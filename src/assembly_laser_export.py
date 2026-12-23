# -*- coding: utf-8 -*-
"""整机装配体按板厚分组批量导出激光下料 DXF 与弯折参考（只读源模型，附审计与 Excel 汇总）。"""

from __future__ import annotations

import copy
import hashlib
import json
import math
from pathlib import Path
import re
import shutil
from typing import Any

from cad_checkpoint import digest_file
from excel_summary_export import export_excel_summary
from factory_craft_settings import load_craft_config, match_craft_bend_rule
from five_sheet_drawing import render_sheet_preview
from job_checkpoint import JobCheckpoint, clear_job_cancel, is_cancel_requested
from multibody_and_bend_support import (
    evaluate_part_bends,
    extract_sw_multibody_and_cutlist,
    normalize_multibody_cut_list,
    write_contour_dxf,
)
from sheet_cad_delivery import audit_cutting_dxf, export_native_flat
from sheetmetal_dfm_preflight import run_laser_pack_dfm_preflight
from sw_popup_watchdog import BatchRecyclePolicy, OwnedSwWatchdog

SHEET_METAL_MARKERS = {'SheetMetal', 'FlatPattern', 'SMBaseFlange'}
BEND_FEATURE_MARKERS = {'SM3dBend', 'SketchBend', 'SMEdgeFlange', 'EdgeFlange', 'OneBend', 'Hem', 'Jog'}


def format_thickness_tag(thickness_mm: float) -> str:
    """Format thickness cleanly for folder/filename grouping, e.g. 4.0 -> '4T', 2.5 -> '2.5T'."""
    val = float(thickness_mm)
    if val.is_integer():
        return f'{int(val)}T'
    return f'{round(val, 2):g}T'


def _safe_filename_stem(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*]+', '_', str(name or '').strip())
    return cleaned.strip(' .') or 'part'


def _render_filename(pattern: str, *, thickness_mm: float, name: str, qty: int) -> str:
    t_str = f'{int(thickness_mm)}' if float(thickness_mm).is_integer() else f'{round(float(thickness_mm), 2):g}'
    raw = str(pattern or '{thickness}T-{name}-x{qty}.dxf')
    filled = raw.format(
        thickness=t_str,
        name=_safe_filename_stem(name),
        qty=int(qty),
    )
    if not filled.lower().endswith('.dxf'):
        filled += '.dxf'
    return _safe_filename_stem(filled[:-4]) + '.dxf'


def _unique_path(folder: Path, filename: str) -> Path:
    cand = folder / filename
    if not cand.exists():
        return cand
    stem = cand.stem
    suffix = cand.suffix
    idx = 2
    while True:
        alt = folder / f'{stem}_{idx}{suffix}'
        if not alt.exists():
            return alt
        idx += 1


def _classify_non_sheet(name: str, material: str = '') -> str:
    nm = str(name or '')
    if '方管' in nm or '管' in nm and '滚筒' not in nm and '琨管' not in nm:
        return 'tube'
    if any(k in nm for k in ('滚筒', '琨管', '辊', 'roller', 'Roller')):
        return 'roller'
    if any(k in nm for k in ('脚杯', '地脚', '螺栓', '螺母', '垫片', '轴承', '标准件')):
        return 'purchased'
    return 'machined'


def _default_material_info(craft_cfg: dict[str, Any]) -> tuple[str, float]:
    mats = craft_cfg.get('materials') or ()
    picked = next((m for m in mats if m.get('default')), mats[0] if mats else None)
    if isinstance(picked, dict):
        return str(picked.get('name') or '碳钢板 (Q235B)'), float(picked.get('density_g_cm3') or 7.85)
    return '碳钢板 (Q235B)', 7.85


def _write_synthetic_flat_dxf(path: Path, length_mm: float, width_mm: float) -> None:
    import ezdxf
    doc = ezdxf.new('R2007')
    doc.units = 4
    msp = doc.modelspace()
    msp.add_lwpolyline(
        [(0.0, 0.0), (float(length_mm), 0.0), (float(length_mm), float(width_mm)), (0.0, float(width_mm))],
        close=True,
    )
    doc.saveas(str(path))


