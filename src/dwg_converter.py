from __future__ import annotations

import hashlib
import math
import os
import shutil
import subprocess
from pathlib import Path
from typing import Any

from sw_session import SessionOwnershipError


class DwgConversionError(RuntimeError):
    """Raised when a DWG drawing cannot be converted to DXF."""


class DwgSessionOwnershipError(DwgConversionError, SessionOwnershipError):
    """An unavailable owned converter, while preserving the ownership contract."""


LAST_DWG_CONVERSION_RECEIPT: dict[str, Any] | None = None


def last_dwg_conversion_receipt() -> dict[str, Any] | None:
    return dict(LAST_DWG_CONVERSION_RECEIPT) if LAST_DWG_CONVERSION_RECEIPT is not None else None


def _is_real_com_dispatch(obj: Any) -> bool:
    return hasattr(getattr(obj, "_oleobj_", None), "QueryInterface")


def _com_bool_failed(result: Any) -> bool:
    if result is False:
        return True
    if type(result) is int and result == 0:
        return True
    return False


def _inspect_sheet_entity_counts(d_doc: Any, sheets: list[str], tlb: Any = None) -> dict[str, int] | None:
    """只读统计各图纸页中的用户草图/注解/子视图图元数；不具备查询接口的简单桩返回 None。"""
    if hasattr(d_doc, "sheet_entity_counts") and isinstance(d_doc.sheet_entity_counts, dict):
        return {str(k): int(v) for k, v in d_doc.sheet_entity_counts.items()}
    if not hasattr(d_doc, "GetViews"):
        return None
    from solidworks_generator import _as_interface, _com_read

    raw_views = _com_read(d_doc, "GetViews")
    if not isinstance(raw_views, (list, tuple)) or len(raw_views) != len(sheets):
        return None
    counts: dict[str, int] = {}
    for s_name, sheet_views in zip(sheets, raw_views):
        views_tuple = tuple(sheet_views or ())
        total = max(0, len(views_tuple) - 1)
        for v_raw in views_tuple:
            view = _as_interface(tlb, v_raw, "IView") if (tlb is not None and _is_real_com_dispatch(v_raw)) else v_raw
            if hasattr(view, "GetSketch"):
                sk_raw = _com_read(view, "GetSketch")
                if sk_raw is not None:
                    sk = _as_interface(tlb, sk_raw, "ISketch") if (tlb is not None and _is_real_com_dispatch(sk_raw)) else sk_raw
                    if hasattr(sk, "GetSketchSegments"):
                        total += len(_com_read(sk, "GetSketchSegments") or ())
                    if hasattr(sk, "GetSketchPoints2"):
                        total += len(_com_read(sk, "GetSketchPoints2") or ())
                    if hasattr(sk, "GetSketchBlockInstances"):
                        total += len(_com_read(sk, "GetSketchBlockInstances") or ())
            if hasattr(view, "GetNoteCount"):
                total += int(_com_read(view, "GetNoteCount") or 0)
            elif hasattr(view, "GetNotes"):
                total += len(_com_read(view, "GetNotes") or ())
            if hasattr(view, "GetDimensionCount4"):
                total += int(_com_read(view, "GetDimensionCount4") or 0)
        counts[s_name] = total
    return counts


