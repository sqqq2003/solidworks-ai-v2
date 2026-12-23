# -*- coding: utf-8 -*-
"""标准库零依赖 Stdio MCP Server（JSON-RPC 2.0，兼容换行 JSON 与 Content-Length 帧）。"""

from __future__ import annotations

import contextlib
import json
import os
from pathlib import Path
import sys
from typing import Any, BinaryIO, Callable, Sequence

PROTOCOL_VERSION = '2024-11-05'
SERVER_INFO = {'name': 'solidworks-ai-v2', 'version': '0.12.0'}


def _json_text(payload: Any) -> str:
    return json.dumps(payload, ensure_ascii=False, indent=2, default=str)


def _call_live_isolated(module_name: str, func_name: str, fn: Any, kwargs: dict[str, Any]) -> Any:
    """Route live SolidWorks COM calls through a fresh subprocess unless mocked in tests."""
    if hasattr(fn, 'assert_called'):
        return fn(**kwargs)
    from full_delivery_pipeline import run_isolated_sw_call

    return run_isolated_sw_call(module_name, func_name, kwargs)


def _tool_sw_doctor(args: dict[str, Any]) -> dict[str, Any]:
    from five_sheet_drawing import detect_default_template_dir
    from project_workbench import discover_installed_solidworks, doctor

    tpl = detect_default_template_dir()
    return {
        **doctor(),
        'discovered_solidworks': discover_installed_solidworks(),
        'default_template_dir': str(tpl) if tpl is not None else '',
        'production_approved': False,
    }


def _tool_craft_get_config(args: dict[str, Any]) -> dict[str, Any]:
    from factory_craft_settings import load_craft_config, match_craft_bend_rule

    cfg = load_craft_config()
    out: dict[str, Any] = {'config': cfg, 'production_approved': False}
    if args.get('thickness_mm') is not None:
        out['bend_rule_match'] = match_craft_bend_rule(
            float(args['thickness_mm']),
            float(args.get('radius_mm', 1.0)),
            float(args.get('angle_degrees', 90.0)),
            cfg=cfg,
        )
    return out


def _tool_generate_five_sheets(args: dict[str, Any]) -> dict[str, Any]:
    from five_sheet_drawing import generate_five_sheets

    out_dir = args.get('out_dir')
    if not out_dir:
        raise ValueError('generate_five_sheets 需要 out_dir')
    asm_path = args.get('asm_path')
    offline = bool(args.get('offline', asm_path is None))
    kwargs = {
        'out_dir': out_dir,
        'asm_path': asm_path,
        'sw_exe': args.get('sw_exe'),
        'template_dir': args.get('template_dir'),
        'machine_name': args.get('machine_name'),
        'product_title': args.get('product_title'),
        'title_block_name': args.get('title_block_name'),
        'thickness_mm': args.get('thickness_mm'),
        'order': str(args.get('order') or ''),
        'revision': str(args.get('revision') or ''),
        'offline': offline,
        'render_preview': bool(args.get('render_preview', True)),
        'laser_manifest': args.get('laser_manifest'),
        'live_banjin': bool(args.get('live_banjin', False)),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'machine_pack': args.get('machine_pack'),
    }
    if not offline:
        return _call_live_isolated('five_sheet_drawing', 'generate_five_sheets', generate_five_sheets, kwargs)
    return generate_five_sheets(**kwargs)


