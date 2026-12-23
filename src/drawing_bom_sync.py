# -*- coding: utf-8 -*-
"""图纸/BOM 与三维模型同步检查器（F5）。

纯离线比对模块 — 不调用 COM/SolidWorks，不自动修复，仅报告差异供人工审核。
"""

from __future__ import annotations

import math
import platform
import re
from datetime import datetime, timezone
from typing import Any

# ---------------------------------------------------------------------------
# 内部工具
# ---------------------------------------------------------------------------

_MATERIAL_STRIP_RE = re.compile(r'[板棒管材料\s]+$')


def _normalize_pn(pn: str) -> str:
    """零件号标准化：去首尾空格、转大写。"""
    return str(pn).strip().upper()


def _normalize_material(mat: str) -> str:
    """材料标准化：去空格和常见后缀，用于模糊匹配核心牌号。"""
    core = ''.join(str(mat).split())
    return _MATERIAL_STRIP_RE.sub('', core)


def _parse_date(val: str | None) -> datetime | None:
    """尽力解析 ISO 日期/日期时间字符串，失败返回 None。"""
    if not val:
        return None
    text = str(val).strip()
    for fmt in ('%Y-%m-%dT%H:%M:%S%z', '%Y-%m-%dT%H:%M:%S', '%Y-%m-%d'):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


# ---------------------------------------------------------------------------
# 公共接口
# ---------------------------------------------------------------------------


def compare_model_vs_drawing(model_data: dict, drawing_data: dict) -> dict:
    """比较单个零件的模型尺寸与图纸标注尺寸，返回差异报告。

    Args:
        model_data: 模型侧数据（part_id, part_number, dimensions_mm, material, modified_at …）。
        drawing_data: 图纸侧数据（annotated_dimensions_mm, title_block …）。

    Returns:
        包含 in_sync / dimension_mismatches / material_match / title_block_issues / status 的字典。
    """
    if not isinstance(model_data, dict) or not isinstance(drawing_data, dict):
        raise ValueError('model_data 和 drawing_data 必须是字典')

    part_id = model_data.get('part_id', drawing_data.get('part_id', ''))
    part_number = model_data.get('part_number', drawing_data.get('part_number', ''))

    # --- 尺寸对比 ---
    model_dims: dict = model_data.get('dimensions_mm') or {}
    drawing_dims: dict = drawing_data.get('annotated_dimensions_mm') or {}
    dim_mismatches: list[dict] = []
    all_dim_keys = sorted(set(model_dims.keys()) | set(drawing_dims.keys()))
    for name in all_dim_keys:
        m_val = model_dims.get(name)
        d_val = drawing_dims.get(name)
        if m_val is None or d_val is None:
            # 只在两侧都有值时比对
            continue
        m_f, d_f = float(m_val), float(d_val)
        if not math.isclose(m_f, d_f, rel_tol=1e-4):
            dim_mismatches.append({
                'name': name,
                'model_mm': m_f,
                'drawing_mm': d_f,
                'delta_mm': round(abs(m_f - d_f), 4),
            })

    # --- 材料对比 ---
    model_mat = str(model_data.get('material') or '')
    title_block: dict = drawing_data.get('title_block') or {}
    drawing_mat = str(title_block.get('material') or '')
    material_match = _normalize_material(model_mat) == _normalize_material(drawing_mat) if (model_mat and drawing_mat) else True

    # --- 标题栏问题 ---
    title_block_issues: list[str] = []

    # 修改日期新旧
    model_ts = _parse_date(model_data.get('modified_at'))
    drw_date = _parse_date(title_block.get('modified_date'))
    if model_ts and drw_date:
        # 比较时若 drw_date 无时区信息则去掉 model_ts 的时区
        drw_naive = drw_date.replace(tzinfo=None)
        model_naive = model_ts.replace(tzinfo=None)
        if drw_naive < model_naive:
            title_block_issues.append(
                f'图纸修改日期({title_block.get("modified_date")})早于模型修改时间({model_data.get("modified_at")})'
            )

    # 零件号一致
    tb_pn = _normalize_pn(title_block.get('part_number', ''))
    if tb_pn and _normalize_pn(part_number) and tb_pn != _normalize_pn(part_number):
        title_block_issues.append(
            f'标题栏零件号({title_block.get("part_number")})与模型零件号({part_number})不一致'
        )

    # 材料不完全一致（即使模糊匹配过了，仍报告精确差异）
    if model_mat and drawing_mat and model_mat.strip() != drawing_mat.strip():
        title_block_issues.append(
            f'材料名称存在差异：模型({model_mat.strip()}) vs 图纸({drawing_mat.strip()})'
        )

    in_sync = (not dim_mismatches) and material_match and (not title_block_issues)
    if in_sync:
        status = 'in_sync'
    elif dim_mismatches:
        status = 'mismatch'
    else:
        status = 'review_required'

    return {
        'part_id': part_id,
        'part_number': part_number,
        'in_sync': in_sync,
        'dimension_mismatches': dim_mismatches,
        'material_match': material_match,
        'title_block_issues': title_block_issues,
        'status': status,
    }