def _select_dwg_export_sheet(
    sheets: list[str],
    entity_counts: dict[str, int] | None,
    explicit_sheet: str | None = None,
) -> tuple[str, str, list[str]]:
    """选择要导出的唯一图纸页；绝不根据 Sheet1/图纸1 名称删除或盲目丢弃含真实内容的页面。"""
    if not sheets:
        raise DwgConversionError("DWG 导入后没有任何可用图纸页。")
    content_sheets = (
        [s for s in sheets if entity_counts.get(s, 0) > 0]
        if entity_counts is not None
        else []
    )
    if explicit_sheet is not None:
        wanted = explicit_sheet.strip()
        if wanted not in sheets:
            raise DwgConversionError(f"请求的图纸页 {wanted!r} 不在导入页列表 {sheets} 中。")
        return wanted, "explicit_sheet_requested", content_sheets

    model_candidates = [s for s in sheets if s.casefold() in {"model", "模型"}]
    if model_candidates:
        m_sheet = model_candidates[0]
        if entity_counts is None or entity_counts.get(m_sheet, 0) > 0:
            return m_sheet, "model_space_sheet", content_sheets
        # Model 页确认为空（0 图元），检查布局页是否有唯一真实内容页
        if len(content_sheets) == 1:
            return content_sheets[0], "unique_non_empty_layout_sheet", content_sheets
        if len(content_sheets) > 1:
            raise DwgConversionError(
                f"DWG 模型空间为空且多个布局页均含内容 {content_sheets}（含 Sheet1/图纸1 等原始内容），拒绝盲目择一或删除；请显式指定导出页。"
            )
        return m_sheet, "empty_model_space_sheet", content_sheets

    # 无 Model 页：优先按实测图元数识别真实内容页（即使名为 Sheet1 / 图纸1 也必须保留并可选中）
    if entity_counts is not None:
        if len(content_sheets) == 1:
            return content_sheets[0], "unique_non_empty_sheet", content_sheets
        if len(content_sheets) > 1:
            raise DwgConversionError(
                f"DWG 不含 Model 页且存在多个非空图纸页 {content_sheets}，拒绝按名称猜测或删除任何页面；请显式指定导出页。"
            )
        if len(sheets) == 1:
            return sheets[0], "single_imported_sheet", content_sheets
        raise DwgConversionError(f"DWG 各图纸页 {sheets} 均未检出有效图元且无 Model 页，拒绝盲目转换。")

    if len(sheets) == 1:
        return sheets[0], "single_imported_sheet", content_sheets
    raise DwgConversionError(
        f"DWG 含多个布局页 {sheets} 且缺少 Model 页与图元统计接口，拒绝按名称猜测导出页。"
    )


def _open_document_titles(solidworks: Any) -> set[str]:
    from solidworks_generator import _list_open_document_titles
    return set(_list_open_document_titles(solidworks))


def _dwg2dxf_candidates() -> list[Path]:
    found: list[Path] = []
    which = shutil.which("dwg2dxf")
    if which:
        found.append(Path(which))
    for candidate in (
        Path("/tmp/libredwg-prefix/bin/dwg2dxf"),
        Path.home() / "libredwg-prefix" / "bin" / "dwg2dxf",
        Path("C:/Program Files/LibreDWG/bin/dwg2dxf.exe"),
        Path("C:/libredwg/bin/dwg2dxf.exe"),
    ):
        if candidate.is_file() and candidate not in found:
            found.append(candidate)
    return found


def convert_dwg_with_libredwg(source: str | Path, target: str | Path) -> None:
    """用 LibreDWG ``dwg2dxf`` 转换。简略草图在 SolidWorks 导入失败时可用。"""

    source_path = Path(source).resolve()
    target_path = Path(target).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"找不到 DWG 文件：{source_path}")

    if source_path == target_path:
        raise ValueError("DWG conversion output must not overwrite its source")

    converters = _dwg2dxf_candidates()
    if not converters:
        raise DwgConversionError(
            "未找到 LibreDWG（dwg2dxf）。可安装 LibreDWG，或改用 SolidWorks 导入。"
        )

    target_path.parent.mkdir(parents=True, exist_ok=True)
    if target_path.exists():
        target_path.unlink()

    env = os.environ.copy()
    last_error = ""
    for converter in converters:
        # Never accept a partial artifact left by a previous failed converter.
        target_path.unlink(missing_ok=True)
        lib_dir = converter.parent.parent / "lib"
        if lib_dir.is_dir():
            env["LD_LIBRARY_PATH"] = (
                f"{lib_dir}{os.pathsep}{env.get('LD_LIBRARY_PATH', '')}"
            )
        try:
            from runtime_env_selector import subprocess_hidden_kwargs
            completed = subprocess.run(
                [str(converter), "-o", str(target_path), str(source_path)],
                capture_output=True,
                text=True,
                env=env,
                check=False,
                timeout=120,
                **subprocess_hidden_kwargs(),
            )
        except (OSError, subprocess.TimeoutExpired) as error:
            last_error = str(error)
            continue
        if completed.returncode == 0 and target_path.is_file() and target_path.stat().st_size > 0:
            return
        last_error = (completed.stderr or completed.stdout or "").strip() or (
            f"exit {completed.returncode}"
        )
    raise DwgConversionError(f"LibreDWG 转换 DWG 失败：{last_error}")


