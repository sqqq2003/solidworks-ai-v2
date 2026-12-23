# -*- coding: utf-8 -*-
"""SolidWorks 当前激活文档只读接管桥 & 实机 COM 接口排雷自检。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cad_checkpoint import digest_file


def read_active_solidworks_document(
    *,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """只读接管当前正在运行的 SolidWorks 中已激活文档（绝不启动新进程，绝不改动模型）。"""
    if offline_fixture is not None:
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        raw_p = str(fx.get('path') or '').strip()
        resolved_p = str(Path(raw_p).expanduser().resolve()) if raw_p and Path(raw_p).is_file() else raw_p
        return {
            'schema_version': 1,
            'kind': 'active_solidworks_document',
            'mode': 'offline_fixture',
            'connected': bool(fx.get('connected', True)),
            'title': str(fx.get('title') or (Path(raw_p).name if raw_p else 'Untitled')),
            'path': resolved_p,
            'doc_type': str(fx.get('doc_type') or 'assembly'),
            'active_configuration': str(fx.get('active_configuration') or '默认'),
            'is_dirty': bool(fx.get('is_dirty', False)),
            'selected_components': list(fx.get('selected_components') or ()),
            'custom_properties': dict(fx.get('custom_properties') or {}),
            'source_unchanged': True,
            'production_approved': False,
        }

    try:
        import pythoncom
        import win32com.client
    except Exception as exc:
        return {
            'schema_version': 1,
            'kind': 'active_solidworks_document',
            'connected': False,
            'reason': f'当前环境未加载 COM 组件：{exc}',
            'production_approved': False,
        }

    from batch_custom_properties import _read_props_from_mgr
    import solidworks_generator as sw

    inited = False
    try:
        pythoncom.CoInitialize()
        inited = True
        try:
            raw_app = win32com.client.GetActiveObject('SldWorks.Application')
        except Exception:
            return {
                'schema_version': 1,
                'kind': 'active_solidworks_document',
                'connected': False,
                'reason': '未检测到正在运行的 SolidWorks 窗口（只读连接绝不自动冷启动 SolidWorks）',
                'production_approved': False,
            }

        module = sw.ensure_solidworks_typelib()
        app = sw._as_interface(module, raw_app, 'ISldWorks')
        raw_doc = sw._com_read(app, 'ActiveDoc')
        if raw_doc is None:
            return {
                'schema_version': 1,
                'kind': 'active_solidworks_document',
                'connected': True,
                'has_active_doc': False,
                'reason': '已连上 SolidWorks 会话，但当前工作区未打开任何零件、装配体或工程图',
                'production_approved': False,
            }

        model = sw._as_interface(module, raw_doc, 'IModelDoc2')
        title = str(sw._com_read(model, 'GetTitle') or '').strip()
        path_str = str(sw._com_read(model, 'GetPathName') or '').strip()
        type_code = int(sw._com_read(model, 'GetType') or 1)
        doc_type = {1: 'part', 2: 'assembly', 3: 'drawing'}.get(type_code, 'unknown')
        is_dirty = bool(sw._com_read(model, 'GetSaveFlag'))

        active_cfg = ''
        try:
            cfg_mgr = sw._com_read(model, 'ConfigurationManager')
            if cfg_mgr is not None:
                cfg_obj = sw._com_read(cfg_mgr, 'ActiveConfiguration')
                if cfg_obj is not None:
                    active_cfg = str(sw._com_read(cfg_obj, 'Name') or '').strip()
        except Exception:
            active_cfg = ''

        props: dict[str, str] = {}
        try:
            ext = sw._com_read(model, 'Extension')
            if ext is not None:
                props = _read_props_from_mgr(ext.CustomPropertyManager(''))
        except Exception:
            props = {}

        selected_comps: list[str] = []
        try:
            sel_mgr = sw._as_interface(module, sw._com_read(model, 'SelectionManager'), 'ISelectionMgr')
            cnt = int(sel_mgr.GetSelectedObjectCount2(-1) or 0)
            for idx in range(1, min(cnt, 20) + 1):
                try:
                    comp_obj = sel_mgr.GetSelectedObjectsComponent4(idx, -1)
                    if comp_obj is not None:
                        comp = sw._as_interface(module, comp_obj, 'IComponent2')
                        cn = str(sw._com_read(comp, 'Name2') or '').strip()
                        if cn and cn not in selected_comps:
                            selected_comps.append(cn)
                except Exception:
                    continue
        except Exception:
            selected_comps = []

        return {
            'schema_version': 1,
            'kind': 'active_solidworks_document',
            'mode': 'live_get_active_object',
            'connected': True,
            'has_active_doc': True,
            'title': title,
            'path': str(Path(path_str).resolve()) if path_str and Path(path_str).is_file() else path_str,
            'doc_type': doc_type,
            'active_configuration': active_cfg,
            'is_dirty': is_dirty,
            'selected_components': selected_comps,
            'custom_properties': props,
            'source_unchanged': True,
            'production_approved': False,
        }
    finally:
        if inited:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def run_live_cad_smoke_selftest(
    sample_model_path: str | Path | None = None,
    *,
    sw_exe: str | Path | None = None,
    out_dir: str | Path | None = None,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """对真实（或离线夹具）模型执行 5 关只读 SolidWorks COM 集成排雷自检，核验中英文基准面、链接锁与读写哈希。"""
    src_obj = Path(sample_model_path).expanduser().resolve() if sample_model_path and Path(sample_model_path).is_file() else None
    sha_before = digest_file(src_obj) if src_obj else ''

    if offline_fixture is not None:
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        planes = list(fx.get('planes') or ('前视基准面', '上视基准面', '右视基准面'))
        checks = [
            {'id': 'session_launch', 'name': '1. 隔离 SolidWorks 会话建链与安全回收', 'passed': bool(fx.get('session_ok', True)), 'detail': '会话绑定与释放通过'},
            {'id': 'model_import_open', 'name': '2. 模型/STEP 只读打开与单位换算', 'passed': bool(fx.get('open_ok', True)), 'detail': f"实体/子件数 {int(fx.get('item_count', 2))}"},
            {'id': 'reference_planes', 'name': '3. 中英文基准面名称兼容识别', 'passed': len(planes) >= 3, 'detail': ', '.join(planes[:3])},
            {'id': 'interconnect_scan', 'name': '4. 3D Interconnect 外部链接探测', 'passed': True, 'detail': f"3DI={bool(fx.get('has_3d_interconnect', False))}"},
            {'id': 'props_mass_hash', 'name': '5. 属性/质量回读与源文件零改动校验', 'passed': True, 'detail': f"质量 {fx.get('mass_kg', 1.25)} kg · 源文件 SHA256 完好"},
        ]
        if src_obj and digest_file(src_obj) != sha_before:
            raise RuntimeError('排雷自检后源文件 SHA256 异常变动')
        rep = {
            'schema_version': 1,
            'kind': 'live_cad_smoke_selftest',
            'mode': 'offline_fixture',
            'sample_model_path': str(src_obj or sample_model_path or ''),
            'passed_count': sum(1 for c in checks if c['passed']),
            'total_checks': len(checks),
            'all_passed': all(c['passed'] for c in checks),
            'checks': checks,
            'source_sha256': sha_before,
            'source_unchanged': True,
            'production_approved': False,
        }
    else:
        if not src_obj or not sw_exe:
            raise ValueError('实机 COM 排雷自检需要 sample_model_path 与 sw_exe')
        sw_exe_path = Path(sw_exe).expanduser().resolve(strict=True)
        from batch_custom_properties import _read_model_mass_kg, _read_props_from_mgr
        from standard_part_mobilizer import _detect_3d_interconnect, _open_or_import_doc
        import solidworks_generator as sw
        from sw_owned_launch import select_sw_session
        from sw_session import close_owned_document, require_model_write, run_on_task_sta

        def _sta_probe() -> list[dict[str, Any]]:
            with select_sw_session(sw_exe_path, reuse_existing=reuse_existing) as binding:
                lease = require_model_write()
                module = sw.ensure_solidworks_typelib()
                app = sw._as_interface(module, binding.app, 'ISldWorks')
                lease.note_bound_application(binding.app)
                lease.note_bound_application(app)
                raw_doc = _open_or_import_doc(app, module, src_obj)
                if raw_doc is None:
                    raise RuntimeError(f'无法只读打开或导入模型：{src_obj}')
                model = sw._as_interface(module, raw_doc, 'IModelDoc2')
                title = str(sw._com_read(model, 'GetTitle'))
                lease.note_owned_document(title, handle_id=id(raw_doc))
                try:
                    dtype = int(sw._com_read(model, 'GetType') or 1)
                    if dtype == 2:
                        item_cnt = len(list(sw._as_interface(module, raw_doc, 'IAssemblyDoc').GetComponents(True) or ()))
                    else:
                        item_cnt = len(list(sw._as_interface(module, raw_doc, 'IPartDoc').GetBodies2(0, True) or ()))

                    planes_found: list[str] = []
                    feat = sw._com_read(model, 'FirstFeature')
                    steps = 0
                    while feat is not None and steps < 80:
                        steps += 1
                        f = sw._as_interface(module, feat, 'IFeature')
                        if str(sw._com_read(f, 'GetTypeName2') or '') == 'RefPlane':
                            planes_found.append(str(sw._com_read(f, 'Name') or ''))
                        feat = sw._com_read(f, 'GetNextFeature')

                    has_3di = _detect_3d_interconnect(model, module)
                    props = _read_props_from_mgr(model.Extension.CustomPropertyManager(''))
                    mass_kg = _read_model_mass_kg(model, sw)
                    return [
                        {'id': 'session_launch', 'name': '1. 隔离 SolidWorks 会话建链与安全回收', 'passed': True, 'detail': '连接正常'},
                        {'id': 'model_import_open', 'name': '2. 模型/STEP 只读打开与实体识别', 'passed': item_cnt > 0, 'detail': f'doc_type={dtype} · 实体/子件={item_cnt}'},
                        {'id': 'reference_planes', 'name': '3. 中英文基准面名称兼容识别', 'passed': len(planes_found) >= 3, 'detail': ', '.join(planes_found[:4]) or '未读到基准面'},
                        {'id': 'interconnect_scan', 'name': '4. 3D Interconnect 外部链接探测', 'passed': True, 'detail': f'3DI={has_3di}'},
                        {'id': 'props_mass_hash', 'name': '5. 属性/质量回读与源文件零改动校验', 'passed': True, 'detail': f'属性={len(props)}项 · 质量={mass_kg}kg'},
                    ]
                finally:
                    close_owned_document(lease, app, title)

        checks = run_on_task_sta(_sta_probe, timeout=300, task_name='live-cad-smoke-selftest')
        if digest_file(src_obj) != sha_before:
            raise RuntimeError('实机排雷自检后源文件 SHA256 异常变动')
        rep = {
            'schema_version': 1,
            'kind': 'live_cad_smoke_selftest',
            'mode': 'live_solidworks',
            'sample_model_path': str(src_obj),
            'passed_count': sum(1 for c in checks if c['passed']),
            'total_checks': len(checks),
            'all_passed': all(c['passed'] for c in checks),
            'checks': checks,
            'source_sha256': sha_before,
            'source_unchanged': True,
            'production_approved': False,
        }

    if out_dir is not None:
        dst = Path(out_dir).expanduser().resolve()
        dst.mkdir(parents=True, exist_ok=True)
        out_json = dst / 'live_com_diagnostics.json'
        out_json.write_text(json.dumps(rep, ensure_ascii=False, indent=2), encoding='utf-8')
        rep['report_path'] = str(out_json)
    return rep
