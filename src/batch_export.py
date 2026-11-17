# -*- coding: utf-8 -*-
"""一键识别全部钣金件并导出 SolidWorks 零件。"""

from __future__ import annotations

import logging
import math
import time
from dataclasses import dataclass, asdict, replace
from pathlib import Path
from typing import Callable, Sequence

from bend_allowance import BendAllowanceSpec
from cad_analyzer import DrawingAnalysis, primitive_bounds
from drawing_notes import annotate_sheet_parts, reading_order
from drawing_notes import is_non_bend_mark_note as _stamping_note_keywords
from paths_local import ensure_dirs, export_dir_for
from profile_selection import candidate_profile_indices, contained_hole_indices, profile_area
from solidworks_generator import (
    GenerationResult,
    generate_sheet_metal_with_relief_retries,
    profile_bend_indices,
)
from sw_session import SessionOwnershipError, SwCallTimeoutError, is_com_server_disconnect, recycle_exclusive_session
from resume_manifest import fingerprint, verified_output, write_record

logger = logging.getLogger(__name__)

ProgressCallback = Callable[[str], None]


@dataclass(frozen=True)
class SheetPartJob:
    profile_index: int
    bend_indices: tuple[int, ...]
    area_mm2: float
    label: str
    quantity: int = 1
    thickness_mm: float | None = None
    thickness_source: str = ""
    quantity_source: str = ""
    # 清单里显示的尺寸文字，例如 420×180。只用于界面展示。
    size_hint: str = ""
    # 轮廓内是否含图纸文字：图例框/焊接打码说明框等，不是可生产零件。
    text_frame: bool = False
    line_role_pending: tuple[str,...] = ()
    line_role_review_sha256: str | None = None


def format_sheet_part_name(sequence: int, quantity: int, thickness_mm: float) -> str:
    """排序后的零件文件名，例如 ``01×2 2mm.SLDPRT``。"""

    if sequence < 1:
        raise ValueError("序号必须从 1 开始。")
    count = max(int(quantity), 1)
    return f"{sequence:02d}×{count} {thickness_mm:g}mm.SLDPRT"


def resolved_part_thickness(job: SheetPartJob, default_mm: float) -> float:
    """分区大字厚度优先；没有则用界面默认，并写明来源。"""

    if job.thickness_mm is not None:
        logger.info(
            "%s 厚度 %.3g mm 来自分区大字「%s」",
            job.label,
            job.thickness_mm,
            job.thickness_source or "（未记录原文）",
        )
        return job.thickness_mm
    logger.info(
        "%s 未找到所在行/区顶部大字厚度，使用界面默认 %.3g mm",
        job.label,
        default_mm,
    )
    return default_mm


def _unique_part_path(out_root: Path, filename: str) -> Path:
    """主名保持 ``01×2 2mm``，撞名时只在后面加短后缀。"""

    path = out_root / filename
    if not path.exists():
        return path
    stem = path.stem
    suffix = path.suffix
    number = 2
    while True:
        candidate = out_root / f"{stem}_{number}{suffix}"
        if not candidate.exists():
            return candidate
        number += 1


@dataclass
class SheetPartResult:
    job: SheetPartJob
    ok: bool
    path: Path | None = None
    auto_bent: bool = False
    # 自动折弯试满上限仍失败，已改为平板 + 折弯线草图（等人手折）。
    auto_bend_abandoned: bool = False
    auto_bend_attempts: int = 0
    bend_count: int = 0
    # 自动折弯里没折上的条数（>0 表示折了一部分，其余留折弯线手折）。
    bend_failed_count: int = 0
    error: str = ""
    elapsed_sec: float = 0.0
    cad_imported: bool = False
    bend_sketch_line_count: int = 0
    skipped: bool = False
    resume_verified: bool = False
    k_factor_readback: float | None = None
    bend_allowance_verified: bool = False
    bend_deduction_readback_mm: float | None = None
    native_hole_patterns: tuple[dict, ...] = ()
    hole_pattern_decisions: tuple[dict, ...] = ()
    process_parameters: dict | None = None
    outcome_category: str = ""
    session_disconnected: bool = False
    retryable: bool = False

    def __post_init__(self) -> None:
        if not self.outcome_category:
            self.outcome_category = "ok" if self.ok else "failed"

    @property
    def status(self) -> str:
        if not self.ok:
            return "failed"
        if self.skipped:
            return "passed" if self.resume_verified else "unverified_existing"
        if self.auto_bend_abandoned or self.bend_failed_count:
            return "degraded"
        return "passed"



