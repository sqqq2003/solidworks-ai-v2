# -*- coding: utf-8 -*-
"""批量一键出工程图（三视图 SLDDRW + PDF + 装配关联 BOM CSV + PDF 页面/字体重开核验 + D6 Embedding 进程审计）。"""

from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path
import sys
from typing import Any

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))


def audit_sldworks_processes() -> dict[str, Any]:
    """D6 / 会话审计：枚举当前本机全部 SLDWORKS.exe 进程与命令行，识别是否存在孤儿 -Embedding 实例。"""
    try:
        import win32com.client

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


def parse_bom_quantities(cells: list[list[str]]) -> dict[str, Any]:
    """解析 SolidWorks ITableAnnotation 读回的 BOM 二维单元格表，提取表头与逐行零件号/数量映射。"""
    if not cells or len(cells) < 2:
        return {"headers": cells[0] if cells else [], "rows": [], "by_part": {}}
    headers = [str(h).strip() for h in cells[0]]
    part_col = next(
        (i for i, h in enumerate(headers) if any(k in h.upper() for k in ("零件号", "代号", "PART", "ITEM NO", "名称"))),
        1 if len(headers) > 1 else 0,
    )
    qty_col = next(
        (i for i, h in enumerate(headers) if any(k in h.upper() for k in ("数量", "QTY", "QUANTITY"))),
        len(headers) - 1,
    )
    parsed_rows = []
    by_part: dict[str, int] = {}
    for raw_row in cells[1:]:
        clean_row = [str(c).strip() for c in raw_row]
        if not any(clean_row):
            continue
        part_name = clean_row[part_col] if part_col < len(clean_row) else ""
        qty_raw = clean_row[qty_col] if qty_col < len(clean_row) else ""
        qty_val: int | None = None
        try:
            qty_val = int(float(qty_raw))
        except (TypeError, ValueError):
            qty_val = None
        parsed_rows.append({"cells": clean_row, "part_key": part_name, "quantity": qty_val})
        if part_name and qty_val is not None:
            by_part[part_name] = by_part.get(part_name, 0) + qty_val
    return {"headers": headers, "part_col": part_col, "qty_col": qty_col, "rows": parsed_rows, "by_part": by_part}


def write_bom_csv(cells: list[list[str]], csv_path: str | Path) -> Path:
    target = Path(csv_path).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    with target.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.writer(stream)
        for row in cells:
            writer.writerow([f"'{cell}" if str(cell).startswith(("=", "+", "-", "@")) else str(cell) for cell in row])
    return target


def inspect_pdf_reopen(
    pdf_path: str | Path,
    *,
    expected_sheet_mm: tuple[float, float] | list[float],
    render_png_path: str | Path | None = None,
) -> dict[str, Any]:
    """T-DRW-06 重开并解析导出的 PDF：校验页数、物理幅面尺寸(mm)、字体字典、可提取文本及渲染预览图。"""
    from pypdf import PdfReader
    import pdfplumber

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

    with pdfplumber.open(pdf_file) as doc:
        p = doc.pages[0]
        extracted_text = (p.extract_text() or "").strip()
        char_count = len(p.chars)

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
        "rendered_png": rendered_png,
        "reopen_verified": True,
    }