def check_bom_vs_assembly(bom_entries: list, assembly_parts: list) -> dict:
    """比较 BOM 条目与装配体实际组件清单，返回差异报告。

    Args:
        bom_entries: BOM 侧条目列表 [{part_number, description, quantity, material}]。
        assembly_parts: 装配体侧条目 [{part_number, description, quantity, material, module}]。

    Returns:
        包含 quantity_mismatches / missing_from_bom / extra_in_bom / description_mismatches / status 的字典。
    """
    bom_map: dict[str, dict] = {}
    for entry in (bom_entries or []):
        key = _normalize_pn(entry.get('part_number', ''))
        if key:
            bom_map[key] = entry

    asm_map: dict[str, dict] = {}
    for part in (assembly_parts or []):
        key = _normalize_pn(part.get('part_number', ''))
        if key:
            asm_map[key] = part

    all_keys = sorted(set(bom_map.keys()) | set(asm_map.keys()))
    qty_mismatches: list[dict] = []
    missing_from_bom: list[dict] = []
    extra_in_bom: list[dict] = []
    desc_mismatches: list[dict] = []
    in_sync_count = 0

    for key in all_keys:
        bom_entry = bom_map.get(key)
        asm_entry = asm_map.get(key)

        if bom_entry and not asm_entry:
            extra_in_bom.append({
                'part_number': bom_entry.get('part_number', key),
                'description': bom_entry.get('description', ''),
                'reason': 'BOM有但装配体无此零件',
            })
            continue

        if asm_entry and not bom_entry:
            missing_from_bom.append({
                'part_number': asm_entry.get('part_number', key),
                'description': asm_entry.get('description', ''),
                'reason': '装配体已有但BOM未列',
            })
            continue

        # 两侧都有
        bom_qty = int(bom_entry.get('quantity', 0))
        asm_qty = int(asm_entry.get('quantity', 0))
        if bom_qty != asm_qty:
            qty_mismatches.append({
                'part_number': bom_entry.get('part_number', key),
                'bom_qty': bom_qty,
                'assembly_qty': asm_qty,
                'delta': asm_qty - bom_qty,
            })

        bom_desc = str(bom_entry.get('description', '')).strip()
        asm_desc = str(asm_entry.get('description', '')).strip()
        if bom_desc and asm_desc and bom_desc != asm_desc:
            desc_mismatches.append({
                'part_number': bom_entry.get('part_number', key),
                'bom_desc': bom_desc,
                'assembly_desc': asm_desc,
            })

        if bom_qty == asm_qty and not (bom_desc and asm_desc and bom_desc != asm_desc):
            in_sync_count += 1

    has_issues = bool(qty_mismatches or missing_from_bom or extra_in_bom)
    return {
        'in_sync_count': in_sync_count,
        'total_bom': len(bom_entries or []),
        'total_assembly': len(assembly_parts or []),
        'quantity_mismatches': qty_mismatches,
        'missing_from_bom': missing_from_bom,
        'extra_in_bom': extra_in_bom,
        'description_mismatches': desc_mismatches,
        'status': 'in_sync' if not has_issues else 'mismatch',
    }