# SolidWorks 连续建很多零件会持续吃内存。超过阈值时只允许回收本任务
# 已经证明独占的会话；证明不了就拒绝，不关闭、不退出用户正在用的实例。
SW_RECYCLE_PRIVATE_MB = 3000
SW_RECYCLE_MIN_COMMIT_FREE_MB = 1500


def _solidworks_memory_mb() -> tuple[float | None, float | None]:
    """(SLDWORKS 私有内存 MB, 系统可用提交内存 MB)；读不到返回 None。"""

    import subprocess

    script = (
        "$p=Get-Process SLDWORKS -ErrorAction SilentlyContinue | Select -First 1;"
        "$o=Get-CimInstance Win32_OperatingSystem;"
        "if($p){[int]($p.PrivateMemorySize64/1MB)}else{-1};"
        "[int]($o.FreeVirtualMemory/1024)"
    )
    try:
        out = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script],
            capture_output=True,
            text=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.split()
        private = float(out[0])
        return (private if private >= 0 else None), float(out[1])
    except Exception:  # noqa: BLE001
        return None, None


def _recycle_solidworks_if_heavy(progress: ProgressCallback | None = None) -> bool:
    """Refuse to restart SolidWorks unless this task proved an exclusive session.

    The memory reading is diagnostic only. It is not a process id, and it is
    not permission to close documents or stop an instance this task did not spawn.
    """

    private, commit_free = _solidworks_memory_mb()
    if private is None:
        return False
    if private < SW_RECYCLE_PRIVATE_MB and (
        commit_free is None or commit_free >= SW_RECYCLE_MIN_COMMIT_FREE_MB
    ):
        return False
    logger.warning(
        "SolidWorks 内存过高（私有 %.0f MB，系统可用提交 %s MB）。"
        "仅当本任务已证明独占会话时才回收。",
        private,
        commit_free,
    )
    if progress:
        progress(f"SolidWorks 内存 {private:.0f} MB，检查是否可以安全回收会话…")
    return recycle_exclusive_session(
        private_mb=private,
        commit_free_mb=commit_free,
        progress=progress,
    )


def stamping_target_indices(
    analysis: DrawingAnalysis,
    located: list[tuple[int, tuple[float, float, float, float]]],
) -> frozenset[int]:
    """旧式邻近范围候选；不得作为取消整件折弯的依据。

    图纸里这类说明文字通常写在一个文字框（图例框/说明框）内部，紧挨着
    它要说明的那块板。规则：打码文字所在的封闭轮廓是说明框，其「紧邻的
    实体零件」（水平相邻且垂直有重叠、或垂直相邻且水平有重叠、距离最近的
    非文字框候选）就是被标记为打码线、不折弯的零件。

    仅为兼容保留，当前生成路径不使用此猜测决定折弯用途。
    """
    stamping_texts = [
        t for t in analysis.text_entities if _stamping_note_keywords(t.text)
    ]
    if not stamping_texts:
        return frozenset()

    # 轮廓分类：内含打码文字的是「说明框」，其余闭合外轮廓是「零件候选」。
    frame_indices: set[int] = set()
    for idx, bounds in located:
        for t in stamping_texts:
            if bounds[0] <= t.x <= bounds[2] and bounds[1] <= t.y <= bounds[3]:
                frame_indices.add(idx)
                break
    part_indices = {idx for idx, _ in located if idx not in frame_indices}
    if not frame_indices or not part_indices:
        return frozenset()

    bounds_of = dict(located)
    targets: set[int] = set()
    for frame_idx in frame_indices:
        fb = bounds_of[frame_idx]
        best_idx: int | None = None
        best_rank: tuple[float, float] | None = None  # (间隙, -重叠) 越小越紧邻
        for part_idx in part_indices:
            pb = bounds_of[part_idx]
            h_overlap = min(fb[3], pb[3]) - max(fb[1], pb[1])
            v_overlap = min(fb[2], pb[2]) - max(fb[0], pb[0])
            if h_overlap > 0:
                gap = max(pb[0] - fb[2], fb[0] - pb[2])
                gap = max(gap, 0.0)
                rank = (gap, -h_overlap)
            elif v_overlap > 0:
                gap = max(pb[1] - fb[3], fb[1] - pb[3])
                gap = max(gap, 0.0)
                rank = (gap, -v_overlap)
            else:
                continue
            if best_rank is None or rank < best_rank:
                best_rank = rank
                best_idx = part_idx
        if best_idx is not None:
            targets.add(best_idx)
    return frozenset(targets)


