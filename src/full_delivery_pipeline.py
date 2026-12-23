# -*- coding: utf-8 -*-
"""整单全链路一键交付引擎（激光分厚DXF -> 真钣金五张套图/合订本PDF -> 4-Sheet Excel -> 视觉自检 -> 车间交付包）。

顶层不导入 tkinter 或 SolidWorks COM。所有产出严格保留 production_approved=False。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

from assembly_laser_export import export_assembly_laser_dxfs
from drawing_visual_review import audit_five_sheets_visual, audit_laser_pack_visual
from excel_summary_export import export_excel_summary
from five_sheet_drawing import generate_five_sheets
from job_checkpoint import JobCheckpoint, clear_job_cancel, is_cancel_requested
from runtime_env_selector import resolve_cli_python
from sheetmetal_dfm_preflight import run_laser_pack_dfm_preflight
from workshop_delivery import build_workshop_package
from workshop_manifest import collect_workshop_manifest


def run_isolated_sw_call(
    module_name: str,
    func_name: str,
    kwargs: dict[str, Any],
    *,
    timeout: float | None = 660.0,
) -> dict[str, Any]:
    """Run a live SolidWorks COM entry function in a fresh child Python process with an unconsumed SessionLease."""
    root = Path(__file__).resolve().parent.parent
    src = root / 'src'
    code = (
        'import json, sys\n'
        f'sys.path[:0] = [{str(root)!r}, {str(src)!r}]\n'
        'payload = json.loads(sys.stdin.read())\n'
        f'mod = __import__({module_name!r}, fromlist=[{func_name!r}])\n'
        f'fn = getattr(mod, {func_name!r})\n'
        'res = fn(**payload)\n'
        "sys.stdout.write('\\n__SW_JSON_RESULT__=' + json.dumps(res, ensure_ascii=False, default=str) + '\\n')\n"
    )
    run_kw: dict[str, Any] = {}
    if sys.platform == 'win32':
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        if flags:
            run_kw['creationflags'] = flags
    try:
        proc = subprocess.run(
            [resolve_cli_python(sys.executable), '-X', 'utf8', '-c', code],
            input=json.dumps(kwargs, ensure_ascii=False, default=str),
            cwd=root,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=timeout,
            **run_kw,
        )
    except subprocess.TimeoutExpired as exc:
        limit_text = f'{float(timeout):g}' if timeout is not None else '未知'
        raise TimeoutError(
            f'{module_name}.{func_name} 隔离 SolidWorks 子进程执行超时（超过 {limit_text} 秒未返回，已停止等待；'
            '未强制结束 SolidWorks 进程，请检查 SolidWorks 是否有弹窗阻塞）'
        ) from exc
    for line in reversed(proc.stdout.splitlines()):
        if line.startswith('__SW_JSON_RESULT__='):
            return json.loads(line[len('__SW_JSON_RESULT__='):])
    err_detail = (proc.stderr or proc.stdout or f'exit code {proc.returncode}').strip()
    raise RuntimeError(f'{module_name}.{func_name} 子进程执行失败：{err_detail}')


def _write_delivery_progress(
    dest: Path,
    stages_state: dict[str, dict[str, Any]],
    *,
    current_stage: str,
    started_ts: float,
    done: bool = False,
) -> None:
    """Atomically snapshot the 5 full-delivery stage states for live UI stepper polling."""
    payload = {
        'schema_version': 1,
        'kind': 'full_delivery_progress',
        'current_stage': current_stage,
        'done': bool(done),
        'elapsed_s': round(max(0.0, time.monotonic() - started_ts), 2),
        'stages': stages_state,
    }
    target = dest / 'full_delivery_progress.json'
    tmp = dest / f'.tmp_progress_{os.getpid()}.json'
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
        os.replace(tmp, target)
    except OSError:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def run_full_delivery_pipeline(
    out_dir: str | Path,
    *,
    asm_path: str | Path | None = None,
    sw_exe: str | Path | None = None,
    template_dir: str | Path | None = None,
    machine_name: str | None = None,
    thickness_mm: float | None = None,
    order: str = 'ORD-AUTO',
    revision: str = 'R01',
    sets_qty: int = 1,
    offline: bool = False,
    offline_laser_fixture: dict[str, Any] | str | Path | None = None,
    reuse_existing: bool = False,
    render_preview: bool = True,
    resume: bool = False,
    machine_pack: str | Path | dict[str, Any] | None = None,
    include_cost_sheet: bool = False,
    include_bar_cutting_sheet: bool = False,
    include_quote_sheet: bool = False,
) -> dict[str, Any]:
    """Run all 5 factory delivery stages into a single fresh (or resumed) order delivery folder."""
    from workshop_manifest import scan_workshop_source

    dest = Path(out_dir).expanduser().resolve()
    if dest.exists() and not resume:
        raise FileExistsError(f'输出目录已存在，拒绝覆盖已有交付结果：{dest}')

    clean_order = str(order or '').strip() or 'ORD-AUTO'
    clean_rev = str(revision or '').strip() or 'R01'
    fp_payload = json.dumps(
        {
            'kind': 'full_delivery_pipeline',
            'order': clean_order,
            'revision': clean_rev,
            'sets_qty': int(sets_qty),
            'asm_name': Path(asm_path).name if asm_path else '',
            'machine_name': machine_name or '',
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    job_fp = hashlib.sha256(fp_payload.encode('utf-8')).hexdigest()

    if resume and dest.exists() and (dest / 'job_checkpoint.json').is_file():
        checkpoint = JobCheckpoint.load(dest, expected_kind='full_delivery_pipeline', expected_fingerprint=job_fp)
    else:
        dest.mkdir(parents=True, exist_ok=True)
        checkpoint = JobCheckpoint(
            dest,
            kind='full_delivery_pipeline',
            job_fingerprint=job_fp,
            metadata={
                'asm_path': str(Path(asm_path).expanduser().resolve()) if asm_path else '',
                'template_dir': str(Path(template_dir).expanduser().resolve()) if template_dir else '',
                'machine_name': machine_name or '',
                'thickness_mm': thickness_mm,
                'order': clean_order,
                'revision': clean_rev,
                'sets_qty': int(sets_qty),
                'offline': bool(offline or asm_path is None),
            },
        )
        checkpoint.save()
    clear_job_cancel(dest)

    started_ts = time.monotonic()
    resumed_stages: list[str] = []
    stages_state: dict[str, dict[str, Any]] = {
        'laser_export': {'state': 'pending', 'detail': ''},
        'five_sheets': {'state': 'pending', 'detail': ''},
        'excel_summary': {'state': 'pending', 'detail': ''},
        'visual_review': {'state': 'pending', 'detail': ''},
        'workshop_package': {'state': 'pending', 'detail': ''},
    }
    stage1_dir = dest / '01_整机激光下料'
    stage2_dir = dest / '02_公司五张套图'
    stage3_dir = dest / '03_采购与下料汇总'
    stage4_dir = dest / '04_视觉与几何自检'
    stage5_dir = dest / '05_车间交付包'
    five_manifest_path = stage2_dir / 'five_sheets_manifest.json'
    vis_report_path = stage4_dir / 'full_visual_review.json'
    stage5_manifest_path = stage5_dir / 'workshop_stage_manifest.json'
    laser_report: dict[str, Any] | None = None
    laser_manifest_path: Path | None = None
    five_report: dict[str, Any] = {}
    excel_report: dict[str, Any] = {}
    vis_passed = False
    dfm_summary: dict[str, Any] | None = None
    pkg_report: dict[str, Any] = {}

    def _cancelled_result() -> dict[str, Any]:
        for s_k, s_v in stages_state.items():
            if s_v.get('state') in {'pending', 'running'}:
                stages_state[s_k] = {'state': 'cancelled', 'detail': '用户安全中止（SolidWorks 已正常退出）'}
        _write_delivery_progress(dest, stages_state, current_stage='cancelled', started_ts=started_ts, done=True)
        payload = {
            'schema_version': 1,
            'kind': 'full_delivery_pipeline',
            'order': clean_order,
            'revision': clean_rev,
            'sets_qty': int(sets_qty),
            'status': 'cancelled',
            'cancelled': True,
            'passed_deterministic': False,
            'production_approved': False,
            'out_dir': str(dest),
            'resumed_stages': resumed_stages,
            'stages': {
                'laser_export': {
                    'dir': str(stage1_dir),
                    'executed': laser_report is not None,
                    'manifest_path': str(laser_manifest_path) if laser_manifest_path else '',
                    'sheet_parts_count': len((laser_report or {}).get('sheet_parts') or ()),
                    'failed_parts_count': len((laser_report or {}).get('failed_parts') or ()),
                },
                'five_sheets': {
                    'dir': str(stage2_dir),
                    'manifest_path': str(five_manifest_path) if five_manifest_path.is_file() else '',
                    'validation_passed': bool((five_report.get('validation') or {}).get('passed')),
                    'banjin_geometry_from_template': five_report.get('banjin_geometry_from_template'),
                    'pdf_booklet': five_report.get('pdf_booklet'),
                },
                'excel_summary': {
                    'dir': str(stage3_dir),
                    'format': excel_report.get('format'),
                    'path': excel_report.get('path'),
                },
                'visual_review': {
                    'dir': str(stage4_dir),
                    'report_path': str(vis_report_path) if vis_report_path.is_file() else '',
                    'passed_deterministic': False,
                    'dfm_preflight': dfm_summary,
                },
                'workshop_package': {
                    'dir': str(stage5_dir),
                    'report_directory': pkg_report.get('report_directory'),
                    'files_count': (pkg_report.get('counts') or {}).get('files', 0),
                    'issues_count': (pkg_report.get('counts') or {}).get('issues', 0),
                },
            },
        }
        (dest / 'full_delivery_manifest.json').write_text(
            json.dumps(payload, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )
        return payload

    if is_cancel_requested(dest, check_parent=False):
        return _cancelled_result()

    # Stage 1: Whole-assembly thickness-grouped laser DXFs
    stages_state['laser_export'] = {'state': 'running', 'detail': '正在分析并导出激光下料 DXF…'}
    _write_delivery_progress(dest, stages_state, current_stage='laser_export', started_ts=started_ts)
    laser_report: dict[str, Any] | None = None
    laser_manifest_path: Path | None = None
    cached_s1 = checkpoint.can_skip_stage('laser_export') if resume else None
    if cached_s1 is not None:
        laser_manifest_path = cached_s1
        laser_report = json.loads(cached_s1.read_text(encoding='utf-8-sig'))
        resumed_stages.append('laser_export')
    elif not offline and asm_path is not None and offline_laser_fixture is None:
        s1_resume = bool(resume and stage1_dir.exists() and (stage1_dir / 'job_checkpoint.json').is_file())
        laser_report = run_isolated_sw_call(
            'assembly_laser_export',
            'export_assembly_laser_dxfs',
            {
                'asm_path': str(asm_path),
                'out_dir': str(stage1_dir),
                'sw_exe': str(sw_exe) if sw_exe else None,
                'sets_qty': int(sets_qty),
                'order': clean_order,
                'revision': clean_rev,
                'generate_excel': False,
                'render_preview': render_preview,
                'reuse_existing': reuse_existing,
                'resume': s1_resume,
            },
        )
        cand_lm = stage1_dir / 'laser_export_manifest.json'
        if cand_lm.is_file():
            laser_manifest_path = cand_lm
    elif offline_laser_fixture is not None:
        s1_resume = bool(resume and stage1_dir.exists() and (stage1_dir / 'job_checkpoint.json').is_file())
        laser_report = export_assembly_laser_dxfs(
            asm_path,
            stage1_dir,
            sw_exe=sw_exe,
            sets_qty=int(sets_qty),
            order=clean_order,
            revision=clean_rev,
            generate_excel=False,
            render_preview=render_preview,
            reuse_existing=reuse_existing,
            offline_fixture=offline_laser_fixture,
            resume=s1_resume,
        )
        cand_lm = stage1_dir / 'laser_export_manifest.json'
        if cand_lm.is_file():
            laser_manifest_path = cand_lm
    if laser_report is not None:
        sp_cnt = len(laser_report.get('sheet_parts') or ())
        fp_cnt = len(laser_report.get('failed_parts') or ())
        s1_ok = fp_cnt == 0
        stages_state['laser_export'] = {'state': 'done' if s1_ok else 'failed', 'detail': f'{sp_cnt} 种钣金 / 失败 {fp_cnt}'}
        if s1_ok and laser_manifest_path is not None and 'laser_export' not in resumed_stages:
            checkpoint.record_stage('laser_export', status='done', output_manifest=laser_manifest_path, detail=stages_state['laser_export']['detail'])
    else:
        stages_state['laser_export'] = {'state': 'skipped', 'detail': '离线模式按模板生成'}

    if is_cancel_requested(dest, check_parent=False) or bool((laser_report or {}).get('cancelled')):
        return _cancelled_result()

    # Stage 2: Chutu-consistent 5-sheet DXF pack + 5-page PDF booklet (using live sheet-metal nesting when available)
    stages_state['five_sheets'] = {'state': 'running', 'detail': '正在生成公司五张套图 DXF 与 PDF 合订本…'}
    _write_delivery_progress(dest, stages_state, current_stage='five_sheets', started_ts=started_ts)
    use_laser = (
        laser_manifest_path
        if (laser_manifest_path is not None and laser_manifest_path.is_file() and (laser_report or {}).get('sheet_parts'))
        else None
    )
    cached_s2 = checkpoint.can_skip_stage('five_sheets') if (resume and ('laser_export' in resumed_stages or use_laser is None)) else None
    if cached_s2 is not None:
        five_report = json.loads(cached_s2.read_text(encoding='utf-8-sig'))
        resumed_stages.append('five_sheets')
    else:
        if resume and stage2_dir.exists():
            shutil.rmtree(stage2_dir)
        use_offline_five = offline or (asm_path is None)
        if use_offline_five:
            five_report = generate_five_sheets(
                stage2_dir,
                asm_path=asm_path,
                sw_exe=sw_exe,
                template_dir=template_dir,
                machine_name=machine_name,
                thickness_mm=thickness_mm,
                order=clean_order,
                revision=clean_rev,
                offline=True,
                render_preview=render_preview,
                laser_manifest=use_laser,
                live_banjin=bool(use_laser is not None),
                reuse_existing=reuse_existing,
                machine_pack=machine_pack,
            )
        else:
            five_report = run_isolated_sw_call(
                'five_sheet_drawing',
                'generate_five_sheets',
                {
                    'out_dir': str(stage2_dir),
                    'asm_path': str(asm_path),
                    'sw_exe': str(sw_exe) if sw_exe else None,
                    'template_dir': str(template_dir) if template_dir else None,
                    'machine_name': machine_name,
                    'thickness_mm': thickness_mm,
                    'order': clean_order,
                    'revision': clean_rev,
                    'offline': False,
                    'render_preview': render_preview,
                    'laser_manifest': str(use_laser) if use_laser else None,
                    'live_banjin': bool(use_laser is not None),
                    'reuse_existing': reuse_existing,
                    'machine_pack': machine_pack,
                },
            )
        if bool((five_report.get('validation') or {}).get('passed')) and five_manifest_path.is_file():
            checkpoint.record_stage('five_sheets', status='done', output_manifest=five_manifest_path, detail='5张套图+PDF')
    five_ok = bool((five_report.get('validation') or {}).get('passed'))
    stages_state['five_sheets'] = {'state': 'done' if five_ok else 'failed', 'detail': '5 张 DXF 与合订本已输出'}

    if is_cancel_requested(dest, check_parent=False):
        return _cancelled_result()

    # Stage 3: 4-Sheet procurement, laser cutting & weight Excel summary
    excel_manifest_path = stage3_dir / 'excel_summary_manifest.json'
    stages_state['excel_summary'] = {'state': 'running', 'detail': '正在生成 4-Sheet Excel 采购与下料汇总…'}
    _write_delivery_progress(dest, stages_state, current_stage='excel_summary', started_ts=started_ts)
    cached_s3 = checkpoint.can_skip_stage('excel_summary') if (resume and 'five_sheets' in resumed_stages) else None
    excel_report: dict[str, Any] | None = None
    if cached_s3 is not None:
        try:
            cand_excel = json.loads(cached_s3.read_text(encoding='utf-8-sig'))
            if cand_excel.get('path') and Path(str(cand_excel['path'])).exists():
                excel_report = cand_excel
                resumed_stages.append('excel_summary')
        except Exception:
            excel_report = None
    if excel_report is None:
        if resume and stage3_dir.exists():
            shutil.rmtree(stage3_dir)
        stage3_dir.mkdir(parents=True, exist_ok=True)
        excel_report = export_excel_summary(
            stage3_dir / '采购与下料汇总.xlsx',
            five_sheets_manifest=five_manifest_path,
            laser_manifest=laser_manifest_path if (laser_manifest_path and laser_manifest_path.is_file()) else None,
            sets_qty=int(sets_qty),
            order=clean_order,
            revision=clean_rev,
            include_cost_sheet=bool(include_cost_sheet),
            include_bar_cutting_sheet=bool(include_bar_cutting_sheet),
            include_quote_sheet=bool(include_quote_sheet),
        )
        excel_manifest_path.write_text(json.dumps(excel_report, ensure_ascii=False, indent=2), encoding='utf-8')
        checkpoint.record_stage('excel_summary', status='done', output_manifest=excel_manifest_path, detail=Path(str(excel_report.get('path') or '')).name)
    stages_state['excel_summary'] = {'state': 'done', 'detail': Path(str(excel_report.get('path') or '')).name}

    if is_cancel_requested(dest, check_parent=False):
        return _cancelled_result()

    # Stage 4: Deterministic visual + DXF inspection
    stage4_dir.mkdir(parents=True, exist_ok=True)
    stages_state['visual_review'] = {'state': 'running', 'detail': '正在执行视觉裁剪/红线/尺寸确定性自检…'}
    _write_delivery_progress(dest, stages_state, current_stage='visual_review', started_ts=started_ts)
    cached_s4 = (
        checkpoint.can_skip_stage('visual_review')
        if (resume and 'five_sheets' in resumed_stages and (laser_manifest_path is None or 'laser_export' in resumed_stages))
        else None
    )
    if cached_s4 is not None:
        vis_summary = json.loads(cached_s4.read_text(encoding='utf-8-sig'))
        vis_passed = bool(vis_summary.get('passed_deterministic'))
        five_vis = vis_summary.get('five_sheets_visual') or {}
        laser_vis = vis_summary.get('laser_visual')
        dfm_summary = vis_summary.get('dfm_preflight')
        resumed_stages.append('visual_review')
    else:
        if render_preview:
            five_vis = audit_five_sheets_visual(stage2_dir)
            laser_vis = audit_laser_pack_visual(stage1_dir) if (laser_manifest_path and laser_manifest_path.is_file()) else None
            vis_passed = bool(five_vis.get('passed_deterministic')) and (
                True if laser_vis is None else bool(laser_vis.get('passed_deterministic'))
            )
        else:
            five_vis = {
                'passed_deterministic': bool((five_report.get('validation') or {}).get('passed')),
                'skipped_preview': True,
            }
            laser_vis = (
                {
                    'passed_deterministic': len((laser_report or {}).get('failed_parts') or ()) == 0,
                    'skipped_preview': True,
                }
                if laser_report is not None
                else None
            )
            vis_passed = bool(five_vis['passed_deterministic']) and (
                True if laser_vis is None else bool(laser_vis['passed_deterministic'])
            )

        dfm_summary: dict[str, Any] | None = None
        if laser_manifest_path and laser_manifest_path.is_file():
            dfm_rep = run_laser_pack_dfm_preflight(
                stage1_dir,
                report_out_path=stage4_dir / 'dfm_preflight_report.json',
            )
            dfm_summary = {
                'parts_checked': dfm_rep['parts_checked'],
                'error_count': dfm_rep['error_count'],
                'warning_count': dfm_rep['warning_count'],
                'passed_preflight': dfm_rep['passed_preflight'],
                'report_path': dfm_rep.get('report_path', ''),
            }

        vis_summary = {
            'schema_version': 1,
            'kind': 'full_visual_review',
            'passed_deterministic': vis_passed,
            'five_sheets_visual': five_vis,
            'laser_visual': laser_vis,
            'dfm_preflight': dfm_summary,
            'production_approved': False,
        }
        vis_report_path.write_text(json.dumps(vis_summary, ensure_ascii=False, indent=2), encoding='utf-8')
        if vis_passed:
            checkpoint.record_stage('visual_review', status='done', output_manifest=vis_report_path, detail='图面与几何核验完成')
    stages_state['visual_review'] = {'state': 'done' if vis_passed else 'failed', 'detail': '图面与几何核验完成'}

    if is_cancel_requested(dest, check_parent=False):
        return _cancelled_result()

    # Stage 5: Tamper-evident workshop package
    stages_state['workshop_package'] = {'state': 'running', 'detail': '正在打包车间防篡改交付清单…'}
    _write_delivery_progress(dest, stages_state, current_stage='workshop_package', started_ts=started_ts)
    pkg_report: dict[str, Any] | None = None
    upstream_all_resumed = (
        'five_sheets' in resumed_stages
        and 'excel_summary' in resumed_stages
        and (laser_manifest_path is None or 'laser_export' in resumed_stages)
    )
    cached_s5 = checkpoint.can_skip_stage('workshop_package') if (resume and upstream_all_resumed) else None
    if cached_s5 is not None:
        try:
            cand_pkg = json.loads(cached_s5.read_text(encoding='utf-8-sig'))
            if cand_pkg.get('report_directory') and Path(str(cand_pkg['report_directory'])).is_dir():
                pkg_report = cand_pkg
                resumed_stages.append('workshop_package')
        except Exception:
            pkg_report = None
    if pkg_report is None:
        if resume and stage5_dir.exists():
            shutil.rmtree(stage5_dir)
        stage5_dir.mkdir(parents=True, exist_ok=True)
        scanned = scan_workshop_source(dest)
        w_manifest = collect_workshop_manifest(
            scanned['source_root'],
            order=clean_order,
            revision=clean_rev,
            reports=scanned['reports'],
            cut_lists=scanned['cut_lists'],
        )
        pkg_report = build_workshop_package(
            w_manifest,
            scanned['source_root'],
            stage5_dir / f'{clean_order}-{clean_rev}-车间交付包',
        )
        stage5_manifest_path.write_text(json.dumps(pkg_report, ensure_ascii=False, indent=2), encoding='utf-8')
        checkpoint.record_stage(
            'workshop_package',
            status='done',
            output_manifest=stage5_manifest_path,
            detail=f"{(pkg_report.get('counts') or {}).get('files', 0)} 个交付文件",
        )
    stages_state['workshop_package'] = {
        'state': 'done',
        'detail': f"{(pkg_report.get('counts') or {}).get('files', 0)} 个交付文件",
    }
    _write_delivery_progress(dest, stages_state, current_stage='workshop_package', started_ts=started_ts, done=True)

    result = {
        'schema_version': 1,
        'kind': 'full_delivery_pipeline',
        'order': clean_order,
        'revision': clean_rev,
        'sets_qty': int(sets_qty),
        'status': 'review_required' if vis_passed else 'failed',
        'passed_deterministic': vis_passed,
        'production_approved': False,
        'out_dir': str(dest),
        'resumed_stages': resumed_stages,
        'stages': {
            'laser_export': {
                'dir': str(stage1_dir),
                'executed': laser_report is not None,
                'manifest_path': str(laser_manifest_path) if laser_manifest_path else '',
                'sheet_parts_count': len((laser_report or {}).get('sheet_parts') or ()),
                'failed_parts_count': len((laser_report or {}).get('failed_parts') or ()),
            },
            'five_sheets': {
                'dir': str(stage2_dir),
                'manifest_path': str(five_manifest_path),
                'validation_passed': bool((five_report.get('validation') or {}).get('passed')),
                'banjin_geometry_from_template': five_report.get('banjin_geometry_from_template'),
                'pdf_booklet': five_report.get('pdf_booklet'),
            },
            'excel_summary': {
                'dir': str(stage3_dir),
                'format': excel_report.get('format'),
                'path': excel_report.get('path'),
            },
            'visual_review': {
                'dir': str(stage4_dir),
                'report_path': str(vis_report_path),
                'passed_deterministic': vis_passed,
                'dfm_preflight': dfm_summary,
            },
            'workshop_package': {
                'dir': str(stage5_dir),
                'report_directory': pkg_report.get('report_directory'),
                'files_count': (pkg_report.get('counts') or {}).get('files', 0),
                'issues_count': (pkg_report.get('counts') or {}).get('issues', 0),
            },
        },
    }
    (dest / 'full_delivery_manifest.json').write_text(
        json.dumps(result, ensure_ascii=False, indent=2),
        encoding='utf-8',
    )
    return result