def convert_dwg_with_solidworks(
    source: str | Path,
    target: str | Path,
    *,
    sheet_name: str | None = None,
) -> dict[str, Any]:
    """Convert only inside an already proved task-owned SW session.

    The CLI owns launch/STA/lifetime. Never Dispatch a second application or
    downgrade the proved lease to a shared connection during DWG conversion.
    """
    global LAST_DWG_CONVERSION_RECEIPT
    import sw_session
    from solidworks_generator import _com_read

    LAST_DWG_CONVERSION_RECEIPT = None
    source_path = Path(source).resolve()
    target_path = Path(target).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"找不到 DWG 文件：{source_path}")
    if source_path == target_path or target_path.exists():
        raise DwgConversionError("DWG 转换输出必须是新文件，不能覆盖源文件或已有文件。")
    if not sw_session.on_task_sta():
        return sw_session.run_on_task_sta(
            lambda: convert_dwg_with_solidworks(source, target, sheet_name=sheet_name),
            timeout=sw_session.SW_SESSION_CALL_TIMEOUT_SEC,
            task_name="convert_dwg_with_solidworks",
        )
    lease = sw_session.current_lease()
    if lease is None or lease.native_launch is None:
        raise DwgSessionOwnershipError(
            "DWG 转换尚未建立任务独占 SolidWorks 会话。请在任务设置中指定 "
            "SLDWORKS.exe（命令行 --sw-exe），或安装 LibreDWG，或先另存为 DXF。"
        )
    source_sha_before = hashlib.sha256(source_path.read_bytes()).hexdigest()
    sw_session.require_model_write(lease)
    solidworks, _ = lease.native_launch.reconnect(lease)
    imported_document: Any = None
    imported_title: str | None = None
    prev_multisheet: tuple[Any, int] | None = None
    stage = "枚举已有文档"
    receipt: dict[str, Any] = {
        "source_path": str(source_path),
        "target_path": str(target_path),
        "source_sha256": source_sha_before,
        "deleted_sheets": [],
    }
    try:
        existing_titles = _open_document_titles(solidworks)
        existing_active = _com_read(solidworks, "ActiveDoc")
        stage = "创建 DWG 导入设置"
        import_data = solidworks.GetImportFileData(str(source_path))
        if import_data is None:
            raise DwgConversionError("SolidWorks 未能为此 DWG 创建导入设置。")

        tlb: Any = None
        if _is_real_com_dispatch(import_data):
            stage = "设置 DWG 导入 1:1 比例 (SetSheetScale)"
            from solidworks_generator import _as_interface, ensure_solidworks_typelib

            tlb = ensure_solidworks_typelib()
            typed_import = _as_interface(tlb, import_data, "IImportDxfDwgData")
            scale_ok = typed_import.SetSheetScale("", 1.0, 1.0)
            if _com_bool_failed(scale_ok):
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：SetSheetScale 返回失败。"
                )
        elif hasattr(import_data, "SetSheetScale"):
            stage = "设置 DWG 导入 1:1 比例 (SetSheetScale)"
            scale_ok = import_data.SetSheetScale("", 1.0, 1.0)
            if _com_bool_failed(scale_ok):
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：SetSheetScale 返回失败。"
                )

        sw_session.require_model_write(lease)
        stage = "导入 DWG (LoadFile3)"
        loaded = solidworks.LoadFile3(str(source_path), "", import_data)
        stage = "读取导入的活动文档"
        document = _com_read(solidworks, "ActiveDoc")
        if document is not None:
            title = str(_com_read(document, "GetTitle"))
            is_distinct_doc = (
                bool(title)
                and title not in existing_titles
                and (existing_active is None or document is not existing_active)
            )
            if is_distinct_doc:
                imported_document = document
                imported_title = title
                # Register immediately, before the next inventory/write guard,
                # including failed imports and failed saves that need cleanup.
                lease.note_owned_document(title, handle_id=id(document))
        if not loaded:
            raise DwgConversionError(f"SolidWorks 处理 DWG 在“{stage}”阶段失败：未能导入此 DWG 文件。")
        if document is None:
            raise DwgConversionError("DWG 已导入，但 SolidWorks 没有返回活动文档。")
        if imported_document is None:
            raise DwgConversionError("DWG 没有返回本任务新建的文档；拒绝把旧活动图纸当作有效转换。")
        stage = "核对导入文档类型"
        if _com_read(document, "GetType") != 3:
            raise DwgConversionError("SolidWorks 没有将此 DWG 作为工程图导入。")

        has_sheet_controls = _is_real_com_dispatch(document) or any(
            hasattr(document, attr)
            for attr in ("GetSheetNames", "ActivateSheet", "SetupSheet5", "GetCurrentSheet")
        )
        if has_sheet_controls:
            if _is_real_com_dispatch(document):
                from solidworks_generator import _as_interface, ensure_solidworks_typelib

                if tlb is None:
                    tlb = ensure_solidworks_typelib()
                typed_app = _as_interface(tlb, solidworks, "ISldWorks")
                d_doc = _as_interface(tlb, document, "IDrawingDoc")
            else:
                typed_app = solidworks
                d_doc = document

            stage = "枚举与识别 DWG 图纸页"
            sheets = [str(s) for s in (_com_read(d_doc, "GetSheetNames") or ())]
            entity_counts = _inspect_sheet_entity_counts(d_doc, sheets, tlb)
            target_sheet, selection_reason, content_sheets = _select_dwg_export_sheet(
                sheets,
                entity_counts,
                explicit_sheet=sheet_name,
            )

            stage = "激活目标图纸页 (ActivateSheet)"
            act_ok = d_doc.ActivateSheet(target_sheet)
            if _com_bool_failed(act_ok):
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：无法激活图纸页 {target_sheet!r}。"
                )

            stage = "读取当前激活页属性"
            raw_cur = _com_read(d_doc, "GetCurrentSheet")
            if raw_cur is None:
                raise DwgConversionError(f"SolidWorks 处理 DWG 在“{stage}”阶段失败：GetCurrentSheet 为空。")
            cur_sheet = _as_interface(tlb, raw_cur, "ISheet") if (tlb is not None and _is_real_com_dispatch(raw_cur)) else raw_cur
            cur_name = str(_com_read(cur_sheet, "GetName"))
            if cur_name != target_sheet:
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：激活页读回 {cur_name!r} 与目标页 {target_sheet!r} 不一致。"
                )
            props = list(_com_read(cur_sheet, "GetProperties2") or ())
            if len(props) < 7:
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：图纸页属性数组长度不足（{len(props)}）。"
                )

            stage = "设置无模板图框与 1:1 图纸比例 (SetupSheet5)"
            # 13 = swDwgTemplateNone: 剥离 SolidWorks 默认 GB 模板图框网格，保留原始 1:1 几何且不删除任何已有页面
            setup_ok = d_doc.SetupSheet5(
                target_sheet,
                12,
                13,
                1.0,
                1.0,
                True,
                "",
                float(props[5]),
                float(props[6]),
                "",
                True,
            )
            if _com_bool_failed(setup_ok):
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：SetupSheet5 返回失败。"
                )

            stage = "读回核验激活页名、图框与 1:1 比例"
            raw_after = _com_read(d_doc, "GetCurrentSheet")
            cur_after = _as_interface(tlb, raw_after, "ISheet") if (tlb is not None and _is_real_com_dispatch(raw_after)) else raw_after
            readback_name = str(_com_read(cur_after, "GetName"))
            props_after = list(_com_read(cur_after, "GetProperties2") or ())
            if readback_name != target_sheet:
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：设置后活动页变为 {readback_name!r}（期望 {target_sheet!r}）。"
                )
            if len(props_after) < 4 or not (
                math.isclose(float(props_after[2]), 1.0, abs_tol=1e-6)
                and math.isclose(float(props_after[3]), 1.0, abs_tol=1e-6)
            ):
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：读回比例 {props_after[2:4]} 非 1:1。"
                )
            if len(props_after) > 1 and int(round(float(props_after[1]))) != 13:
                raise DwgConversionError(
                    f"SolidWorks 处理 DWG 在“{stage}”阶段失败：读回模板标志 {props_after[1]} 非 swDwgTemplateNone(13)。"
                )

            if hasattr(typed_app, "GetUserPreferenceIntegerValue") and hasattr(typed_app, "SetUserPreferenceIntegerValue"):
                stage = "设置单页 DXF 导出选项 (swDxfActiveSheetOnly)"
                old_opt = int(typed_app.GetUserPreferenceIntegerValue(253))
                set_opt_ok = typed_app.SetUserPreferenceIntegerValue(253, 0)
                if _com_bool_failed(set_opt_ok):
                    raise DwgConversionError(
                        f"SolidWorks 处理 DWG 在“{stage}”阶段失败：无法设置单页导出选项。"
                    )
                prev_multisheet = (typed_app, old_opt)

            receipt.update(
                all_sheets=sheets,
                sheet_entity_counts=entity_counts,
                content_sheets=content_sheets,
                selected_sheet=target_sheet,
                selection_reason=selection_reason,
                readback_sheet=readback_name,
                readback_scale=[float(props_after[2]), float(props_after[3])],
                readback_template_in=int(round(float(props_after[1]))),
            )

        target_path.parent.mkdir(parents=True, exist_ok=True)
        sw_session.require_model_write(lease)
        stage = "保存 DXF (SaveAs3)"
        save_errors = document.SaveAs3(str(target_path), 0, 1)
        # SaveAs may rename the same document even if it reports an error.
        stage = "读取保存后的文档标题"
        saved_title = str(_com_read(document, "GetTitle"))
        if saved_title and saved_title != imported_title:
            lease.rename_owned(imported_title, saved_title)
            imported_title = saved_title
        if save_errors != 0:
            target_path.unlink(missing_ok=True)
            raise DwgConversionError(f"SolidWorks 在“保存 DXF (SaveAs3)”阶段失败，错误代码：{save_errors}。")
        if not target_path.is_file() or target_path.stat().st_size == 0:
            raise DwgConversionError("SolidWorks 未生成有效的 DXF 导出文件。")
        source_sha_after = hashlib.sha256(source_path.read_bytes()).hexdigest()
        if source_sha_after != source_sha_before:
            raise DwgConversionError("DWG 转换期间源文件的哈希发生变化，违反只读红线。")
        receipt["source_sha256_unchanged"] = True
        LAST_DWG_CONVERSION_RECEIPT = dict(receipt)
        return receipt
    except (DwgConversionError, sw_session.SessionOwnershipError):
        target_path.unlink(missing_ok=True)
        raise
    except Exception as error:
        target_path.unlink(missing_ok=True)
        raise DwgConversionError(f"SolidWorks 处理 DWG 在“{stage}”阶段出错：{error}") from error
    finally:
        if prev_multisheet is not None:
            try:
                prev_multisheet[0].SetUserPreferenceIntegerValue(253, prev_multisheet[1])
            except Exception:
                pass
        sw_session.release_task_documents(
            lease, solidworks, title=imported_title, close=bool(imported_title),
            resolve_title=(lambda: _com_read(imported_document, "GetTitle"))
                if imported_document is not None else None,
        )