def part_bend_indices(
    analysis: DrawingAnalysis,
    profile_index: int,
    *,
    stamping_targets: frozenset[int] | None = None,
    line_role_review=None,
) -> tuple[int, ...]:
    """单件和批量共用的折弯选择；特殊注记需明确范围及来源绑定审核。

    stamping_targets 仅保留参数兼容，不再授权清除整件折弯。
    """
    from sheet_line_policy import select_sheet_lines
    decision=select_sheet_lines(analysis,profile_index,line_role_review)
    if decision['pending']:raise ValueError('焊接/反刀等特殊注记的线段范围或方向待确认：'+','.join(decision['pending']))
    return decision['bend_indices']


def discover_sheet_parts(analysis: DrawingAnalysis, *, line_role_reviews=None) -> tuple[SheetPartJob, ...]:
    """外轮廓候选。顺序从上到下、从左到右；厚度和件数从图纸文字读取。"""

    located: list[tuple[int, tuple[float, float, float, float]]] = []
    pending: dict[int, tuple[tuple[int, ...], float]] = {}
    for profile_index in candidate_profile_indices(
        analysis.profiles, include_enclosed=False
    ):
        profile = analysis.profiles[profile_index]
        bounds = primitive_bounds(profile)
        located.append((profile_index, bounds))
    # 文字说明保留原候选线，未定位的特殊用途不能按最近零件直接清零。
    from sheet_line_policy import select_sheet_lines
    decisions={}
    for profile_index, _bounds in located:
        profile = analysis.profiles[profile_index]
        decisions[profile_index]=select_sheet_lines(analysis,profile_index,(line_role_reviews or {}).get(profile_index))
        pending[profile_index] = (
            decisions[profile_index]['bend_indices'],
            profile_area(profile),
        )
    annotations = annotate_sheet_parts(located, list(analysis.text_entities))
    jobs: list[SheetPartJob] = []
    for sequence, profile_index in enumerate(reading_order(located), start=1):
        bends, area = pending[profile_index]
        note = annotations.get(profile_index)
        bounds = next(b for i, b in located if i == profile_index)
        size_hint = f"{bounds[2] - bounds[0]:.0f}×{bounds[3] - bounds[1]:.0f}"
        text_inside = [
            t.text
            for t in analysis.text_entities
            if bounds[0] <= t.x <= bounds[2] and bounds[1] <= t.y <= bounds[3]
        ]
        jobs.append(
            SheetPartJob(
                profile_index=profile_index,
                bend_indices=bends,
                area_mm2=area,
                label=f"件{sequence:02d}_#{profile_index + 1}",
                quantity=1 if note is None else note.quantity,
                thickness_mm=None if note is None else note.thickness_mm,
                thickness_source="" if note is None else note.thickness_source,
                quantity_source="" if note is None else note.quantity_source,
                size_hint=size_hint,
                text_frame=bool(text_inside),
                line_role_pending=decisions[profile_index]['pending'],
                line_role_review_sha256=decisions[profile_index]['review_sha256'],
            )
        )
    return tuple(jobs)


def resolve_batch_part_bend(job,thickness_mm,radius_mm,angle_degrees,flip_direction,allowance=None):
    thickness=resolved_part_thickness(job,thickness_mm)
    if not math.isfinite(thickness) or thickness<=0:raise ValueError('逐件板厚必须为正的有限数值')
    spec=allowance if job.bend_indices else None
    selection=None
    if job.bend_indices and spec is None:
        from factory_bend_rules import shop_bend_spec
        spec,selection=shop_bend_spec(thickness,radius_mm,angle_degrees,reverse=flip_direction)
    return thickness,spec,selection


def batch_process_plan(jobs,thickness_mm,radius_mm,angle_degrees,flip_direction=False,allowance=None):
    """Read-only per-part process gate; never invent rules or confirm material."""
    rows=[]
    for job in jobs:
        try:
            if job.line_role_pending:raise ValueError('特殊线段用途尚未确认')
            thickness,spec,selection=resolve_batch_part_bend(job,thickness_mm,radius_mm,angle_degrees,flip_direction,allowance)
            row={'label':job.label,'profile':job.profile_index+1,'status':'ready','thickness_mm':thickness,
                 'thickness_source':job.thickness_source or 'explicit_operator_default',
                 'bend_count':len(job.bend_indices),'bend_allowance':asdict(spec) if spec else None,
                 'line_role_review_sha256':job.line_role_review_sha256,
                 'factory_selection':selection,'production_approved':False}
        except ValueError as error:
            row={'label':job.label,'profile':job.profile_index+1,'status':'pending_confirmation','error':str(error),'production_approved':False}
        rows.append(row)
    return rows


def require_batch_process_ready(rows):
    pending=[row for row in rows if row['status']!='ready']
    if pending:raise ValueError('批量工艺待确认：'+'；'.join(row['label']+'：'+row['error'] for row in pending))


def selected_sheet_jobs(jobs, labels):
    """Resolve an explicit reviewed selection; None retains legacy all-parts mode."""
    real=tuple(job for job in jobs if not job.text_frame)
    if labels is None:return real
    if not isinstance(labels,(list,tuple)) or any(not isinstance(label,str) or not label.strip() for label in labels):
        raise ValueError('批量选择清单必须是非空编号组成的列表')
    if len(set(labels))!=len(labels):raise ValueError('批量选择清单包含重复编号')
    known={job.label for job in real}
    if set(labels)-known:raise ValueError('批量选择包含不存在或不可导出的编号，请重新预检')
    wanted=set(labels)
    selected=tuple(job for job in real if job.label in wanted)
    if any(job.line_role_pending for job in selected):raise ValueError('勾选零件存在待核对的特殊线段用途，请先逐件审核')
    return selected