def _tool_export_laser(args: dict[str, Any]) -> dict[str, Any]:
    from assembly_laser_export import export_assembly_laser_dxfs

    out_dir = args.get('out_dir')
    if not out_dir:
        raise ValueError('export_assembly_laser_dxfs 需要 out_dir')
    kwargs = {
        'asm_path': args.get('asm_path'),
        'out_dir': out_dir,
        'sw_exe': args.get('sw_exe'),
        'sets_qty': int(args.get('sets_qty', 1)),
        'order': str(args.get('order') or ''),
        'revision': str(args.get('revision') or ''),
        'export_bend_ref': args.get('export_bend_ref'),
        'generate_excel': bool(args.get('generate_excel', True)),
        'render_preview': bool(args.get('render_preview', True)),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('assembly_laser_export', 'export_assembly_laser_dxfs', export_assembly_laser_dxfs, kwargs)
    return export_assembly_laser_dxfs(**kwargs)


def _tool_export_excel(args: dict[str, Any]) -> dict[str, Any]:
    from excel_summary_export import export_excel_summary

    output_path = args.get('output_path')
    if not output_path:
        raise ValueError('export_excel_summary 需要 output_path')
    return export_excel_summary(
        output_path,
        five_sheets_manifest=args.get('five_sheets_manifest'),
        laser_manifest=args.get('laser_manifest'),
        sets_qty=int(args.get('sets_qty', 1)),
        order=str(args.get('order') or ''),
        revision=str(args.get('revision') or ''),
        include_cost_sheet=bool(args.get('include_cost_sheet', False)),
        include_bar_cutting_sheet=bool(args.get('include_bar_cutting_sheet', False)),
        include_quote_sheet=bool(args.get('include_quote_sheet', False)),
    )


def _tool_batch_props(args: dict[str, Any]) -> dict[str, Any]:
    from batch_custom_properties import read_assembly_properties, write_batch_custom_properties

    mode = str(args.get('mode') or '').strip().lower()
    if mode == 'read':
        kwargs = {
            'asm_path': args.get('source'),
            'sw_exe': args.get('sw_exe'),
            'config_name': str(args.get('config_name') or ''),
            'reuse_existing': bool(args.get('reuse_existing', False)),
            'offline_fixture': args.get('offline_fixture'),
        }
        if args.get('offline_fixture') is None:
            return _call_live_isolated('batch_custom_properties', 'read_assembly_properties', read_assembly_properties, kwargs)
        return read_assembly_properties(**kwargs)
    if mode == 'write':
        sources = args.get('sources') or args.get('source')
        out_dir = args.get('out_dir')
        props = args.get('properties') if isinstance(args.get('properties'), dict) else {}
        if not sources or not out_dir:
            raise ValueError('batch_custom_properties write 模式需要 sources 与 out_dir')
        kwargs = {
            'sources': sources,
            'out_dir': out_dir,
            'properties': props,
            'sw_exe': args.get('sw_exe'),
            'config_name': str(args.get('config_name') or ''),
            'auto_drawing_prefix': str(args.get('auto_drawing_prefix') or ''),
            'auto_mass': bool(args.get('auto_mass', True)),
            'reuse_existing': bool(args.get('reuse_existing', False)),
            'offline_fixture': args.get('offline_fixture'),
        }
        if args.get('offline_fixture') is None:
            return _call_live_isolated('batch_custom_properties', 'write_batch_custom_properties', write_batch_custom_properties, kwargs)
        return write_batch_custom_properties(**kwargs)
    raise ValueError("batch_custom_properties mode 必须是 'read' 或 'write'")


def _tool_audit_visual(args: dict[str, Any]) -> dict[str, Any]:
    from drawing_visual_review import audit_pack_visual_auto

    pack_dir = args.get('pack_dir')
    if not pack_dir:
        raise ValueError('audit_drawing_visual 需要 pack_dir')
    return audit_pack_visual_auto(
        pack_dir,
        kind=str(args.get('kind') or 'auto'),
        write_report=bool(args.get('write_report', True)),
    )


def _tool_build_workshop_pkg(args: dict[str, Any]) -> dict[str, Any]:
    from workshop_delivery import build_workshop_package
    from workshop_manifest import collect_workshop_manifest, scan_workshop_source

    for req in ('source_root', 'order', 'revision', 'destination'):
        if not str(args.get(req) or '').strip():
            raise ValueError(f'build_workshop_package 缺少必填参数：{req}')
    scanned = scan_workshop_source(args['source_root'])
    manifest = collect_workshop_manifest(
        scanned['source_root'],
        order=str(args['order']),
        revision=str(args['revision']),
        reports=scanned['reports'],
        cut_lists=scanned['cut_lists'],
    )
    return build_workshop_package(manifest, scanned['source_root'], args['destination'])


def _tool_run_full_delivery(args: dict[str, Any]) -> dict[str, Any]:
    from full_delivery_pipeline import run_full_delivery_pipeline

    out_dir = args.get('out_dir')
    if not out_dir:
        raise ValueError('run_full_delivery 需要 out_dir')
    asm_path = args.get('asm_path')
    offline = bool(args.get('offline', asm_path is None))
    return run_full_delivery_pipeline(
        out_dir,
        asm_path=asm_path,
        sw_exe=args.get('sw_exe'),
        template_dir=args.get('template_dir'),
        machine_name=args.get('machine_name'),
        thickness_mm=args.get('thickness_mm'),
        order=str(args.get('order') or 'ORD-AUTO'),
        revision=str(args.get('revision') or 'R01'),
        sets_qty=int(args.get('sets_qty', 1)),
        offline=offline,
        offline_laser_fixture=args.get('offline_laser_fixture'),
        reuse_existing=bool(args.get('reuse_existing', False)),
        render_preview=bool(args.get('render_preview', True)),
        machine_pack=args.get('machine_pack'),
        include_cost_sheet=bool(args.get('include_cost_sheet', False)),
        include_bar_cutting_sheet=bool(args.get('include_bar_cutting_sheet', False)),
        include_quote_sheet=bool(args.get('include_quote_sheet', False)),
    )


def _tool_dfm_preflight(args: dict[str, Any]) -> dict[str, Any]:
    from sheetmetal_dfm_preflight import inspect_dxf_dfm, run_laser_pack_dfm_preflight

    if args.get('dxf_path'):
        return inspect_dxf_dfm(
            args['dxf_path'],
            thickness_mm=float(args.get('thickness_mm') or 4.0),
            radius_mm=float(args.get('radius_mm') or 1.0),
            bend_reference_dxf=args.get('bend_reference_dxf'),
            bend_angles_deg=args.get('bend_angles_deg'),
        )
    pack = args.get('pack_dir')
    if not pack:
        raise ValueError('dfm_preflight 需要 pack_dir 或 dxf_path')
    return run_laser_pack_dfm_preflight(pack, write_report=bool(args.get('write_report', True)))


def _tool_interference_preflight(args: dict[str, Any]) -> dict[str, Any]:
    from assembly_interference_preflight import run_assembly_interference_preflight

    kwargs = {
        'asm_path': args.get('asm_path'),
        'sw_exe': args.get('sw_exe'),
        'out_dir': args.get('out_dir'),
        'min_clearance_mm': float(args.get('min_clearance_mm', 0.5)),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('assembly_interference_preflight', 'run_assembly_interference_preflight', run_assembly_interference_preflight, kwargs)
    return run_assembly_interference_preflight(**kwargs)


def _tool_revision_diff(args: dict[str, Any]) -> dict[str, Any]:
    from delivery_revision_diff import compare_delivery_revisions

    old_src = args.get('old_source')
    new_src = args.get('new_source')
    if not old_src or not new_src:
        raise ValueError('revision_diff 需要 old_source 与 new_source')
    return compare_delivery_revisions(old_src, new_src, write_dir=args.get('write_dir'))


def _tool_list_machine_packs(args: dict[str, Any]) -> dict[str, Any]:
    from machine_template_packs import detect_machine_template_pack, list_machine_template_packs

    if args.get('asm_name') or args.get('part_names'):
        return detect_machine_template_pack(
            str(args.get('asm_name') or ''),
            list(args.get('part_names') or ()),
        )
    packs = list_machine_template_packs()
    return {
        'schema_version': 1,
        'count': len(packs),
        'packs': packs,
        'production_approved': False,
    }


def _tool_smart_drawing_layout(args: dict[str, Any]) -> dict[str, Any]:
    from drawing_smart_layout import (
        audit_dxf_annotation_collisions,
        recommend_sheet_and_scale,
        solve_annotation_layout,
    )

    if args.get('dxf_path'):
        return audit_dxf_annotation_collisions(
            args['dxf_path'],
            keepout_zones=args.get('keepout_zones') or (),
            padding_mm=float(args.get('padding_mm', 1.0)),
            write_dir=args.get('write_dir'),
        )
    if args.get('model_extents_mm') and not args.get('items'):
        return recommend_sheet_and_scale(
            args['model_extents_mm'],
            preferred_sheet=str(args.get('preferred_sheet') or 'A3'),
        )
    if args.get('items') is not None:
        rec = (
            recommend_sheet_and_scale(
                args['model_extents_mm'],
                preferred_sheet=str(args.get('preferred_sheet') or 'A3'),
            )
            if args.get('model_extents_mm')
            else None
        )
        bounds = args.get('sheet_bounds') or (rec['sheet_bounds'] if rec else [0.0, 0.0, 420.0, 297.0])
        ko = args.get('keepout_zones') if 'keepout_zones' in args else (rec['keepout_zones'] if rec else ())
        vb = args.get('view_boxes') if 'view_boxes' in args else (rec['view_boxes'] if rec else ())
        res = solve_annotation_layout(
            args['items'],
            sheet_bounds=bounds,
            keepout_zones=ko,
            view_boxes=vb,
            padding_mm=float(args.get('padding_mm', 2.5)),
        )
        if rec is not None:
            res['recommended_sheet'] = rec['sheet']
            res['recommended_scale'] = rec['scale']
        return res
    raise ValueError('smart_drawing_layout 需要 dxf_path、model_extents_mm 或 items')


def _tool_diagnose_assembly_reconstruction(args: dict[str, Any]) -> dict[str, Any]:
    from assembly_reconstruction_diagnostics import run_assembly_reconstruction_diagnostics

    kwargs = {
        'asm_path': args.get('asm_path'),
        'sw_exe': args.get('sw_exe'),
        'out_dir': args.get('out_dir'),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('assembly_reconstruction_diagnostics', 'run_assembly_reconstruction_diagnostics', run_assembly_reconstruction_diagnostics, kwargs)
    return run_assembly_reconstruction_diagnostics(**kwargs)


def _tool_convert_order_dwgs(args: dict[str, Any]) -> dict[str, Any]:
    from dwg_converter import convert_order_dwgs_to_dxf, has_libredwg

    kwargs = {
        'order_dir': args['order_dir'],
        'out_dir': args['out_dir'],
        'sw_exe': args.get('sw_exe'),
        'reuse_existing': bool(args.get('reuse_existing', True)),
        'max_files': int(args.get('max_files', 200)),
    }
    if not has_libredwg() and args.get('sw_exe'):
        return _call_live_isolated('dwg_converter', 'convert_order_dwgs_to_dxf', convert_order_dwgs_to_dxf, kwargs)
    return convert_order_dwgs_to_dxf(**kwargs)


def _tool_clone_order_master(args: dict[str, Any]) -> dict[str, Any]:
    from order_master_clone import clone_order_from_master

    kwargs = {
        'master_dir': args['master_dir'],
        'destination_dir': args['destination_dir'],
        'order_prefix': str(args.get('order_prefix') or ''),
        'sw_exe': args.get('sw_exe'),
        'dry_run': bool(args.get('dry_run', False)),
    }
    if args.get('sw_exe') and not kwargs['dry_run']:
        return _call_live_isolated('order_master_clone', 'clone_order_from_master', clone_order_from_master, kwargs)
    return clone_order_from_master(**kwargs)


def _tool_search_similar_parts(args: dict[str, Any]) -> dict[str, Any]:
    from part_similarity_index import search_similar_parts

    return search_similar_parts(
        args['query'],
        args['library_dir'],
        dim_tol_mm=float(args.get('dim_tol_mm', 2.0)),
        pitch_tol_mm=float(args.get('pitch_tol_mm', 0.5)),
        top_k=int(args.get('top_k', 10)),
    )


def _tool_estimate_sheet_nesting_cost(args: dict[str, Any]) -> dict[str, Any]:
    from sheet_nesting_cost import estimate_sheet_nesting_and_cost

    stock = args.get('stock_sheet_mm')
    stock_pair = (float(stock[0]), float(stock[1])) if isinstance(stock, (list, tuple)) and len(stock) == 2 else None
    return estimate_sheet_nesting_and_cost(
        list(args.get('sheet_parts') or ()),
        sets_qty=int(args.get('sets_qty', 1)),
        stock_sheet_mm=stock_pair,
    )


def _tool_evaluate_rodless_pusher(args: dict[str, Any]) -> dict[str, Any]:
    from rodless_cylinder_selection import evaluate_rodless_pusher

    return evaluate_rodless_pusher(args)


def _tool_evaluate_conveyor_drive(args: dict[str, Any]) -> dict[str, Any]:
    from conveyor_drive_selection import evaluate_conveyor_drive

    return evaluate_conveyor_drive(args)


def _tool_audit_mated_hole_pairs(args: dict[str, Any]) -> dict[str, Any]:
    from assembly_mate_clearance_audit import audit_mated_hole_pairs

    return audit_mated_hole_pairs(
        list(args.get('parts_holes') or ()),
        search_radius_mm=float(args.get('search_radius_mm', 5.0)),
        max_offset_mm=float(args.get('max_offset_mm', 0.3)),
    )


def _tool_analyze_clearance_stackup(args: dict[str, Any]) -> dict[str, Any]:
    from assembly_mate_clearance_audit import analyze_clearance_stackup

    return analyze_clearance_stackup(
        str(args.get('chain_name') or '间隙公差链'),
        list(args.get('contributors') or ()),
        min_clearance_mm=float(args.get('min_clearance_mm', 0.5)),
        max_clearance_mm=float(args['max_clearance_mm']) if args.get('max_clearance_mm') is not None else None,
    )


def _tool_preview_component_mounting(args: dict[str, Any]) -> dict[str, Any]:
    from standard_component_mounting import preview_component_mounting

    orig = args.get('origin_xy') or (0.0, 0.0)
    plate = args.get('target_plate_size_mm')
    plate_pair = (float(plate[0]), float(plate[1])) if isinstance(plate, (list, tuple)) and len(plate) == 2 else None
    return preview_component_mounting(
        str(args['component_id']),
        stroke_mm=float(args.get('stroke_mm', 0.0)),
        origin_xy=(float(orig[0]), float(orig[1])),
        angle_deg=float(args.get('angle_deg', 0.0)),
        target_plate_size_mm=plate_pair,
        existing_holes=list(args.get('existing_holes') or ()),
        component_tag=args.get('component_tag'),
        previous_component_tag=args.get('previous_component_tag'),
    )


def _tool_extract_assembly_holes(args: dict[str, Any]) -> dict[str, Any]:
    from assembly_hole_extractor import extract_assembly_holes_and_clearances

    kwargs = {
        'asm_path': args.get('asm_path'),
        'sw_exe': args.get('sw_exe'),
        'max_components': int(args.get('max_components', 80)),
        'reuse_existing': bool(args.get('reuse_existing', True)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('assembly_hole_extractor', 'extract_assembly_holes_and_clearances', extract_assembly_holes_and_clearances, kwargs)
    return extract_assembly_holes_and_clearances(**kwargs)


def _tool_build_delta_rework_package(args: dict[str, Any]) -> dict[str, Any]:
    from delivery_revision_diff import build_delta_rework_package

    return build_delta_rework_package(
        args['old_source'],
        args['new_source'],
        args['destination'],
        order=str(args.get('order') or ''),
        new_revision=str(args.get('new_revision') or ''),
    )


def _tool_generate_outsourcing_dispatch_html(args: dict[str, Any]) -> dict[str, Any]:
    from outsourcing_dispatch_sheet import generate_outsourcing_dispatch_html

    return generate_outsourcing_dispatch_html(
        args['source_dir'],
        args.get('output_html'),
        order=str(args.get('order') or ''),
        revision=str(args.get('revision') or ''),
        sets_qty=int(args.get('sets_qty', 1)),
    )


def _tool_plan_linear_bar_cutting(args: dict[str, Any]) -> dict[str, Any]:
    from linear_bar_nesting import plan_1d_bar_cutting

    return plan_1d_bar_cutting(
        args['tube_rows'],
        stock_length_mm=float(args.get('stock_length_mm', 6000.0)),
        kerf_mm=float(args.get('kerf_mm', 3.0)),
        trim_loss_mm=float(args.get('trim_loss_mm', 20.0)),
        min_reusable_remnant_mm=float(args.get('min_reusable_remnant_mm', 300.0)),
        sets_qty=int(args.get('sets_qty', 1)),
    )


def _tool_rollup_fastener_bom(args: dict[str, Any]) -> dict[str, Any]:
    from fastener_bom_rollup import rollup_fastener_kit

    payload = args.get('items_or_audit')
    if payload is None:
        payload = args.get('items') if 'items' in args else args.get('hole_audit')
    if payload is None:
        raise ValueError('rollup_fastener_bom 需要 items_or_audit（配孔列表或对接孔核对结果）')
    return rollup_fastener_kit(
        payload,
        clamp_thickness_mm=float(args.get('clamp_thickness_mm', 8.0)),
        nut_mode=str(args.get('nut_mode') or 'through_nut'),
        spare_ratio=float(args.get('spare_ratio', 0.10)),
        sets_qty=int(args.get('sets_qty', 1)),
    )


def _tool_evaluate_pre_release_gate(args: dict[str, Any]) -> dict[str, Any]:
    from release_gate_dashboard import evaluate_pre_release_gate

    return evaluate_pre_release_gate(
        order_report=args.get('order_report'),
        interference_report=args.get('interference_report'),
        hole_audit=args.get('hole_audit'),
        dfm_report=args.get('dfm_report'),
        visual_review=args.get('visual_review'),
        delivery_manifest=args.get('delivery_manifest'),
        bom_dirty=bool(args.get('bom_dirty', False)),
        signoff_verification=args.get('signoff_verification'),
        machine_pack=args.get('machine_pack'),
        settings_file=args.get('settings_file'),
    )


def _tool_audit_custom_properties(args: dict[str, Any]) -> dict[str, Any]:
    from batch_custom_properties import audit_custom_property_completeness

    payload = args.get('items_or_report')
    if payload is None:
        payload = args.get('items') or args
    return audit_custom_property_completeness(payload)


def _tool_calculate_sheet_blank_length(args: dict[str, Any]) -> dict[str, Any]:
    from sheet_blank_calculator import calculate_multibend_flat_length

    return calculate_multibend_flat_length(
        float(args['thickness_mm']),
        args['legs_mm'],
        args.get('bends'),
        default_radius_mm=float(args.get('default_radius_mm', 1.0)),
        default_angle_degrees=float(args.get('default_angle_degrees', 90.0)),
        explicit_deduction_mm=args.get('explicit_deduction_mm'),
        explicit_k_factor=args.get('explicit_k_factor'),
    )


def _tool_calibrate_bend_deduction(args: dict[str, Any]) -> dict[str, Any]:
    from sheet_blank_calculator import calibrate_bend_from_measured_flat

    return calibrate_bend_from_measured_flat(
        float(args['thickness_mm']),
        float(args.get('radius_mm', 1.0)),
        float(args.get('angle_degrees', 90.0)),
        args['legs_mm'],
        float(args['measured_flat_mm']),
        bend_count=int(args['bend_count']) if args.get('bend_count') is not None else None,
    )


def _tool_estimate_weldment_frame(args: dict[str, Any]) -> dict[str, Any]:
    from weldment_frame_estimator import estimate_weldment_frame

    return estimate_weldment_frame(
        list(args.get('tube_rows') or ()),
        sets_qty=int(args.get('sets_qty', 1)),
        density_g_cm3=float(args.get('density_g_cm3', 7.85)),
        material_rmb_per_kg=float(args.get('material_rmb_per_kg', 5.2)),
        welder_rmb_per_hour=float(args.get('welder_rmb_per_hour', 65.0)),
        powder_coat_rmb_per_m2=float(args.get('powder_coat_rmb_per_m2', 28.0)),
    )


def _tool_clean_laser_dxf(args: dict[str, Any]) -> dict[str, Any]:
    from dxf_laser_cleaner import audit_and_clean_laser_dxf

    dxf_path = args.get('dxf_path')
    if not dxf_path:
        raise ValueError('clean_laser_dxf 需要 dxf_path')
    return audit_and_clean_laser_dxf(
        dxf_path,
        out_dxf_path=args.get('out_dxf_path'),
        merge_tol_mm=float(args.get('merge_tol_mm', 0.05)),
        gap_close_tol_mm=float(args.get('gap_close_tol_mm', 0.15)),
        min_seg_mm=float(args.get('min_seg_mm', 0.05)),
        strip_non_cutting=bool(args.get('strip_non_cutting', True)),
        dry_run=bool(args.get('dry_run', False)),
    )


def _tool_check_beam_deflection(args: dict[str, Any]) -> dict[str, Any]:
    from structural_beam_check import evaluate_beam_deflection

    return evaluate_beam_deflection(
        str(args['section_spec']),
        float(args['span_mm']),
        float(args['load_kg']),
        load_case=str(args.get('load_case') or 'simply_supported_uniform'),
        material=str(args.get('material') or 'Q235B'),
        beam_count=int(args.get('beam_count', 1)),
        include_self_weight=bool(args.get('include_self_weight', True)),
        allowable_ratio=float(args['allowable_ratio']) if args.get('allowable_ratio') is not None else None,
        min_safety_factor=float(args.get('min_safety_factor', 2.0)),
    )


def _tool_evaluate_iso_fit(args: dict[str, Any]) -> dict[str, Any]:
    from iso_fit_tolerance import evaluate_iso_fit, recommend_fit_for_application

    nom = float(args.get('nominal_mm', 25.0))
    app = str(args.get('application') or '').strip()
    if app:
        return recommend_fit_for_application(app, nom)
    return evaluate_iso_fit(
        nom,
        str(args.get('hole_zone') or 'H7'),
        str(args.get('shaft_zone') or 'g6'),
    )


def _tool_rollup_machine_quote(args: dict[str, Any]) -> dict[str, Any]:
    from machine_quote_rollup import rollup_machine_quote

    return rollup_machine_quote(
        five_sheets_manifest=args.get('five_sheets_manifest'),
        laser_manifest=args.get('laser_manifest'),
        sets_qty=int(args.get('sets_qty', 1)),
        purchased_unit_prices=args.get('purchased_unit_prices'),
        assembly_hours=float(args.get('assembly_hours', 8.0)),
        assembly_rate_rmb_per_h=float(args.get('assembly_rate_rmb_per_h', 75.0)),
        overhead_pct=float(args.get('overhead_pct', 10.0)),
        profit_pct=float(args.get('profit_pct', 15.0)),
        tax_pct=float(args.get('tax_pct', 13.0)),
        order=str(args.get('order') or ''),
        revision=str(args.get('revision') or ''),
        use_price_catalog=bool(args.get('use_price_catalog', False)),
        catalog_file=args.get('catalog_file'),
        price_expiry_days=int(args.get('price_expiry_days', 180)),
    )


def _tool_calculate_belt_chain_drive(args: dict[str, Any]) -> dict[str, Any]:
    from drive_belt_chain_calc import calculate_belt_chain_drive

    mode = str(args.get('mode') or 'roller_chain')
    rest = {k: v for k, v in args.items() if k != 'mode'}
    return calculate_belt_chain_drive(mode, **rest)


def _tool_rollup_pneumatic_kit(args: dict[str, Any]) -> dict[str, Any]:
    from pneumatic_kit_rollup import rollup_pneumatic_kit

    return rollup_pneumatic_kit(
        list(args.get('cylinders') or ()),
        supply_pressure_mpa=float(args.get('supply_pressure_mpa', 0.5)),
        tubing_meters_per_cyl=float(args.get('tubing_meters_per_cyl', 3.5)),
        spare_fitting_ratio=float(args.get('spare_fitting_ratio', 0.10)),
        sets_qty=int(args.get('sets_qty', 1)),
    )


def _tool_audit_pem_fasteners(args: dict[str, Any]) -> dict[str, Any]:
    from pem_fastener_audit import audit_pem_fasteners_dxf, lookup_pem_spec

    dxf_p = args.get('dxf_path')
    if not dxf_p:
        sp = lookup_pem_spec(str(args.get('spec_code') or 'S-M6'))
        return {'spec': sp, 'production_approved': False}
    return audit_pem_fasteners_dxf(
        dxf_p,
        sheet_thickness_mm=float(args['sheet_thickness_mm']) if args.get('sheet_thickness_mm') is not None else None,
        expected_specs=list(args['expected_specs']) if args.get('expected_specs') else None,
        sets_qty=int(args.get('sets_qty', 1)),
    )


def _tool_export_machined_steps(args: dict[str, Any]) -> dict[str, Any]:
    from batch_step_export import export_machined_steps

    out_dir = args.get('out_dir')
    if not out_dir:
        raise ValueError('export_machined_steps 需要 out_dir')
    kwargs = {
        'sources': args.get('sources'),
        'out_dir': out_dir,
        'sw_exe': args.get('sw_exe'),
        'sets_qty': int(args.get('sets_qty', 1)),
        'skip_purchased': bool(args.get('skip_purchased', True)),
        'skip_sheet_metal': bool(args.get('skip_sheet_metal', False)),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('batch_step_export', 'export_machined_steps', export_machined_steps, kwargs)
    return export_machined_steps(**kwargs)


def _tool_plan_shipping_crates(args: dict[str, Any]) -> dict[str, Any]:
    from shipping_crate_planner import plan_shipping_crates

    return plan_shipping_crates(
        float(args['length_mm']),
        float(args['width_mm']),
        float(args['height_mm']),
        float(args['net_weight_kg']),
        max_section_length_mm=float(args.get('max_section_length_mm', 2250.0)),
        vehicle=str(args.get('vehicle') or '6.8m货车'),
        packaging=str(args.get('packaging') or 'wooden_crate'),
        sets_qty=int(args.get('sets_qty', 1)),
        order=str(args.get('order') or ''),
        output_html=args.get('output_html'),
    )


def _tool_get_shop_floor_lessons(args: dict[str, Any]) -> dict[str, Any]:
    from shop_lesson_kb import add_custom_shop_lesson, delete_custom_shop_lesson, get_lessons_for_machine

    action = str(args.get('action') or 'list').strip().lower()
    settings_file = args.get('settings_file')
    if action == 'add':
        return add_custom_shop_lesson(
            str(args.get('machine_pack') or 'general'),
            str(args.get('title') or ''),
            str(args.get('detail') or ''),
            severity=str(args.get('severity') or 'must_check'),
            settings_file=settings_file,
        )
    if action == 'delete':
        return delete_custom_shop_lesson(str(args.get('lesson_id') or ''), settings_file=settings_file)
    return get_lessons_for_machine(
        args.get('machine_pack'),
        include_general=bool(args.get('include_general', True)),
        settings_file=settings_file,
    )


def _tool_scan_external_standard_part(args: dict[str, Any]) -> dict[str, Any]:
    from standard_part_mobilizer import scan_external_standard_part

    kwargs = {
        'source_path': args.get('source_path'),
        'sw_exe': args.get('sw_exe'),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('standard_part_mobilizer', 'scan_external_standard_part', scan_external_standard_part, kwargs)
    return scan_external_standard_part(**kwargs)


def _tool_mobilize_standard_part(args: dict[str, Any]) -> dict[str, Any]:
    from standard_part_mobilizer import mobilize_standard_part

    out_dir = args.get('out_dir')
    if not out_dir:
        raise ValueError('mobilize_standard_part 需要 out_dir')
    kwargs = {
        'source_path': args.get('source_path'),
        'out_dir': out_dir,
        'motion_type': str(args.get('motion_type') or 'linear'),
        'axis': str(args.get('axis') or 'Z'),
        'min_travel': float(args.get('min_travel', 0.0)),
        'max_travel': float(args.get('max_travel', 100.0)),
        'flip_direction': bool(args.get('flip_direction', False)),
        'fixed_items': list(args['fixed_items']) if args.get('fixed_items') else None,
        'moving_items': list(args['moving_items']) if args.get('moving_items') else None,
        'model_code': str(args.get('model_code') or ''),
        'brand': str(args.get('brand') or ''),
        'category': str(args.get('category') or '气缸'),
        'create_configurations': bool(args.get('create_configurations', True)),
        'save_to_library': bool(args.get('save_to_library', False)),
        'library_dir': args.get('library_dir'),
        'sw_exe': args.get('sw_exe'),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('standard_part_mobilizer', 'mobilize_standard_part', mobilize_standard_part, kwargs)
    return mobilize_standard_part(**kwargs)


def _tool_manage_mobilized_standard_parts(args: dict[str, Any]) -> dict[str, Any]:
    from standard_part_mobilizer import delete_from_mobilized_library, list_mobilized_library

    action = str(args.get('action') or 'list').strip().lower()
    lib_dir = args.get('library_dir')
    if action == 'delete':
        return delete_from_mobilized_library(str(args.get('entry_id') or ''), library_dir=lib_dir)
    return list_mobilized_library(keyword=str(args.get('keyword') or ''), library_dir=lib_dir)


def _tool_toggle_assembly_flexible_subassemblies(args: dict[str, Any]) -> dict[str, Any]:
    from standard_part_mobilizer import inspect_assembly_subassemblies, set_subassemblies_flexible_copy

    action = str(args.get('action') or 'inspect').strip().lower()
    if action == 'update':
        out_dir = args.get('out_dir')
        if not out_dir:
            raise ValueError('toggle_assembly_flexible_subassemblies update 模式需要 out_dir')
        kwargs = {
            'asm_path': args.get('asm_path'),
            'out_dir': out_dir,
            'target_subassemblies': list(args.get('target_subassemblies') or ()),
            'solving': str(args.get('solving') or 'flexible'),
            'target_configuration': args.get('target_configuration'),
            'sw_exe': args.get('sw_exe'),
            'reuse_existing': bool(args.get('reuse_existing', False)),
            'offline_fixture': args.get('offline_fixture'),
        }
        if args.get('offline_fixture') is None:
            return _call_live_isolated('standard_part_mobilizer', 'set_subassemblies_flexible_copy', set_subassemblies_flexible_copy, kwargs)
        return set_subassemblies_flexible_copy(**kwargs)

    kwargs_i = {
        'asm_path': args.get('asm_path'),
        'sw_exe': args.get('sw_exe'),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('standard_part_mobilizer', 'inspect_assembly_subassemblies', inspect_assembly_subassemblies, kwargs_i)
    return inspect_assembly_subassemblies(**kwargs_i)


def _tool_batch_rename_assembly_tree(args: dict[str, Any]) -> dict[str, Any]:
    from assembly_batch_rename import execute_assembly_batch_rename, plan_assembly_batch_rename

    action = str(args.get('action') or 'execute').strip().lower()
    src = args.get('source_dir') or args.get('sources')
    if not src:
        raise ValueError('batch_rename_assembly_tree 需要 source_dir 或 sources')
    if action == 'plan':
        return plan_assembly_batch_rename(
            src,
            order_prefix=str(args.get('order_prefix') or 'QL2601'),
            group_code=str(args.get('group_code') or '01'),
            start_seq=int(args.get('start_seq', 1)),
            seq_digits=int(args.get('seq_digits', 2)),
            skip_purchased=bool(args.get('skip_purchased', True)),
            pair_drawings=bool(args.get('pair_drawings', True)),
        )
    out_dir = args.get('out_dir')
    if not out_dir:
        raise ValueError('batch_rename_assembly_tree execute 模式需要 out_dir')
    kwargs = {
        'source_dir_or_files': src,
        'out_dir': out_dir,
        'order_prefix': str(args.get('order_prefix') or 'QL2601'),
        'group_code': str(args.get('group_code') or '01'),
        'start_seq': int(args.get('start_seq', 1)),
        'seq_digits': int(args.get('seq_digits', 2)),
        'skip_purchased': bool(args.get('skip_purchased', True)),
        'pair_drawings': bool(args.get('pair_drawings', True)),
        'sync_dwg_no_property': bool(args.get('sync_dwg_no_property', True)),
        'sw_exe': args.get('sw_exe'),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('sw_exe') and args.get('offline_fixture') is None:
        return _call_live_isolated('assembly_batch_rename', 'execute_assembly_batch_rename', execute_assembly_batch_rename, kwargs)
    return execute_assembly_batch_rename(**kwargs)


def _tool_manage_purchased_price_catalog(args: dict[str, Any]) -> dict[str, Any]:
    from purchased_price_catalog import (
        delete_price_catalog_item,
        list_price_catalog,
        match_purchased_item_price,
        upsert_price_catalog_item,
    )

    action = str(args.get('action') or 'list').strip().lower()
    cat_file = args.get('catalog_file')
    expiry = int(args.get('expiry_days', 180))
    if action == 'upsert':
        return upsert_price_catalog_item(
            str(args.get('name') or ''),
            float(args['unit_price_rmb']),
            spec=str(args.get('spec') or ''),
            brand=str(args.get('brand') or ''),
            supplier=str(args.get('supplier') or ''),
            sku=str(args.get('sku') or ''),
            unit=str(args.get('unit') or '件'),
            quoted_date=args.get('quoted_date'),
            catalog_file=cat_file,
        )
    if action == 'delete':
        return delete_price_catalog_item(str(args.get('entry_id') or ''), catalog_file=cat_file)
    if action == 'match':
        return match_purchased_item_price(
            str(args.get('name') or ''),
            spec=str(args.get('spec') or ''),
            catalog_file=cat_file,
            expiry_days=expiry,
        )
    return list_price_catalog(keyword=str(args.get('keyword') or ''), catalog_file=cat_file, expiry_days=expiry)


def _tool_generate_drawing_fai_balloon(args: dict[str, Any]) -> dict[str, Any]:
    from drawing_fai_balloon import generate_drawing_fai_package

    dxf_p = args.get('dxf_path')
    out_d = args.get('out_dir')
    if not dxf_p or not out_d:
        raise ValueError('generate_drawing_fai_balloon 需要 dxf_path 与 out_dir')
    return generate_drawing_fai_package(
        dxf_p,
        out_d,
        part_name=str(args.get('part_name') or ''),
        dwg_no=str(args.get('dwg_no') or ''),
        render_balloon_png=bool(args.get('render_balloon_png', True)),
        export_excel=bool(args.get('export_excel', True)),
    )


def _tool_audit_gdt_and_dfa_clearance(args: dict[str, Any]) -> dict[str, Any]:
    from gdt_dfa_audit import audit_dfa_wrench_clearance, audit_drawing_gdt_consistency

    out: dict[str, Any] = {'production_approved': False}
    if args.get('dxf_path') is not None:
        out['gdt'] = audit_drawing_gdt_consistency(args['dxf_path'])
    elif args.get('gdt_payload') is not None:
        out['gdt'] = audit_drawing_gdt_consistency(args['gdt_payload'])
    if args.get('fasteners'):
        out['dfa'] = audit_dfa_wrench_clearance(list(args['fasteners']))
    if 'gdt' not in out and 'dfa' not in out:
        raise ValueError('audit_gdt_and_dfa_clearance 需要 dxf_path / gdt_payload / fasteners 至少一项')
    out['passed'] = all(bool(out[k]['passed']) for k in ('gdt', 'dfa') if k in out)
    return out


def _tool_bundle_drawings_by_bom_pdf(args: dict[str, Any]) -> dict[str, Any]:
    from drawing_bundle_and_defeature import bundle_drawings_by_bom_order

    drw_dir = args.get('drawing_dir')
    out_d = args.get('out_dir')
    if not drw_dir or not out_d:
        raise ValueError('bundle_drawings_by_bom_pdf 需要 drawing_dir 与 out_dir')
    return bundle_drawings_by_bom_order(
        drw_dir,
        out_d,
        bom_rows=list(args['bom_rows']) if args.get('bom_rows') else None,
        order=str(args.get('order') or ''),
        revision=str(args.get('revision') or ''),
        split_by_sheet_size=bool(args.get('split_by_sheet_size', True)),
    )


def _tool_export_customer_envelope_step(args: dict[str, Any]) -> dict[str, Any]:
    from drawing_bundle_and_defeature import export_customer_envelope_step

    out_d = args.get('out_dir')
    if not out_d:
        raise ValueError('export_customer_envelope_step 需要 out_dir')
    kwargs = {
        'source_path': args.get('source_path'),
        'out_dir': out_d,
        'keep_outer_envelope_only': bool(args.get('keep_outer_envelope_only', True)),
        'strip_internal_fasteners': bool(args.get('strip_internal_fasteners', True)),
        'strip_custom_properties': bool(args.get('strip_custom_properties', True)),
        'sw_exe': args.get('sw_exe'),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('drawing_bundle_and_defeature', 'export_customer_envelope_step', export_customer_envelope_step, kwargs)
    return export_customer_envelope_step(**kwargs)


def _tool_read_active_solidworks_doc(args: dict[str, Any]) -> dict[str, Any]:
    from sw_active_doc_bridge import read_active_solidworks_document

    return read_active_solidworks_document(offline_fixture=args.get('offline_fixture'))


def _tool_manage_order_project_hub(args: dict[str, Any]) -> dict[str, Any]:
    from order_project_hub import delete_order_project, list_order_projects, load_order_project, save_order_project

    action = str(args.get('action') or 'list').strip().lower()
    p_dir = args.get('projects_dir')
    if action == 'save':
        return save_order_project(str(args.get('order_id') or ''), dict(args.get('state') or {}), projects_dir=p_dir)
    if action == 'load':
        return load_order_project(str(args.get('order_id') or ''), projects_dir=p_dir)
    if action == 'delete':
        return delete_order_project(str(args.get('order_id') or ''), projects_dir=p_dir)
    return list_order_projects(keyword=str(args.get('keyword') or ''), projects_dir=p_dir)


def _tool_extract_cad_thumbnail_info(args: dict[str, Any]) -> dict[str, Any]:
    from cad_thumbnail_preview import extract_cad_thumbnail_and_info

    fp = args.get('file_path')
    if not fp:
        raise ValueError('extract_cad_thumbnail_info 需要 file_path')
    return extract_cad_thumbnail_and_info(fp, cache_dir=args.get('cache_dir'))


def _tool_run_live_cad_smoke_selftest(args: dict[str, Any]) -> dict[str, Any]:
    from sw_active_doc_bridge import run_live_cad_smoke_selftest

    kwargs = {
        'sample_model_path': args.get('sample_model_path') or args.get('source_path'),
        'sw_exe': args.get('sw_exe'),
        'out_dir': args.get('out_dir'),
        'reuse_existing': bool(args.get('reuse_existing', False)),
        'offline_fixture': args.get('offline_fixture'),
    }
    if args.get('offline_fixture') is None:
        return _call_live_isolated('sw_active_doc_bridge', 'run_live_cad_smoke_selftest', run_live_cad_smoke_selftest, kwargs)
    return run_live_cad_smoke_selftest(**kwargs)


TOOL_SPECS: list[dict[str, Any]] = [
    {
        'name': 'sw_doctor',
        'description': '只读诊断 Python 环境、已安装的 SolidWorks 与本地 Chutu 模板目录（不启动 SolidWorks）。',
        'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False},
        'handler': _tool_sw_doctor,
    },
    {
        'name': 'craft_get_config',
        'description': '读取本厂折弯扣除规则、材料密度及导出配置；可选传入板厚/R角/角度执行精确匹配（绝不插值）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'thickness_mm': {'type': 'number'},
                'radius_mm': {'type': 'number', 'default': 1.0},
                'angle_degrees': {'type': 'number', 'default': 90.0},
            },
        },
        'handler': _tool_craft_get_config,
    },
    {
        'name': 'generate_five_sheets',
        'description': '生成与桌面 Chutu 一致的公司五张套图 DXF（钣金/方管/明细/总图/三视图）及预览 PNG，支持实机展开嵌套。',
        'inputSchema': {
            'type': 'object',
            'required': ['out_dir'],
            'properties': {
                'out_dir': {'type': 'string'},
                'asm_path': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'template_dir': {'type': 'string'},
                'machine_name': {'type': 'string'},
                'product_title': {'type': 'string'},
                'title_block_name': {'type': 'string'},
                'thickness_mm': {'type': 'number'},
                'order': {'type': 'string'},
                'revision': {'type': 'string'},
                'offline': {'type': 'boolean'},
                'render_preview': {'type': 'boolean', 'default': True},
                'laser_manifest': {'type': 'string'},
                'live_banjin': {'type': 'boolean', 'default': False},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'machine_pack': {'type': 'string'},
            },
        },
        'handler': _tool_generate_five_sheets,
    },
    {
        'name': 'export_assembly_laser_dxfs',
        'description': '遍历总装按板厚(2T/3T/4T)批量导出激光下料 DXF、折弯参考 DXF、闭合审计及采购汇总 Excel。',
        'inputSchema': {
            'type': 'object',
            'required': ['out_dir'],
            'properties': {
                'out_dir': {'type': 'string'},
                'asm_path': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'sets_qty': {'type': 'integer', 'default': 1},
                'order': {'type': 'string'},
                'revision': {'type': 'string'},
                'export_bend_ref': {'type': 'boolean'},
                'generate_excel': {'type': 'boolean', 'default': True},
                'render_preview': {'type': 'boolean', 'default': True},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': 'string'},
            },
        },
        'handler': _tool_export_laser,
    },
    {
        'name': 'export_excel_summary',
        'description': '根据五张套图清单与/或整机激光导出清单生成带公式采购与下料汇总 Excel（或 CSV 备选）。',
        'inputSchema': {
            'type': 'object',
            'required': ['output_path'],
            'properties': {
                'output_path': {'type': 'string'},
                'five_sheets_manifest': {'type': 'string'},
                'laser_manifest': {'type': 'string'},
                'sets_qty': {'type': 'integer', 'default': 1},
                'order': {'type': 'string'},
                'revision': {'type': 'string'},
                'include_cost_sheet': {'type': 'boolean', 'default': False},
                'include_bar_cutting_sheet': {'type': 'boolean', 'default': False},
                'include_quote_sheet': {'type': 'boolean', 'default': False},
            },
        },
        'handler': _tool_export_excel,
    },
    {
        'name': 'batch_custom_properties',
        'description': '只读读取(mode=read)或安全复制到新目录后批量写入并重开核验(mode=write) SolidWorks 自定义属性。',
        'inputSchema': {
            'type': 'object',
            'required': ['mode'],
            'properties': {
                'mode': {'type': 'string', 'enum': ['read', 'write']},
                'source': {'type': 'string'},
                'sources': {'type': 'array', 'items': {'type': 'string'}},
                'out_dir': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'properties': {'type': 'object'},
                'config_name': {'type': 'string'},
                'auto_drawing_prefix': {'type': 'string'},
                'auto_mass': {'type': 'boolean', 'default': True},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': 'string'},
            },
        },
        'handler': _tool_batch_props,
    },
    {
        'name': 'audit_drawing_visual',
        'description': '对五张套图或激光下料包执行确定性 DXF 规范与预览 PNG 像素/红线/裁剪/重叠自检。',
        'inputSchema': {
            'type': 'object',
            'required': ['pack_dir'],
            'properties': {
                'pack_dir': {'type': 'string'},
                'kind': {'type': 'string', 'enum': ['auto', 'five_sheets', 'laser'], 'default': 'auto'},
                'write_report': {'type': 'boolean', 'default': True},
            },
        },
        'handler': _tool_audit_visual,
    },
    {
        'name': 'build_workshop_package',
        'description': '自动扫描来源目录清单并构建带 SHA256 校验与生产未放行标记的车间交付包。',
        'inputSchema': {
            'type': 'object',
            'required': ['source_root', 'order', 'revision', 'destination'],
            'properties': {
                'source_root': {'type': 'string'},
                'order': {'type': 'string'},
                'revision': {'type': 'string'},
                'destination': {'type': 'string'},
            },
        },
        'handler': _tool_build_workshop_pkg,
    },
    {
        'name': 'run_full_delivery',
        'description': '整单全链路一键交付（激光分厚DXF -> 真钣金五张套图/合订本PDF -> 4-Sheet Excel -> 视觉自检 -> 车间交付包）。',
        'inputSchema': {
            'type': 'object',
            'required': ['out_dir'],
            'properties': {
                'out_dir': {'type': 'string'},
                'asm_path': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'template_dir': {'type': 'string'},
                'machine_name': {'type': 'string'},
                'thickness_mm': {'type': 'number'},
                'order': {'type': 'string', 'default': 'ORD-AUTO'},
                'revision': {'type': 'string', 'default': 'R01'},
                'sets_qty': {'type': 'integer', 'default': 1},
                'offline': {'type': 'boolean'},
                'offline_laser_fixture': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'render_preview': {'type': 'boolean', 'default': True},
                'machine_pack': {'type': 'string'},
                'include_cost_sheet': {'type': 'boolean', 'default': False},
                'include_bar_cutting_sheet': {'type': 'boolean', 'default': False},
                'include_quote_sheet': {'type': 'boolean', 'default': False},
            },
        },
        'handler': _tool_run_full_delivery,
    },
    {
        'name': 'dfm_preflight',
        'description': '对整机激光下料包或单张 DXF 执行钣金 DFM 工艺预检（孔径/孔边距/折弯避让/最短折边/台面/非90°折弯规则）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'pack_dir': {'type': 'string'},
                'dxf_path': {'type': 'string'},
                'bend_reference_dxf': {'type': 'string'},
                'thickness_mm': {'type': 'number'},
                'radius_mm': {'type': 'number'},
                'bend_angles_deg': {'type': 'array'},
                'write_report': {'type': 'boolean', 'default': True},
            },
        },
        'handler': _tool_dfm_preflight,
    },
    {
        'name': 'interference_preflight',
        'description': '执行总装 3D 干涉、最小安全间隙预检及历史基线漂移比对（支持离线夹具与只读 SolidWorks）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'asm_path': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'min_clearance_mm': {'type': 'number', 'default': 0.5},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_interference_preflight,
    },
    {
        'name': 'revision_diff',
        'description': '对比两版交付目录或清单（BOM/钣金展开/焊件切割/五张套图）生成结构化差异报告与 Markdown 变更单。',
        'inputSchema': {
            'type': 'object',
            'required': ['old_source', 'new_source'],
            'properties': {
                'old_source': {'type': 'string'},
                'new_source': {'type': 'string'},
                'write_dir': {'type': 'string'},
            },
        },
        'handler': _tool_revision_diff,
    },
    {
        'name': 'list_machine_template_packs',
        'description': '列出通用多机型模板包（滚筒线/皮带线/提升机架/钣金机箱及自定义包），或按总装与零件名自动识别机型。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'asm_name': {'type': 'string'},
                'part_names': {'type': 'array', 'items': {'type': 'string'}},
            },
        },
        'handler': _tool_list_machine_packs,
    },
    {
        'name': 'smart_drawing_layout',
        'description': '推荐工程图标准图幅/比例（避开标题栏与BOM区），并对标注气泡/文字进行无碰撞与零交叉引线重排。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'dxf_path': {'type': 'string'},
                'model_extents_mm': {'type': 'array', 'items': {'type': 'number'}},
                'preferred_sheet': {'type': 'string', 'default': 'A3'},
                'sheet_bounds': {'type': 'array', 'items': {'type': 'number'}},
                'keepout_zones': {'type': 'array'},
                'view_boxes': {'type': ['array', 'object']},
                'items': {'type': 'array'},
                'padding_mm': {'type': 'number', 'default': 2.5},
                'write_dir': {'type': 'string'},
            },
        },
        'handler': _tool_smart_drawing_layout,
    },
    {
        'name': 'diagnose_assembly_reconstruction',
        'description': '执行装配体外部引用/方程式/特征报错/配合健康四层因果诊断并生成按根因排序的非破坏性修复方案。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'asm_path': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_diagnose_assembly_reconstruction,
    },
    {
        'name': 'convert_order_dwgs',
        'description': '将订单文件夹内的 .dwg 批量转为隔离 DXF 副本（原文件全程只读）。',
        'inputSchema': {
            'type': 'object',
            'required': ['order_dir', 'out_dir'],
            'properties': {
                'order_dir': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': True},
                'max_files': {'type': 'integer', 'default': 200},
            },
        },
        'handler': _tool_convert_order_dwgs,
    },
    {
        'name': 'clone_order_master',
        'description': '将旧母版订单整包克隆到全新目录，支持订单前缀重命名与隔离引用重链（母版只读）。',
        'inputSchema': {
            'type': 'object',
            'required': ['master_dir', 'destination_dir'],
            'properties': {
                'master_dir': {'type': 'string'},
                'destination_dir': {'type': 'string'},
                'order_prefix': {'type': 'string', 'default': ''},
                'sw_exe': {'type': 'string'},
                'dry_run': {'type': 'boolean', 'default': False},
            },
        },
        'handler': _tool_clone_order_master,
    },
    {
        'name': 'search_similar_parts',
        'description': '在本地历史零件 DXF 库中检索同件异名、左右镜像件或孔距特征微调件（支持增量缓存索引）。',
        'inputSchema': {
            'type': 'object',
            'required': ['query', 'library_dir'],
            'properties': {
                'query': {'type': ['string', 'object']},
                'library_dir': {'type': 'string'},
                'dim_tol_mm': {'type': 'number', 'default': 2.0},
                'pitch_tol_mm': {'type': 'number', 'default': 0.5},
                'top_k': {'type': 'integer', 'default': 10},
            },
        },
        'handler': _tool_search_similar_parts,
    },
    {
        'name': 'estimate_sheet_nesting_cost',
        'description': '按材料与板厚执行 1250x2500/1500x3000 标准整板 2D 套料张数与材料/切割/穿孔/折弯参考成本估算。',
        'inputSchema': {
            'type': 'object',
            'required': ['sheet_parts'],
            'properties': {
                'sheet_parts': {'type': 'array'},
                'sets_qty': {'type': 'integer', 'default': 1},
                'stock_sheet_mm': {'type': 'array', 'items': {'type': 'number'}},
            },
        },
        'handler': _tool_estimate_sheet_nesting_cost,
    },
    {
        'name': 'evaluate_rodless_pusher',
        'description': '无杆气缸推包机构选型（推力/偏心矩M1-M3/缓冲动能/五步节拍防撞冲突核对与BOM行输出）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'load_mass_kg': {'type': 'number'},
                'stroke_mm': {'type': 'number'},
                'air_pressure_mpa': {'type': 'number'},
                'friction_coeff': {'type': 'number'},
                'measured_thrust_n': {'type': 'number'},
                'target_cycle_s': {'type': 'number'},
                'ppm': {'type': 'number'},
                'load_offset_mm': {'type': 'array', 'items': {'type': 'number'}},
                'safety_factor': {'type': 'number', 'default': 1.5},
                'qty': {'type': 'integer', 'default': 1},
            },
        },
        'handler': _tool_evaluate_rodless_pusher,
    },
    {
        'name': 'evaluate_conveyor_drive',
        'description': '动力滚筒线/皮带线主传动功率、扭矩、齿轮减速比、链轮齿数比及可选滚筒管壁挠度校核。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'conveyor_type': {'type': 'string', 'enum': ['roller', 'belt']},
                'total_load_kg': {'type': 'number'},
                'line_speed_m_min': {'type': 'number'},
                'roller_diameter_mm': {'type': 'number'},
                'friction_coeff': {'type': 'number'},
                'incline_deg': {'type': 'number', 'default': 0.0},
                'drive_efficiency': {'type': 'number', 'default': 0.8},
                'safety_factor': {'type': 'number', 'default': 1.5},
                'roller_length_mm': {'type': 'number'},
                'roller_wall_mm': {'type': 'number'},
                'max_single_box_kg': {'type': 'number'},
                'qty': {'type': 'integer', 'default': 1},
            },
        },
        'handler': _tool_evaluate_conveyor_drive,
    },
    {
        'name': 'audit_mated_hole_pairs',
        'description': '跨零件核对对接孔同轴偏心、长圆槽滑移及公制 M3-M16 底孔与过孔匹配。',
        'inputSchema': {
            'type': 'object',
            'required': ['parts_holes'],
            'properties': {
                'parts_holes': {'type': 'array'},
                'search_radius_mm': {'type': 'number', 'default': 5.0},
                'max_offset_mm': {'type': 'number', 'default': 0.3},
            },
        },
        'handler': _tool_audit_mated_hole_pairs,
    },
    {
        'name': 'analyze_clearance_stackup',
        'description': '1D 装配间隙公差链极值(Worst-Case)与方和根(RSS)核算及方差贡献排序（缺失公差标 pending_tolerance）。',
        'inputSchema': {
            'type': 'object',
            'required': ['chain_name', 'contributors'],
            'properties': {
                'chain_name': {'type': 'string'},
                'contributors': {'type': 'array'},
                'min_clearance_mm': {'type': 'number', 'default': 0.5},
                'max_clearance_mm': {'type': 'number'},
            },
        },
        'handler': _tool_analyze_clearance_stackup,
    },
    {
        'name': 'preview_component_mounting',
        'description': '纯内存预览标准件安装孔群、行程扫掠区、板边适装检查与换型旧孔清理计划（不写文件）。',
        'inputSchema': {
            'type': 'object',
            'required': ['component_id'],
            'properties': {
                'component_id': {'type': 'string'},
                'stroke_mm': {'type': 'number', 'default': 0.0},
                'origin_xy': {'type': 'array', 'items': {'type': 'number'}},
                'angle_deg': {'type': 'number', 'default': 0.0},
                'target_plate_size_mm': {'type': 'array', 'items': {'type': 'number'}},
                'existing_holes': {'type': 'array'},
                'component_tag': {'type': 'string'},
                'previous_component_tag': {'type': 'string'},
            },
        },
        'handler': _tool_preview_component_mounting,
    },
    {
        'name': 'extract_assembly_holes',
        'description': '从 .SLDASM 总装或离线夹具只读抽取各组件圆柱孔位并自动执行对接孔审核。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'asm_path': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'max_components': {'type': 'integer', 'default': 80},
                'reuse_existing': {'type': 'boolean', 'default': True},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_extract_assembly_holes,
    },
    {
        'name': 'build_delta_rework_package',
        'description': '根据版次差异仅拷贝新增/修改的激光 DXF 与五张图至独立补加工包，并输出废止停切清单。',
        'inputSchema': {
            'type': 'object',
            'required': ['old_source', 'new_source', 'destination'],
            'properties': {
                'old_source': {'type': 'string'},
                'new_source': {'type': 'string'},
                'destination': {'type': 'string'},
                'order': {'type': 'string'},
                'new_revision': {'type': 'string'},
            },
        },
        'handler': _tool_build_delta_rework_package,
    },
    {
        'name': 'generate_outsourcing_dispatch_html',
        'description': '生成单页离线可打印外协图文发包交接单 HTML（含排样成本汇总、型材锯切排料方案与缩略图）。',
        'inputSchema': {
            'type': 'object',
            'required': ['source_dir'],
            'properties': {
                'source_dir': {'type': 'string'},
                'output_html': {'type': 'string'},
                'order': {'type': 'string'},
                'revision': {'type': 'string'},
                'sets_qty': {'type': 'integer', 'default': 1},
            },
        },
        'handler': _tool_generate_outsourcing_dispatch_html,
    },
    {
        'name': 'plan_linear_bar_cutting',
        'description': '方管/型材 6 米定尺一维锯切排料与锯床下料组合优化（含锯缝、端头余量与可复用余料统计）。',
        'inputSchema': {
            'type': 'object',
            'required': ['tube_rows'],
            'properties': {
                'tube_rows': {'type': 'array'},
                'stock_length_mm': {'type': 'number', 'default': 6000.0},
                'kerf_mm': {'type': 'number', 'default': 3.0},
                'trim_loss_mm': {'type': 'number', 'default': 20.0},
                'min_reusable_remnant_mm': {'type': 'number', 'default': 300.0},
                'sets_qty': {'type': 'integer', 'default': 1},
            },
        },
        'handler': _tool_plan_linear_bar_cutting,
    },
    {
        'name': 'rollup_fastener_bom',
        'description': '根据对接孔/螺孔规格、夹紧板厚与装配余量生成内六角螺栓+平垫+弹垫+螺母防漏买清单。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'items_or_audit': {'type': ['array', 'object']},
                'clamp_thickness_mm': {'type': 'number', 'default': 8.0},
                'nut_mode': {'type': 'string', 'enum': ['through_nut', 'tap'], 'default': 'through_nut'},
                'spare_ratio': {'type': 'number', 'default': 0.1},
                'sets_qty': {'type': 'integer', 'default': 1},
            },
        },
        'handler': _tool_rollup_fastener_bom,
    },
    {
        'name': 'evaluate_pre_release_gate',
        'description': '汇总订单预检、3D干涉/对孔、钣金DFM、视觉自检、BOM同步与签认封存 6 项放行红绿灯门禁。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'order_report': {'type': 'object'},
                'interference_report': {'type': 'object'},
                'hole_audit': {'type': 'object'},
                'dfm_report': {'type': 'object'},
                'visual_review': {'type': 'object'},
                'delivery_manifest': {'type': 'object'},
                'bom_dirty': {'type': 'boolean', 'default': False},
                'signoff_verification': {'type': 'object'},
            },
        },
        'handler': _tool_evaluate_pre_release_gate,
    },
    {
        'name': 'audit_custom_properties',
        'description': '核查零件/总装自定义属性（图号/名称/材质/表面处理/重量）完整性，支持中英别名映射。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'items_or_report': {'type': ['array', 'object']},
            },
        },
        'handler': _tool_audit_custom_properties,
    },
    {
        'name': 'calculate_sheet_blank_length',
        'description': '多道折弯件展开下料总长确定性试算（匹配本厂规则或显式扣数，绝不猜测默认 K 因子）。',
        'inputSchema': {
            'type': 'object',
            'required': ['thickness_mm', 'legs_mm'],
            'properties': {
                'thickness_mm': {'type': 'number'},
                'legs_mm': {'type': ['array', 'string']},
                'bends': {'type': 'array'},
                'default_radius_mm': {'type': 'number', 'default': 1.0},
                'default_angle_degrees': {'type': 'number', 'default': 90.0},
                'explicit_deduction_mm': {'type': 'number'},
                'explicit_k_factor': {'type': 'number'},
            },
        },
        'handler': _tool_calculate_sheet_blank_length,
    },
    {
        'name': 'calibrate_bend_deduction',
        'description': '由车间试折样件外边长与实测展开总长反推每弯扣除 BD 与等效 K 因子，输出合理性核查与待确认规则建议。',
        'inputSchema': {
            'type': 'object',
            'required': ['thickness_mm', 'legs_mm', 'measured_flat_mm'],
            'properties': {
                'thickness_mm': {'type': 'number'},
                'radius_mm': {'type': 'number', 'default': 1.0},
                'angle_degrees': {'type': 'number', 'default': 90.0},
                'legs_mm': {'type': ['array', 'string']},
                'measured_flat_mm': {'type': 'number'},
                'bend_count': {'type': 'integer'},
            },
        },
        'handler': _tool_calibrate_bend_deduction,
    },
    {
        'name': 'estimate_weldment_frame',
        'description': '估算方管/矩形管/圆管/角钢机架理论净重、外表面喷塑面积(m²)、角焊缝长度、焊丝保护气消耗及参考工时成本。',
        'inputSchema': {
            'type': 'object',
            'required': ['tube_rows'],
            'properties': {
                'tube_rows': {'type': 'array'},
                'sets_qty': {'type': 'integer', 'default': 1},
                'density_g_cm3': {'type': 'number', 'default': 7.85},
                'material_rmb_per_kg': {'type': 'number', 'default': 5.2},
                'welder_rmb_per_hour': {'type': 'number', 'default': 65.0},
                'powder_coat_rmb_per_m2': {'type': 'number', 'default': 28.0},
            },
        },
        'handler': _tool_estimate_weldment_frame,
    },
    {
        'name': 'clean_laser_dxf',
        'description': '对激光下料 DXF 执行闭合/重线/非切割文字折弯线体检，并可安全导出净化副本（绝不改动原图）。',
        'inputSchema': {
            'type': 'object',
            'required': ['dxf_path'],
            'properties': {
                'dxf_path': {'type': 'string'},
                'out_dxf_path': {'type': 'string'},
                'merge_tol_mm': {'type': 'number', 'default': 0.05},
                'gap_close_tol_mm': {'type': 'number', 'default': 0.15},
                'min_seg_mm': {'type': 'number', 'default': 0.05},
                'strip_non_cutting': {'type': 'boolean', 'default': True},
                'dry_run': {'type': 'boolean', 'default': False},
            },
        },
        'handler': _tool_clean_laser_dxf,
    },
    {
        'name': 'check_beam_deflection',
        'description': '校核方管/矩形管/圆管/实心轴在不同工况与材料下的最大挠度与弯曲安全系数，超限时自动推荐标准升级规格。',
        'inputSchema': {
            'type': 'object',
            'required': ['section_spec', 'span_mm', 'load_kg'],
            'properties': {
                'section_spec': {'type': 'string'},
                'span_mm': {'type': 'number'},
                'load_kg': {'type': 'number'},
                'load_case': {'type': 'string', 'enum': ['simply_supported_uniform', 'simply_supported_center', 'cantilever_tip'], 'default': 'simply_supported_uniform'},
                'material': {'type': 'string', 'default': 'Q235B'},
                'beam_count': {'type': 'integer', 'default': 1},
                'include_self_weight': {'type': 'boolean', 'default': True},
                'allowable_ratio': {'type': 'number'},
                'min_safety_factor': {'type': 'number', 'default': 2.0},
            },
        },
        'handler': _tool_check_beam_deflection,
    },
    {
        'name': 'evaluate_iso_fit',
        'description': 'GB/T 1800.2 / ISO 286 轴孔配合公差查表与典型机械装配推荐（输出上下偏差、配合性质与图面标注）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'nominal_mm': {'type': 'number', 'default': 25.0},
                'hole_zone': {'type': 'string', 'default': 'H7'},
                'shaft_zone': {'type': 'string', 'default': 'g6'},
                'application': {'type': 'string'},
            },
        },
        'handler': _tool_evaluate_iso_fit,
    },
    {
        'name': 'rollup_machine_quote',
        'description': '汇总整机钣金套料加工、焊接喷塑机架、外购件与装配调试人工及税费利润，生成透明报价估算（未报价外购件不虚构单价）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'five_sheets_manifest': {'type': ['object', 'string']},
                'laser_manifest': {'type': ['object', 'string']},
                'sets_qty': {'type': 'integer', 'default': 1},
                'purchased_unit_prices': {'type': 'object'},
                'assembly_hours': {'type': 'number', 'default': 8.0},
                'assembly_rate_rmb_per_h': {'type': 'number', 'default': 75.0},
                'overhead_pct': {'type': 'number', 'default': 10.0},
                'profit_pct': {'type': 'number', 'default': 15.0},
                'tax_pct': {'type': 'number', 'default': 13.0},
                'order': {'type': 'string'},
                'revision': {'type': 'string'},
            },
        },
        'handler': _tool_rollup_machine_quote,
    },
    {
        'name': 'calculate_belt_chain_drive',
        'description': '计算滚子链条强制偶数链节与反推精确中心距、环形同步带标准长匹配及平面输送带内周长与张紧行程。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'mode': {'type': 'string', 'enum': ['roller_chain', 'timing_belt', 'flat_belt'], 'default': 'roller_chain'},
                'chain_no': {'type': 'string', 'default': '08B'},
                'rows': {'type': 'integer', 'default': 1},
                'profile': {'type': 'string', 'default': 'HTD-5M'},
                'z1': {'type': 'integer', 'default': 15},
                'z2': {'type': 'integer', 'default': 15},
                'target_center_mm': {'type': 'number', 'default': 350.0},
                'd_drive_mm': {'type': 'number', 'default': 113.0},
                'd_tail_mm': {'type': 'number', 'default': 89.0},
                'center_distance_mm': {'type': 'number', 'default': 2000.0},
                'belt_width_mm': {'type': 'number', 'default': 600.0},
                'thickness_mm': {'type': 'number', 'default': 2.0},
                'takeup_stroke_mm': {'type': 'number', 'default': 40.0},
                'material': {'type': 'string', 'default': '绿色PVC'},
                'qty': {'type': 'integer', 'default': 1},
            },
        },
        'handler': _tool_calculate_belt_chain_drive,
    },
    {
        'name': 'rollup_pneumatic_kit',
        'description': '核算多工位气缸平均/并发峰值耗气量 (L/min ANR)，自动汇总调速阀、磁性开关、浮动接头、阀岛、二联件与PU气管防漏买清单。',
        'inputSchema': {
            'type': 'object',
            'required': ['cylinders'],
            'properties': {
                'cylinders': {'type': 'array'},
                'supply_pressure_mpa': {'type': 'number', 'default': 0.5},
                'tubing_meters_per_cyl': {'type': 'number', 'default': 3.5},
                'spare_fitting_ratio': {'type': 'number', 'default': 0.10},
                'sets_qty': {'type': 'integer', 'default': 1},
            },
        },
        'handler': _tool_rollup_pneumatic_kit,
    },
    {
        'name': 'audit_pem_fasteners',
        'description': '只读核查展开 DXF 上的压铆螺母(S/CLS)、压铆螺柱(BSO/FH)与拉铆螺母底孔孔径、最小板厚及孔心距边防鼓包风险，或速查标准底孔。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'dxf_path': {'type': 'string'},
                'spec_code': {'type': 'string'},
                'sheet_thickness_mm': {'type': 'number'},
                'expected_specs': {'type': 'array', 'items': {'type': 'string'}},
                'sets_qty': {'type': 'integer', 'default': 1},
            },
        },
        'handler': _tool_audit_pem_fasteners,
    },
    {
        'name': 'export_machined_steps',
        'description': '只读扫描总装或零件列表，自动剔除紧固件与外购标准件，按 {图号_}{名称}_{材质}_x{数量}.step 批量导出机加 3D 数模。',
        'inputSchema': {
            'type': 'object',
            'required': ['out_dir'],
            'properties': {
                'sources': {'type': ['string', 'array']},
                'out_dir': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'sets_qty': {'type': 'integer', 'default': 1},
                'skip_purchased': {'type': 'boolean', 'default': True},
                'skip_sheet_metal': {'type': 'boolean', 'default': False},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_export_machined_steps,
    },
    {
        'name': 'plan_shipping_crates',
        'description': '计算设备分段发货拆解、免熏蒸木箱/托盘外廓毛重叉车距，并针对 4.2m/6.8m/9.6m 货车与 20GP/40GP/40HQ 海运柜做超宽超高预警。',
        'inputSchema': {
            'type': 'object',
            'required': ['length_mm', 'width_mm', 'height_mm', 'net_weight_kg'],
            'properties': {
                'length_mm': {'type': 'number'},
                'width_mm': {'type': 'number'},
                'height_mm': {'type': 'number'},
                'net_weight_kg': {'type': 'number'},
                'max_section_length_mm': {'type': 'number', 'default': 2250.0},
                'vehicle': {'type': 'string', 'default': '6.8m货车'},
                'packaging': {'type': 'string', 'enum': ['wooden_crate', 'wooden_pallet', 'bare_skid'], 'default': 'wooden_crate'},
                'sets_qty': {'type': 'integer', 'default': 1},
                'order': {'type': 'string'},
                'output_html': {'type': 'string'},
            },
        },
        'handler': _tool_plan_shipping_crates,
    },
    {
        'name': 'get_shop_floor_lessons',
        'description': '按机型查询、追加或删除车间历史踩坑防呆知识库条目（与放行红绿灯面板共享）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['list', 'add', 'delete'], 'default': 'list'},
                'machine_pack': {'type': 'string'},
                'include_general': {'type': 'boolean', 'default': True},
                'title': {'type': 'string'},
                'detail': {'type': 'string'},
                'severity': {'type': 'string', 'enum': ['must_check', 'tip'], 'default': 'must_check'},
                'lesson_id': {'type': 'string'},
                'settings_file': {'type': 'string'},
            },
        },
        'handler': _tool_get_shop_floor_lessons,
    },
    {
        'name': 'scan_external_standard_part',
        'description': '只读扫描下载的 STEP/X_T/IGES/SLDASM/SLDPRT，识别 3D Interconnect 锁与定子(固定)/动子(活动)及推荐行程（不改原文件）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'source_path': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_scan_external_standard_part,
    },
    {
        'name': 'mobilize_standard_part',
        'description': '将外部死块标准件在独立目录改造为可拖动/摆动 .SLDASM，自动拆多实体、加极限距离/角度配合、创建缩回/中位/伸出配置并标记外购件属性。',
        'inputSchema': {
            'type': 'object',
            'required': ['out_dir'],
            'properties': {
                'source_path': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'motion_type': {'type': 'string', 'enum': ['linear', 'rotary'], 'default': 'linear'},
                'axis': {'type': 'string', 'enum': ['X', 'Y', 'Z'], 'default': 'Z'},
                'min_travel': {'type': 'number', 'default': 0.0},
                'max_travel': {'type': 'number', 'default': 100.0},
                'flip_direction': {'type': 'boolean', 'default': False},
                'fixed_items': {'type': 'array', 'items': {'type': 'string'}},
                'moving_items': {'type': 'array', 'items': {'type': 'string'}},
                'model_code': {'type': 'string'},
                'brand': {'type': 'string'},
                'category': {'type': 'string', 'default': '气缸'},
                'create_configurations': {'type': 'boolean', 'default': True},
                'save_to_library': {'type': 'boolean', 'default': False},
                'library_dir': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_mobilize_standard_part,
    },
    {
        'name': 'manage_mobilized_standard_parts',
        'description': '检索或管理本机可动标准件复用库中的已改造气缸/导轨/铰链。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['list', 'delete'], 'default': 'list'},
                'keyword': {'type': 'string'},
                'entry_id': {'type': 'string'},
                'library_dir': {'type': 'string'},
            },
        },
        'handler': _tool_manage_mobilized_standard_parts,
    },
    {
        'name': 'toggle_assembly_flexible_subassemblies',
        'description': '扫描总装中被锁成刚性的标准件子装配体，或在隔离副本中一键切换为柔性 (Flexible) 与指定极限配置。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['inspect', 'update'], 'default': 'inspect'},
                'asm_path': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'target_subassemblies': {'type': 'array', 'items': {'type': 'string'}},
                'solving': {'type': 'string', 'enum': ['flexible', 'rigid'], 'default': 'flexible'},
                'target_configuration': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_toggle_assembly_flexible_subassemblies,
    },
    {
        'name': 'batch_rename_assembly_tree',
        'description': '在隔离新目录内对 SolidWorks 装配/零件/工程图树按订单图号规范批量重命名、自动保留外购件原名并刷新父装配/工程图引用（源目录零改动）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['plan', 'execute'], 'default': 'execute'},
                'source_dir': {'type': 'string'},
                'sources': {'type': 'array'},
                'out_dir': {'type': 'string'},
                'order_prefix': {'type': 'string', 'default': 'QL2601'},
                'group_code': {'type': 'string', 'default': '01'},
                'start_seq': {'type': 'integer', 'default': 1},
                'seq_digits': {'type': 'integer', 'default': 2},
                'skip_purchased': {'type': 'boolean', 'default': True},
                'pair_drawings': {'type': 'boolean', 'default': True},
                'sync_dwg_no_property': {'type': 'boolean', 'default': True},
                'sw_exe': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_batch_rename_assembly_tree,
    },
    {
        'name': 'manage_purchased_price_catalog',
        'description': '查询、匹配或录入更新本厂外购件历史采购单价与供应商物料库（自动检测超期报价，联动整机总报价）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['list', 'upsert', 'delete', 'match'], 'default': 'list'},
                'keyword': {'type': 'string'},
                'name': {'type': 'string'},
                'spec': {'type': 'string'},
                'unit_price_rmb': {'type': 'number'},
                'brand': {'type': 'string'},
                'supplier': {'type': 'string'},
                'sku': {'type': 'string'},
                'unit': {'type': 'string'},
                'quoted_date': {'type': 'string'},
                'entry_id': {'type': 'string'},
                'expiry_days': {'type': 'integer', 'default': 180},
                'catalog_file': {'type': 'string'},
            },
        },
        'handler': _tool_manage_purchased_price_catalog,
    },
    {
        'name': 'generate_drawing_fai_balloon',
        'description': '只读提取 DXF 工程图标注尺寸与 ISO/对称/非对称公差，自动打红圈气泡号 PNG 并生成带公式的 FAI 首件检验表（源 DXF 零改动）。',
        'inputSchema': {
            'type': 'object',
            'required': ['dxf_path', 'out_dir'],
            'properties': {
                'dxf_path': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'part_name': {'type': 'string'},
                'dwg_no': {'type': 'string'},
                'render_balloon_png': {'type': 'boolean', 'default': True},
                'export_excel': {'type': 'boolean', 'default': True},
            },
        },
        'handler': _tool_generate_drawing_fai_balloon,
    },
    {
        'name': 'audit_gdt_and_dfa_clearance',
        'description': '审查机加图纸 GD&T 基准引用与配合粗糙度一致性，以及 DFA 紧固件套筒/内六角扳手径向防撞与轴向抽拔空间。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'dxf_path': {'type': 'string'},
                'gdt_payload': {'type': 'object'},
                'fasteners': {'type': 'array'},
            },
        },
        'handler': _tool_audit_gdt_and_dfa_clearance,
    },
    {
        'name': 'bundle_drawings_by_bom_pdf',
        'description': '将零散工程图 PDF 按 BOM 装配顺序合并为带目录书签合订本，并按 A2/A3/A4 图幅自动分包以便文印店批量出图。',
        'inputSchema': {
            'type': 'object',
            'required': ['drawing_dir', 'out_dir'],
            'properties': {
                'drawing_dir': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'bom_rows': {'type': 'array'},
                'order': {'type': 'string'},
                'revision': {'type': 'string'},
                'split_by_sheet_size': {'type': 'boolean', 'default': True},
            },
        },
        'handler': _tool_bundle_drawings_by_bom_pdf,
    },
    {
        'name': 'export_customer_envelope_step',
        'description': '为客户布局确认导出脱敏简化外廓 .STEP（隐藏内部核心机构/细碎紧固件并剥离单价/供应商属性，源模型零改动）。',
        'inputSchema': {
            'type': 'object',
            'required': ['out_dir'],
            'properties': {
                'source_path': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'keep_outer_envelope_only': {'type': 'boolean', 'default': True},
                'strip_internal_fasteners': {'type': 'boolean', 'default': True},
                'strip_custom_properties': {'type': 'boolean', 'default': True},
                'sw_exe': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_export_customer_envelope_step,
    },
    {
        'name': 'read_active_solidworks_doc',
        'description': '只读连接当前正在运行的 SolidWorks 会话并获取激活文档路径、类型、当前配置、选中组件与自定义属性（绝不冷启动 SW）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_read_active_solidworks_doc,
    },
    {
        'name': 'manage_order_project_hub',
        'description': '保存、读取、搜索或删除以订单号为主线的持久化项目总档案（含 BOM、模型路径与放行进度）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'action': {'type': 'string', 'enum': ['list', 'save', 'load', 'delete'], 'default': 'list'},
                'order_id': {'type': 'string'},
                'state': {'type': 'object'},
                'keyword': {'type': 'string'},
                'projects_dir': {'type': 'string'},
            },
        },
        'handler': _tool_manage_order_project_hub,
    },
    {
        'name': 'extract_cad_thumbnail_info',
        'description': '无需启动 SolidWorks，抽取 .SLDPRT/.SLDASM/.SLDDRW 内嵌缩略图或解析 .STEP 实体/曲面复杂度，并提示重型数模。',
        'inputSchema': {
            'type': 'object',
            'required': ['file_path'],
            'properties': {
                'file_path': {'type': 'string'},
                'cache_dir': {'type': 'string'},
            },
        },
        'handler': _tool_extract_cad_thumbnail_info,
    },
    {
        'name': 'run_live_cad_smoke_selftest',
        'description': '对真实模型或 STEP 运行 5 关只读 SolidWorks COM 集成排雷自检（会话回收/单位/中英文基准面/3DI/属性与质量回读）。',
        'inputSchema': {
            'type': 'object',
            'properties': {
                'source_path': {'type': 'string'},
                'sw_exe': {'type': 'string'},
                'out_dir': {'type': 'string'},
                'reuse_existing': {'type': 'boolean', 'default': False},
                'offline_fixture': {'type': ['object', 'string']},
            },
        },
        'handler': _tool_run_live_cad_smoke_selftest,
    },
]