def _filename_prefers_libredwg(source: str | Path) -> bool:
    """简略滚筒尺寸草图：LibreDWG 更能保留尺寸覆盖字（700 vs 测量 655）。"""

    name = Path(source).name
    markers = ("滚筒", "斜滚", "动力", "无动力", "尺寸图")
    return any(marker in name for marker in markers)


def has_libredwg() -> bool:
    """本机是否可用 dwg2dxf。"""

    return bool(_dwg2dxf_candidates())


def iter_dwg_converters(
    source: str | Path | None = None,
) -> list[tuple[str, Any]]:
    """返回按优先级排列的 (名称, 转换函数)。

    Drawing1.dwg 等通用名不含「滚筒」关键字时，旧逻辑会优先 SolidWorks；
    SW 常“转成功”却丢掉注记块，导致一张滚筒规格都识别不到。
    有 LibreDWG 时一律先试它（覆盖字/块注记更完整），再回退 SolidWorks。
    """

    _ = source  # 保留参数：调用方可按源文件区分策略；当前统一优先 LibreDWG。
    if has_libredwg():
        return [
            ("libredwg", convert_dwg_with_libredwg),
            ("solidworks", convert_dwg_with_solidworks),
        ]
    return [("solidworks", convert_dwg_with_solidworks)]


