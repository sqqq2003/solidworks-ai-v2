# -*- coding: utf-8 -*-
"""整机总成本汇总与报价估算器（钣金套料 + 焊接喷塑机架 + 外购件 + 装配调试 + 税费利润，估算参考）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from weldment_frame_estimator import estimate_weldment_frame


def _lookup_unit_price(
    row: dict[str, Any],
    price_map: dict[str, float],
) -> tuple[float | None, str]:
    if not price_map:
        return None, ''
    name = str(row.get('name') or '').strip()
    spec = str(row.get('spec') or '').strip()
    combo = f'{name} {spec}'.strip()
    norm_exact = {str(k).strip().casefold(): (str(k), float(v)) for k, v in price_map.items() if str(k).strip() and v is not None}
    for cand in (combo, name, spec):
        if cand and cand.casefold() in norm_exact:
            mk, mv = norm_exact[cand.casefold()]
            return mv, mk
    # Substring fallback ordered longest-first to avoid overly broad short matches
    combo_low = combo.casefold()
    for low_k, (orig_k, mv) in sorted(norm_exact.items(), key=lambda kv: len(kv[0]), reverse=True):
        if low_k and low_k in combo_low:
            return mv, orig_k
    return None, ''


def rollup_machine_quote(
    five_sheets_manifest: dict[str, Any] | str | Path | None = None,
    laser_manifest: dict[str, Any] | str | Path | None = None,
    *,
    sets_qty: int = 1,
    purchased_unit_prices: dict[str, float] | None = None,
    assembly_hours: float = 8.0,
    assembly_rate_rmb_per_h: float = 75.0,
    overhead_pct: float = 10.0,
    profit_pct: float = 15.0,
    tax_pct: float = 13.0,
    craft_config: dict[str, Any] | None = None,
    weldment_rates: dict[str, Any] | None = None,
    order: str = '',
    revision: str = '',
    prebuilt_tables: dict[str, Any] | None = None,
    use_price_catalog: bool = False,
    catalog_file: str | Path | None = None,
    price_expiry_days: int = 180,
) -> dict[str, Any]:
    """Roll up Sheet Metal + Weldment Frame + Purchased Parts + Assembly Labor into a transparent machine quote."""
    if prebuilt_tables is not None:
        tables = prebuilt_tables
    else:
        from excel_summary_export import build_summary_tables

        tables = build_summary_tables(
            five_sheets_manifest=five_sheets_manifest,
            laser_manifest=laser_manifest,
            sets_qty=sets_qty,
            order=order,
            revision=revision,
            craft_cfg=craft_config,
        )

    eff_sets = max(1, int(tables.get('sets_qty') or sets_qty))
    asm_hrs = float(assembly_hours)
    asm_rate = float(assembly_rate_rmb_per_h)
    oh_pct = float(overhead_pct)
    prof_pct = float(profit_pct)
    vat_pct = float(tax_pct)
    if min(asm_hrs, asm_rate, oh_pct, prof_pct, vat_pct) < 0:
        raise ValueError('工时、工价与费率百分比不能为负。')

    # 1. 钣金套料 + 激光 + 穿孔 + 折弯
    ce = tables.get('cost_estimate') or {}
    ce_tot = ce.get('totals') or {}
    sheet_total = float(ce_tot.get('total_cost_rmb') or 0.0)
    sheet_breakdown = {
        'part_kinds': len(tables.get('sheet_rows') or ()),
        'sheets_needed': int(ce_tot.get('sheets_needed') or 0),
        'net_weight_kg': float(ce_tot.get('net_weight_kg') or 0.0),
        'material_cost_rmb': round(float(ce_tot.get('material_cost_rmb') or 0.0), 2),
        'laser_cut_cost_rmb': round(float(ce_tot.get('laser_cut_cost_rmb') or 0.0), 2),
        'pierce_cost_rmb': round(float(ce_tot.get('pierce_cost_rmb') or 0.0), 2),
        'bend_cost_rmb': round(float(ce_tot.get('bend_cost_rmb') or 0.0), 2),
        'total_cost_rmb': round(sheet_total, 2),
    }

    # 2. 焊接机架型材 + 焊材工时 + 外表面喷塑
    wf = estimate_weldment_frame(tables.get('tube_rows') or (), sets_qty=eff_sets, **(weldment_rates or {}))
    wf_tot = wf.get('totals') or {}
    weld_total = float(wf_tot.get('total_estimated_cost_rmb') or 0.0)
    weldment_breakdown = {
        'member_types': int(wf_tot.get('member_types_count') or 0),
        'total_pieces': int(wf_tot.get('total_pieces') or 0),
        'total_weight_kg': float(wf_tot.get('total_weight_kg') or 0.0),
        'outer_surface_area_m2': float(wf_tot.get('outer_surface_area_m2') or 0.0),
        'material_cost_rmb': round(float(wf_tot.get('material_cost_rmb') or 0.0), 2),
        'welding_cost_rmb': round(float(wf_tot.get('welding_cost_rmb') or 0.0), 2),
        'coating_cost_rmb': round(float(wf_tot.get('coating_cost_rmb') or 0.0), 2),
        'total_cost_rmb': round(weld_total, 2),
    }

    # 3. 外购件采购（手工传入单价优先；若启用历史价库则自动匹配并标注报价日期/超期提醒，缺价项仍诚实列出绝不虚构）
    prices_dict = dict(purchased_unit_prices or {})
    pur_items: list[dict[str, Any]] = []
    unpriced_items: list[dict[str, Any]] = []
    catalog_matched_count = 0
    stale_price_count = 0
    pur_total = 0.0
    if use_price_catalog:
        from purchased_price_catalog import match_purchased_item_price
    else:
        match_purchased_item_price = None

    for row in tables.get('purchased_rows') or ():
        qty = int(row.get('total_qty') or row.get('qty') or 0)
        unit_p, matched_k = _lookup_unit_price(row, prices_dict)
        price_source = 'manual' if unit_p is not None else ''
        cat_supplier = ''
        cat_date = ''
        is_stale = False

        if unit_p is None and match_purchased_item_price is not None:
            m_res = match_purchased_item_price(
                str(row.get('name') or ''),
                str(row.get('spec') or ''),
                catalog_file=catalog_file,
                expiry_days=price_expiry_days,
            )
            if m_res.get('matched') and m_res.get('unit_price_rmb') is not None:
                unit_p = float(m_res['unit_price_rmb'])
                matched_k = str((m_res.get('entry') or {}).get('name') or '')
                price_source = 'catalog'
                cat_supplier = str((m_res.get('entry') or {}).get('supplier') or '')
                cat_date = str((m_res.get('entry') or {}).get('quoted_date') or '')
                is_stale = bool(m_res.get('is_stale', False))
                catalog_matched_count += 1
                if is_stale:
                    stale_price_count += 1

        if unit_p is None:
            item = {
                'no': row.get('no'),
                'name': row.get('name', ''),
                'spec': row.get('spec', ''),
                'total_qty': qty,
                'unit_price_rmb': None,
                'line_total_rmb': 0.0,
                'priced': False,
                'price_source': '',
                'matched_key': '',
                'supplier': '',
                'quoted_date': '',
                'is_stale': False,
                'remark': row.get('remark', ''),
            }
            unpriced_items.append(item)
        else:
            line_tot = round(float(unit_p) * qty, 2)
            pur_total += line_tot
            item = {
                'no': row.get('no'),
                'name': row.get('name', ''),
                'spec': row.get('spec', ''),
                'total_qty': qty,
                'unit_price_rmb': round(float(unit_p), 2),
                'line_total_rmb': line_tot,
                'priced': True,
                'price_source': price_source,
                'matched_key': matched_k,
                'supplier': cat_supplier,
                'quoted_date': cat_date,
                'is_stale': is_stale,
                'remark': row.get('remark', ''),
            }
        pur_items.append(item)
    pur_total = round(pur_total, 2)

    # 4. 整机装配、电气接线与出厂调试人工
    asm_total_hrs = round(asm_hrs * eff_sets, 2)
    asm_total = round(asm_total_hrs * asm_rate, 2)
    assembly_breakdown = {
        'hours_per_set': asm_hrs,
        'sets_qty': eff_sets,
        'total_hours': asm_total_hrs,
        'rate_rmb_per_h': asm_rate,
        'total_cost_rmb': asm_total,
    }

    direct_cost = round(sheet_total + weld_total + pur_total + asm_total, 2)
    overhead_rmb = round(direct_cost * (oh_pct / 100.0), 2)
    profit_rmb = round((direct_cost + overhead_rmb) * (prof_pct / 100.0), 2)
    excl_tax = round(direct_cost + overhead_rmb + profit_rmb, 2)
    tax_rmb = round(excl_tax * (vat_pct / 100.0), 2)
    incl_tax = round(excl_tax + tax_rmb, 2)
    per_set_incl = round(incl_tax / eff_sets, 2)

    denom = direct_cost if direct_cost > 1e-9 else 1.0
    cost_share_pct = {
        'sheet': round(sheet_total / denom * 100.0, 1) if direct_cost > 0 else 0.0,
        'weldment': round(weld_total / denom * 100.0, 1) if direct_cost > 0 else 0.0,
        'purchased': round(pur_total / denom * 100.0, 1) if direct_cost > 0 else 0.0,
        'assembly': round(asm_total / denom * 100.0, 1) if direct_cost > 0 else 0.0,
    }

    return {
        'schema_version': 1,
        'kind': 'machine_quote_rollup',
        'order': str(order or tables.get('order') or ''),
        'revision': str(revision or tables.get('revision') or ''),
        'sets_qty': eff_sets,
        'sheet_metal': sheet_breakdown,
        'weldment_frame': weldment_breakdown,
        'purchased_parts': {
            'total_items': len(pur_items),
            'priced_count': len(pur_items) - len(unpriced_items),
            'unpriced_count': len(unpriced_items),
            'catalog_matched_count': catalog_matched_count,
            'stale_price_count': stale_price_count,
            'total_cost_rmb': pur_total,
            'items': pur_items,
            'unpriced_items': unpriced_items,
        },
        'unpriced_purchased_items': unpriced_items,
        'assembly_labor': assembly_breakdown,
        'totals': {
            'sheet_cost_rmb': round(sheet_total, 2),
            'weldment_cost_rmb': round(weld_total, 2),
            'purchased_cost_rmb': pur_total,
            'assembly_cost_rmb': asm_total,
            'direct_cost_rmb': direct_cost,
            'overhead_pct': oh_pct,
            'overhead_rmb': overhead_rmb,
            'profit_pct': prof_pct,
            'profit_rmb': profit_rmb,
            'subtotal_excl_tax_rmb': excl_tax,
            'tax_pct': vat_pct,
            'tax_rmb': tax_rmb,
            'total_incl_tax_rmb': incl_tax,
            'per_set_incl_tax_rmb': per_set_incl,
        },
        'cost_share_pct': cost_share_pct,
        'quote_complete': len(unpriced_items) == 0,
        'estimation_only': True,
        'production_approved': False,
    }