RESOURCES: list[dict[str, str]] = [
    {
        'uri': 'solidworks://craft-config',
        'name': 'Factory Craft Settings',
        'description': '本厂折弯扣除规则、材料密度与批量导出默认配置 JSON。',
        'mimeType': 'application/json',
    },
    {
        'uri': 'solidworks://capabilities',
        'name': 'SolidWorks AI Capabilities Registry',
        'description': '工程能力矩阵与当前验证边界说明 JSON。',
        'mimeType': 'application/json',
    },
]


_PATH_ARGUMENT_KEYS: frozenset[str] = frozenset({
    'asm_path',
    'out_dir',
    'output_path',
    'source',
    'sources',
    'source_root',
    'destination',
    'template_dir',
    'laser_manifest',
    'five_sheets_manifest',
    'offline_fixture',
    'offline_laser_fixture',
    'dxf_path',
    'out_dxf_path',
    'bend_reference_dxf',
    'file_path',
    'path',
    'old_path',
    'new_path',
    'old_source',
    'new_source',
    'baseline_path',
    'candidate_path',
    'pack_dir',
    'write_dir',
    'order_dir',
    'master_dir',
    'destination_dir',
    'library_dir',
    'source_dir',
    'output_html',
    'settings_file',
    'source_path',
    'drawing_dir',
    'catalog_file',
    'projects_dir',
    'cache_dir',
    'query',
})