def _collect_from_sw2025(
    asm_path: Path,
    sw_exe: Path,
    dest: Path,
    *,
    craft_cfg: dict[str, Any],
    export_bend_ref: bool,
    render_preview: bool,
    reuse_existing: bool = False,
    checkpoint: JobCheckpoint | None = None,
    resume_mode: bool = False,
    retry_failed_only: bool = False,
    recycle_every: int = 25,
    max_memory_mb: float = 2800.0,
    auto_dismiss_benign_popups: bool = False,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    import pythoncom
    import win32com.client
    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, is_com_server_disconnect, require_model_write, run_on_task_sta

    before_asm_sha = digest_file(asm_path)
    prefs = craft_cfg.get('export_prefs') or {}
    group_by_thickness = bool(prefs.get('group_by_thickness', True))
    filename_pattern = str(prefs.get('filename_pattern') or '{thickness}T-{name}-x{qty}.dxf')
    default_mat_name, default_density = _default_material_info(craft_cfg)

    def _discover_leaf_parts() -> tuple[str, list[dict[str, Any]]]:
        with select_sw_session(sw_exe, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            try:
                app.Visible = True
            except Exception:
                pass

            opened = app.OpenDoc6(str(asm_path), 2, 1, '', 0, 0)
            raw_asm = opened[0] if isinstance(opened, tuple) else opened
            if raw_asm is None:
                raise RuntimeError(f'SolidWorks 无法只读打开总装：{asm_path}')
            asm_model = sw._as_interface(module, raw_asm, 'IModelDoc2')
            asm_doc = sw._as_interface(module, raw_asm, 'IAssemblyDoc')
            asm_title = str(sw._com_read(asm_model, 'GetTitle'))
            lease.note_owned_document(asm_title, handle_id=id(raw_asm))

            cfg_name = ''
            leaf_groups: dict[tuple[str, str], dict[str, Any]] = {}
            try:
                try:
                    cfg_mgr = sw._com_read(asm_model, 'ConfigurationManager')
                    act_cfg = sw._com_read(cfg_mgr, 'ActiveConfiguration')
                    cfg_name = str(sw._com_read(act_cfg, 'Name') or '')
                except Exception:
                    cfg_name = ''

                for raw_c in list(asm_doc.GetComponents(False) or ()):
                    comp = sw._as_interface(module, raw_c, 'IComponent2')
                    try:
                        if bool(comp.IsSuppressed()):
                            continue
                    except Exception:
                        continue
                    c_path_raw = str(sw._com_read(comp, 'GetPathName') or '').strip()
                    if not c_path_raw or c_path_raw.lower().endswith('.sldasm'):
                        continue
                    c_path = Path(c_path_raw).expanduser().resolve()
                    if not c_path.is_file() or c_path.suffix.casefold() != '.sldprt':
                        continue
                    try:
                        ref_cfg = str(sw._com_read(comp, 'ReferencedConfiguration') or '').strip()
                    except Exception:
                        ref_cfg = ''
                    key = (str(c_path).casefold(), ref_cfg.casefold())
                    rec = leaf_groups.get(key)
                    if rec is None:
                        leaf_groups[key] = {
                            'name': c_path.stem,
                            'path': c_path,
                            'configuration': ref_cfg,
                            'unit_qty': 0,
                            'before_sha256': digest_file(c_path),
                        }
                    leaf_groups[key]['unit_qty'] += 1
            finally:
                raw_c = None
                comp = None
                asm_doc = None
                asm_model = None
                raw_asm = None
                close_owned_document(lease, app, asm_title)
                for child_t in list(lease.owned_docs):
                    close_owned_document(lease, app, child_t)
            return cfg_name, sorted(leaf_groups.values(), key=lambda x: (x['name'], x['configuration']))

    cfg_name, sorted_recs = run_on_task_sta(_discover_leaf_parts, timeout=300, task_name='assembly-laser-discover')

    sheet_parts: list[dict[str, Any]] = []
    non_sheet_parts: list[dict[str, Any]] = []
    failed_parts: list[dict[str, Any]] = []
    weldment_cut_list: list[dict[str, Any]] = []
    pending_recs: list[dict[str, Any]] = []
    reused_count = 0

    for rec in sorted_recs:
        part_key = f"{rec['name']}::{rec['configuration'] or '默认'}"
        if checkpoint is not None and resume_mode:
            cached = checkpoint.can_skip_item(part_key, source_sha256=rec['before_sha256'])
            if cached is not None:
                row_data = cached.get('row')
                if isinstance(row_data, dict):
                    if cached.get('category') == 'non_sheet':
                        non_sheet_parts.append(row_data)
                    else:
                        sheet_parts.append(row_data)
                    reused_count += 1
                    continue
        pending_recs.append(rec)

    watchdog_events: list[dict[str, Any]] = []
    recycled_sessions = 0
    recycle_policy = BatchRecyclePolicy(max_parts_per_session=recycle_every, max_private_mb=max_memory_mb)

    def _run_chunk(chunk_start: int) -> int:
        with select_sw_session(sw_exe, reuse_existing=(reuse_existing and chunk_start == 0), watch_popups=False) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            try:
                app.Visible = True
            except Exception:
                pass
            owned_pid = getattr(getattr(binding, 'lifetime', None), 'pid', None)
            processed_here = 0
            idx = chunk_start
            with OwnedSwWatchdog(owned_pid, auto_dismiss_benign=auto_dismiss_benign_popups) as wd:
                while idx < len(pending_recs):
                    if is_cancel_requested(dest):
                        break
                    rec = pending_recs[idx]
                    idx += 1
                    processed_here += 1
                    p_path: Path = rec['path']
                    p_cfg: str = rec['configuration']
                    part_key = f"{rec['name']}::{p_cfg or '默认'}"
                    raw_part = None
                    model = None
                    part_doc = None
                    part_title = ''
                    features: list[Any] = []
                    definition = None
                    sm_data = None
                    mass_prop = None
                    wd.note_part_start(rec['name'])
                    try:
                        opened_p = app.OpenDoc6(str(p_path), 1, 1, p_cfg or '', 0, 0)
                        raw_part = opened_p[0] if isinstance(opened_p, tuple) else opened_p
                        if raw_part is None:
                            err_s = f'OpenDoc6 无法打开零件：{p_path.name}'
                            failed_parts.append({
                                'name': rec['name'],
                                'path': str(p_path),
                                'configuration': p_cfg,
                                'error': err_s,
                            })
                            if checkpoint is not None:
                                checkpoint.record_item(part_key, status='failed', source_sha256=rec['before_sha256'], error=err_s)
                            continue
                        model = sw._as_interface(module, raw_part, 'IModelDoc2')
                        part_doc = sw._as_interface(module, raw_part, 'IPartDoc')
                        part_title = str(sw._com_read(model, 'GetTitle'))
                        lease.note_owned_document(part_title, handle_id=id(raw_part))
                        if p_cfg:
                            try:
                                model.ShowConfiguration2(p_cfg)
                            except Exception:
                                pass
                        try:
                            app.ActivateDoc3(part_title, False, 0, 0)
                        except Exception:
                            pass

                        features = sw._features(model, module)
                        ftypes = [str(sw._com_read(f, 'GetTypeName2') or '') for f in features]
                        is_sheet_metal = bool(SHEET_METAL_MARKERS & set(ftypes))
                        extra_sw = extract_sw_multibody_and_cutlist(model, part_doc, features, ftypes, sw, module)
                        for w_row in extra_sw.get('weldment_cut_list') or ():
                            weldment_cut_list.append({
                                'parent_part': rec['name'],
                                'item_name': w_row['item_name'],
                                'profile_spec': w_row['profile_spec'],
                                'length_mm': w_row['length_mm'],
                                'angle1_deg': w_row['angle1_deg'],
                                'angle2_deg': w_row['angle2_deg'],
                                'unit_qty': int(w_row.get('quantity') or 1) * int(rec['unit_qty']),
                                'material': w_row.get('material') or '',
                                'mass_kg': None,
                                'category': 'weldment_member',
                                'source_sha256': rec['before_sha256'],
                            })

                        sw_mat = ''
                        try:
                            mat_res = part_doc.GetMaterialPropertyName2(p_cfg or '', '')
                            sw_mat = str(mat_res[0] if isinstance(mat_res, tuple) else mat_res or '').strip()
                        except Exception:
                            sw_mat = ''

                        volume_mm3 = None
                        mass_kg = None
                        try:
                            mass_prop = sw._com_read(model.Extension, 'CreateMassProperty')
                            if mass_prop is not None:
                                vol_raw = float(sw._com_read(mass_prop, 'Volume')) * 1e9
                                m_raw = float(sw._com_read(mass_prop, 'Mass'))
                                if math.isfinite(vol_raw) and vol_raw > 0:
                                    volume_mm3 = round(vol_raw, 2)
                                if math.isfinite(m_raw) and m_raw > 0:
                                    mass_kg = round(m_raw, 4)
                        except Exception:
                            pass

                        mat_display = sw_mat
                        if not sw_mat and volume_mm3 is not None and volume_mm3 > 0:
                            mass_kg = round((volume_mm3 / 1000.0) * default_density / 1000.0, 4)
                            mat_display = f'{default_mat_name} (按默认密度 {default_density:g} 估算)'

                        bounds_sorted = None
                        try:
                            box = part_doc.GetPartBox(True)
                            if box and len(box) == 6:
                                bounds_sorted = sorted(
                                    round(abs(float(box[i + 3]) - float(box[i])) * 1000.0, 2) for i in range(3)
                                )
                        except Exception:
                            bounds_sorted = None

                        if not is_sheet_metal:
                            ns_row = {
                                'name': rec['name'],
                                'path': str(p_path),
                                'source_sha256': rec['before_sha256'],
                                'configuration': p_cfg,
                                'category': _classify_non_sheet(rec['name'], mat_display),
                                'unit_qty': rec['unit_qty'],
                                'material': mat_display or '未指派材料',
                                'mass_kg': mass_kg,
                                'volume_mm3': volume_mm3,
                                'bounds_sorted_mm': bounds_sorted,
                                'feature_types': sorted(set(ftypes)),
                                'skip_reason': '非钣金件（无 SolidWorks SheetMetal/FlatPattern 特征）',
                            }
                            non_sheet_parts.append(ns_row)
                            if checkpoint is not None:
                                checkpoint.record_item(
                                    part_key,
                                    status='skipped',
                                    source_sha256=rec['before_sha256'],
                                    output_files=(),
                                    payload={'category': 'non_sheet', 'row': ns_row},
                                )
                            continue

                        thickness_mm = None
                        radius_mm = 1.0
                        for feat, ftype in zip(features, ftypes):
                            if ftype != 'SheetMetal':
                                continue
                            definition = feat.GetDefinition()
                            sm_data = sw._as_interface(module, definition, 'ISheetMetalFeatureData')
                            if sm_data.AccessSelections(model, None):
                                try:
                                    t_raw = float(sm_data.Thickness) * 1000.0
                                    r_raw = float(sm_data.BendRadius) * 1000.0
                                    if math.isfinite(t_raw) and t_raw > 0:
                                        thickness_mm = round(t_raw, 3)
                                    if math.isfinite(r_raw) and r_raw > 0:
                                        radius_mm = round(r_raw, 3)
                                finally:
                                    sm_data.ReleaseSelectionAccess()
                            break

                        if thickness_mm is None:
                            err_s = '含钣金特征但未能读取 ISheetMetalFeatureData 板厚'
                            failed_parts.append({
                                'name': rec['name'],
                                'path': str(p_path),
                                'configuration': p_cfg,
                                'error': err_s,
                            })
                            if checkpoint is not None:
                                checkpoint.record_item(part_key, status='failed', source_sha256=rec['before_sha256'], error=err_s)
                            continue

                        bend_count = sum(1 for ft in ftypes if ft in BEND_FEATURE_MARKERS)
                        t_tag = format_thickness_tag(thickness_mm)
                        sub_dir = dest / t_tag if group_by_thickness else dest / 'laser_dxf'
                        sub_dir.mkdir(parents=True, exist_ok=True)
                        dxf_name = _render_filename(
                            filename_pattern,
                            thickness_mm=thickness_mm,
                            name=rec['name'],
                            qty=rec['unit_qty'],
                        )
                        cut_path = _unique_path(sub_dir, dxf_name)

                        alignment = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [0.0] * 12)
                        empty_views = win32com.client.VARIANT(pythoncom.VT_EMPTY, None)
                        export_native_flat(
                            part_doc,
                            p_path,
                            cut_path,
                            purpose='cutting',
                            alignment=alignment,
                            empty_views=empty_views,
                        )
                        if not cut_path.is_file() or not cut_path.stat().st_size:
                            raise RuntimeError(f'ExportToDWG2 未生成有效切割 DXF：{cut_path.name}')

                        audit = audit_cutting_dxf(cut_path)
                        sz = sorted((audit.get('size_mm') or []), reverse=True)
                        flat_l = round(float(sz[0]), 2) if len(sz) == 2 else None
                        flat_w = round(float(sz[1]), 2) if len(sz) == 2 else None

                        out_files: list[Path] = [cut_path]
                        bend_ref_rel = None
                        bend_ref_sha = None
                        if export_bend_ref and bend_count > 0:
                            ref_path = _unique_path(sub_dir, f'{cut_path.stem}-折弯参考.dxf')
                            alignment2 = win32com.client.VARIANT(pythoncom.VT_ARRAY | pythoncom.VT_R8, [0.0] * 12)
                            empty_views2 = win32com.client.VARIANT(pythoncom.VT_EMPTY, None)
                            export_native_flat(
                                part_doc,
                                p_path,
                                ref_path,
                                purpose='bend_reference',
                                alignment=alignment2,
                                empty_views=empty_views2,
                            )
                            if ref_path.is_file() and ref_path.stat().st_size:
                                bend_ref_rel = ref_path.relative_to(dest).as_posix()
                                bend_ref_sha = digest_file(ref_path)
                                out_files.append(ref_path)

                        preview_rel = None
                        if render_preview:
                            prev_p = cut_path.with_name(f'{cut_path.stem}_preview.png')
                            if render_sheet_preview(cut_path, prev_p):
                                preview_rel = prev_p.relative_to(dest).as_posix()
                                out_files.append(prev_p)

                        raw_angles = extra_sw.get('bend_angles') or ([90.0] * bend_count)
                        bend_eval = evaluate_part_bends(thickness_mm, radius_mm, raw_angles, craft_cfg=craft_cfg) if raw_angles else None
                        rule_match = match_craft_bend_rule(thickness_mm, radius_mm, 90.0, cfg=craft_cfg)
                        if bend_eval and bend_eval['has_non_90_bends'] and not bend_eval['all_bends_confirmed']:
                            rule_match = {
                                'matched': False,
                                'confirmed': False,
                                'status': 'pending_confirmation',
                                'label': f"含非90°折弯 {bend_eval['angles_summary']} (待确认)",
                            }
                        row_payload = {
                            'name': rec['name'],
                            'path': str(p_path),
                            'source_sha256': rec['before_sha256'],
                            'configuration': p_cfg,
                            'thickness_mm': thickness_mm,
                            'thickness_tag': t_tag,
                            'radius_mm': radius_mm,
                            'bend_count': bend_count,
                            'bend_angles_deg': bend_eval['angles_deg'] if bend_eval else [],
                            'bend_evaluation': bend_eval,
                            'is_multibody_sheet': bool(extra_sw.get('is_multibody_sheet')),
                            'unit_qty': rec['unit_qty'],
                            'material': mat_display or '未指派材料',
                            'mass_kg': mass_kg,
                            'volume_mm3': volume_mm3,
                            'flat_length_mm': flat_l,
                            'flat_width_mm': flat_w,
                            'dxf_path': str(cut_path),
                            'dxf_relpath': cut_path.relative_to(dest).as_posix(),
                            'dxf_sha256': digest_file(cut_path),
                            'bend_reference_relpath': bend_ref_rel,
                            'bend_reference_sha256': bend_ref_sha,
                            'preview_relpath': preview_rel,
                            'audit': audit,
                            'bend_rule': rule_match,
                        }
                        sheet_parts.append(row_payload)
                        if checkpoint is not None:
                            checkpoint.record_item(
                                part_key,
                                status='done',
                                source_sha256=rec['before_sha256'],
                                output_files=out_files,
                                payload={'category': 'sheet', 'row': row_payload},
                            )
                    except Exception as exc:
                        if is_com_server_disconnect(exc):
                            if checkpoint is not None:
                                checkpoint.record_item(part_key, status='failed', source_sha256=rec['before_sha256'], error=str(exc))
                            raise
                        failed_parts.append({
                            'name': rec['name'],
                            'path': str(p_path),
                            'configuration': p_cfg,
                            'error': str(exc),
                        })
                        if checkpoint is not None:
                            checkpoint.record_item(part_key, status='failed', source_sha256=rec['before_sha256'], error=str(exc))
                    finally:
                        wd.note_part_done(rec['name'])
                        mass_prop = None
                        sm_data = None
                        definition = None
                        features = []
                        part_doc = None
                        model = None
                        raw_part = None
                        if part_title:
                            close_owned_document(lease, app, part_title)
                        for child_t in list(lease.owned_docs):
                            close_owned_document(lease, app, child_t)
                        after_p_sha = digest_file(p_path)
                        if after_p_sha != rec['before_sha256']:
                            raise RuntimeError(f'零件原件在只读导出后发生哈希变化：{p_path}')
                    if idx < len(pending_recs):
                        should_rec, rec_reason = recycle_policy.should_recycle(processed_here, owned_pid)
                        if should_rec:
                            watchdog_events.append({'kind': 'session_recycle', 'reason': rec_reason, 'processed_in_chunk': processed_here})
                            break
                watchdog_events.extend(wd.events)
            return idx

    cursor = 0
    cancelled = False
    while cursor < len(pending_recs):
        if is_cancel_requested(dest):
            cancelled = True
            break
        next_cursor = run_on_task_sta(lambda c=cursor: _run_chunk(c), timeout=600, task_name=f'assembly-laser-chunk-{cursor}')
        if is_cancel_requested(dest):
            cursor = max(cursor, next_cursor)
            cancelled = True
            break
        if next_cursor <= cursor:
            break
        cursor = next_cursor
        if cursor < len(pending_recs):
            recycled_sessions += 1

    after_asm_sha = digest_file(asm_path)
    if after_asm_sha != before_asm_sha:
        raise RuntimeError(f'装配体原件在导出期间发生哈希变化：{asm_path}')
    return cfg_name, sheet_parts, non_sheet_parts, failed_parts, {
        'reused_parts_count': reused_count,
        'recycled_sessions_count': recycled_sessions,
        'watchdog_events': watchdog_events,
        'weldment_cut_list': weldment_cut_list,
        'cancelled': cancelled,
        'not_run_parts_count': max(0, len(pending_recs) - cursor) if cancelled else 0,
    }


def _collect_from_fixture(
    fixture: dict[str, Any],
    dest: Path,
    *,
    craft_cfg: dict[str, Any],
    export_bend_ref: bool,
    render_preview: bool,
    checkpoint: JobCheckpoint | None = None,
    resume_mode: bool = False,
    retry_failed_only: bool = False,
) -> tuple[str, list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    prefs = craft_cfg.get('export_prefs') or {}
    group_by_thickness = bool(prefs.get('group_by_thickness', True))
    filename_pattern = str(prefs.get('filename_pattern') or '{thickness}T-{name}-x{qty}.dxf')
    default_mat_name, default_density = _default_material_info(craft_cfg)

    sheet_parts: list[dict[str, Any]] = []
    non_sheet_parts: list[dict[str, Any]] = []
    failed_parts: list[dict[str, Any]] = list(fixture.get('failed_parts') or ())
    weldment_cut_list: list[dict[str, Any]] = []
    for raw_w in fixture.get('weldment_cut_list') or ():
        if not isinstance(raw_w, dict):
            continue
        weldment_cut_list.append({
            'parent_part': str(raw_w.get('parent_part') or '总装焊件'),
            'item_name': str(raw_w.get('item_name') or '焊件型材'),
            'profile_spec': str(raw_w.get('profile_spec') or raw_w.get('description') or '型材'),
            'length_mm': round(float(raw_w.get('length_mm') or 0.0), 2),
            'angle1_deg': round(float(raw_w.get('angle1_deg', 90.0)), 1),
            'angle2_deg': round(float(raw_w.get('angle2_deg', 90.0)), 1),
            'unit_qty': int(raw_w.get('unit_qty') or raw_w.get('quantity') or 1),
            'material': str(raw_w.get('material') or default_mat_name),
            'mass_kg': raw_w.get('mass_kg'),
            'category': 'weldment_member',
            'source_sha256': '',
        })
    reused_count = 0
    cancelled = False
    not_run_parts_count = 0
    raw_parts = [r for r in (fixture.get('parts') or ()) if isinstance(r, dict)]

    for pos, rec in enumerate(raw_parts):
        if is_cancel_requested(dest):
            cancelled = True
            not_run_parts_count = len(raw_parts) - pos
            break
        name = str(rec.get('name') or 'part').strip()
        cfg_label = str(rec.get('configuration') or '默认')
        part_key = f'{name}::{cfg_label}'
        src_sha = str(rec.get('source_sha256') or '')

        sim_err = str(rec.get('simulate_error') or '').strip()
        if sim_err:
            if checkpoint is not None and resume_mode:
                cached_sim = checkpoint.can_skip_item(part_key, source_sha256=src_sha)
                if cached_sim is not None and isinstance(cached_sim.get('row'), dict):
                    sheet_parts.append(cached_sim['row'])
                    reused_count += 1
                    continue
            failed_parts.append({
                'name': name,
                'path': str(rec.get('path') or ''),
                'configuration': cfg_label,
                'error': sim_err,
            })
            if checkpoint is not None:
                checkpoint.record_item(part_key, status='failed', source_sha256=src_sha, error=sim_err)
            continue

        norm = normalize_multibody_cut_list(rec, default_material=default_mat_name, default_density=default_density)
        weldment_cut_list.extend(norm['weldment_cut_list'])

        if not norm['sheet_bodies']:
            if checkpoint is not None and resume_mode:
                cached = checkpoint.can_skip_item(part_key, source_sha256=src_sha)
                if cached is not None and isinstance(cached.get('row'), dict):
                    non_sheet_parts.append(cached['row'])
                    reused_count += 1
                    continue
            qty = int(rec.get('unit_qty') or 1)
            mat = str(rec.get('material') or default_mat_name)
            ns_row = {
                'name': name,
                'path': str(rec.get('path') or ''),
                'source_sha256': src_sha,
                'configuration': cfg_label,
                'category': str(rec.get('category') or _classify_non_sheet(name, mat)),
                'unit_qty': qty,
                'material': mat,
                'mass_kg': rec.get('mass_kg'),
                'bounds_sorted_mm': rec.get('bounds_sorted_mm'),
                'skip_reason': '非钣金件（无 SolidWorks SheetMetal/FlatPattern 特征）',
            }
            non_sheet_parts.append(ns_row)
            if checkpoint is not None:
                checkpoint.record_item(
                    part_key,
                    status='skipped',
                    source_sha256=src_sha,
                    output_files=(),
                    payload={'category': 'non_sheet', 'row': ns_row},
                )
            continue

        for body_rec in norm['sheet_bodies']:
            exp_name = str(body_rec.get('export_name') or name).strip()
            body_key = f'{exp_name}::{cfg_label}'
            body_sha = str(body_rec.get('source_sha256') or src_sha)
            if checkpoint is not None and resume_mode:
                cached = checkpoint.can_skip_item(body_key, source_sha256=body_sha)
                if cached is not None and isinstance(cached.get('row'), dict):
                    sheet_parts.append(cached['row'])
                    reused_count += 1
                    continue

            qty = int(body_rec.get('unit_qty') or 1)
            mat = str(body_rec.get('material') or default_mat_name)
            mass_kg = body_rec.get('mass_kg')
            t_mm = float(body_rec.get('thickness_mm') or 4.0)
            r_mm = float(body_rec.get('radius_mm') or 1.0)
            angle_deg = float(body_rec.get('angle_degrees') or 90.0)
            fl = float(body_rec.get('flat_length_mm') or 200.0)
            fw = float(body_rec.get('flat_width_mm') or 100.0)
            explicit_angles = body_rec.get('bend_angles_deg')
            bend_count = int(body_rec.get('bend_count') if body_rec.get('bend_count') is not None else len(explicit_angles or ()))
            bend_angles_list = list(explicit_angles) if explicit_angles is not None else ([angle_deg] * bend_count if bend_count > 0 else [])

            contour_kind = str(body_rec.get('contour_kind') or 'rect')
            contour_points = body_rec.get('contour_points')
            notch_l = body_rec.get('notch_length_mm')
            notch_w = body_rec.get('notch_width_mm')
            holes = body_rec.get('holes')
            bend_lines = body_rec.get('bend_lines')
            corner_fillet = float(body_rec.get('corner_fillet_mm') or 0.0)

            t_tag = format_thickness_tag(t_mm)
            sub_dir = dest / t_tag if group_by_thickness else dest / 'laser_dxf'
            sub_dir.mkdir(parents=True, exist_ok=True)
            dxf_name = _render_filename(filename_pattern, thickness_mm=t_mm, name=exp_name, qty=qty)
            cut_path = _unique_path(sub_dir, dxf_name)
            contour_info = write_contour_dxf(
                cut_path,
                contour_kind=contour_kind,
                flat_length_mm=fl,
                flat_width_mm=fw,
                contour_points=contour_points,
                notch_length_mm=notch_l,
                notch_width_mm=notch_w,
                holes=holes,
                bend_lines=bend_lines,
                corner_fillet_mm=corner_fillet,
                include_bend_lines=False,
            )
            audit = audit_cutting_dxf(cut_path)

            if mass_kg is None:
                mass_kg = round((float(contour_info['net_area_mm2']) * t_mm / 1000.0) * default_density / 1000.0, 4)

            out_files: list[Path] = [cut_path]
            bend_ref_rel = None
            bend_ref_sha = None
            if export_bend_ref and (bend_count > 0 or bend_angles_list or bend_lines):
                ref_path = _unique_path(sub_dir, f'{cut_path.stem}-折弯参考.dxf')
                write_contour_dxf(
                    ref_path,
                    contour_kind=contour_kind,
                    flat_length_mm=fl,
                    flat_width_mm=fw,
                    contour_points=contour_points,
                    notch_length_mm=notch_l,
                    notch_width_mm=notch_w,
                    holes=holes,
                    bend_lines=bend_lines,
                    corner_fillet_mm=corner_fillet,
                    include_bend_lines=True,
                )
                bend_ref_rel = ref_path.relative_to(dest).as_posix()
                bend_ref_sha = digest_file(ref_path)
                out_files.append(ref_path)

            preview_rel = None
            if render_preview:
                prev_p = cut_path.with_name(f'{cut_path.stem}_preview.png')
                if render_sheet_preview(cut_path, prev_p):
                    preview_rel = prev_p.relative_to(dest).as_posix()
                    out_files.append(prev_p)

            bend_eval = evaluate_part_bends(t_mm, r_mm, bend_angles_list, craft_cfg=craft_cfg) if bend_angles_list else None
            rule_match = match_craft_bend_rule(t_mm, r_mm, angle_deg, cfg=craft_cfg)
            if bend_eval and bend_eval['has_non_90_bends'] and not bend_eval['all_bends_confirmed']:
                rule_match = {
                    'matched': False,
                    'confirmed': False,
                    'status': 'pending_confirmation',
                    'label': f"含非90°折弯 {bend_eval['angles_summary']} (待确认)",
                }

            row_payload = {
                'name': exp_name,
                'parent_name': str(body_rec.get('parent_name') or exp_name),
                'body_name': str(body_rec.get('body_name') or ''),
                'path': str(body_rec.get('path') or ''),
                'source_sha256': body_sha,
                'configuration': cfg_label,
                'thickness_mm': t_mm,
                'thickness_tag': t_tag,
                'radius_mm': r_mm,
                'bend_count': bend_count,
                'bend_angles_deg': bend_eval['angles_deg'] if bend_eval else [],
                'bend_evaluation': bend_eval,
                'contour_kind': contour_info['contour_kind'],
                'net_area_mm2': contour_info['net_area_mm2'],
                'unit_qty': qty,
                'material': mat,
                'mass_kg': mass_kg,
                'flat_length_mm': fl,
                'flat_width_mm': fw,
                'dxf_path': str(cut_path),
                'dxf_relpath': cut_path.relative_to(dest).as_posix(),
                'dxf_sha256': digest_file(cut_path),
                'bend_reference_relpath': bend_ref_rel,
                'bend_reference_sha256': bend_ref_sha,
                'preview_relpath': preview_rel,
                'audit': audit,
                'bend_rule': rule_match,
            }
            sheet_parts.append(row_payload)
            if checkpoint is not None:
                checkpoint.record_item(
                    body_key,
                    status='done',
                    source_sha256=body_sha,
                    output_files=out_files,
                    payload={'category': 'sheet', 'row': row_payload},
                )

    return str(fixture.get('configuration') or '默认'), sheet_parts, non_sheet_parts, failed_parts, {
        'reused_parts_count': reused_count,
        'recycled_sessions_count': 0,
        'watchdog_events': [],
        'weldment_cut_list': weldment_cut_list,
        'cancelled': cancelled,
        'not_run_parts_count': not_run_parts_count,
    }


def export_assembly_laser_dxfs(
    asm_path: str | Path | None,
    out_dir: str | Path,
    *,
    sw_exe: str | Path | None = None,
    sets_qty: int = 1,
    order: str = '',
    revision: str = '',
    export_bend_ref: bool | None = None,
    generate_excel: bool = True,
    render_preview: bool = True,
    reuse_existing: bool = False,
    craft_cfg: dict[str, Any] | None = None,
    offline_fixture: dict[str, Any] | str | Path | None = None,
    resume: bool = False,
    retry_failed_only: bool = False,
    recycle_every: int = 25,
    max_memory_mb: float = 2800.0,
    auto_dismiss_benign_popups: bool = False,
    run_dfm_preflight: bool = True,
) -> dict[str, Any]:
    """Export thickness-grouped sheet-metal flat-pattern laser DXFs across a whole assembly."""
    if isinstance(sets_qty, bool) or not isinstance(sets_qty, int) or sets_qty < 1:
        raise ValueError('sets_qty 必须是 >= 1 的正整数')

    dest = Path(out_dir).expanduser().resolve()
    resume_mode = bool(resume or retry_failed_only)
    if dest.exists() and not resume_mode:
        raise FileExistsError(f'输出目录已存在，拒绝覆盖：{dest}')

    cfg = copy.deepcopy(craft_cfg) if isinstance(craft_cfg, dict) else load_craft_config()
    prefs = cfg.get('export_prefs') or {}
    use_bend_ref = bool(prefs.get('export_bend_reference', True)) if export_bend_ref is None else bool(export_bend_ref)
    group_by_thickness = bool(prefs.get('group_by_thickness', True))

    fp_payload = json.dumps(
        {
            'kind': 'assembly_laser_export',
            'asm_name': Path(asm_path).name if asm_path else '',
            'sets_qty': sets_qty,
            'order': str(order or '').strip(),
            'revision': str(revision or '').strip(),
            'group_by_thickness': group_by_thickness,
            'export_bend_ref': use_bend_ref,
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    job_fp = hashlib.sha256(fp_payload.encode('utf-8')).hexdigest()

    if resume_mode and dest.exists():
        checkpoint = JobCheckpoint.load(dest, expected_kind='assembly_laser_export', expected_fingerprint=job_fp)
    else:
        dest.mkdir(parents=True, exist_ok=True)
        checkpoint = JobCheckpoint(
            dest,
            kind='assembly_laser_export',
            job_fingerprint=job_fp,
            metadata={
                'asm_path': str(Path(asm_path).expanduser().resolve()) if asm_path else '',
                'order': str(order or '').strip(),
                'revision': str(revision or '').strip(),
                'sets_qty': sets_qty,
                'offline': offline_fixture is not None,
            },
        )
        checkpoint.save()
    clear_job_cancel(dest)

    if offline_fixture is not None:
        if isinstance(offline_fixture, dict):
            fx = offline_fixture
        else:
            fx = json.loads(Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig'))
        asm_str = str(fx.get('assembly_path') or (Path(asm_path).expanduser().resolve() if asm_path else ''))
        asm_sha = str(fx.get('assembly_sha256') or '')
        cfg_name, sheet_parts, non_sheet_parts, failed_parts, stability = _collect_from_fixture(
            fx,
            dest,
            craft_cfg=cfg,
            export_bend_ref=use_bend_ref,
            render_preview=render_preview,
            checkpoint=checkpoint,
            resume_mode=resume_mode,
            retry_failed_only=bool(retry_failed_only),
        )
    else:
        if not asm_path or not sw_exe:
            raise ValueError('实机整机导出激光 DXF 需要提供 --asm 和 --sw-exe')
        asm_resolved = Path(asm_path).expanduser().resolve(strict=True)
        exe_resolved = Path(sw_exe).expanduser().resolve(strict=True)
        if asm_resolved.suffix.casefold() != '.sldasm':
            raise ValueError(f'需要总装 .SLDASM 文件：{asm_resolved}')
        asm_str = str(asm_resolved)
        asm_sha = digest_file(asm_resolved)
        cfg_name, sheet_parts, non_sheet_parts, failed_parts, stability = _collect_from_sw2025(
            asm_resolved,
            exe_resolved,
            dest,
            craft_cfg=cfg,
            export_bend_ref=use_bend_ref,
            render_preview=render_preview,
            reuse_existing=reuse_existing,
            checkpoint=checkpoint,
            resume_mode=resume_mode,
            retry_failed_only=bool(retry_failed_only),
            recycle_every=recycle_every,
            max_memory_mb=max_memory_mb,
            auto_dismiss_benign_popups=auto_dismiss_benign_popups,
        )

    thickness_groups: dict[str, dict[str, Any]] = {}
    for row in sheet_parts:
        t_tag = row['thickness_tag']
        grp = thickness_groups.setdefault(t_tag, {
            'thickness_mm': row['thickness_mm'],
            'part_count': 0,
            'total_pcs': 0,
            'files': [],
        })
        grp['part_count'] += 1
        grp['total_pcs'] += int(row['unit_qty']) * sets_qty
        grp['files'].append(row['dxf_relpath'])

    is_cancelled = bool(stability.get('cancelled'))
    manifest: dict[str, Any] = {
        'schema_version': 1,
        'kind': 'assembly_laser_export',
        'order': str(order or '').strip(),
        'revision': str(revision or '').strip(),
        'sets_qty': sets_qty,
        'assembly_path': asm_str,
        'assembly_sha256': asm_sha,
        'configuration': cfg_name,
        'source_unchanged': True,
        'cancelled': is_cancelled,
        'status': 'cancelled' if is_cancelled else ('failed' if (failed_parts or not sheet_parts) else 'review_required'),
        'thickness_groups': thickness_groups,
        'sheet_parts': sheet_parts,
        'non_sheet_parts': non_sheet_parts,
        'weldment_cut_list': list(stability.get('weldment_cut_list') or ()),
        'failed_parts': failed_parts,
        'excel_summary': None,
        'dfm_preflight': None,
        'stability': {
            'resumed': bool(resume_mode),
            'retry_failed_only': bool(retry_failed_only),
            'reused_parts_count': int(stability.get('reused_parts_count') or 0),
            'recycled_sessions_count': int(stability.get('recycled_sessions_count') or 0),
            'not_run_parts_count': int(stability.get('not_run_parts_count') or 0),
            'watchdog_events': list(stability.get('watchdog_events') or ()),
            'checkpoint_path': str(checkpoint.path),
        },
        'production_approved': False,
    }

    if generate_excel and not is_cancelled:
        if resume_mode:
            old_xlsx = dest / '采购与下料汇总.xlsx'
            if old_xlsx.is_file():
                old_xlsx.unlink()
            old_csv_dir = dest / '采购与下料汇总_csv'
            if old_csv_dir.is_dir():
                shutil.rmtree(old_csv_dir)
        manifest['excel_summary'] = export_excel_summary(
            dest / '采购与下料汇总.xlsx',
            laser_manifest=manifest,
            sets_qty=sets_qty,
            order=manifest['order'],
            revision=manifest['revision'],
            craft_cfg=cfg,
        )

    manifest_path = dest / 'laser_export_manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    if run_dfm_preflight and sheet_parts and not is_cancelled:
        dfm_rep = run_laser_pack_dfm_preflight(
            dest,
            craft_cfg=cfg,
            write_report=True,
            report_out_path=dest / 'dfm_preflight_report.json',
        )
        manifest['dfm_preflight'] = {
            'parts_checked': dfm_rep['parts_checked'],
            'error_count': dfm_rep['error_count'],
            'warning_count': dfm_rep['warning_count'],
            'passed_preflight': dfm_rep['passed_preflight'],
            'report_path': dfm_rep.get('report_path', ''),
        }
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest
