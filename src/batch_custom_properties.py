# -*- coding: utf-8 -*-
"""SolidWorks 自定义属性只读核对与副本批量写入（严格禁止直接覆盖用户原件）。"""

from __future__ import annotations

import json
import math
from pathlib import Path
import shutil
from typing import Any

from cad_checkpoint import digest_file


def _resolve_model_sources(sources: list[str | Path] | str | Path) -> list[Path]:
    raw_list = [sources] if isinstance(sources, (str, Path)) else list(sources or ())
    collected: list[Path] = []
    seen: set[str] = set()
    for item in raw_list:
        p = Path(item).expanduser().resolve(strict=True)
        if p.is_file():
            if p.suffix.casefold() in {'.sldprt', '.sldasm'} and not p.name.startswith('~$'):
                key = str(p).casefold()
                if key not in seen:
                    seen.add(key)
                    collected.append(p)
        elif p.is_dir():
            for child in sorted(p.iterdir(), key=lambda x: x.name.casefold()):
                if (
                    child.is_file()
                    and not child.name.startswith('~$')
                    and child.suffix.casefold() in {'.sldprt', '.sldasm'}
                ):
                    res = child.resolve()
                    key = str(res).casefold()
                    if key not in seen:
                        seen.add(key)
                        collected.append(res)
    if not collected:
        raise ValueError('未找到有效的 .SLDPRT / .SLDASM 模型文件')
    return collected


def _read_props_from_mgr(mgr: Any) -> dict[str, str]:
    props: dict[str, str] = {}
    if mgr is None:
        return props
    try:
        raw_names = mgr.GetNames()
        names = [str(n) for n in (raw_names or ())] if raw_names is not None else []
    except Exception:
        names = []
    for name in names:
        try:
            res = mgr.Get5(name, False)
            if isinstance(res, tuple):
                raw_v = str(res[1] or '') if len(res) >= 2 else ''
                resolved_v = str(res[2] or '') if len(res) >= 3 else ''
                props[name] = resolved_v or raw_v
            else:
                props[name] = str(res or '')
        except Exception:
            continue
    return props


def _write_prop_to_mgr(mgr: Any, key: str, value: str) -> None:
    s_key = str(key).strip()
    s_val = str(value)
    if not s_key:
        raise ValueError('属性名不能为空')
    add_res = mgr.Add3(s_key, 30, s_val, 1)
    set_res = mgr.Set2(s_key, s_val)
    if add_res not in (0, 1, None) and set_res is False:
        raise RuntimeError(f'写入自定义属性失败：{s_key} (code={add_res})')
    if set_res is False:
        raise RuntimeError(f'更新自定义属性值失败：{s_key}')


def _read_model_mass_kg(model: Any, sw: Any) -> float | None:
    try:
        mass_prop = sw._com_read(model.Extension, 'CreateMassProperty')
        if mass_prop is None:
            return None
        val = float(sw._com_read(mass_prop, 'Mass'))
        if math.isfinite(val) and val > 0:
            return round(val, 4)
    except Exception:
        return None
    return None


def read_assembly_properties(
    asm_path: str | Path | None,
    sw_exe: str | Path | None = None,
    *,
    config_name: str = '',
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """Read custom properties from an assembly & unique leaf parts strictly read-only."""
    if offline_fixture is not None:
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        items = []
        for row in fx.get('items') or ():
            if not isinstance(row, dict):
                continue
            p_raw = str(row.get('path') or '')
            p_obj = Path(p_raw).expanduser().resolve() if p_raw and Path(p_raw).is_file() else None
            items.append({
                'name': str(row.get('name') or (p_obj.stem if p_obj else '')),
                'path': str(p_obj or p_raw),
                'source_sha256': digest_file(p_obj) if p_obj else str(row.get('source_sha256') or ''),
                'configuration': config_name,
                'properties': dict(row.get('properties') or {}),
            })
        return {
            'schema_version': 1,
            'kind': 'batch_custom_properties_read',
            'source_unchanged': True,
            'items': items,
            'production_approved': False,
        }

    if not asm_path or not sw_exe:
        raise ValueError('只读读取装配体自定义属性需要提供 --source 与 --sw-exe')

    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    target = Path(asm_path).expanduser().resolve(strict=True)
    before_sha = digest_file(target)

    def _job() -> list[dict[str, Any]]:
        with select_sw_session(Path(sw_exe).expanduser().resolve(strict=True), reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            try:
                app.Visible = True
            except Exception:
                pass

            doc_type = 2 if target.suffix.casefold() == '.sldasm' else 1
            opened = app.OpenDoc6(str(target), doc_type, 1, '', 0, 0)
            raw_doc = opened[0] if isinstance(opened, tuple) else opened
            if raw_doc is None:
                raise RuntimeError(f'无法只读打开模型：{target}')
            model = sw._as_interface(module, raw_doc, 'IModelDoc2')
            title = str(sw._com_read(model, 'GetTitle'))
            lease.note_owned_document(title, handle_id=id(raw_doc))

            leaf_paths: list[Path] = []
            try:
                mgr = model.Extension.CustomPropertyManager(config_name)
                root_props = _read_props_from_mgr(mgr)
                items_out = [{
                    'name': target.stem,
                    'path': str(target),
                    'source_sha256': before_sha,
                    'configuration': config_name,
                    'properties': root_props,
                }]
                if doc_type == 2:
                    asm_doc = sw._as_interface(module, raw_doc, 'IAssemblyDoc')
                    seen_p = {str(target).casefold()}
                    for raw_c in list(asm_doc.GetComponents(False) or ()):
                        comp = sw._as_interface(module, raw_c, 'IComponent2')
                        try:
                            if bool(comp.IsSuppressed()):
                                continue
                        except Exception:
                            continue
                        cp = str(sw._com_read(comp, 'GetPathName') or '').strip()
                        if cp and not cp.lower().endswith('.sldasm') and Path(cp).is_file():
                            rp = Path(cp).resolve()
                            if str(rp).casefold() not in seen_p:
                                seen_p.add(str(rp).casefold())
                                leaf_paths.append(rp)
            finally:
                close_owned_document(lease, app, title)
                for ct in list(lease.owned_docs):
                    close_owned_document(lease, app, ct)

            for lp in leaf_paths:
                lp_sha = digest_file(lp)
                op_l = app.OpenDoc6(str(lp), 1, 1, '', 0, 0)
                raw_p = op_l[0] if isinstance(op_l, tuple) else op_l
                if raw_p is None:
                    continue
                pm = sw._as_interface(module, raw_p, 'IModelDoc2')
                pt = str(sw._com_read(pm, 'GetTitle'))
                lease.note_owned_document(pt, handle_id=id(raw_p))
                try:
                    p_props = _read_props_from_mgr(pm.Extension.CustomPropertyManager(config_name))
                    items_out.append({
                        'name': lp.stem,
                        'path': str(lp),
                        'source_sha256': lp_sha,
                        'configuration': config_name,
                        'properties': p_props,
                    })
                finally:
                    close_owned_document(lease, app, pt)
                    if digest_file(lp) != lp_sha:
                        raise RuntimeError(f'只读属性巡检后零件哈希变化：{lp}')
            return items_out

    items = run_on_task_sta(_job, timeout=300, task_name='batch-custom-props-read')
    if digest_file(target) != before_sha:
        raise RuntimeError(f'只读属性巡检后文件哈希变化：{target}')
    return {
        'schema_version': 1,
        'kind': 'batch_custom_properties_read',
        'source_unchanged': True,
        'items': items,
        'production_approved': False,
    }


def write_batch_custom_properties(
    sources: list[str | Path] | str | Path,
    out_dir: str | Path,
    properties: dict[str, str],
    *,
    sw_exe: str | Path | None = None,
    config_name: str = '',
    auto_drawing_prefix: str = '',
    auto_mass: bool = True,
    reuse_existing: bool = False,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """Copy models to fresh ``out_dir/models``, write CustomProperties, Save3, and reopen readback."""
    if not isinstance(properties, dict):
        raise ValueError('properties 必须是键值字典')
    for k in properties:
        if not isinstance(k, str) or not k.strip():
            raise ValueError(f'无效的属性键名：{k!r}')
    clean_props = {k.strip(): str(v) for k, v in properties.items()}
    if not clean_props and not str(auto_drawing_prefix or '').strip() and not auto_mass:
        raise ValueError('请至少提供一项待写入的自定义属性、图号前缀或自动重量计算')

    dest = Path(out_dir).expanduser().resolve()
    if dest.exists():
        raise FileExistsError(f'输出目录已存在，拒绝覆盖已有副本：{dest}')

    source_files = _resolve_model_sources(sources)
    if offline_fixture is None and not sw_exe:
        raise ValueError('实机写入自定义属性需要提供 --sw-exe')

    from job_checkpoint import clear_job_cancel, is_cancel_requested

    models_dir = dest / 'models'
    models_dir.mkdir(parents=True, exist_ok=False)
    clear_job_cancel(dest)

    copy_records: list[dict[str, Any]] = []
    used_names: set[str] = set()
    for orig in source_files:
        orig_sha = digest_file(orig)
        cand_name = orig.name
        if cand_name.casefold() in used_names:
            idx = 2
            while f'{orig.stem}_{idx}{orig.suffix}'.casefold() in used_names:
                idx += 1
            cand_name = f'{orig.stem}_{idx}{orig.suffix}'
        used_names.add(cand_name.casefold())
        copy_p = (models_dir / cand_name).resolve()
        shutil.copy2(orig, copy_p)
        copy_records.append({
            'name': orig.stem,
            'orig_path': orig,
            'orig_sha256': orig_sha,
            'copy_path': copy_p,
        })

    items_out: list[dict[str, Any]] = []
    popup_events: list[dict[str, Any]] = []
    cancelled = False

    if offline_fixture is not None:
        fx = (
            offline_fixture
            if isinstance(offline_fixture, dict)
            else json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        )
        mock_masses = fx.get('mass_by_name') or {}
        for idx, rec in enumerate(copy_records, start=1):
            if is_cancel_requested(dest):
                cancelled = True
                for rem in copy_records[idx - 1:]:
                    items_out.append({
                        'name': rem['name'],
                        'source_path': str(rem['orig_path']),
                        'source_sha256': rem['orig_sha256'],
                        'copy_path': str(rem['copy_path']),
                        'written': {},
                        'verified': False,
                        'status': 'not_run',
                        'error': '用户请求安全中止，已完成前序项并正常退出 SolidWorks',
                    })
                break
            eff = dict(clean_props)
            if str(auto_drawing_prefix or '').strip() and '图号' not in eff:
                eff['图号'] = f"{auto_drawing_prefix.strip()}{idx:02d}"
            if auto_mass and '重量' not in eff:
                m_val = mock_masses.get(rec['name'])
                if isinstance(m_val, (int, float)) and float(m_val) > 0:
                    eff['重量'] = f'{float(m_val):.3f} kg'
            sidecar = rec['copy_path'].with_suffix(rec['copy_path'].suffix + '.props.json')
            sidecar.write_text(json.dumps({'configuration': config_name, 'properties': eff}, ensure_ascii=False, indent=2), encoding='utf-8')
            readback = json.loads(sidecar.read_text(encoding='utf-8')).get('properties') or {}
            verified = all(readback.get(k) == str(v) for k, v in eff.items())
            if digest_file(rec['orig_path']) != rec['orig_sha256']:
                raise RuntimeError(f"原件哈希发生意外变化：{rec['orig_path']}")
            items_out.append({
                'name': rec['name'],
                'source_path': str(rec['orig_path']),
                'source_sha256': rec['orig_sha256'],
                'copy_path': str(rec['copy_path']),
                'copy_sha256': digest_file(rec['copy_path']),
                'written': eff,
                'readback': readback,
                'verified': verified,
                'error': '' if verified else '回读不一致',
            })
    else:
        import solidworks_generator as sw
        from sw_owned_launch import select_sw_session
        from sw_session import close_owned_document, is_com_server_disconnect, require_model_write, run_on_task_sta

        exe_path = Path(sw_exe).expanduser().resolve(strict=True)

        def _write_job() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            results: list[dict[str, Any]] = []
            popup_events: list[dict[str, Any]] = []
            with select_sw_session(exe_path, reuse_existing=reuse_existing) as binding:
                lease = require_model_write()
                module = sw.ensure_solidworks_typelib()
                app = sw._as_interface(module, binding.app, 'ISldWorks')
                lease.note_bound_application(binding.app)
                lease.note_bound_application(app)
                try:
                    app.Visible = True
                except Exception:
                    pass
                wd = getattr(binding, 'watchdog', None)

                for idx, rec in enumerate(copy_records, start=1):
                    if is_cancel_requested(dest):
                        for rem in copy_records[idx - 1:]:
                            results.append({
                                'name': rem['name'],
                                'source_path': str(rem['orig_path']),
                                'source_sha256': rem['orig_sha256'],
                                'copy_path': str(rem['copy_path']),
                                'written': {},
                                'verified': False,
                                'status': 'not_run',
                                'error': '用户请求安全中止，已完成前序项并正常退出 SolidWorks',
                            })
                        break
                    cp: Path = rec['copy_path']
                    if wd is not None:
                        wd.note_part_start(rec['name'])
                    doc_type = 2 if cp.suffix.casefold() == '.sldasm' else 1
                    title_w = ''
                    title_r = ''
                    eff: dict[str, str] = {}
                    try:
                        # Open copy RW silently (option=1 Silent)
                        op1 = app.OpenDoc6(str(cp), doc_type, 1, '', 0, 0)
                        raw1 = op1[0] if isinstance(op1, tuple) else op1
                        if raw1 is None:
                            raise RuntimeError(f'无法打开副本：{cp.name}')
                        m1 = sw._as_interface(module, raw1, 'IModelDoc2')
                        title_w = str(sw._com_read(m1, 'GetTitle'))
                        lease.note_owned_document(title_w, handle_id=id(raw1))
                        if config_name:
                            try:
                                m1.ShowConfiguration2(config_name)
                            except Exception:
                                pass

                        mgr = m1.Extension.CustomPropertyManager(config_name)
                        before_props = _read_props_from_mgr(mgr)
                        eff = dict(clean_props)
                        if str(auto_drawing_prefix or '').strip() and '图号' not in eff:
                            eff['图号'] = f"{auto_drawing_prefix.strip()}{idx:02d}"
                        if auto_mass and '重量' not in eff:
                            mass_kg = _read_model_mass_kg(m1, sw)
                            if mass_kg is not None:
                                eff['重量'] = f'{mass_kg:.3f} kg'

                        for pk, pv in eff.items():
                            _write_prop_to_mgr(mgr, pk, pv)

                        save_res = m1.Save3(1, 0, 0)
                        save_ok = save_res[0] if isinstance(save_res, tuple) else (save_res is not False)
                        if not save_ok:
                            raise RuntimeError(f'Save3 保存副本失败：{cp.name}')

                        close_owned_document(lease, app, title_w)
                        title_w = ''

                        # Reopen copy strictly for verified readback
                        op2 = app.OpenDoc6(str(cp), doc_type, 1, '', 0, 0)
                        raw2 = op2[0] if isinstance(op2, tuple) else op2
                        if raw2 is None:
                            raise RuntimeError(f'Save3 后重开副本失败：{cp.name}')
                        m2 = sw._as_interface(module, raw2, 'IModelDoc2')
                        title_r = str(sw._com_read(m2, 'GetTitle'))
                        lease.note_owned_document(title_r, handle_id=id(raw2))
                        if config_name:
                            try:
                                m2.ShowConfiguration2(config_name)
                            except Exception:
                                pass
                        after_props = _read_props_from_mgr(m2.Extension.CustomPropertyManager(config_name))
                        verified = all(after_props.get(k) == str(v) for k, v in eff.items())
                        close_owned_document(lease, app, title_r)
                        title_r = ''

                        if digest_file(rec['orig_path']) != rec['orig_sha256']:
                            raise RuntimeError(f"原件哈希发生变化：{rec['orig_path']}")
                        results.append({
                            'name': rec['name'],
                            'source_path': str(rec['orig_path']),
                            'source_sha256': rec['orig_sha256'],
                            'copy_path': str(cp),
                            'copy_sha256': digest_file(cp),
                            'before': before_props,
                            'written': eff,
                            'readback': after_props,
                            'verified': verified,
                            'error': '' if verified else '重开回读与写入属性不一致',
                        })
                    except Exception as exc:
                        if is_com_server_disconnect(exc):
                            raise
                        results.append({
                            'name': rec['name'],
                            'source_path': str(rec['orig_path']),
                            'source_sha256': rec['orig_sha256'],
                            'copy_path': str(cp),
                            'written': eff,
                            'verified': False,
                            'error': str(exc),
                        })
                    finally:
                        if wd is not None:
                            wd.note_part_done(rec['name'])
                        if title_w:
                            close_owned_document(lease, app, title_w)
                        if title_r:
                            close_owned_document(lease, app, title_r)
                        for ct in list(lease.owned_docs):
                            close_owned_document(lease, app, ct)
            popup_events = list(getattr(binding, 'popup_events', ()) or ())
            return results, popup_events

        items_out, popup_events = run_on_task_sta(_write_job, timeout=600, task_name='batch-custom-props-write')
        cancelled = any(row.get('status') == 'not_run' for row in items_out)

    all_sources_unchanged = all(digest_file(rec['orig_path']) == rec['orig_sha256'] for rec in copy_records)
    if not all_sources_unchanged:
        raise RuntimeError('检测到源文件哈希变化，已拒绝生成通过清单')

    passed_count = sum(1 for row in items_out if row.get('verified'))
    failed_count = len(items_out) - passed_count
    manifest = {
        'schema_version': 1,
        'kind': 'batch_custom_properties',
        'configuration': config_name,
        'source_unchanged': True,
        'cancelled': cancelled,
        'passed_count': passed_count,
        'failed_count': failed_count,
        'status': 'cancelled' if cancelled else ('review_required' if failed_count == 0 and passed_count > 0 else 'failed'),
        'items': items_out,
        'popup_events': popup_events,
        'production_approved': False,
    }
    (dest / 'batch_props_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


DEFAULT_REQUIRED_PROPERTY_ALIASES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ('图号', ('图号', '代号', '零件代号', '零件号', 'DrawingNo', 'PartNo', 'PartNumber')),
    ('名称', ('名称', '零件名称', '图名', 'Description', 'Title')),
    ('材质', ('材质', '材料', 'Material', 'SW-Material')),
    ('表面处理', ('表面处理', '表面', '处理', 'Finish', 'SurfaceFinish', 'Surface')),
    ('重量', ('重量', '单重', '质量', 'Weight', 'Mass')),
)


def audit_custom_property_completeness(
    items_or_report: dict[str, Any] | list[dict[str, Any]],
    *,
    required_aliases: tuple[tuple[str, tuple[str, ...]], ...] | None = None,
) -> dict[str, Any]:
    """Deterministically audit custom property completeness across parts/assemblies."""
    raw_items = (
        items_or_report.get('items')
        if isinstance(items_or_report, dict)
        else items_or_report
    ) or ()
    specs = required_aliases or DEFAULT_REQUIRED_PROPERTY_ALIASES
    missing_by_field: dict[str, int] = {canon: 0 for canon, _ in specs}
    audited_rows: list[dict[str, Any]] = []
    complete_count = 0

    for row in raw_items:
        if not isinstance(row, dict):
            continue
        props = row.get('readback') or row.get('properties') or row.get('written') or {}
        norm_map = {str(k).strip().casefold(): str(v).strip() for k, v in props.items() if str(k).strip()}
        resolved: dict[str, str] = {}
        missing_fields: list[str] = []
        for canon, aliases in specs:
            val = ''
            for alias in aliases:
                cand = norm_map.get(alias.casefold(), '')
                if cand and cand not in {'-', 'N/A', '未填', '待定'}:
                    val = cand
                    break
            resolved[canon] = val
            if not val:
                missing_fields.append(canon)
                missing_by_field[canon] = missing_by_field.get(canon, 0) + 1
        if not missing_fields:
            complete_count += 1
        audited_rows.append({
            'name': str(row.get('name') or Path(str(row.get('path') or row.get('source_path') or '')).stem),
            'path': str(row.get('copy_path') or row.get('path') or row.get('source_path') or ''),
            'resolved': resolved,
            'missing_fields': missing_fields,
            'status': 'complete' if not missing_fields else 'missing_fields',
        })

    total = len(audited_rows)
    incomplete_count = total - complete_count
    return {
        'schema_version': 1,
        'kind': 'custom_property_completeness_audit',
        'item_count': total,
        'complete_count': complete_count,
        'incomplete_count': incomplete_count,
        'missing_by_field': missing_by_field,
        'items': audited_rows,
        'status': 'ok' if total > 0 and incomplete_count == 0 else ('review_required' if total > 0 else 'empty'),
        'production_approved': False,
    }