def _parse_allowed_roots(allowed_roots: Sequence[str | Path] | None = None) -> tuple[Path, ...]:
    if allowed_roots is None:
        env_raw = os.environ.get('SOLIDWORKS_AI_MCP_ALLOWED_ROOTS', '').strip()
        items: list[str | Path] = [part for part in env_raw.split(os.pathsep) if part.strip()] if env_raw else []
    else:
        items = [item for item in allowed_roots if str(item).strip()]
    return tuple(Path(item).expanduser().resolve() for item in items)


class MCPServer:
    """Zero-dependency JSON-RPC 2.0 MCP server implementation."""

    def __init__(self, *, allowed_roots: Sequence[str | Path] | None = None) -> None:
        self._handlers: dict[str, Callable[[dict[str, Any]], Any]] = {
            spec['name']: spec['handler'] for spec in TOOL_SPECS
        }
        self._allowed_roots: tuple[Path, ...] = _parse_allowed_roots(allowed_roots)

    def _validate_path_arguments(self, arguments: dict[str, Any]) -> None:
        if not self._allowed_roots:
            return

        def _ensure_within_roots(raw: str | Path) -> None:
            resolved = Path(str(raw)).expanduser().resolve()
            if not any(resolved.is_relative_to(root) for root in self._allowed_roots):
                raise ValueError(f'路径超出 MCP 允许工作区范围：{raw}')

        for key in _PATH_ARGUMENT_KEYS:
            val = arguments.get(key)
            if isinstance(val, (str, Path)):
                if str(val).strip():
                    _ensure_within_roots(val)
            elif isinstance(val, (list, tuple)):
                for elem in val:
                    if isinstance(elem, (str, Path)) and str(elem).strip():
                        _ensure_within_roots(elem)

    def handle_message(self, msg: dict[str, Any]) -> dict[str, Any] | None:
        if not isinstance(msg, dict):
            return self._error(None, -32600, 'Invalid Request')

        req_id = msg.get('id')
        method = str(msg.get('method') or '')
        params = msg.get('params')
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return None if req_id is None else self._error(req_id, -32602, 'Invalid params: object expected')

        if method == 'notifications/initialized' or (method.startswith('notifications/') and req_id is None):
            return None

        if method == 'initialize':
            req_ver = str(params.get('protocolVersion') or PROTOCOL_VERSION)
            return {
                'jsonrpc': '2.0',
                'id': req_id,
                'result': {
                    'protocolVersion': req_ver if req_ver else PROTOCOL_VERSION,
                    'capabilities': {
                        'tools': {'listChanged': False},
                        'resources': {'subscribe': False, 'listChanged': False},
                    },
                    'serverInfo': SERVER_INFO,
                },
            }

        if method == 'ping':
            return {'jsonrpc': '2.0', 'id': req_id, 'result': {}}

        if method == 'tools/list':
            tools = [
                {
                    'name': s['name'],
                    'description': s['description'],
                    'inputSchema': s['inputSchema'],
                }
                for s in TOOL_SPECS
            ]
            return {'jsonrpc': '2.0', 'id': req_id, 'result': {'tools': tools}}

        if method == 'tools/call':
            name = str(params.get('name') or '')
            arguments = params.get('arguments') or {}
            if not isinstance(arguments, dict):
                return self._error(req_id, -32602, 'tools/call arguments must be an object')
            handler = self._handlers.get(name)
            if handler is None:
                return {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'content': [{'type': 'text', 'text': _json_text({'error': f'未知工具：{name}'})}],
                        'isError': True,
                    },
                }
            try:
                self._validate_path_arguments(arguments)
                with contextlib.redirect_stdout(sys.stderr):
                    res = handler(arguments)
                return {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'content': [{'type': 'text', 'text': _json_text(res)}],
                        'isError': False,
                    },
                }
            except Exception as exc:
                return {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {
                        'content': [{'type': 'text', 'text': _json_text({'error': str(exc)})}],
                        'isError': True,
                    },
                }

        if method == 'resources/list':
            return {'jsonrpc': '2.0', 'id': req_id, 'result': {'resources': RESOURCES}}

        if method == 'resources/read':
            uri = str(params.get('uri') or '')
            try:
                with contextlib.redirect_stdout(sys.stderr):
                    if uri == 'solidworks://craft-config':
                        from factory_craft_settings import load_craft_config
                        body = _json_text(load_craft_config())
                    elif uri == 'solidworks://capabilities':
                        from project_workbench import capabilities
                        body = _json_text(capabilities())
                    else:
                        return self._error(req_id, -32602, f'Unknown resource URI: {uri}')
                return {
                    'jsonrpc': '2.0',
                    'id': req_id,
                    'result': {'contents': [{'uri': uri, 'mimeType': 'application/json', 'text': body}]},
                }
            except Exception as exc:
                return self._error(req_id, -32603, str(exc))

        if req_id is None:
            return None
        return self._error(req_id, -32601, f'Method not found: {method}')

    @staticmethod
    def _error(req_id: Any, code: int, message: str) -> dict[str, Any]:
        return {'jsonrpc': '2.0', 'id': req_id, 'error': {'code': int(code), 'message': str(message)}}


