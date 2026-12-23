# -*- coding: utf-8 -*-
"""6米定尺方管/型材一维锯切排料 (FFD + 锯缝 + 端头修剪余量 + 可复用余料统计，估算参考)。"""

from __future__ import annotations

from collections import Counter
import math
import re
from typing import Any


def _num_or_none(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, str) and not val.strip():
        return None
    try:
        v = float(val)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def _base_section_name(raw_section: str) -> str:
    txt = str(raw_section or '').strip()
    if not txt:
        return '方管/型材'
    # 同截面带切角与直切共享 6m 原材库位，仅去掉末尾 "(45°/45°切角)" 标识用于分组合料
    cleaned = re.sub(r'\s*\([^)]*切角[^)]*\)\s*$', '', txt).strip()
    return cleaned or txt


def plan_1d_bar_cutting(
    tube_rows: list[dict[str, Any]],
    *,
    stock_length_mm: float = 6000.0,
    kerf_mm: float = 3.0,
    trim_loss_mm: float = 20.0,
    min_reusable_remnant_mm: float = 300.0,
    sets_qty: int = 1,
) -> dict[str, Any]:
    """按截面分组执行一维定尺锯切 FFD 排料，输出每根定尺锯切方案、余料与利用率。"""
    stock_len = float(stock_length_mm)
    kerf = float(kerf_mm)
    trim = float(trim_loss_mm)
    min_rem = float(min_reusable_remnant_mm)
    sets_val = max(1, int(sets_qty))
    if stock_len <= 0 or kerf < 0 or trim < 0 or min_rem < 0:
        raise ValueError('定尺长度必须 > 0，锯缝、端头余量与可复用余料阈值不能为负。')
    usable_len = stock_len - trim
    if usable_len <= 0:
        raise ValueError('扣除端头修剪余量后定尺有效长度必须 > 0。')

    grouped_pieces: dict[str, list[dict[str, Any]]] = {}
    oversized_items: list[dict[str, Any]] = []

    for row in tube_rows or ():
        if not isinstance(row, dict):
            continue
        raw_sec = str(row.get('section') or row.get('profile_spec') or row.get('item_name') or row.get('name') or '型材').strip()
        sec_key = _base_section_name(raw_sec)
        length_v = _num_or_none(row.get('length_mm'))
        if length_v is None or length_v <= 0:
            continue
        if row.get('total_pcs') is not None:
            qty_v = int(row.get('total_pcs') or 0)
        elif row.get('qty') is not None:
            qty_v = int(row.get('qty') or 0)
        else:
            qty_v = int(row.get('unit_qty') or 1) * sets_val
        if qty_v < 1:
            continue

        note = str(row.get('note') or row.get('parent_part') or '').strip()
        if length_v > usable_len + 1e-6:
            oversized_items.append({
                'section': sec_key,
                'raw_section': raw_sec,
                'length_mm': round(length_v, 2),
                'qty': qty_v,
                'usable_length_mm': round(usable_len, 2),
                'reason': f'单支长 {length_v:g} mm 超出定尺可切长 {usable_len:g} mm，需分段拼焊或定制加长管',
            })
            continue

        bucket = grouped_pieces.setdefault(sec_key, [])
        for _ in range(qty_v):
            bucket.append({
                'length_mm': round(length_v, 2),
                'raw_section': raw_sec,
                'note': note,
            })

    group_results: list[dict[str, Any]] = []
    tot_pcs = 0
    tot_bars = 0
    tot_cuts_mm = 0.0
    tot_reusable = 0

    for sec_key in sorted(grouped_pieces):
        pieces = sorted(grouped_pieces[sec_key], key=lambda p: p['length_mm'], reverse=True)
        bars: list[dict[str, Any]] = []

        for pc in pieces:
            plen = pc['length_mm']
            placed = False
            for bar in bars:
                need_add = plen + kerf
                if bar['consumed_mm'] + need_add <= usable_len + 1e-6:
                    bar['cuts'].append(plen)
                    bar['used_mm'] += plen
                    bar['kerf_total_mm'] += kerf
                    bar['consumed_mm'] += need_add
                    placed = True
                    break
            if not placed:
                bars.append({
                    'bar_index': len(bars) + 1,
                    'cuts': [plen],
                    'used_mm': plen,
                    'kerf_total_mm': 0.0,
                    'consumed_mm': plen,
                })

        formatted_bars: list[dict[str, Any]] = []
        grp_cuts_mm = 0.0
        grp_reusable = 0
        for bar in bars:
            counts = Counter(bar['cuts'])
            cut_summary = ' + '.join(
                f"{length:g}×{cnt}" if cnt > 1 else f"{length:g}"
                for length, cnt in counts.items()
            )
            remnant_mm = round(max(0.0, usable_len - bar['consumed_mm']), 2)
            reusable = remnant_mm >= min_rem - 1e-6
            if reusable:
                grp_reusable += 1
            grp_cuts_mm += bar['used_mm']
            formatted_bars.append({
                'bar_index': bar['bar_index'],
                'cuts_mm': bar['cuts'],
                'cut_summary': cut_summary,
                'piece_count': len(bar['cuts']),
                'used_mm': round(bar['used_mm'], 2),
                'kerf_total_mm': round(bar['kerf_total_mm'], 2),
                'remnant_mm': remnant_mm,
                'reusable_remnant': reusable,
            })

        bars_needed = len(formatted_bars)
        grp_stock_mm = bars_needed * stock_len
        util_pct = round((grp_cuts_mm / grp_stock_mm) * 100.0, 2) if grp_stock_mm > 0 else 0.0
        grp_total_remnant = round(sum(b['remnant_mm'] for b in formatted_bars), 1)
        tot_pcs += len(pieces)
        tot_bars += bars_needed
        tot_cuts_mm += grp_cuts_mm
        tot_reusable += grp_reusable

        # 将完全相同的切割方案合并摘要（如 "根#1~#4: 1100×4 + 750×2 (余90mm)"），便于车间看懂
        plan_freq: Counter[tuple[str, float, bool]] = Counter(
            (b['cut_summary'], b['remnant_mm'], b['reusable_remnant']) for b in formatted_bars
        )
        compact_patterns = [
            f"{cnt}根 × [{pat}]（余{rem:g}mm{'·可复用' if reu else ''}）"
            for (pat, rem, reu), cnt in plan_freq.items()
        ]

        group_results.append({
            'section': sec_key,
            'piece_count': len(pieces),
            'total_cut_meters': round(grp_cuts_mm / 1000.0, 3),
            'bars_needed': bars_needed,
            'utilization_pct': util_pct,
            'reusable_remnants_count': grp_reusable,
            'total_remnant_mm': grp_total_remnant,
            'compact_summary': '；'.join(compact_patterns),
            'bars': formatted_bars,
        })

    tot_stock_m = round((tot_bars * stock_len) / 1000.0, 3)
    tot_cut_m = round(tot_cuts_mm / 1000.0, 3)
    overall_util = round((tot_cut_m / tot_stock_m) * 100.0, 2) if tot_stock_m > 0 else 0.0

    return {
        'schema_version': 1,
        'stock_length_mm': round(stock_len, 2),
        'kerf_mm': round(kerf, 2),
        'trim_loss_mm': round(trim, 2),
        'usable_length_mm': round(usable_len, 2),
        'min_reusable_remnant_mm': round(min_rem, 2),
        'groups': group_results,
        'oversized_items': oversized_items,
        'totals': {
            'profile_groups': len(group_results),
            'total_pieces': tot_pcs,
            'bars_needed': tot_bars,
            'total_cuts_meters': tot_cut_m,
            'total_stock_meters': tot_stock_m,
            'overall_utilization_pct': overall_util,
            'reusable_remnants_count': tot_reusable,
        },
        'is_estimate': True,
        'production_approved': False,
    }
