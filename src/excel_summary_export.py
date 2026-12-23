# -*- coding: utf-8 -*-
"""整机采购、钣金激光下料与型材下料 Excel / CSV 汇总生成器。"""

from __future__ import annotations

import csv
import json
import math
from pathlib import Path
import re
from typing import Any

from cad_checkpoint import digest_file
from factory_craft_settings import load_craft_config
from linear_bar_nesting import plan_1d_bar_cutting
from sheet_nesting_cost import estimate_sheet_nesting_and_cost

SHEET_NAMES = ('总BOM明细', '钣金激光下料', '型材方管下料', '外购标准件采购')
COST_SHEET_NAME = '板材排样与成本估算'
BAR_CUTTING_SHEET_NAME = '型材锯切排料单'
QUOTE_SHEET_NAME = '整机成本汇总报价'


def _fmt_human_spec(text: Any) -> str:
    return str(text or '').replace('%%C', 'Ø').replace('%%c', 'Ø').strip()


def _load_manifest_arg(arg: dict[str, Any] | str | Path | None) -> dict[str, Any] | None:
    if arg is None:
        return None
    if isinstance(arg, dict):
        return arg
    p = Path(arg).expanduser().resolve(strict=True)
    data = json.loads(p.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError(f'清单格式不是 JSON 对象：{p}')
    return data


def _norm_part_key(name: str) -> str:
    stem = re.sub(r'\.(sldprt|sldasm|dxf)$', '', str(name or ''), flags=re.I)
    return re.sub(r'[\s\-_()（）]+', '', stem).lower()


def _build_weight_lookup(laser_manifest: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not isinstance(laser_manifest, dict):
        return []
    entries: list[dict[str, Any]] = []
    for key in ('sheet_parts', 'non_sheet_parts'):
        for item in laser_manifest.get(key) or ():
            if not isinstance(item, dict):
                continue
            entries.append({
                'name': str(item.get('name') or '').strip(),
                'norm': _norm_part_key(str(item.get('name') or '')),
                'material': str(item.get('material') or ''),
                'mass_kg': item.get('mass_kg'),
            })
    return entries


def _match_laser_part(bom_name: str, lookup: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not lookup or not bom_name:
        return None
    bn = _norm_part_key(bom_name)
    if not bn:
        return None
    exact = [row for row in lookup if row['norm'] == bn]
    if len(exact) == 1:
        return exact[0]
    suffix = [row for row in lookup if row['norm'] and (bn.endswith(row['norm']) or f'连接件{row["norm"]}' == bn)]
    if len(suffix) == 1:
        return suffix[0]
    contains = [row for row in lookup if len(row['norm']) >= 2 and (row['norm'] in bn or bn in row['norm'])]
    if len(contains) == 1:
        return contains[0]
    return None


def _parse_len_mm(spec: str) -> float | None:
    m = re.search(r'(\d+(?:\.\d+)?)\s*mm', spec or '', flags=re.I)
    if m:
        return float(m.group(1))
    m2 = re.search(r'\b(\d{3,4})\b', spec or '')
    return float(m2.group(1)) if m2 else None


def build_summary_tables(
    *,
    five_sheets_manifest: dict[str, Any] | str | Path | None = None,
    laser_manifest: dict[str, Any] | str | Path | None = None,
    sets_qty: int = 1,
    order: str = '',
    revision: str = '',
    craft_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build structured BOM, sheet-metal cutting, tube cutting, and purchased parts tables."""
    if isinstance(sets_qty, bool) or not isinstance(sets_qty, int) or sets_qty < 1:
        raise ValueError('sets_qty 必须是 >= 1 的正整数')

    five = _load_manifest_arg(five_sheets_manifest)
    laser = _load_manifest_arg(laser_manifest)
    if five is None and laser is None:
        raise ValueError('至少需要五张套图清单 (five_sheets_manifest) 或整机激光清单 (laser_manifest) 之一')

    cfg = craft_cfg if isinstance(craft_cfg, dict) else load_craft_config()
    bar_stock_mm = float((cfg.get('export_prefs') or {}).get('bar_stock_length_mm', 6000.0))
    if not math.isfinite(bar_stock_mm) or bar_stock_mm <= 0:
        bar_stock_mm = 6000.0

    resolved_order = str(order or (five or {}).get('order') or (laser or {}).get('order') or '').strip()
    resolved_rev = str(revision or (five or {}).get('revision') or (laser or {}).get('revision') or '').strip()

    weight_lookup = _build_weight_lookup(laser)

    # 1) 总 BOM 明细
    bom_rows: list[dict[str, Any]] = []
    if five and isinstance(five.get('bom'), list) and five['bom']:
        for idx, raw in enumerate(five['bom'], start=1):
            name = str(raw.get('name') or '').strip()
            spec = _fmt_human_spec(raw.get('spec', ''))
            remark = str(raw.get('remark') or '加工件').strip()
            unit_qty = int(raw.get('qty') or 1)
            matched = _match_laser_part(name, weight_lookup)
            unit_w = (
                round(float(matched['mass_kg']), 4)
                if matched and isinstance(matched.get('mass_kg'), (int, float)) and math.isfinite(float(matched['mass_kg']))
                else None
            )
            material = str((matched or {}).get('material') or '')
            if not material and ('钣金' in remark or any(k in name for k in ('侧板', '连接件', '挡板'))):
                material = str(((five.get('banjin') or {}).get('material_text') or '')).strip()
            total_qty = unit_qty * sets_qty
            bom_rows.append({
                'no': int(raw.get('no') or idx),
                'name': name,
                'spec': spec,
                'remark': remark,
                'unit_qty': unit_qty,
                'sets_qty': sets_qty,
                'total_qty': total_qty,
                'material': material or '按图确认',
                'unit_weight_kg': unit_w,
                'total_weight_kg': round(unit_w * total_qty, 3) if unit_w is not None else None,
            })
    elif laser:
        combined = [
            *(dict(r, _kind='sheet') for r in (laser.get('sheet_parts') or ())),
            *(dict(r, _kind='non_sheet') for r in (laser.get('non_sheet_parts') or ())),
        ]
        for idx, raw in enumerate(combined, start=1):
            name = str(raw.get('name') or '').strip()
            unit_qty = int(raw.get('unit_qty') or raw.get('qty') or 1)
            total_qty = unit_qty * sets_qty
            if raw.get('_kind') == 'sheet':
                fl, fw = raw.get('flat_length_mm'), raw.get('flat_width_mm')
                t_val = raw.get('thickness_mm')
                spec = f"{t_val:g}mm 展开 {fl:g}x{fw:g}" if (fl and fw and t_val) else f"{t_val}mm 钣金"
                remark = '加工件'
            else:
                spans = raw.get('bounds_sorted_mm') or []
                spec = ' x '.join(f'{float(v):.1f}' for v in spans) + ' mm' if spans else str(raw.get('category') or '')
                remark = '外购件' if raw.get('category') == 'purchased' else '加工件'
            unit_w = (
                round(float(raw['mass_kg']), 4)
                if isinstance(raw.get('mass_kg'), (int, float)) and math.isfinite(float(raw['mass_kg']))
                else None
            )
            bom_rows.append({
                'no': idx,
                'name': name,
                'spec': spec,
                'remark': remark,
                'unit_qty': unit_qty,
                'sets_qty': sets_qty,
                'total_qty': total_qty,
                'material': str(raw.get('material') or '按图确认'),
                'unit_weight_kg': unit_w,
                'total_weight_kg': round(unit_w * total_qty, 3) if unit_w is not None else None,
            })

    # 2) 钣金激光下料表 + 按板厚统计
    sheet_rows: list[dict[str, Any]] = []
    thickness_acc: dict[str, dict[str, Any]] = {}
    if laser and (laser.get('sheet_parts') is not None):
        sorted_sheets = sorted(
            (r for r in (laser.get('sheet_parts') or ()) if isinstance(r, dict)),
            key=lambda r: (float(r.get('thickness_mm') or 0.0), str(r.get('name') or '')),
        )
        for r in sorted_sheets:
            t_mm = float(r.get('thickness_mm') or 0.0)
            t_tag = str(r.get('thickness_tag') or f'{t_mm:g}T')
            fl = r.get('flat_length_mm')
            fw = r.get('flat_width_mm')
            unit_qty = int(r.get('unit_qty') or 1)
            total_qty = unit_qty * sets_qty
            unit_w = round(float(r['mass_kg']), 4) if isinstance(r.get('mass_kg'), (int, float)) else None
            total_w = round(unit_w * total_qty, 3) if unit_w is not None else None
            rule_info = r.get('bend_rule') or {}
            rule_label = str(rule_info.get('label') or r.get('bend_rule_label') or '未匹配')
            bend_eval = r.get('bend_evaluation') if isinstance(r.get('bend_evaluation'), dict) else None
            if bend_eval and bend_eval.get('has_non_90_bends') and bend_eval.get('angles_summary'):
                if str(bend_eval['angles_summary']) not in rule_label:
                    rule_label = f"{rule_label} | {bend_eval['angles_summary']}"
            audit = r.get('audit') or {}
            audit_status = str(audit.get('status') or r.get('audit_status') or 'review_required')
            sheet_rows.append({
                'thickness_tag': t_tag,
                'thickness_mm': t_mm,
                'name': str(r.get('name') or ''),
                'flat_length_mm': round(float(fl), 2) if isinstance(fl, (int, float)) else None,
                'flat_width_mm': round(float(fw), 2) if isinstance(fw, (int, float)) else None,
                'bend_count': int(r.get('bend_count') or 0),
                'unit_qty': unit_qty,
                'sets_qty': sets_qty,
                'total_qty': total_qty,
                'unit_weight_kg': unit_w,
                'total_weight_kg': total_w,
                'bend_rule_label': rule_label,
                'dxf_relpath': str(r.get('dxf_relpath') or ''),
                'audit_status': audit_status,
            })
            acc = thickness_acc.setdefault(t_tag, {
                'thickness_tag': t_tag,
                'thickness_mm': t_mm,
                'part_kinds': 0,
                'total_pcs': 0,
                'total_area_m2': 0.0,
                'total_weight_kg': 0.0,
                '_has_area': False,
                '_has_weight': False,
            })
            acc['part_kinds'] += 1
            acc['total_pcs'] += total_qty
            if isinstance(fl, (int, float)) and isinstance(fw, (int, float)):
                acc['total_area_m2'] += (float(fl) * float(fw) / 1_000_000.0) * total_qty
                acc['_has_area'] = True
            if total_w is not None:
                acc['total_weight_kg'] += total_w
                acc['_has_weight'] = True
    elif five:
        t_default = float(((five.get('banjin') or {}).get('thickness_mm')) or 4.0)
        t_tag = f'{int(t_default) if t_default.is_integer() else t_default:g}T'
        for r in bom_rows:
            nm = r['name']
            if '加工' in r['remark'] and '方管' not in nm:
                sheet_rows.append({
                    'thickness_tag': t_tag,
                    'thickness_mm': t_default,
                    'name': nm,
                    'flat_length_mm': None,
                    'flat_width_mm': None,
                    'bend_count': None,
                    'unit_qty': r['unit_qty'],
                    'sets_qty': sets_qty,
                    'total_qty': r['total_qty'],
                    'unit_weight_kg': None,
                    'total_weight_kg': None,
                    'bend_rule_label': '按五张套图母版（待激光实测展开）',
                    'dxf_relpath': '钣金图_latest.dxf',
                    'audit_status': '来自五张套图（待激光实测展开）',
                })
                acc = thickness_acc.setdefault(t_tag, {
                    'thickness_tag': t_tag,
                    'thickness_mm': t_default,
                    'part_kinds': 0,
                    'total_pcs': 0,
                    'total_area_m2': 0.0,
                    'total_weight_kg': 0.0,
                    '_has_area': False,
                    '_has_weight': False,
                })
                acc['part_kinds'] += 1
                acc['total_pcs'] += r['total_qty']

    thickness_subtotals = []
    for k in sorted(thickness_acc.keys(), key=lambda x: thickness_acc[x]['thickness_mm']):
        acc = thickness_acc[k]
        thickness_subtotals.append({
            'thickness_tag': acc['thickness_tag'],
            'thickness_mm': acc['thickness_mm'],
            'part_kinds': acc['part_kinds'],
            'total_pcs': acc['total_pcs'],
            'total_area_m2': round(acc['total_area_m2'], 4) if acc['_has_area'] else None,
            'total_weight_kg': round(acc['total_weight_kg'], 3) if acc['_has_weight'] else None,
        })

    # 3) 型材方管下料表
    tube_rows: list[dict[str, Any]] = []
    tubes_src = ((five or {}).get('xialiao') or {}).get('tubes') or ()
    section_title = str(((five or {}).get('xialiao') or {}).get('title') or '40-60方管')
    if tubes_src:
        for idx, tr in enumerate(tubes_src, start=1):
            len_mm = float(tr.get('len') or 0.0)
            unit_qty = int(tr.get('qty') or 1)
            total_pcs = unit_qty * sets_qty
            total_meters = round((len_mm * total_pcs) / 1000.0, 3) if len_mm > 0 else 0.0
            stock_bars = math.ceil((len_mm * total_pcs) / bar_stock_mm) if len_mm > 0 else 0
            drilled = '是（参见方管图红框）' if any(
                str(int(round(len_mm))) in str(b.get('spec', '')) and ('打孔' in str(b.get('name', '')) or '带孔' in str(b.get('name', '')))
                for b in bom_rows if str(int(round(len_mm))) in str(b.get('spec', ''))
            ) else '否'
            tube_rows.append({
                'no': idx,
                'section': section_title,
                'length_mm': len_mm,
                'drilled': drilled,
                'unit_qty': unit_qty,
                'sets_qty': sets_qty,
                'total_pcs': total_pcs,
                'total_meters': total_meters,
                'bar_stock_mm': bar_stock_mm,
                'stock_bars': stock_bars,
                'note': str(tr.get('label') or ''),
            })
    else:
        tube_cands = [b for b in bom_rows if '方管' in b['name']]
        for idx, b in enumerate(tube_cands, start=1):
            len_mm = _parse_len_mm(b['spec']) or 0.0
            total_pcs = b['total_qty']
            tube_rows.append({
                'no': idx,
                'section': b['name'],
                'length_mm': len_mm,
                'drilled': '是' if ('孔' in b['name']) else '否',
                'unit_qty': b['unit_qty'],
                'sets_qty': sets_qty,
                'total_pcs': total_pcs,
                'total_meters': round((len_mm * total_pcs) / 1000.0, 3) if len_mm > 0 else 0.0,
                'bar_stock_mm': bar_stock_mm,
                'stock_bars': math.ceil((len_mm * total_pcs) / bar_stock_mm) if len_mm > 0 else 0,
                'note': b['spec'],
            })

    for w in (laser or {}).get('weldment_cut_list') or ():
        if not isinstance(w, dict):
            continue
        len_mm = float(w.get('length_mm') or 0.0)
        unit_qty = int(w.get('unit_qty') or w.get('quantity') or 1)
        total_pcs = unit_qty * sets_qty
        a1 = float(w.get('angle1_deg', 90.0))
        a2 = float(w.get('angle2_deg', 90.0))
        prof = str(w.get('profile_spec') or w.get('item_name') or '焊件型材').strip()
        miter = f' ({a1:g}°/{a2:g}°切角)' if (abs(a1 - 90.0) > 0.1 or abs(a2 - 90.0) > 0.1) else ''
        tube_rows.append({
            'no': len(tube_rows) + 1,
            'section': f'{prof}{miter}',
            'length_mm': len_mm,
            'drilled': '按图核对',
            'unit_qty': unit_qty,
            'sets_qty': sets_qty,
            'total_pcs': total_pcs,
            'total_meters': round((len_mm * total_pcs) / 1000.0, 3) if len_mm > 0 else 0.0,
            'bar_stock_mm': bar_stock_mm,
            'stock_bars': math.ceil((len_mm * total_pcs) / bar_stock_mm) if len_mm > 0 else 0,
            'note': f"{w.get('parent_part', '')}:{w.get('item_name', '')}".strip(':'),
        })

    # 4) 外购标准件采购表
    purchased_rows = [
        {
            'no': idx,
            'name': b['name'],
            'spec': b['spec'],
            'unit_qty': b['unit_qty'],
            'sets_qty': sets_qty,
            'total_qty': b['total_qty'],
            'remark': b['remark'],
        }
        for idx, b in enumerate((r for r in bom_rows if '外购' in str(r.get('remark', ''))), start=1)
    ]

    raw_sheet_parts = [dict(r) for r in ((laser or {}).get('sheet_parts') or ()) if isinstance(r, dict)]
    cost_source = raw_sheet_parts if raw_sheet_parts else sheet_rows
    cost_estimate = estimate_sheet_nesting_and_cost(cost_source, sets_qty=sets_qty, craft_cfg=cfg)
    bar_cutting_plan = plan_1d_bar_cutting(tube_rows, stock_length_mm=bar_stock_mm, sets_qty=sets_qty)

    return {
        'order': resolved_order,
        'revision': resolved_rev,
        'sets_qty': sets_qty,
        'bar_stock_length_mm': bar_stock_mm,
        'bom_rows': bom_rows,
        'sheet_rows': sheet_rows,
        'thickness_subtotals': thickness_subtotals,
        'tube_rows': tube_rows,
        'purchased_rows': purchased_rows,
        'cost_estimate': cost_estimate,
        'bar_cutting_plan': bar_cutting_plan,
    }


def _cjk_display_width(text: Any) -> float:
    w = 0.0
    for ch in str(text or ''):
        w += 2.1 if ord(ch) > 0x1100 else 1.05
    return w


def _resolve_target(output_path: str | Path) -> Path:
    p = Path(output_path).expanduser().resolve()
    if p.suffix.lower() == '.xlsx':
        if p.exists():
            raise FileExistsError(f'目标 Excel 文件已存在，拒绝覆盖：{p}')
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    if p.exists() and not p.is_dir():
        raise ValueError(f'请提供 .xlsx 文件路径或输出目录：{p}')
    p.mkdir(parents=True, exist_ok=True)
    target = p / '采购与下料汇总.xlsx'
    if target.exists():
        raise FileExistsError(f'目标 Excel 文件已存在，拒绝覆盖：{target}')
    return target


def _write_csv_fallback(
    target_xlsx: Path,
    tables: dict[str, Any],
    *,
    include_cost_sheet: bool = False,
    include_bar_cutting_sheet: bool = False,
    include_quote_sheet: bool = False,
    quote_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    csv_dir = target_xlsx.parent / f'{target_xlsx.stem}_csv'
    if csv_dir.exists():
        raise FileExistsError(f'CSV 备用目录已存在：{csv_dir}')
    csv_dir.mkdir(parents=True, exist_ok=False)

    specs = [
        (
            '01-总BOM明细.csv',
            ['序号', '零件名称', '规格', '分类/备注', '单台数量', '生产套数', '合计数量', '材料', '单重(kg)', '合计重量(kg)'],
            [
                [
                    r['no'], r['name'], r['spec'], r['remark'], r['unit_qty'], r['sets_qty'], r['total_qty'],
                    r['material'], r['unit_weight_kg'] if r['unit_weight_kg'] is not None else '待核算',
                    r['total_weight_kg'] if r['total_weight_kg'] is not None else '待核算',
                ]
                for r in tables['bom_rows']
            ],
        ),
        (
            '02-钣金激光下料.csv',
            ['板厚分组', '零件名称', '展开长(mm)', '展开宽(mm)', '折弯刀数', '单台数量', '套数', '合计件数', '单重(kg)', '合计重量(kg)', '折弯扣除工艺', '激光DXF路径', '几何检查'],
            [
                [
                    r['thickness_tag'], r['name'],
                    r['flat_length_mm'] if r['flat_length_mm'] is not None else '待测',
                    r['flat_width_mm'] if r['flat_width_mm'] is not None else '待测',
                    r['bend_count'] if r['bend_count'] is not None else '待测',
                    r['unit_qty'], r['sets_qty'], r['total_qty'],
                    r['unit_weight_kg'] if r['unit_weight_kg'] is not None else '待核算',
                    r['total_weight_kg'] if r['total_weight_kg'] is not None else '待核算',
                    r['bend_rule_label'], r['dxf_relpath'], r['audit_status'],
                ]
                for r in tables['sheet_rows']
            ],
        ),
        (
            '03-型材方管下料.csv',
            ['序号', '型材规格', '单支下料长(mm)', '是否打孔', '单台支数', '套数', '合计支数', '合计米数(m)', '定尺长度(mm)', '估算定尺根数', '备注'],
            [
                [
                    r['no'], r['section'], r['length_mm'], r['drilled'], r['unit_qty'], r['sets_qty'],
                    r['total_pcs'], r['total_meters'], r['bar_stock_mm'], r['stock_bars'], r['note'],
                ]
                for r in tables['tube_rows']
            ],
        ),
        (
            '04-外购标准件采购.csv',
            ['序号', '名称', '规格参数', '单台数量', '套数', '采购总数量', '备注'],
            [
                [r['no'], r['name'], r['spec'], r['unit_qty'], r['sets_qty'], r['total_qty'], r['remark']]
                for r in tables['purchased_rows']
            ],
        ),
    ]
    sheet_list = list(SHEET_NAMES)
    if include_cost_sheet:
        ce = tables['cost_estimate']
        specs.append((
            '05-板材排样与成本估算.csv',
            ['材料', '板厚分组', '整板规格', '估算整板(张)', '排样利用率(%)', '净重(kg)', '整板毛重(kg)', '切割米数(m)', '穿孔数', '折弯刀数', '材料费(元)', '激光切割费(元)', '穿孔费(元)', '折弯费(元)', '估算小计(元)'],
            [
                [
                    g['material'], g['thickness_tag'], g['sheet_spec_label'], g['sheets_needed'], g['utilization_pct'],
                    g['net_weight_kg'], g['gross_sheet_weight_kg'], g['cut_length_m'], g['pierce_count'], g['bend_hits'],
                    g['material_cost_rmb'], g['laser_cut_cost_rmb'], g['pierce_cost_rmb'], g['bend_cost_rmb'], g['total_cost_rmb'],
                ]
                for g in (ce.get('groups') or ())
            ],
        ))
        sheet_list.append(COST_SHEET_NAME)
    if include_bar_cutting_sheet:
        bc = tables['bar_cutting_plan']
        bar_csv_rows: list[list[Any]] = []
        for grp in bc.get('groups') or ():
            for b in grp.get('bars') or ():
                bar_csv_rows.append([
                    grp['section'],
                    f"第 {b['bar_index']} 根",
                    bc['stock_length_mm'],
                    b['cut_summary'],
                    b['piece_count'],
                    b['used_mm'],
                    b['kerf_total_mm'],
                    b['remnant_mm'],
                    '可复用余料' if b['reusable_remnant'] else '短余料',
                    f"{grp['utilization_pct']}%",
                ])
        specs.append((
            '06-型材锯切排料单.csv',
            ['型材规格', '原材编号', '定尺长度(mm)', '锯切组合明细(mm)', '切出支数', '有效用料(mm)', '锯缝损耗(mm)', '剩余余料(mm)', '余料评级', '分组利用率'],
            bar_csv_rows,
        ))
        sheet_list.append(BAR_CUTTING_SHEET_NAME)
    machine_quote = None
    if include_quote_sheet:
        from machine_quote_rollup import rollup_machine_quote

        machine_quote = rollup_machine_quote(prebuilt_tables=tables, **(quote_options or {}))
        qt = machine_quote['totals']
        qp = machine_quote['purchased_parts']
        q_rows = [
            ['1. 钣金套料加工', f"{machine_quote['sheet_metal']['part_kinds']}种 / {machine_quote['sheet_metal']['sheets_needed']}张整板", qt['sheet_cost_rmb'], f"{machine_quote['cost_share_pct']['sheet']}%", '含板材+切割+穿孔+折弯估算'],
            ['2. 焊接机架喷塑', f"{machine_quote['weldment_frame']['total_pieces']}支 / {machine_quote['weldment_frame']['outer_surface_area_m2']}m²", qt['weldment_cost_rmb'], f"{machine_quote['cost_share_pct']['weldment']}%", '含型材+焊材工时+喷塑估算'],
            ['3. 外购标准件采购', f"已核价 {qp['priced_count']}/{qp['total_items']} 项", qt['purchased_cost_rmb'], f"{machine_quote['cost_share_pct']['purchased']}%", f"未报价 {qp['unpriced_count']} 项（未虚构单价）" if qp['unpriced_count'] else '外购件单价齐备'],
            ['4. 装配电控调试', f"{machine_quote['assembly_labor']['total_hours']} 小时", qt['assembly_cost_rmb'], f"{machine_quote['cost_share_pct']['assembly']}%", '机械装配+接线+厂内调试'],
            ['直接成本小计', '', qt['direct_cost_rmb'], '100%', ''],
            [f"管理费 ({qt['overhead_pct']:g}%)", '', qt['overhead_rmb'], '', ''],
            [f"预期毛利 ({qt['profit_pct']:g}%)", '', qt['profit_rmb'], '', ''],
            ['未税总价', '', qt['subtotal_excl_tax_rmb'], '', ''],
            [f"增值税 ({qt['tax_pct']:g}%)", '', qt['tax_rmb'], '', ''],
            ['含税总报价(全部套数)', f"{machine_quote['sets_qty']} 台/套", qt['total_incl_tax_rmb'], '', '估算参考（production_approved=False）'],
            ['单台含税参考价', '1 台/套', qt['per_set_incl_tax_rmb'], '', ''],
        ]
        specs.append((
            '07-整机成本汇总报价.csv',
            ['费用分项', '工程规模/依据', '估算金额(元)', '直接成本占比', '备注说明'],
            q_rows,
        ))
        sheet_list.append(QUOTE_SHEET_NAME)
    written: list[dict[str, str]] = []
    for fname, headers, rows in specs:
        fpath = csv_dir / fname
        with fpath.open('w', newline='', encoding='utf-8-sig') as handle:
            writer = csv.writer(handle)
            writer.writerow(headers)
            writer.writerows(rows)
        written.append({'path': str(fpath), 'sha256': digest_file(fpath)})

    return {
        'schema_version': 1,
        'format': 'csv_fallback',
        'path': str(csv_dir),
        'csv_files': written,
        'sheets': sheet_list,
        'order': tables['order'],
        'revision': tables['revision'],
        'sets_qty': tables['sets_qty'],
        'counts': {
            'bom': len(tables['bom_rows']),
            'sheet': len(tables['sheet_rows']),
            'tube': len(tables['tube_rows']),
            'purchased': len(tables['purchased_rows']),
        },
        'cost_estimate': tables['cost_estimate'],
        'bar_cutting_plan': tables['bar_cutting_plan'],
        'machine_quote': machine_quote,
        'note': '当前 Python 环境未安装 openpyxl，已自动输出 UTF-8 CSV 汇总表（使用 miniconda Python 可输出 .xlsx）',
        'production_approved': False,
    }


def export_excel_summary(
    output_path: str | Path,
    *,
    five_sheets_manifest: dict[str, Any] | str | Path | None = None,
    laser_manifest: dict[str, Any] | str | Path | None = None,
    sets_qty: int = 1,
    order: str = '',
    revision: str = '',
    craft_cfg: dict[str, Any] | None = None,
    include_cost_sheet: bool = False,
    include_bar_cutting_sheet: bool = False,
    include_quote_sheet: bool = False,
    quote_options: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate a styled multi-sheet Excel procurement & cutting workbook (or CSV fallback)."""
    tables = build_summary_tables(
        five_sheets_manifest=five_sheets_manifest,
        laser_manifest=laser_manifest,
        sets_qty=sets_qty,
        order=order,
        revision=revision,
        craft_cfg=craft_cfg,
    )
    target_xlsx = _resolve_target(output_path)

    try:
        import openpyxl
        from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
        from openpyxl.utils import get_column_letter
    except ImportError:
        return _write_csv_fallback(
            target_xlsx,
            tables,
            include_cost_sheet=include_cost_sheet,
            include_bar_cutting_sheet=include_bar_cutting_sheet,
            include_quote_sheet=include_quote_sheet,
            quote_options=quote_options,
        )

    wb = openpyxl.Workbook()
    ws_bom = wb.active
    ws_bom.title = '总BOM明细'
    ws_sheet = wb.create_sheet('钣金激光下料')
    ws_tube = wb.create_sheet('型材方管下料')
    ws_pur = wb.create_sheet('外购标准件采购')

    hdr_fill = PatternFill(start_color='2F6E5F', end_color='2F6E5F', fill_type='solid')
    zebra_fill = PatternFill(start_color='F7F5EF', end_color='F7F5EF', fill_type='solid')
    sub_fill = PatternFill(start_color='E5F0EB', end_color='E5F0EB', fill_type='solid')
    hdr_font = Font(name='Microsoft YaHei UI', size=10, bold=True, color='FFFFFF')
    body_font = Font(name='Microsoft YaHei UI', size=10, color='1C211E')
    bold_font = Font(name='Microsoft YaHei UI', size=10, bold=True, color='1C211E')
    thin = Side(style='thin', color='CFCBC0')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    def _style_table(ws: Any, headers: list[str], rows_count: int, *, total_row: int | None = None) -> None:
        ws.freeze_panes = 'A2'
        ws.page_setup.orientation = ws.ORIENTATION_LANDSCAPE
        ws.page_setup.fitToWidth = 1
        ws.page_setup.fitToHeight = 0
        ws.sheet_properties.pageSetUpPr.fitToPage = True

        for c in range(1, len(headers) + 1):
            cell = ws.cell(row=1, column=c)
            cell.fill = hdr_fill
            cell.font = hdr_font
            cell.alignment = Alignment(horizontal='center', vertical='center')
            cell.border = border
        ws.row_dimensions[1].height = 24

        max_r = total_row or (1 + rows_count)
        for r in range(2, max_r + 1):
            ws.row_dimensions[r].height = 20
            is_tot = total_row is not None and r == total_row
            for c in range(1, len(headers) + 1):
                cell = ws.cell(row=r, column=c)
                cell.font = bold_font if is_tot else body_font
                if is_tot:
                    cell.fill = sub_fill
                elif r % 2 == 1:
                    cell.fill = zebra_fill
                cell.border = border
                cell.alignment = Alignment(vertical='center')

        for col_idx in range(1, len(headers) + 1):
            max_w = _cjk_display_width(headers[col_idx - 1])
            for row_idx in range(2, ws.max_row + 1):
                v = ws.cell(row=row_idx, column=col_idx).value
                if isinstance(v, str) and v.startswith('='):
                    max_w = max(max_w, 12.0)
                else:
                    max_w = max(max_w, _cjk_display_width(v))
            ws.column_dimensions[get_column_letter(col_idx)].width = min(46.0, max(9.0, max_w + 3.0))

    # Sheet 1: 总BOM明细
    bom_headers = ['序号', '零件名称', '规格', '分类/备注', '单台数量', '生产套数', '合计数量', '材料', '单重(kg)', '合计重量(kg)']
    ws_bom.append(bom_headers)
    for r_idx, row in enumerate(tables['bom_rows'], start=2):
        ws_bom.append([
            row['no'],
            row['name'],
            row['spec'],
            row['remark'],
            row['unit_qty'],
            row['sets_qty'],
            f'=E{r_idx}*F{r_idx}',
            row['material'],
            row['unit_weight_kg'] if row['unit_weight_kg'] is not None else '待核算',
            f'=IF(ISNUMBER(I{r_idx}),G{r_idx}*I{r_idx},"待核算")',
        ])
    tot_r = 2 + len(tables['bom_rows'])
    if tables['bom_rows']:
        ws_bom.append([
            '合计',
            f"共 {len(tables['bom_rows'])} 项",
            f"订单:{tables['order']} 版次:{tables['revision']}".strip(),
            '',
            f'=SUM(E2:E{tot_r - 1})',
            tables['sets_qty'],
            f'=SUM(G2:G{tot_r - 1})',
            '',
            '',
            f'=SUM(J2:J{tot_r - 1})',
        ])
        _style_table(ws_bom, bom_headers, len(tables['bom_rows']), total_row=tot_r)
    else:
        _style_table(ws_bom, bom_headers, 0)

    # Sheet 2: 钣金激光下料
    sheet_headers = ['板厚分组', '零件名称', '展开长(mm)', '展开宽(mm)', '折弯刀数', '单台数量', '套数', '合计件数', '单重(kg)', '合计重量(kg)', '折弯扣除工艺', '激光DXF路径', '几何检查']
    ws_sheet.append(sheet_headers)
    for r_idx, row in enumerate(tables['sheet_rows'], start=2):
        ws_sheet.append([
            row['thickness_tag'],
            row['name'],
            row['flat_length_mm'] if row['flat_length_mm'] is not None else '待测',
            row['flat_width_mm'] if row['flat_width_mm'] is not None else '待测',
            row['bend_count'] if row['bend_count'] is not None else '待测',
            row['unit_qty'],
            row['sets_qty'],
            f'=F{r_idx}*G{r_idx}',
            row['unit_weight_kg'] if row['unit_weight_kg'] is not None else '待核算',
            f'=IF(ISNUMBER(I{r_idx}),H{r_idx}*I{r_idx},"待核算")',
            row['bend_rule_label'],
            row['dxf_relpath'],
            row['audit_status'],
        ])
    sheet_tot_r = 2 + len(tables['sheet_rows'])
    if tables['sheet_rows']:
        ws_sheet.append([
            '合计',
            f"共 {len(tables['sheet_rows'])} 种钣金",
            '', '', '',
            f'=SUM(F2:F{sheet_tot_r - 1})',
            tables['sets_qty'],
            f'=SUM(H2:H{sheet_tot_r - 1})',
            '',
            f'=SUM(J2:J{sheet_tot_r - 1})',
            '', '', '',
        ])
        _style_table(ws_sheet, sheet_headers, len(tables['sheet_rows']), total_row=sheet_tot_r)
    else:
        _style_table(ws_sheet, sheet_headers, 0)

    if tables['thickness_subtotals']:
        sub_start = sheet_tot_r + 2 if tables['sheet_rows'] else 3
        sub_headers = ['按板厚分组汇总', '零件种数', '合计件数', '展开净面积(m²)', '合计重量(kg)']
        for c_i, h in enumerate(sub_headers, start=1):
            c = ws_sheet.cell(row=sub_start, column=c_i, value=h)
            c.fill = hdr_fill
            c.font = hdr_font
            c.border = border
        for off, sub in enumerate(tables['thickness_subtotals'], start=1):
            rr = sub_start + off
            vals = [
                sub['thickness_tag'],
                sub['part_kinds'],
                sub['total_pcs'],
                sub['total_area_m2'] if sub['total_area_m2'] is not None else '待测',
                sub['total_weight_kg'] if sub['total_weight_kg'] is not None else '待核算',
            ]
            for c_i, val in enumerate(vals, start=1):
                cell = ws_sheet.cell(row=rr, column=c_i, value=val)
                cell.font = body_font
                cell.border = border

    # Sheet 3: 型材方管下料
    tube_headers = ['序号', '型材规格', '单支下料长(mm)', '是否打孔', '单台支数', '套数', '合计支数', '合计米数(m)', '定尺长度(mm)', '估算定尺根数', '备注']
    ws_tube.append(tube_headers)
    for r_idx, row in enumerate(tables['tube_rows'], start=2):
        ws_tube.append([
            row['no'],
            row['section'],
            row['length_mm'],
            row['drilled'],
            row['unit_qty'],
            row['sets_qty'],
            f'=E{r_idx}*F{r_idx}',
            f'=C{r_idx}*G{r_idx}/1000',
            row['bar_stock_mm'],
            f'=ROUNDUP(C{r_idx}*G{r_idx}/I{r_idx},0)',
            row['note'],
        ])
    tube_tot_r = 2 + len(tables['tube_rows'])
    if tables['tube_rows']:
        ws_tube.append([
            '合计', '', '', '',
            f'=SUM(E2:E{tube_tot_r - 1})',
            tables['sets_qty'],
            f'=SUM(G2:G{tube_tot_r - 1})',
            f'=SUM(H2:H{tube_tot_r - 1})',
            tables['bar_stock_length_mm'],
            f'=SUM(J2:J{tube_tot_r - 1})',
            f"按{tables['bar_stock_length_mm']:g}mm定尺估算",
        ])
        _style_table(ws_tube, tube_headers, len(tables['tube_rows']), total_row=tube_tot_r)
    else:
        _style_table(ws_tube, tube_headers, 0)

    # Sheet 4: 外购标准件采购
    pur_headers = ['序号', '名称', '规格参数', '单台数量', '套数', '采购总数量', '备注']
    ws_pur.append(pur_headers)
    for r_idx, row in enumerate(tables['purchased_rows'], start=2):
        ws_pur.append([
            row['no'],
            row['name'],
            row['spec'],
            row['unit_qty'],
            row['sets_qty'],
            f'=D{r_idx}*E{r_idx}',
            row['remark'],
        ])
    pur_tot_r = 2 + len(tables['purchased_rows'])
    if tables['purchased_rows']:
        ws_pur.append([
            '合计', f"共 {len(tables['purchased_rows'])} 项外购", '',
            f'=SUM(D2:D{pur_tot_r - 1})',
            tables['sets_qty'],
            f'=SUM(F2:F{pur_tot_r - 1})',
            '',
        ])
        _style_table(ws_pur, pur_headers, len(tables['purchased_rows']), total_row=pur_tot_r)
    else:
        _style_table(ws_pur, pur_headers, 0)

    sheet_list = list(SHEET_NAMES)
    if include_cost_sheet:
        ws_cost = wb.create_sheet(COST_SHEET_NAME)
        cost_headers = [
            '材料', '板厚分组', '整板规格', '估算整板(张)', '排样利用率(%)',
            '净重(kg)', '整板毛重(kg)', '切割米数(m)', '穿孔数', '折弯刀数',
            '材料费(元)', '激光切割费(元)', '穿孔费(元)', '折弯费(元)', '估算小计(元)',
        ]
        ws_cost.append(cost_headers)
        ce = tables['cost_estimate']
        cost_groups = list(ce.get('groups') or ())
        for g in cost_groups:
            ws_cost.append([
                g['material'], g['thickness_tag'], g['sheet_spec_label'], g['sheets_needed'], g['utilization_pct'],
                g['net_weight_kg'], g['gross_sheet_weight_kg'], g['cut_length_m'], g['pierce_count'], g['bend_hits'],
                g['material_cost_rmb'], g['laser_cut_cost_rmb'], g['pierce_cost_rmb'], g['bend_cost_rmb'], g['total_cost_rmb'],
            ])
        cost_tot_r = 2 + len(cost_groups)
        if cost_groups:
            tot = ce['totals']
            ws_cost.append([
                '合计(估算参考)', f"含 {len(cost_groups)} 组", f"{ce['stock_sheet_mm'][0]:g}×{ce['stock_sheet_mm'][1]:g}",
                f'=SUM(D2:D{cost_tot_r - 1})', tot['utilization_pct'],
                f'=SUM(F2:F{cost_tot_r - 1})', f'=SUM(G2:G{cost_tot_r - 1})',
                f'=SUM(H2:H{cost_tot_r - 1})', f'=SUM(I2:I{cost_tot_r - 1})', f'=SUM(J2:J{cost_tot_r - 1})',
                f'=SUM(K2:K{cost_tot_r - 1})', f'=SUM(L2:L{cost_tot_r - 1})',
                f'=SUM(M2:M{cost_tot_r - 1})', f'=SUM(N2:N{cost_tot_r - 1})', f'=SUM(O2:O{cost_tot_r - 1})',
            ])
            _style_table(ws_cost, cost_headers, len(cost_groups), total_row=cost_tot_r)
        else:
            _style_table(ws_cost, cost_headers, 0)
        sheet_list.append(COST_SHEET_NAME)

    if include_bar_cutting_sheet:
        ws_bar = wb.create_sheet(BAR_CUTTING_SHEET_NAME)
        bar_headers = ['型材规格', '原材编号', '定尺长度(mm)', '锯切组合明细(mm)', '切出支数', '有效用料(mm)', '锯缝损耗(mm)', '剩余余料(mm)', '余料评级', '分组利用率(%)']
        ws_bar.append(bar_headers)
        bc = tables['bar_cutting_plan']
        bar_rows_written = 0
        for grp in bc.get('groups') or ():
            for b in grp.get('bars') or ():
                ws_bar.append([
                    grp['section'],
                    f"第 {b['bar_index']} 根",
                    bc['stock_length_mm'],
                    b['cut_summary'],
                    b['piece_count'],
                    b['used_mm'],
                    b['kerf_total_mm'],
                    b['remnant_mm'],
                    '可复用余料' if b['reusable_remnant'] else '短余料',
                    grp['utilization_pct'],
                ])
                bar_rows_written += 1
        bar_tot_r = 2 + bar_rows_written
        if bar_rows_written:
            btot = bc['totals']
            ws_bar.append([
                '合计(排料参考)',
                f"实买 {btot['bars_needed']} 根",
                bc['stock_length_mm'],
                f"切出 {btot['total_pieces']} 支 · 可复用余料 {btot['reusable_remnants_count']} 根",
                btot['total_pieces'],
                round(btot['total_cuts_meters'] * 1000.0, 1),
                '',
                '',
                '',
                btot['overall_utilization_pct'],
            ])
            _style_table(ws_bar, bar_headers, bar_rows_written, total_row=bar_tot_r)
        else:
            _style_table(ws_bar, bar_headers, 0)
        sheet_list.append(BAR_CUTTING_SHEET_NAME)

    machine_quote = None
    if include_quote_sheet:
        from machine_quote_rollup import rollup_machine_quote

        ws_quote = wb.create_sheet(QUOTE_SHEET_NAME)
        quote_headers = ['费用分项', '工程规模/依据', '估算金额(元)', '直接成本占比', '备注说明']
        ws_quote.append(quote_headers)
        machine_quote = rollup_machine_quote(prebuilt_tables=tables, **(quote_options or {}))
        qt = machine_quote['totals']
        qp = machine_quote['purchased_parts']
        q_rows = [
            ['1. 钣金套料加工', f"{machine_quote['sheet_metal']['part_kinds']}种 / {machine_quote['sheet_metal']['sheets_needed']}张整板", qt['sheet_cost_rmb'], f"{machine_quote['cost_share_pct']['sheet']}%", '含板材+激光切割+穿孔+折弯估算'],
            ['2. 焊接机架喷塑', f"{machine_quote['weldment_frame']['total_pieces']}支 / {machine_quote['weldment_frame']['outer_surface_area_m2']}m²", qt['weldment_cost_rmb'], f"{machine_quote['cost_share_pct']['weldment']}%", '含型材+焊丝工时+静电喷塑估算'],
            ['3. 外购标准件采购', f"已核价 {qp['priced_count']}/{qp['total_items']} 项", qt['purchased_cost_rmb'], f"{machine_quote['cost_share_pct']['purchased']}%", f"未报价 {qp['unpriced_count']} 项（未虚构单价）" if qp['unpriced_count'] else '外购件单价齐备'],
            ['4. 装配电控调试', f"{machine_quote['assembly_labor']['total_hours']} 小时", qt['assembly_cost_rmb'], f"{machine_quote['cost_share_pct']['assembly']}%", '机械装配+电控接线+调试工时'],
            ['直接成本小计', '', '=SUM(C2:C5)', '100%', ''],
            [f"管理费 ({qt['overhead_pct']:g}%)", '', qt['overhead_rmb'], '', ''],
            [f"预期毛利 ({qt['profit_pct']:g}%)", '', qt['profit_rmb'], '', ''],
            ['未税总价', '', '=C6+C7+C8', '', ''],
            [f"增值税 ({qt['tax_pct']:g}%)", '', qt['tax_rmb'], '', ''],
            ['含税总报价(全部套数)', f"{machine_quote['sets_qty']} 台/套", '=C9+C10', '', '估算参考（production_approved=False）'],
            ['单台含税参考价', '1 台/套', f"=C11/{max(1, machine_quote['sets_qty'])}", '', ''],
        ]
        for row_vals in q_rows:
            ws_quote.append(row_vals)
        _style_table(ws_quote, quote_headers, len(q_rows), total_row=11)
        ws_quote.row_dimensions[12].height = 20
        for c_i in range(1, len(quote_headers) + 1):
            cell = ws_quote.cell(row=12, column=c_i)
            cell.font = bold_font
            cell.fill = sub_fill
            cell.border = border
            cell.alignment = Alignment(vertical='center')
        sheet_list.append(QUOTE_SHEET_NAME)

    wb.save(str(target_xlsx))
    return {
        'schema_version': 1,
        'format': 'xlsx',
        'path': str(target_xlsx),
        'sha256': digest_file(target_xlsx),
        'sheets': sheet_list,
        'order': tables['order'],
        'revision': tables['revision'],
        'sets_qty': tables['sets_qty'],
        'counts': {
            'bom': len(tables['bom_rows']),
            'sheet': len(tables['sheet_rows']),
            'tube': len(tables['tube_rows']),
            'purchased': len(tables['purchased_rows']),
        },
        'thickness_subtotals': tables['thickness_subtotals'],
        'cost_estimate': tables['cost_estimate'],
        'bar_cutting_plan': tables['bar_cutting_plan'],
        'machine_quote': machine_quote,
        'production_approved': False,
    }