def _read_message(stream: BinaryIO) -> tuple[str | None, dict[str, Any] | None]:
    while True:
        line = stream.readline()
        if not line:
            return None, None
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.lower().startswith(b'content-length:'):
            headers = {'content-length': int(stripped.split(b':', 1)[1].strip())}
            while True:
                hline = stream.readline()
                if not hline or hline in (b'\r\n', b'\n'):
                    break
                if b':' in hline:
                    k, v = hline.split(b':', 1)
                    headers[k.strip().decode('ascii', errors='ignore').lower()] = v.strip().decode('ascii', errors='ignore')
            length = int(headers['content-length'])
            payload = stream.read(length)
            if not payload:
                return None, None
            return 'lsp', json.loads(payload.decode('utf-8-sig'))
        return 'jsonl', json.loads(stripped.decode('utf-8-sig'))


def _write_message(stream: BinaryIO, framing: str, payload: dict[str, Any]) -> None:
    raw = json.dumps(payload, ensure_ascii=False).encode('utf-8')
    if framing == 'lsp':
        header = f'Content-Length: {len(raw)}\r\n\r\n'.encode('ascii')
        stream.write(header + raw)
    else:
        stream.write(raw + b'\n')
    stream.flush()


def serve_stdio(
    stdin_bin: BinaryIO | None = None,
    stdout_bin: BinaryIO | None = None,
    *,
    allowed_roots: Sequence[str | Path] | None = None,
) -> None:
    """Run blocking JSON-RPC 2.0 MCP loop on binary stdin/stdout until EOF."""
    in_s = stdin_bin if stdin_bin is not None else sys.stdin.buffer
    out_s = stdout_bin if stdout_bin is not None else sys.stdout.buffer
    server = MCPServer(allowed_roots=allowed_roots)

    while True:
        try:
            framing, msg = _read_message(in_s)
        except Exception as exc:
            _write_message(out_s, 'jsonl', MCPServer._error(None, -32700, f'Parse error: {exc}'))
            continue
        if framing is None or msg is None:
            break
        resp = server.handle_message(msg)
        if resp is not None:
            _write_message(out_s, framing, resp)
