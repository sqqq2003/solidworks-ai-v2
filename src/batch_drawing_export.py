# -*- coding: utf-8 -*-
"""批量一键出工程图（三视图 SLDDRW + PDF + 装配关联 BOM CSV + PDF 页面/字体重开核验 + D6 Embedding 进程审计）。"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import re
import sys
from typing import Any

_SW_RICH_TEXT_TAG_RE = re.compile(r"</?(?:FONT|STYLE|STACK|PAR)(?:\s+[^>]*)?>", re.IGNORECASE)


def sanitize_bom_cell_text(value: Any) -> str:
    """清除 SolidWorks BOM 表单元格泄漏的富文本格式标签（如 <FONT size=3.5>），保留业务字符与 <未指定>。"""
    raw = "" if value is None else str(value)
    cleaned = _SW_RICH_TEXT_TAG_RE.sub("", raw)
    return " ".join(cleaned.split()).strip()

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def audit_sldworks_processes() -> dict[str, Any]:
    """D6 / 会话审计：枚举当前本机全部 SLDWORKS.exe 进程与命令行，识别是否存在孤儿 -Embedding 实例。"""
    co_inited = False
    try:
        import pythoncom
        import win32com.client

        pythoncom.CoInitialize()
        co_inited = True
        wmi = win32com.client.GetObject("winmgmts:")
        rows = []
        for proc in wmi.ExecQuery("SELECT ProcessId, CommandLine, CreationDate FROM Win32_Process WHERE Name='SLDWORKS.exe'"):
            cmd = str(getattr(proc, "CommandLine", "") or "")
            rows.append(
                {
                    "pid": int(proc.ProcessId),
                    "command_line": cmd,
                    "is_embedding": "-embedding" in cmd.casefold() or "/embedding" in cmd.casefold(),
                    "creation_date": str(getattr(proc, "CreationDate", "") or ""),
                }
            )
        return {
            "checked": True,
            "total_count": len(rows),
            "embedding_count": sum(1 for r in rows if r["is_embedding"]),
            "processes": rows,
        }
    except Exception as error:
        return {"checked": False, "error": str(error), "total_count": -1, "embedding_count": -1, "processes": []}
    finally:
        if co_inited:
            try:
                import pythoncom

                pythoncom.CoUninitialize()
            except Exception:
                pass


def suggest_drawing_fit_alternatives(sheet: str, denominator: int) -> list[dict[str, Any]]:
    """当当前图幅/比例放不下三视图时，给出候选图幅与比例供用户人工确认（绝不静默自动缩小）。"""
    candidates: list[dict[str, Any]] = []
    seen: set[tuple[str, int]] = set()
    if sheet == "A3":
        candidates.append({"sheet": "A2", "denominator": denominator, "scale": f"1:{denominator}"})
        seen.add(("A2", denominator))
    for next_denom in (2, 5, 10, 20):
        if next_denom > denominator:
            for sh in ((sheet, "A2") if sheet == "A3" else ("A2",)):
                if (sh, next_denom) not in seen:
                    seen.add((sh, next_denom))
                    candidates.append({"sheet": sh, "denominator": next_denom, "scale": f"1:{next_denom}"})
    return candidates


def classify_batch_drawing_failure(error: BaseException, *, sheet: str, denominator: int) -> dict[str, Any]:
    msg = str(error)
    if "layout_does_not_fit" in msg or "layout_title_block_conflict" in msg:
        alts = getattr(error, "alternatives", None) or suggest_drawing_fit_alternatives(sheet, denominator)
        return {
            "failure_category": "layout_does_not_fit",
            "retryable_with_user_confirmation": True,
            "fit_alternatives": alts,
            "layout_diagnostic": getattr(error, "diagnostic", None),
        }
    if "missing_reference" in msg or isinstance(error, FileNotFoundError):
        return {
            "failure_category": "missing_reference",
            "retryable_with_user_confirmation": False,
            "fit_alternatives": [],
        }
    if "配置" in msg:
        return {
            "failure_category": "configuration_mismatch",
            "retryable_with_user_confirmation": False,
            "fit_alternatives": [],
        }
    return {
        "failure_category": "execution_error",
        "retryable_with_user_confirmation": False,
        "fit_alternatives": [],
    }


def parse_bom_quantities(cells: list[list[str]]) -> dict[str, Any]:
    """解析 SolidWorks ITableAnnotation 读回的 BOM 二维单元格表，清洗标签并提取零件号/说明/数量审计信息。"""
    if not cells:
        return {
            "headers": [],
            "rows": [],
            "by_part": {},
            "descriptions_by_part": {},
            "missing_descriptions": [],
            "sanitized_tag_count": 0,
            "cleaned_cells": [],
        }
    sanitized_tag_count = 0

    def _clean(raw_cell: Any) -> str:
        nonlocal sanitized_tag_count
        raw_str = "" if raw_cell is None else str(raw_cell)
        cleaned = sanitize_bom_cell_text(raw_str)
        if _SW_RICH_TEXT_TAG_RE.search(raw_str):
            sanitized_tag_count += 1
        return cleaned

    headers = [_clean(h) for h in cells[0]]
    if len(cells) < 2:
        return {
            "headers": headers,
            "rows": [],
            "by_part": {},
            "descriptions_by_part": {},
            "missing_descriptions": [],
            "sanitized_tag_count": sanitized_tag_count,
            "cleaned_cells": [headers],
        }
    item_col = next(
        (i for i, h in enumerate(headers) if any(k in h.upper() for k in ("项目号", "序号", "ITEM"))),
        0,
    )
    part_col = next(
        (i for i, h in enumerate(headers) if any(k in h.upper() for k in ("零件号", "代号", "PART", "名称"))),
        1 if len(headers) > 1 else 0,
    )
    desc_col = next(
        (i for i, h in enumerate(headers) if any(k in h.upper() for k in ("说明", "描述", "DESCRIPTION", "规格"))),
        None,
    )
    qty_col = next(
        (i for i, h in enumerate(headers) if any(k in h.upper() for k in ("数量", "QTY", "QUANTITY"))),
        len(headers) - 1,
    )
    parsed_rows = []
    by_part: dict[str, int] = {}
    descriptions_by_part: dict[str, str] = {}
    missing_descriptions: list[dict[str, str]] = []
    cleaned_rows: list[list[str]] = [headers]
    for raw_row in cells[1:]:
        clean_row = [_clean(c) for c in raw_row]
        if not any(clean_row):
            continue
        cleaned_rows.append(clean_row)
        item_no = clean_row[item_col] if item_col < len(clean_row) else ""
        part_name = clean_row[part_col] if part_col < len(clean_row) else ""
        desc_val = clean_row[desc_col] if (desc_col is not None and desc_col < len(clean_row)) else ""
        qty_raw = clean_row[qty_col] if qty_col < len(clean_row) else ""
        qty_val: int | None = None
        try:
            qty_val = int(float(qty_raw))
        except (TypeError, ValueError):
            qty_val = None
        parsed_rows.append(
            {
                "item_no": item_no,
                "cells": clean_row,
                "part_key": part_name,
                "description": desc_val,
                "quantity": qty_val,
            }
        )
        if part_name and qty_val is not None:
            by_part[part_name] = by_part.get(part_name, 0) + qty_val
        if part_name:
            if desc_val and desc_val not in {"<未指定>", "-"}:
                descriptions_by_part[part_name] = desc_val
            else:
                missing_descriptions.append({"item_no": item_no, "part_key": part_name})
    return {
        "headers": headers,
        "item_col": item_col,
        "part_col": part_col,
        "desc_col": desc_col,
        "qty_col": qty_col,
        "rows": parsed_rows,
        "by_part": by_part,
        "descriptions_by_part": descriptions_by_part,
        "missing_descriptions": missing_descriptions,
        "sanitized_tag_count": sanitized_tag_count,
        "cleaned_cells": cleaned_rows,
    }


def write_bom_csv(cells: list[list[str]], csv_path: str | Path) -> Path:
    target = Path(csv_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        for row in cells:
            sanitized = [sanitize_bom_cell_text(cell) for cell in row]
            writer.writerow([f"'{val}" if val.startswith(("=", "+", "-", "@")) else val for val in sanitized])
    return target


def inspect_pdf_reopen(
    pdf_path: str | Path,
    *,
    expected_sheet_mm: tuple[float, float] | list[float],
    render_png_path: str | Path | None = None,
) -> dict[str, Any]:
    """T-DRW-06 重开并解析导出的 PDF：校验页数、物理幅面尺寸(mm)、字体字典、可提取文本及渲染预览图。"""
    from pypdf import PdfReader

    pdf_file = Path(pdf_path).expanduser().resolve(strict=True)
    reader = PdfReader(str(pdf_file), strict=False)
    if reader.is_encrypted or len(reader.pages) != 1:
        raise ValueError(f"PDF 页数或加密状态异常：pages={len(reader.pages)}, encrypted={reader.is_encrypted}")
    page0 = reader.pages[0]
    pt_to_mm = 25.4 / 72.0
    width_mm = round(float(page0.mediabox.width) * pt_to_mm, 2)
    height_mm = round(float(page0.mediabox.height) * pt_to_mm, 2)
    exp_w, exp_h = float(expected_sheet_mm[0]), float(expected_sheet_mm[1])
    if abs(width_mm - exp_w) > 0.5 or abs(height_mm - exp_h) > 0.5:
        raise ValueError(f"PDF 页面尺寸 ({width_mm}×{height_mm} mm) 与图幅 ({exp_w}×{exp_h} mm) 不一致")

    fonts: list[str] = []
    resources = page0.get("/Resources")
    if resources and "/Font" in resources:
        font_dict = resources["/Font"].get_object()
        for f_key in font_dict:
            try:
                f_obj = font_dict[f_key].get_object()
                fonts.append(str(f_obj.get("/BaseFont", f_key)))
            except Exception:
                fonts.append(str(f_key))

    text_backend = "pdfplumber"
    try:
        import pdfplumber

        with pdfplumber.open(pdf_file) as doc:
            p = doc.pages[0]
            extracted_text = (p.extract_text() or "").strip()
            char_count = len(p.chars)
    except ImportError:
        text_backend = "pypdf_fallback"
        extracted_text = (page0.extract_text() or "").strip()
        char_count = len(extracted_text)

    rendered_png: str | None = None
    if render_png_path is not None:
        try:
            import pypdfium2 as pdfium

            png_target = Path(render_png_path).expanduser().resolve()
            png_target.parent.mkdir(parents=True, exist_ok=True)
            pdf_doc = pdfium.PdfDocument(str(pdf_file))
            try:
                bitmap = pdf_doc[0].render(scale=150.0 / 72.0)
                pil_image = bitmap.to_pil()
                pil_image.save(png_target)
                rendered_png = str(png_target)
            finally:
                pdf_doc.close()
        except Exception:
            rendered_png = None

    return {
        "pdf_path": str(pdf_file),
        "pdf_sha256": hashlib.sha256(pdf_file.read_bytes()).hexdigest(),
        "pages": len(reader.pages),
        "sheet_size_mm": [width_mm, height_mm],
        "font_count": len(fonts),
        "fonts": sorted(set(fonts)),
        "char_count": char_count,
        "text_excerpt": extracted_text[:400],
        "text_backend": text_backend,
        "rendered_png": rendered_png,
        "reopen_verified": True,
    }


def validate_batch_drawing_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    from src.ql5050px.drawing_details import validate_title_block_fields
    from src.ql5050px.drawing_trial import validate_trial_case

    if not isinstance(items, list) or not items:
        raise ValueError("批量一键出图清单不能为空")
    seen_ids: set[str] = set()
    normalized: list[dict[str, Any]] = []
    for raw in items:
        if not isinstance(raw, dict):
            raise ValueError("出图条目必须是对象")
        item_id = str(raw.get("id", "")).strip()
        if not item_id or not all(c.isalnum() or c in "_-" for c in item_id):
            raise ValueError(f"出图条目 id 非法：{item_id!r}")
        if item_id in seen_ids:
            raise ValueError(f"重复的批量出图条目 id：{item_id}")
        seen_ids.add(item_id)
        case = validate_trial_case({"sheet": raw.get("sheet"), "denominator": raw.get("denominator")})
        model_path = raw.get("model_path")
        if not isinstance(model_path, (str, Path)) or not str(model_path).strip():
            raise ValueError(f"条目 {item_id} 缺少 model_path")
        cfg = raw.get("configuration")
        if cfg is not None and (not isinstance(cfg, str) or not cfg.strip()):
            raise ValueError(f"条目 {item_id} 的 configuration 不能为空字符串")
        title_block = raw.get("title_block")
        if title_block is not None:
            validate_title_block_fields(title_block)
        balloon_view = str(raw.get("balloon_view", "top") or "top").strip()
        if balloon_view not in {"front", "top", "right"}:
            raise ValueError(f"条目 {item_id} 的 balloon_view 必须是 front/top/right")
        bom_descriptions = raw.get("bom_descriptions")
        if bom_descriptions is not None:
            if not isinstance(bom_descriptions, dict):
                raise ValueError(f"条目 {item_id} 的 bom_descriptions 必须是字典")
            for part_key, desc in bom_descriptions.items():
                if not isinstance(part_key, str) or not part_key.strip() or not isinstance(desc, str) or not desc.strip() or any(c in desc for c in "\r\n$"):
                    raise ValueError(f"条目 {item_id} 的 bom_descriptions 条目无效：{part_key!r}")
        review_banner = raw.get("review_banner")
        if review_banner is not None:
            if not isinstance(review_banner, str) or not review_banner.strip() or any(c in review_banner for c in "\r\n"):
                raise ValueError(f"条目 {item_id} 的 review_banner 必须是单行非空字符串")
        normalized.append(
            {
                "id": item_id,
                "model_path": str(model_path),
                "sheet": case["sheet"],
                "denominator": case["denominator"],
                "configuration": cfg,
                "drawing_details": raw.get("drawing_details"),
                "correlate_model_dimensions_pdf": bool(raw.get("correlate_model_dimensions_pdf", False)),
                "title_block": title_block,
                "place_unmatched_title_fields": bool(raw.get("place_unmatched_title_fields", False)),
                "auto_overall_dimensions": bool(raw.get("auto_overall_dimensions", False)),
                "auto_balloons": bool(raw.get("auto_balloons", False)),
                "balloon_view": balloon_view,
                "bom_descriptions": bom_descriptions,
                "populate_bom_descriptions_from_models": bool(raw.get("populate_bom_descriptions_from_models", False)),
                "review_banner": review_banner,
            }
        )
    return normalized


def drawing_review_issues(entry, result, bom):
    """A generated file may still be missing requested engineering evidence."""
    from drawing_review import automatic_annotation_issues
    issues = automatic_annotation_issues(entry, result)
    if entry.get('populate_bom_descriptions_from_models') and (bom or {}).get('missing_descriptions'):
        issues.append('source_bom_descriptions_missing')
    if entry.get('title_block') or (entry.get('drawing_details') or {}).get('title_block'):
        path = result.get('drawing_evidence')
        try:
            title_pdf = json.loads(Path(path).read_text(encoding='utf-8')).get('pdf_title_block', {})
        except (OSError, TypeError, ValueError):
            title_pdf = {}
        if title_pdf.get('status') != 'verified':
            issues.append('pdf_title_block_unverified')
    return issues


def bind_batch_outputs(items, output_root, source_hashes):
    """Bind each drawing package to the exact configuration and files rendered."""
    output_root = Path(output_root).resolve()
    bound = []
    for row in items:
        if row['status'] not in {'passed', 'needs_review'}:
            continue
        source = str(Path(row['model_path']).resolve())
        configuration = row.get('resolved_configuration')
        issues = []
        if not configuration or (row.get('requested_configuration') and
                                 configuration != row['requested_configuration']):
            issues.append('configuration_not_verified')
        if not source_hashes.get(source):
            issues.append('source_hash_missing')
        if row['model_kind'] == 'assembly' and (row.get('bom') or {}).get('configuration') != configuration:
            issues.append('bom_configuration_mismatch')
        files = {}
        for role, value, expected_hash in (
            ('slddrw', row.get('slddrw'), row.get('slddrw_sha256')),
            ('pdf', row.get('pdf'), row.get('pdf_sha256')),
            ('bom_csv', (row.get('bom') or {}).get('bom_csv'), None),
        ):
            if not value and role == 'bom_csv' and row['model_kind'] == 'part':
                continue
            try:
                path = Path(value).resolve(strict=True)
                if not path.is_relative_to(output_root / row['id']) or not path.is_file():
                    raise ValueError()
                with path.open('rb') as stream:
                    checksum = hashlib.file_digest(stream, 'sha256').hexdigest()
                if expected_hash and checksum != expected_hash:
                    raise ValueError()
                files[role] = {'path': str(path), 'sha256': checksum}
            except (OSError, TypeError, ValueError):
                issues.append('artifact_unverified:' + role)
        bound.append({'id': row['id'], 'source': source, 'source_sha256': source_hashes.get(source),
                      'configuration': configuration, 'artifacts': files, 'issues': issues,
                      'status': 'needs_review' if issues else 'bound_for_review',
                      'manufacturing_approved': False})
    return bound


def export_batch_drawings(
    items: list[dict[str, Any]],
    output_dir: str | Path,
    *,
    models_root: str | Path,
    sw_exe: str | Path,
    templates: dict[str, str | Path],
    bom_template: str | Path,
    render_png: bool = True,
    reuse_existing: bool = False,
) -> dict[str, Any]:
    """T-DRW-07 / T-DRW-04 / T-DRW-06：在隔离会话串行执行批量出图，逐件记录成功与失败，绝不混用旧配置。"""
    from src.ql5050px.drawing_trial import TrialDriver, trial_task
    from src.ql5050px.native_machine import read_member
    from sw_owned_launch import attached_solidworks, owned_solidworks
    from sw_session import current_lease, run_on_task_sta

    validated_items = validate_batch_drawing_items(items)
    out_root = Path(output_dir).expanduser().resolve()
    if out_root.exists():
        raise FileExistsError(f"批量出图输出目录已存在，拒绝覆盖：{out_root}")
    models_dir = Path(models_root).expanduser().resolve(strict=True)
    for sheet_key in {it["sheet"] for it in validated_items}:
        if sheet_key not in templates or not Path(templates[sheet_key]).is_file():
            raise FileNotFoundError(f"缺少工程图模板 {sheet_key}：{templates.get(sheet_key)}")
    bom_tpl = Path(bom_template).expanduser().resolve(strict=True)

    originals = {
        str(p): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in models_dir.rglob("*")
        if p.is_file() and not p.name.startswith("~$")
    }
    preflight_proc = audit_sldworks_processes()

    def _job() -> dict[str, Any]:
        from job_checkpoint import clear_job_cancel, is_cancel_requested

        out_root.mkdir(parents=True, exist_ok=False)
        clear_job_cancel(out_root)
        driver_report: dict[str, Any] = {}
        item_results: list[dict[str, Any]] = []
        cancelled = False
        progress_path = out_root / "batch_drawing_progress.json"

        def _write_progress(stage: str, current_id: str | None = None) -> None:
            snap = {
                "schema_version": 1,
                "stage": stage,
                "current_id": current_id,
                "completed": len(item_results),
                "total": len(validated_items),
                "passed_count": sum(1 for r in item_results if r["status"] == "passed"),
                "failed_count": sum(1 for r in item_results if r["status"] == "failed"),
                "review_count": sum(1 for r in item_results if r["status"] == "needs_review"),
                "items": item_results,
            }
            tmp_p = out_root / "batch_drawing_progress.tmp"
            tmp_p.write_text(json.dumps(snap, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
            tmp_p.replace(progress_path)

        _write_progress("starting_solidworks")

        session = (attached_solidworks(Path(sw_exe), require_empty=True) if reuse_existing
                   else owned_solidworks(Path(sw_exe)))
        with session as binding:
            lease = current_lease()
            if getattr(lease, "durable_attempt", None) is not None:
                from drawing_run import note_drawing_process

                note_drawing_process(lease)
            driver = TrialDriver(lease, out_root, models_dir, driver_report)

            for pos, entry in enumerate(validated_items):
                if is_cancel_requested(out_root):
                    cancelled = True
                    for rem in validated_items[pos:]:
                        item_results.append({
                            "id": rem["id"],
                            "model_path": rem["model_path"],
                            "requested_configuration": rem["configuration"],
                            "sheet": rem["sheet"],
                            "scale": [1, rem["denominator"]],
                            "status": "not_run",
                            "error": "用户请求安全中止，已完成前序零件并正常退出 SolidWorks",
                            "request": dict(rem),
                            "manufacturing_approved": False,
                        })
                    break
                item_id = entry["id"]
                _write_progress("exporting_item", item_id)
                wd = getattr(binding, "watchdog", None)
                if wd is not None:
                    wd.note_part_start(item_id)
                item_folder = out_root / item_id
                record: dict[str, Any] = {
                    "id": item_id,
                    "model_path": entry["model_path"],
                    "requested_configuration": entry["configuration"],
                    "sheet": entry["sheet"],
                    "scale": [1, entry["denominator"]],
                    "status": "running",
                    "request": dict(entry),
                    "manufacturing_approved": False,
                }
                source_doc = None
                try:
                    m_path = Path(entry["model_path"]).expanduser().resolve()
                    if not m_path.is_file():
                        raise FileNotFoundError(f"missing_reference: 模型文件不存在：{m_path}")
                    if not m_path.is_relative_to(models_dir):
                        raise ValueError(f"模型不在受控隔离目录内：{m_path}")
                    if m_path.suffix.lower() not in {".sldprt", ".sldasm"}:
                        raise ValueError(f"不支持的模型后缀：{m_path.suffix}")

                    if m_path.suffix.lower() == ".sldasm":
                        import solidworks_generator as sw
                        from native_assembly_acceptance import audit_assembly_references_native

                        sw_mod = sw.ensure_solidworks_typelib()
                        sw_app = sw._as_interface(sw_mod, binding.app, "ISldWorks")
                        ref_audit = audit_assembly_references_native(
                            sw_app,
                            sw_mod,
                            m_path,
                            expected_root=models_dir,
                        )
                        if ref_audit["missing_count"] > 0:
                            missing_names = [r["path"] for r in ref_audit["missing_references"]]
                            raise FileNotFoundError(
                                f"missing_reference: 装配体 {m_path.name} 缺少被引用零件 {missing_names}，拒绝在不完整状态下出图"
                            )
                        if ref_audit["external_count"] > 0:
                            ext_names = [r["path"] for r in ref_audit["external_references"]]
                            raise ValueError(
                                f"装配体 {m_path.name} 含有受控目录外的外部引用 {ext_names}，拒绝出图"
                            )

                    driver.report.pop("components", None)
                    source_doc = driver.open_document(m_path, readonly=True)
                    missing_comps = [
                        c.get("path") or c.get("name")
                        for c in (driver.report.get("components") or [])
                        if not c.get("exists", True)
                    ]
                    if missing_comps:
                        raise FileNotFoundError(
                            f"missing_reference: 装配体打开后检测到缺失组件 {missing_comps}，拒绝在不完整状态下出图"
                        )
                    avail_configs = [str(c) for c in (read_member(source_doc, "GetConfigurationNames") or ())]
                    active_cfg = str(source_doc.ConfigurationManager.ActiveConfiguration.Name)
                    chosen_cfg = entry["configuration"] or active_cfg
                    if chosen_cfg not in avail_configs:
                        raise ValueError(
                            f"请求的配置 {chosen_cfg!r} 在模型 {m_path.name} 中不存在（可用配置：{avail_configs}），拒绝混用默认配置"
                        )
                    model_kind = int(read_member(source_doc, "GetType"))
                    driver.close_document(source_doc)
                    source_doc = None

                    task = trial_task(
                        {"sheet": entry["sheet"], "denominator": entry["denominator"]},
                        str(Path(templates[entry["sheet"]]).resolve()),
                        chosen_cfg,
                        str(bom_tpl),
                        model_kind=model_kind,
                        review_banner=entry.get("review_banner"),
                    )
                    task["id"] = item_id
                    task["filename"] = f"{item_id}.SLDDRW"
                    if entry["drawing_details"] is not None:
                        task.update(
                            drawing_details=entry["drawing_details"],
                            correlate_model_dimensions_pdf=entry["correlate_model_dimensions_pdf"],
                            view_gap_mm=30,
                        )
                    elif entry.get("title_block") is not None:
                        task["title_block"] = entry["title_block"]
                    if entry.get("place_unmatched_title_fields"):
                        task["place_unmatched_title_fields"] = True
                    if entry.get("auto_overall_dimensions"):
                        task["auto_overall_dimensions"] = True
                        task["view_gap_mm"] = max(int(task.get("view_gap_mm", 10)), 22)
                    if entry.get("auto_balloons"):
                        task["auto_balloons"] = True
                        task["balloon_view"] = entry.get("balloon_view", "top")
                    if entry.get("bom_descriptions") is not None:
                        task["bom_descriptions"] = entry["bom_descriptions"]
                    if entry.get("populate_bom_descriptions_from_models"):
                        task["populate_bom_descriptions_from_models"] = True

                    exported = driver.export_manufacturing(
                        {"status": "ready_for_native", "tasks": [task]},
                        {"documents": {"machine": {"path": str(m_path), "configuration": chosen_cfg}}},
                        item_folder,
                    )
                    res0 = exported["results"][0]
                    png_out = (item_folder / f"{item_id}-preview.png") if render_png else None
                    pdf_check = inspect_pdf_reopen(
                        res0["pdf"],
                        expected_sheet_mm=(task["width_mm"], task["height_mm"]),
                        render_png_path=png_out,
                    )

                    bom_summary = None
                    if model_kind == 2 and res0.get("bom_readback"):
                        bom_rb = res0["bom_readback"]
                        raw_cells = bom_rb.get("cells") or []
                        parsed_bom = parse_bom_quantities(raw_cells)
                        clean_cells = parsed_bom.get("cleaned_cells") or raw_cells
                        csv_file = write_bom_csv(clean_cells, item_folder / f"{item_id}-BOM.csv") if clean_cells else None
                        bom_summary = {
                            "configuration": bom_rb["configuration"],
                            "rows": bom_rb["rows"],
                            "columns": bom_rb["columns"],
                            "bom_csv": str(csv_file) if csv_file else None,
                            "parsed": parsed_bom,
                            "sanitized_tag_count": parsed_bom.get("sanitized_tag_count", 0),
                            "missing_descriptions": parsed_bom.get("missing_descriptions", []),
                        }

                    # 清理中间自动打开的被引用零件，确保下一条目不残留旧配置句柄
                    for opened_doc in list(getattr(driver, "_drawing_open_documents", {}).values()):
                        try:
                            driver.close_document(opened_doc)
                        except Exception:
                            pass

                    review_issues = drawing_review_issues(entry, res0, bom_summary)
                    record.update(
                        status="needs_review" if review_issues else "passed",
                        review_issues=review_issues,
                        resolved_configuration=chosen_cfg,
                        model_kind="part" if model_kind == 1 else "assembly",
                        slddrw=res0["path"],
                        slddrw_sha256=res0["slddrw_sha256"],
                        pdf=res0["pdf"],
                        pdf_sha256=res0["pdf_sha256"],
                        drawing_evidence=res0["drawing_evidence"],
                        layout_readback=res0.get("layout_readback"),
                        bom=bom_summary,
                        title_block=res0.get("title_block"),
                        overall_dimensions=res0.get("overall_dimensions"),
                        bom_balloon_sync=res0.get("bom_balloon_sync"),
                        pdf_reopen=pdf_check,
                        pdf_dimension_correlation=res0.get("pdf_dimension_correlation"),
                    )
                except Exception as error:
                    failure_meta = classify_batch_drawing_failure(
                        error,
                        sheet=entry["sheet"],
                        denominator=entry["denominator"],
                    )
                    record.update(
                        status="failed",
                        error=str(error),
                        error_type=type(error).__name__,
                        **failure_meta,
                    )
                finally:
                    if wd is not None:
                        wd.note_part_done(item_id)
                    if source_doc is not None:
                        try:
                            driver.close_document(source_doc)
                        except Exception:
                            pass
                    # 关闭当前条目残留的 owned 文档，防止单件失败影响后续件
                    from sw_session import close_owned_document

                    for leftover in list(driver.lease.owned_docs):
                        try:
                            close_owned_document(driver.lease, driver.app, leftover)
                        except Exception:
                            pass
                item_results.append(record)
                _write_progress("item_finished", item_id)

            _write_progress("cancelled" if cancelled else "completed")
            session_ev = binding.evidence()
        session_after = binding.evidence()
        return {
            "items": item_results,
            "cancelled": cancelled,
            "session": session_ev,
            "session_after_exit": session_after,
        }

    run_data = run_on_task_sta(_job, timeout=1800, task_name="batch-one-click-drawings")
    post_proc = audit_sldworks_processes()
    mismatches = [
        p for p, h in originals.items() if not Path(p).is_file() or hashlib.sha256(Path(p).read_bytes()).hexdigest() != h
    ]
    passed_count = sum(1 for r in run_data["items"] if r["status"] == "passed")
    failed_count = sum(1 for r in run_data["items"] if r["status"] == "failed")
    review_count = sum(1 for r in run_data["items"] if r["status"] == "needs_review")
    actual_drawings = [
        {
            "id": r["id"],
            "model_path": r["model_path"],
            "configuration": r.get("resolved_configuration"),
            "sheet": r["sheet"],
            "scale": f"1:{r['scale'][1]}",
            "slddrw": r["slddrw"],
            "pdf": r["pdf"],
            "bom_csv": (r.get("bom") or {}).get("bom_csv"),
        }
        for r in run_data["items"]
        if r["status"] in {"passed", "needs_review"}
    ]

    output_bindings = bind_batch_outputs(run_data['items'], out_root, originals)
    binding_issues = any(row['issues'] for row in output_bindings)
    is_cancelled = bool(run_data.get("cancelled"))
    manifest = {
        "schema_version": 1,
        "cancelled": is_cancelled,
        "status": (
            "cancelled" if is_cancelled else
            "failed" if mismatches or not actual_drawings else
            "degraded" if failed_count or review_count or binding_issues else "passed"
        ),
        "total": len(run_data["items"]),
        "passed_count": passed_count,
        "failed_count": failed_count,
        "review_count": review_count,
        "actual_drawings": actual_drawings,
        "output_bindings": output_bindings,
        "items": run_data["items"],
        "source_hash_mismatches": mismatches,
        "process_audit": {"before": preflight_proc, "after": post_proc},
        "session": run_data["session_after_exit"],
        "popup_events": list((run_data["session_after_exit"] or {}).get("popup_events") or ()),
        "dangerous_dialog_count": int((run_data["session_after_exit"] or {}).get("dangerous_dialog_count") or 0),
        "manufacturing_approved": False,
    }
    (out_root / "batch_drawing_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return manifest


def build_retry_drawing_items(manifest, selected_ids):
    """Reuse the original request of each explicitly selected unfinished item."""
    if not isinstance(manifest, dict) or not isinstance(manifest.get('items'), list):
        raise ValueError('需要完整的批量出图清单')
    if not selected_ids or len(set(selected_ids)) != len(selected_ids):
        raise ValueError('请选择待补跑的条目')
    wanted = set(selected_ids)
    items = []
    for row in manifest['items']:
        if row.get('id') not in wanted:
            continue
        if row.get('status') not in {'failed', 'needs_review'}:
            raise ValueError(f"{row['id']} 已完成或仍在执行")
        if row.get('failure_category') == 'layout_does_not_fit':
            raise ValueError(f"{row['id']} 需先确认新图幅或比例")
        request = row.get('request')
        if not isinstance(request, dict) or request.get('id') != row['id']:
            raise ValueError(f"{row['id']} 缺原始请求，请用新版本重新建立任务")
        items.append(request)
    if {row['id'] for row in items} != wanted:
        raise ValueError('部分选中条目未出现在批次清单')
    return validate_batch_drawing_items(items)


def build_retry_items_for_oversized(
    manifest: dict[str, Any],
    confirmed_adjustments: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """T-DRW-07.B1：仅对因图幅放不下且用户已显式确认新图幅/比例的条目生成重试清单；缺引用等其他失败绝不混入重试。"""
    if not isinstance(manifest, dict) or not isinstance(manifest.get("items"), list):
        raise ValueError("无效的批量出图结果清单")
    if not isinstance(confirmed_adjustments, dict) or not confirmed_adjustments:
        raise ValueError("调整图幅或比例必须经操作员逐项确认")

    by_id = {str(r.get("id")): r for r in manifest["items"] if isinstance(r, dict)}
    retry_items: list[dict[str, Any]] = []
    for item_id, choice in confirmed_adjustments.items():
        if item_id not in by_id:
            raise ValueError(f"确认调整的条目不存在：{item_id}")
        orig = by_id[item_id]
        if orig.get("status") == "passed":
            raise ValueError(f"条目 {item_id} 已完成出图，不应重复重试")
        if orig.get("failure_category") != "layout_does_not_fit":
            raise ValueError(
                f"条目 {item_id} 失败原因为 {orig.get('failure_category')!r}（非图幅放不下），禁止按改比例方式重试"
            )
        if not isinstance(choice, dict) or choice.get("user_confirmed") is not True:
            raise ValueError(f"条目 {item_id} 的图幅/比例调整未经用户确认")
        from src.ql5050px.drawing_trial import validate_trial_case

        validated_case = validate_trial_case(
            {"sheet": choice.get("sheet"), "denominator": choice.get("denominator")}
        )
        entry: dict[str, Any] = {
            **(orig.get("request") or {}),
            "id": item_id,
            "model_path": orig["model_path"],
            "sheet": validated_case["sheet"],
            "denominator": validated_case["denominator"],
        }
        if orig.get("requested_configuration"):
            entry["configuration"] = orig["requested_configuration"]
        retry_items.append(entry)
    return validate_batch_drawing_items(retry_items)