def validate_batch_drawing_items(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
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
        normalized.append(
            {
                "id": item_id,
                "model_path": str(model_path),
                "sheet": case["sheet"],
                "denominator": case["denominator"],
                "configuration": cfg,
                "drawing_details": raw.get("drawing_details"),
                "correlate_model_dimensions_pdf": bool(raw.get("correlate_model_dimensions_pdf", False)),
            }
        )
    return normalized


def export_batch_drawings(
    items: list[dict[str, Any]],
    output_dir: str | Path,
    *,
    models_root: str | Path,
    sw_exe: str | Path,
    templates: dict[str, str | Path],
    bom_template: str | Path,
    render_png: bool = True,
) -> dict[str, Any]:
    """T-DRW-07 / T-DRW-04 / T-DRW-06：在隔离会话串行执行批量出图，逐件记录成功与失败，绝不混用旧配置。"""
    from src.ql5050px.drawing_trial import TrialDriver, trial_task
    from src.ql5050px.native_machine import read_member
    from sw_owned_launch import owned_solidworks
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
        # owned_solidworks 采用 new_process_alongside_existing + spawned_pid_rot_only 隔离绑定，
        # 不触碰本机可能已打开或刚由前序任务留存的空载 SolidWorks 会话。
        out_root.mkdir(parents=True, exist_ok=False)
        driver_report: dict[str, Any] = {}
        item_results: list[dict[str, Any]] = []

        with owned_solidworks(Path(sw_exe)) as binding:
            lease = current_lease()
            if getattr(lease, "durable_attempt", None) is not None:
                from drawing_run import note_drawing_process

                note_drawing_process(lease)
            driver = TrialDriver(lease, out_root, models_dir, driver_report)

            for entry in validated_items:
                item_id = entry["id"]
                item_folder = out_root / item_id
                record: dict[str, Any] = {
                    "id": item_id,
                    "model_path": entry["model_path"],
                    "requested_configuration": entry["configuration"],
                    "sheet": entry["sheet"],
                    "scale": [1, entry["denominator"]],
                    "status": "running",
                    "manufacturing_approved": False,
                }
                source_doc = None
                try:
                    m_path = Path(entry["model_path"]).expanduser().resolve()
                    if not m_path.is_file():
                        raise FileNotFoundError(f"模型文件不存在：{m_path}")
                    if not m_path.is_relative_to(models_dir):
                        raise ValueError(f"模型不在受控隔离目录内：{m_path}")
                    if m_path.suffix.lower() not in {".sldprt", ".sldasm"}:
                        raise ValueError(f"不支持的模型后缀：{m_path.suffix}")

                    source_doc = driver.open_document(m_path, readonly=True)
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
                    )
                    task["id"] = item_id
                    task["filename"] = f"{item_id}.SLDDRW"
                    if entry["drawing_details"] is not None:
                        task.update(
                            drawing_details=entry["drawing_details"],
                            correlate_model_dimensions_pdf=entry["correlate_model_dimensions_pdf"],
                            view_gap_mm=30,
                        )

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
                        cells = bom_rb.get("cells") or []
                        csv_file = write_bom_csv(cells, item_folder / f"{item_id}-BOM.csv") if cells else None
                        parsed_bom = parse_bom_quantities(cells)
                        bom_summary = {
                            "configuration": bom_rb["configuration"],
                            "rows": bom_rb["rows"],
                            "columns": bom_rb["columns"],
                            "bom_csv": str(csv_file) if csv_file else None,
                            "parsed": parsed_bom,
                        }

                    # 清理中间自动打开的被引用零件，确保下一条目不残留旧配置句柄
                    for opened_doc in list(getattr(driver, "_drawing_open_documents", {}).values()):
                        try:
                            driver.close_document(opened_doc)
                        except Exception:
                            pass

                    record.update(
                        status="passed",
                        resolved_configuration=chosen_cfg,
                        model_kind="part" if model_kind == 1 else "assembly",
                        slddrw=res0["path"],
                        slddrw_sha256=res0["slddrw_sha256"],
                        pdf=res0["pdf"],
                        pdf_sha256=res0["pdf_sha256"],
                        drawing_evidence=res0["drawing_evidence"],
                        layout_readback=res0.get("layout_readback"),
                        bom=bom_summary,
                        pdf_reopen=pdf_check,
                        pdf_dimension_correlation=res0.get("pdf_dimension_correlation"),
                    )
                except Exception as error:
                    record.update(status="failed", error=str(error), error_type=type(error).__name__)
                finally:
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

            session_ev = binding.evidence()
        session_after = binding.evidence()
        return {
            "items": item_results,
            "session": session_ev,
            "session_after_exit": session_after,
        }

    run_data = run_on_task_sta(_job, timeout=1800, task_name="batch-one-click-drawings")
    post_proc = audit_sldworks_processes()
    mismatches = [
        p for p, h in originals.items() if not Path(p).is_file() or hashlib.sha256(Path(p).read_bytes()).hexdigest() != h
    ]
    passed_count = sum(1 for r in run_data["items"] if r["status"] == "passed")
    failed_count = sum(1 for r in run_data["items"] if r["status"] != "passed")

    manifest = {
        "schema_version": 1,
        "status": "passed" if failed_count == 0 and not mismatches else ("degraded" if passed_count > 0 and not mismatches else "failed"),
        "total": len(run_data["items"]),
        "passed_count": passed_count,
        "failed_count": failed_count,
        "items": run_data["items"],
        "source_hash_mismatches": mismatches,
        "process_audit": {"before": preflight_proc, "after": post_proc},
        "session": run_data["session_after_exit"],
        "manufacturing_approved": False,
    }
    (out_root / "batch_drawing_manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )
    return manifest