def export_all_sheet_parts(
    analysis: DrawingAnalysis,
    *,
    thickness_mm: float,
    radius_mm: float,
    angle_degrees: float = 90.0,
    flip_direction: bool = False,
    bend_allowance: BendAllowanceSpec | None = None,
    auto_bend: bool = True,
    output_dir: Path | None = None,
    progress: ProgressCallback | None = None,
    skip_existing: bool = False,
    on_result: Callable[[SheetPartResult], None] | None = None,
    selected_labels: Sequence[str] | None = None,
    jobs: Sequence[SheetPartJob] | None = None,
    line_role_reviews=None,
    expected_factory_table_sha256=None,
) -> list[SheetPartResult]:
    """对图上每块外轮廓导出一个 SLDPRT；单件失败跳过并继续。

    skip_existing=True：输出文件已存在的件视为已完成直接跳过（断点续跑）。
    on_result：每件完成后立即回调（用于逐件落盘进度日志）。
    selected_labels：只导这些编号（确认窗里勾选的）；None 表示全导。
    jobs：复用调用方已经识别好的清单，省一次重复识别。
    """

    from sheet_safety import bend_note_warning
    from sw_session import current_lease
    lease = current_lease()
    if lease is not None and (lease.disconnected or lease.writes_blocked or lease.timed_out or lease.poisoned):
        raise SessionOwnershipError(
            "检测到当前 SolidWorks 会话已断连、超时或禁止写入；拒绝继续复用故障连接执行批量建模"
        )
    warning=bend_note_warning(analysis)
    if warning:raise ValueError(warning)
    ensure_dirs()
    out_root = output_dir or export_dir_for(analysis.path.stem)
    out_root.mkdir(parents=True, exist_ok=True)
    all_jobs = tuple(jobs) if jobs is not None else discover_sheet_parts(analysis,line_role_reviews=line_role_reviews)
    from sheet_line_policy import select_sheet_lines,instruction_intents
    if jobs is not None and (line_role_reviews or instruction_intents(analysis)):
        selected=[]
        for job in all_jobs:
            decision=select_sheet_lines(analysis,job.profile_index,(line_role_reviews or {}).get(job.profile_index))
            selected.append(replace(job,bend_indices=decision['bend_indices'],line_role_pending=decision['pending'],
                                    line_role_review_sha256=decision['review_sha256']))
        all_jobs=tuple(selected)
    # 疑似文字框（图例框、焊接打码说明框）不是可生产零件，默认排除。
    # 调用方若已显式确认这些候选是可生产零件，可传 jobs 时把 text_frame 置 False。
    frames = [job for job in all_jobs if job.text_frame]
    all_jobs = tuple(job for job in all_jobs if not job.text_frame)
    if frames:
        names = "、".join(job.label for job in frames)
        logger.info("一键全部导出：排除 %d 个疑似文字框：%s", len(frames), names)
        if progress:
            progress(f"已排除 {len(frames)} 个疑似文字框（{names}），不进入生成清单")
    # 编号按整张图排好序的序号算，勾掉一件不影响其余件的文件名，
    # 否则中途重开一次、勾选变了，已导出的文件就对不上号了。
    numbered = list(enumerate(all_jobs, start=1))
    if selected_labels is not None:
        wanted = {job.label for job in selected_sheet_jobs(all_jobs,selected_labels)}
        numbered = [entry for entry in numbered if entry[1].label in wanted]
        dropped = len(all_jobs) - len(numbered)
        if dropped:
            logger.info("一键全部导出：确认窗里取消了 %d 件，实际导出 %d 件", dropped, len(numbered))
            if progress:
                progress(f"已取消 {dropped} 件，只导出勾选的 {len(numbered)} 件")
    if not numbered:
        if progress:
            progress("没有勾选任何件，未导出。")
        return []
    if progress:
        progress(f"识别到 {len(all_jobs)} 块钣金件，本次导出 {len(numbered)} 件，输出目录 {out_root}")
    logger.info(
        "一键全部导出：图纸=%s 件数=%d（导出 %d）折弯线总数=%d 输出=%s",
        analysis.path.name,
        len(all_jobs),
        len(numbered),
        len(analysis.bend_lines),
        out_root,
    )
    import solidworks_generator as _swg

    previous_close = _swg.CLOSE_SAVED_DOCS
    _swg.CLOSE_SAVED_DOCS = True
    try:
        return _export_jobs(
            analysis, numbered, out_root, thickness_mm, radius_mm, angle_degrees,
            flip_direction, bend_allowance, auto_bend, progress,
            skip_existing, on_result, line_role_reviews,
            expected_factory_table_sha256,
        )
    finally:
        _swg.CLOSE_SAVED_DOCS = previous_close