def find_missing_drawings(assembly_parts: list, available_drawings: list) -> dict:
    """查找装配体中有但缺少对应工程图的零件。

    Args:
        assembly_parts: [{part_number, type, module}]  — type='purchased' 的零件跳过。
        available_drawings: [{part_number, drawing_path, modified_at}]。

    Returns:
        包含 covered / missing / stale / coverage_pct / status 的字典。
    """
    drw_map: dict[str, dict] = {}
    for drw in (available_drawings or []):
        key = _normalize_pn(drw.get('part_number', ''))
        if key:
            drw_map[key] = drw

    covered: list[dict] = []
    missing: list[dict] = []
    stale: list[dict] = []

    checkable = 0
    for part in (assembly_parts or []):
        ptype = str(part.get('type', '')).lower()
        if ptype == 'purchased':
            # 外购件不需要工程图
            continue
        checkable += 1
        key = _normalize_pn(part.get('part_number', ''))
        drw = drw_map.get(key)
        if drw is None:
            missing.append({
                'part_number': part.get('part_number', key),
                'module': part.get('module', ''),
                'reason': '缺少工程图',
            })
        else:
            covered.append({
                'part_number': part.get('part_number', key),
                'drawing_path': drw.get('drawing_path', ''),
            })
            # 检查陈旧性
            drw_dt = _parse_date(drw.get('modified_at'))
            part_dt = _parse_date(part.get('modified_at'))
            if drw_dt and part_dt:
                drw_naive = drw_dt.replace(tzinfo=None)
                part_naive = part_dt.replace(tzinfo=None)
                if drw_naive < part_naive:
                    stale.append({
                        'part_number': part.get('part_number', key),
                        'drawing_path': drw.get('drawing_path', ''),
                        'reason': f'图纸修改日期早于零件修改日期',
                    })

    coverage_pct = round(len(covered) / checkable * 100, 2) if checkable > 0 else 100.0
    complete = (not missing) and (not stale)
    return {
        'covered': covered,
        'missing': missing,
        'stale': stale,
        'coverage_pct': coverage_pct,
        'status': 'complete' if complete else 'incomplete',
    }


def full_sync_check(
    model_parts: list,
    drawing_parts: list,
    bom_entries: list,
    assembly_parts: list,
    available_drawings: list,
) -> dict:
    """综合同步检查：尺寸同步 + BOM 同步 + 图纸覆盖率。

    Returns:
        包含 schema_version / checks / summary / status / production_approved 的字典。
    """
    # --- 尺寸同步 ---
    out_of_sync: list[dict] = []
    in_sync_count = 0
    drw_map: dict[str, dict] = {_normalize_pn(d.get('part_id', '')): d for d in (drawing_parts or []) if d}
    for m in (model_parts or []):
        key = _normalize_pn(m.get('part_id', ''))
        d = drw_map.get(key)
        if d is None:
            continue
        result = compare_model_vs_drawing(m, d)
        if result['in_sync']:
            in_sync_count += 1
        else:
            out_of_sync.append(result)

    # --- BOM 同步 ---
    bom_sync = check_bom_vs_assembly(bom_entries, assembly_parts)

    # --- 图纸覆盖率 ---
    drawing_coverage = find_missing_drawings(assembly_parts, available_drawings)

    # --- 汇总 ---
    total_parts = len(model_parts or [])
    dim_mismatch_count = len(out_of_sync)
    bom_mismatch_count = (
        len(bom_sync.get('quantity_mismatches', []))
        + len(bom_sync.get('missing_from_bom', []))
        + len(bom_sync.get('extra_in_bom', []))
    )
    missing_drawing_count = len(drawing_coverage.get('missing', []))
    stale_drawing_count = len(drawing_coverage.get('stale', []))
    fully_synced = in_sync_count

    all_ok = (
        dim_mismatch_count == 0
        and bom_sync['status'] == 'in_sync'
        and drawing_coverage['status'] == 'complete'
    )

    return {
        'schema_version': 1,
        'machine': platform.node(),
        'checks': {
            'dimension_sync': {
                'out_of_sync': out_of_sync,
                'in_sync_count': in_sync_count,
                'total': total_parts,
            },
            'bom_sync': bom_sync,
            'drawing_coverage': drawing_coverage,
        },
        'summary': {
            'total_parts': total_parts,
            'fully_synced': fully_synced,
            'dimension_mismatch': dim_mismatch_count,
            'bom_mismatch': bom_mismatch_count,
            'missing_drawing': missing_drawing_count,
            'stale_drawing': stale_drawing_count,
        },
        'status': 'synced' if all_ok else 'out_of_sync',
        'cad_executed': False,
        'production_approved': False,
    }


