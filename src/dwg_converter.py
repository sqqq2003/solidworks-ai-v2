from __future__ import annotations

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
            completed = subprocess.run(
                [str(converter), "-o", str(target_path), str(source_path)],
                capture_output=True,
                text=True,
                env=env,
                check=False,
                timeout=120,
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


def convert_dwg_with_solidworks(source: str | Path, target: str | Path) -> None:
    """Convert only inside an already proved task-owned SW session.

    The CLI owns launch/STA/lifetime. Never Dispatch a second application or
    downgrade the proved lease to a shared connection during DWG conversion.
    """
    import sw_session
    from solidworks_generator import _com_read

    source_path = Path(source).resolve()
    target_path = Path(target).resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"找不到 DWG 文件：{source_path}")
    if source_path == target_path or target_path.exists():
        raise DwgConversionError("DWG 转换输出必须是新文件，不能覆盖源文件或已有文件。")
    if not sw_session.on_task_sta():
        sw_session.run_on_task_sta(
            lambda: convert_dwg_with_solidworks(source, target),
            timeout=sw_session.SW_SESSION_CALL_TIMEOUT_SEC,
            task_name="convert_dwg_with_solidworks",
        )
        return
    lease = sw_session.current_lease()
    if lease is None or lease.native_launch is None:
        raise DwgSessionOwnershipError(
            "DWG 转换尚未建立任务独占 SolidWorks 会话。请在任务设置中指定 "
            "SLDWORKS.exe（命令行 --sw-exe），或安装 LibreDWG，或先另存为 DXF。"
        )
    sw_session.require_model_write(lease)
    solidworks, _ = lease.native_launch.reconnect(lease)
    imported_document: Any = None
    imported_title: str | None = None
    prev_multisheet: tuple[Any, int] | None = None
    stage = "枚举已有文档"
    try:
        existing_titles = _open_document_titles(solidworks)
        stage = "创建 DWG 导入设置"
        import_data = solidworks.GetImportFileData(str(source_path))
        if import_data is None:
            raise DwgConversionError("SolidWorks 未能为此 DWG 创建导入设置。")
        is_real_com_import = hasattr(import_data, "_oleobj_")
        if is_real_com_import:
            try:
                from solidworks_generator import _as_interface, ensure_solidworks_typelib

                tlb = ensure_solidworks_typelib()
                typed_import = _as_interface(tlb, import_data, "IImportDxfDwgData")
                typed_import.SetSheetScale("", 1.0, 1.0)
            except Exception:
                pass
        sw_session.require_model_write(lease)
        stage = "导入 DWG"
        loaded = solidworks.LoadFile3(str(source_path), "", import_data)
        stage = "读取导入的活动文档"
        document = _com_read(solidworks, "ActiveDoc")
        if document is not None:
            title = str(_com_read(document, "GetTitle"))
            if title and title not in existing_titles:
                imported_document = document
                imported_title = title
                # Register immediately, before the next inventory/write guard,
                # including failed imports and failed saves that need cleanup.
                lease.note_owned_document(title, handle_id=id(document))
        if not loaded:
            raise DwgConversionError("SolidWorks 未能导入此 DWG 文件。")
        if document is None:
            raise DwgConversionError("DWG 已导入，但 SolidWorks 没有返回活动文档。")
        if imported_document is None:
            raise DwgConversionError("DWG 没有返回本任务新建的文档；拒绝修改已有文档。")
        stage = "核对导入文档类型"
        if _com_read(document, "GetType") != 3:
            raise DwgConversionError("SolidWorks 没有将此 DWG 作为工程图导入。")
        if is_real_com_import and hasattr(document, "_oleobj_"):
            try:
                from solidworks_generator import _as_interface, ensure_solidworks_typelib

                tlb = ensure_solidworks_typelib()
                typed_app = _as_interface(tlb, solidworks, "ISldWorks")
                m_doc = _as_interface(tlb, document, "IModelDoc2")
                d_doc = _as_interface(tlb, document, "IDrawingDoc")
                sheets = [str(s) for s in (d_doc.GetSheetNames() or ())]
                if sheets:
                    non_blank = [s for s in sheets if s not in {"图纸1", "Sheet1"}]
                    target_sheet = "Model" if "Model" in sheets else (non_blank[0] if non_blank else sheets[-1])
                    d_doc.ActivateSheet(target_sheet)
                    for s_name in sheets:
                        if s_name != target_sheet and s_name in {"图纸1", "Sheet1"}:
                            if m_doc.Extension.SelectByID2(s_name, "SHEET", 0.0, 0.0, 0.0, False, 0, None, 0):
                                m_doc.Extension.DeleteSelection2(0)
                    cur_sheet = _as_interface(tlb, d_doc.GetCurrentSheet(), "ISheet")
                    cur_name = str(cur_sheet.GetName())
                    props = list(cur_sheet.GetProperties2())
                    # 13 = swDwgTemplateNone: 剥离 SolidWorks 默认 GB 模板图框网格，保留 DWG 原始 1:1 几何
                    d_doc.SetupSheet5(cur_name, 12, 13, 1.0, 1.0, True, "", float(props[5]), float(props[6]), "", True)
                old_opt = int(typed_app.GetUserPreferenceIntegerValue(253))
                typed_app.SetUserPreferenceIntegerValue(253, 0)  # swDxfMultiSheetOption = swDxfActiveSheetOnly
                prev_multisheet = (typed_app, old_opt)
            except Exception:
                pass
        target_path.parent.mkdir(parents=True, exist_ok=True)
        sw_session.require_model_write(lease)
        stage = "保存 DXF"
        save_errors = document.SaveAs3(str(target_path), 0, 1)
        # SaveAs may rename the same document even if it reports an error.
        stage = "读取保存后的文档标题"
        saved_title = str(_com_read(document, "GetTitle"))
        if saved_title and saved_title != imported_title:
            lease.rename_owned(imported_title, saved_title)
            imported_title = saved_title
        if save_errors != 0:
            raise DwgConversionError(f"SolidWorks 导出 DXF 失败，错误代码：{save_errors}。")
        if not target_path.is_file() or target_path.stat().st_size == 0:
            raise DwgConversionError("SolidWorks 未生成有效的 DXF 导出文件。")
    except (DwgConversionError, sw_session.SessionOwnershipError):
        raise
    except Exception as error:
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