def _export_jobs(
    analysis, numbered_jobs, out_root, thickness_mm, radius_mm, angle_degrees,
    flip_direction, bend_allowance, auto_bend, progress,
    skip_existing=False, on_result=None, line_role_reviews=None,
    expected_factory_table_sha256=None,
) -> list[SheetPartResult]:
    results: list[SheetPartResult] = []
    for sequence, job in numbered_jobs:
        part_thickness = resolved_part_thickness(job, thickness_mm)
        effective_allowance=bend_allowance if job.bend_indices else None
        factory_selection=None
        try:
            if job.line_role_pending:raise ValueError('焊接/反刀文字范围待核对：'+','.join(job.line_role_pending))
            if job.line_role_review_sha256:
                from sheet_line_policy import select_sheet_lines
                decision=select_sheet_lines(analysis,job.profile_index,(line_role_reviews or {}).get(job.profile_index))
                if (decision['pending'] or decision['review_sha256']!=job.line_role_review_sha256
                        or decision['bend_indices']!=job.bend_indices):raise ValueError('逐线审核过期或未随任务提交')
            if job.bend_indices and effective_allowance is None:
                part_thickness,effective_allowance,factory_selection=resolve_batch_part_bend(job,thickness_mm,radius_mm,angle_degrees,flip_direction)
            if factory_selection is not None and expected_factory_table_sha256 is not None and factory_selection['table_file_sha256']!=expected_factory_table_sha256:
                raise ValueError('本厂扣除表在批量执行期间变化，禁止按新表继续生成，请重新确认')
        except ValueError as error:
            item=SheetPartResult(
                job=job,
                ok=False,
                error=str(error),
                outcome_category="pending_confirmation",
                retryable=False,
            )
            results.append(item)
            if progress:progress(f'{job.label} 待确认（未生成）：{error}')
            if on_result:
                try:on_result(item)
                except Exception:logger.exception('on_result callback failed for pending line review')
            continue
        filename = format_sheet_part_name(sequence, job.quantity, part_thickness)
        process_parameters={'thickness_mm':part_thickness,'thickness_source':job.thickness_source or 'explicit_operator_default',
                            'line_role_review_sha256':job.line_role_review_sha256,
                            'bend_allowance':asdict(effective_allowance) if effective_allowance else None,
                            'factory_selection':factory_selection,'production_approved':False}
        canonical = out_root / filename
        resume_key = fingerprint(Path(analysis.path), dict(
            job=asdict(job), thickness_mm=part_thickness, radius_mm=radius_mm,
            angle_degrees=angle_degrees, flip_direction=flip_direction,
            bend_allowance=asdict(effective_allowance) if effective_allowance else None,
            factory_selection=factory_selection,
            auto_bend=auto_bend, primitives=[asdict(p) for p in analysis.primitives],
            profiles=[asdict(p) for p in analysis.profiles],
            bend_lines=[asdict(p) for p in analysis.bend_lines],
        ), Path(__file__).resolve().parent)
        existing = verified_output(canonical, resume_key) if skip_existing else None
        if existing is not None:
            item = SheetPartResult(job=job, ok=True, path=existing, skipped=True,
                                   process_parameters=process_parameters,
                                   resume_verified=True,
                                   auto_bent=auto_bend and bool(job.bend_indices),
                                   bend_count=len(job.bend_indices) if auto_bend else 0)
            logger.info("已存在，跳过 %s：%s", job.label, canonical)
            if progress:
                progress(f"{job.label} 已存在，跳过")
            results.append(item)
            if on_result:
                try:
                    on_result(item)
                except Exception:
                    logger.exception("on_result callback failed for resumed artifact")
            continue
        try:
            _recycle_solidworks_if_heavy(progress)
        except SessionOwnershipError as error:
            logger.error(
                "拒绝回收 SolidWorks 会话（不关闭、不退出、不结束未知实例）：%s",
                error,
            )
            if progress:
                progress(f"拒绝重启 SolidWorks：{error}")
        except Exception:  # noqa: BLE001
            logger.exception("SolidWorks 内存检查失败，已跳过会话回收")
        output = _unique_part_path(out_root, filename)
        if progress:
            progress(
                f"导出 {filename}（轮廓 #{job.profile_index + 1}，"
                f"折弯 {len(job.bend_indices)} 条，板厚 {part_thickness:g} mm）…"
            )
        t0 = time.monotonic()
        session_failed=False
        try:
            result: GenerationResult = generate_sheet_metal_with_relief_retries(
                analysis,
                job.profile_index,
                job.bend_indices,
                part_thickness,
                radius_mm,
                angle_degrees,
                output,
                flip_direction=flip_direction,
                bend_allowance=effective_allowance,
                auto_bend=auto_bend and bool(job.bend_indices),
                progress=(
                    (lambda text, label=job.label: progress(f"{label}：{text}"))
                    if progress
                    else None
                ),
            )
            if effective_allowance is not None and job.bend_indices:
                if not result.bend_allowance_verified:
                    raise RuntimeError('requested batch bend allowance was not verified')
                if effective_allowance.mode=='k_factor' and (result.k_factor_readback is None or
                        not math.isclose(result.k_factor_readback,effective_allowance.k_factor,abs_tol=1e-8)):
                    raise RuntimeError('requested batch K factor differs from native readback')
                if effective_allowance.mode=='bend_deduction' and (getattr(result,'bend_deduction_readback_mm',None) is None or
                        not math.isclose(result.bend_deduction_readback_mm,effective_allowance.bend_deduction_mm,abs_tol=1e-8)):
                    raise RuntimeError('requested batch deduction differs from native readback')
            item = SheetPartResult(
                job=job,
                ok=True,
                process_parameters=process_parameters,
                k_factor_readback=getattr(result,'k_factor_readback',None) if job.bend_indices else None,
                bend_allowance_verified=bool(getattr(result,'bend_allowance_verified',False)) if job.bend_indices else False,
                bend_deduction_readback_mm=getattr(result,'bend_deduction_readback_mm',None) if job.bend_indices else None,
                native_hole_patterns=tuple(getattr(result,"native_hole_patterns",())),
                hole_pattern_decisions=tuple(getattr(result,"hole_pattern_decisions",())),
                path=result.path,
                auto_bent=result.auto_bent,
                auto_bend_abandoned=result.auto_bend_abandoned,
                auto_bend_attempts=result.auto_bend_attempts,
                bend_count=result.bend_count,
                bend_failed_count=result.auto_bend_failed_count,
                elapsed_sec=time.monotonic() - t0,
                cad_imported=result.cad_imported,
                bend_sketch_line_count=result.bend_sketch_line_count,
            )
            write_record(canonical, Path(result.path), resume_key, item.status)
            logger.info(
                "导出成功 %s path=%s auto_bent=%s bends=%d 原样导入=%s 折弯线草图=%d/%d %.1fs",
                job.label,
                result.path,
                result.auto_bent,
                result.bend_count,
                result.cad_imported,
                result.bend_sketch_line_count,
                len(job.bend_indices),
                item.elapsed_sec,
            )
            if (
                job.bend_indices
                and not result.auto_bent
                and result.bend_sketch_line_count != len(job.bend_indices)
            ):
                logger.warning(
                    "%s 平板件折弯线草图 %d 条 ≠ 识别 %d 条",
                    job.label,
                    result.bend_sketch_line_count,
                    len(job.bend_indices),
                )
        except Exception as error:  # noqa: BLE001 - 单件失败不中断整批
            session_failed=isinstance(error,(SessionOwnershipError,SwCallTimeoutError)) or is_com_server_disconnect(error)
            if session_failed:
                from sw_session import current_lease
                active_lease = current_lease()
                if active_lease is not None:
                    active_lease.disconnected = True
                    active_lease.writes_blocked = True
            item = SheetPartResult(
                job=job,
                ok=False,
                error=str(error),
                process_parameters=process_parameters,
                elapsed_sec=time.monotonic() - t0,
                outcome_category="failed",
                session_disconnected=bool(session_failed),
                retryable=not session_failed,
            )
            logger.exception("导出失败 %s：%s", job.label, error)
            if progress:
                progress(f"{job.label} 失败：{error}")
        results.append(item)
        if on_result:
            try:
                on_result(item)
            except Exception:  # noqa: BLE001
                logger.exception("on_result 回调失败")
        if session_failed:
            if progress:progress('原生会话状态不明，已停止后续 CAD 写入；保留已生成文件和失败记录。')
            break
    ok = sum(1 for item in results if item.ok)
    manual = [item for item in results if item.ok and item.auto_bend_abandoned]
    partial = [
        item
        for item in results
        if item.ok and item.bend_failed_count and not item.auto_bend_abandoned
    ]
    if progress:
        if manual or partial:
            parts = [f"完成：成功 {ok}/{len(results)}"]
            if manual:
                parts.append(
                    f"其中 {len(manual)} 件自动折弯失败已改手折（折弯线草图已留）"
                )
            if partial:
                parts.append(
                    f"{len(partial)} 件部分折弯未成（折弯线已留）"
                )
            parts.append(f"目录 {out_root}")
            progress("；".join(parts[:-1]) + "，" + parts[-1])
        else:
            progress(f"完成：成功 {ok}/{len(results)}，目录 {out_root}")
    if manual:
        logger.warning(
            "自动折弯放弃，已改手折的件：%s",
            "、".join(item.job.label for item in manual),
        )
    if partial:
        logger.warning(
            "部分折弯未成的件：%s",
            "、".join(
                f"{item.job.label}({item.bend_failed_count}条)"
                for item in partial
            ),
        )
    return results