def format_sync_report(result: dict) -> str:
    """将同步检查结果格式化为中文可读报告。"""
    lines: list[str] = []
    lines.append('=' * 60)
    lines.append('  图纸/BOM 同步检查报告')
    lines.append('=' * 60)
    lines.append('')

    summary = result.get('summary', {})
    status = result.get('status', '未知')
    status_label = '✅ 全部同步' if status == 'synced' else '❌ 存在差异'
    lines.append(f'总体状态: {status_label}')
    lines.append(f'零件总数: {summary.get("total_parts", 0)}')
    lines.append(f'完全同步: {summary.get("fully_synced", 0)}')
    lines.append('')

    # 尺寸同步
    checks = result.get('checks', {})
    dim_sync = checks.get('dimension_sync', {})
    lines.append('── 尺寸同步 ──')
    lines.append(f'  同步数: {dim_sync.get("in_sync_count", 0)} / {dim_sync.get("total", 0)}')
    for item in dim_sync.get('out_of_sync', []):
        lines.append(f'  ⚠ 零件 {item.get("part_number", "?")}:')
        for mm in item.get('dimension_mismatches', []):
            lines.append(f'    - {mm["name"]}: 模型={mm["model_mm"]}mm, 图纸={mm["drawing_mm"]}mm, 差值={mm["delta_mm"]}mm')
        for issue in item.get('title_block_issues', []):
            lines.append(f'    - {issue}')
    lines.append('')

    # BOM 同步
    bom = checks.get('bom_sync', {})
    lines.append('── BOM 同步 ──')
    bom_status_label = '同步' if bom.get('status') == 'in_sync' else '不一致'
    lines.append(f'  状态: {bom_status_label}')
    lines.append(f'  BOM条目: {bom.get("total_bom", 0)}, 装配体零件: {bom.get("total_assembly", 0)}')
    for qm in bom.get('quantity_mismatches', []):
        lines.append(f'  ⚠ {qm["part_number"]}: BOM数量={qm["bom_qty"]}, 装配体数量={qm["assembly_qty"]}')
    for m in bom.get('missing_from_bom', []):
        lines.append(f'  ⚠ {m["part_number"]}: {m["reason"]}')
    for e in bom.get('extra_in_bom', []):
        lines.append(f'  ⚠ {e["part_number"]}: {e["reason"]}')
    lines.append('')

    # 图纸覆盖率
    cov = checks.get('drawing_coverage', {})
    lines.append('── 图纸覆盖率 ──')
    lines.append(f'  覆盖率: {cov.get("coverage_pct", 0)}%')
    for m in cov.get('missing', []):
        lines.append(f'  ⚠ {m["part_number"]}: {m["reason"]}')
    for s in cov.get('stale', []):
        lines.append(f'  ⚠ {s["part_number"]}: {s["reason"]}')
    lines.append('')

    lines.append(f'生产批准: {"是" if result.get("production_approved") else "否"}')
    lines.append('=' * 60)
    return '\n'.join(lines)