def convert_dwg_to_dxf(source: str | Path, target: str | Path) -> None:
    """DWG→DXF：有 LibreDWG 时优先用之，失败再试 SolidWorks。"""

    errors: list[str] = []
    for _name, converter in iter_dwg_converters(source):
        try:
            converter(source, target)
            return
        except DwgConversionError as error:
            errors.append(str(error))
        except ImportError as error:
            errors.append(str(error))

    raise DwgConversionError("；".join(errors) if errors else "DWG 转换失败。")


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def convert_order_dwgs_to_dxf(
    order_dir: str | Path,
    out_dir: str | Path,
    *,
    sw_exe: str | Path | None = None,
    reuse_existing: bool = True,
    max_files: int = 200,
) -> dict[str, Any]:
    """批量将订单目录内所有 .dwg 转为隔离 DXF 副本（原 .dwg 全程只读不变）。"""
    import json

    order_root = Path(order_dir).expanduser().resolve(strict=True)
    if not order_root.is_dir():
        raise ValueError(f"订单目录不存在：{order_dir}")
    out_root = Path(out_dir).expanduser().resolve()
    if out_root == order_root or out_root.is_relative_to(order_root) or order_root.is_relative_to(out_root):
        raise ValueError("DWG 转出的 DXF 副本必须放在订单目录之外的新目录，不能混写进原订单。")
    if max_files < 1:
        raise ValueError("max_files 必须 >= 1")

    dwg_files = sorted(
        (p for p in order_root.rglob("*") if p.is_file() and p.suffix.casefold() == ".dwg"),
        key=lambda p: p.relative_to(order_root).as_posix().casefold(),
    )
    truncated = len(dwg_files) > max_files
    if truncated:
        dwg_files = dwg_files[:max_files]

    source_hashes = {str(p): _sha256_file(p) for p in dwg_files}
    out_root.mkdir(parents=True, exist_ok=True)

    converted: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    backend = "none"

    if dwg_files:
        if has_libredwg():
            backend = "libredwg"
            for src in dwg_files:
                rel = src.relative_to(order_root)
                dst = (out_root / rel).with_suffix(".dxf")
                dst.parent.mkdir(parents=True, exist_ok=True)
                try:
                    convert_dwg_with_libredwg(src, dst)
                    converted.append({
                        "source": str(src),
                        "relative": rel.as_posix(),
                        "target": str(dst),
                        "source_sha256": source_hashes[str(src)],
                        "target_sha256": _sha256_file(dst),
                    })
                except Exception as exc:
                    failed.append({
                        "source": str(src),
                        "relative": rel.as_posix(),
                        "error": str(exc),
                    })
        else:
            if not sw_exe:
                raise DwgSessionOwnershipError(
                    "未检测到 LibreDWG，也未指定 SLDWORKS.exe，无法批量转换 DWG。"
                )
            sw_path = Path(sw_exe).expanduser().resolve(strict=True)
            backend = "solidworks"
            import sw_session
            from sw_owned_launch import select_sw_session

            def _run_batch_sw() -> None:
                with select_sw_session(sw_path, reuse_existing=reuse_existing):
                    for src in dwg_files:
                        rel = src.relative_to(order_root)
                        dst = (out_root / rel).with_suffix(".dxf")
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        try:
                            convert_dwg_with_solidworks(src, dst)
                            converted.append({
                                "source": str(src),
                                "relative": rel.as_posix(),
                                "target": str(dst),
                                "source_sha256": source_hashes[str(src)],
                                "target_sha256": _sha256_file(dst),
                            })
                        except Exception as exc:
                            failed.append({
                                "source": str(src),
                                "relative": rel.as_posix(),
                                "error": str(exc),
                            })

            sw_session.run_on_task_sta(
                _run_batch_sw,
                timeout=max(240.0, float(len(dwg_files)) * 60.0),
                task_name="convert_order_dwgs_to_dxf",
            )

    source_unchanged = all(_sha256_file(p) == source_hashes[str(p)] for p in dwg_files)
    if not source_unchanged:
        raise DwgConversionError("批量 DWG 转换期间源文件的哈希发生变化，违反只读红线。")

    if not dwg_files:
        status = "no_dwg_files"
    elif converted and not failed:
        status = "ok"
    elif converted and failed:
        status = "partial"
    else:
        status = "failed"

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "status": status,
        "order_dir": str(order_root),
        "out_dir": str(out_root),
        "backend": backend,
        "total_dwg": len(dwg_files),
        "converted_count": len(converted),
        "failed_count": len(failed),
        "truncated": truncated,
        "converted": converted,
        "failed": failed,
        "source_files_unchanged": source_unchanged,
        "production_approved": False,
    }
    manifest_path = out_root / "dwg_batch_convert_manifest.json"
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    manifest["manifest_path"] = str(manifest_path)
    return manifest