def summarize_sheet_batch_accounting(
    planned_jobs: Sequence[SheetPartJob],
    results: Sequence[SheetPartResult],
) -> dict:
    """T-SHT-03.B1 / T-SES-04.B1：核算计划数量 = 成功 + 失败 + 待确认 + 未运行，并给出允许重试清单。"""
    planned = [j for j in planned_jobs if not j.text_frame]
    by_profile = {item.job.profile_index: item for item in results}
    ok_labels: list[str] = []
    failed_labels: list[str] = []
    pending_labels: list[str] = []
    not_run_labels: list[str] = []
    disconnected_labels: list[str] = []
    same_session_retryable: list[str] = []
    fresh_session_retryable: list[str] = []

    for job in planned:
        item = by_profile.get(job.profile_index)
        if item is None:
            not_run_labels.append(job.label)
            fresh_session_retryable.append(job.label)
            continue
        if item.ok:
            ok_labels.append(job.label)
        elif item.outcome_category == "pending_confirmation":
            pending_labels.append(job.label)
        else:
            failed_labels.append(job.label)
            if item.session_disconnected:
                disconnected_labels.append(job.label)
                fresh_session_retryable.append(job.label)
            elif item.retryable:
                same_session_retryable.append(job.label)
                fresh_session_retryable.append(job.label)

    planned_count = len(planned)
    ok_count = len(ok_labels)
    failed_count = len(failed_labels)
    pending_count = len(pending_labels)
    not_run_count = len(not_run_labels)
    if planned_count != (ok_count + failed_count + pending_count + not_run_count):
        raise RuntimeError(
            f"批次统计不守恒：planned={planned_count}, ok={ok_count}, failed={failed_count}, "
            f"pending={pending_count}, not_run={not_run_count}"
        )

    return {
        "planned_count": planned_count,
        "ok_count": ok_count,
        "failed_count": failed_count,
        "pending_confirmation_count": pending_count,
        "not_run_count": not_run_count,
        "invariant_verified": True,
        "session_disconnected": bool(disconnected_labels),
        "ok_labels": ok_labels,
        "failed_labels": failed_labels,
        "pending_confirmation_labels": pending_labels,
        "not_run_labels": not_run_labels,
        "disconnected_labels": disconnected_labels,
        "retryable_same_session_labels": [] if disconnected_labels else same_session_retryable,
        "retryable_after_fresh_session_labels": fresh_session_retryable,
    }


def select_retryable_sheet_labels(accounting: dict, *, fresh_session_confirmed: bool = False) -> list[str]:
    """仅返回允许重试的条目：已完成项不重跑、待确认项未补齐参数绝不自动重试、断连会话未重建新会话前拒绝重试。"""
    if accounting.get("session_disconnected") and not fresh_session_confirmed:
        raise SessionOwnershipError("上一次批次因 COM 断连/超时中止；未启动全新受控会话前，禁止在故障连接上重试")
    key = "retryable_after_fresh_session_labels" if fresh_session_confirmed else "retryable_same_session_labels"
    return list(accounting.get(key) or [])
