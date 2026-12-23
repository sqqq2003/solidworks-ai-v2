# -*- coding: utf-8 -*-
"""紧固件防漏买一键配齐汇总：由对接孔/螺纹孔规格与夹紧总厚推算国标螺栓长度及配套平垫/弹垫/螺母。"""

from __future__ import annotations

import math
from typing import Any

STANDARD_BOLT_LENGTHS_MM: tuple[int, ...] = (
    8, 10, 12, 16, 20, 25, 30, 35, 40, 45, 50, 55, 60, 65, 70, 75, 80, 90, 100,
)

# 常用粗牙规格参考高度 (GB/T 6170 六角螺母厚, GB/T 97.1 平垫厚, GB/T 93 弹垫厚) mm
_THREAD_STACK_MM: dict[str, dict[str, float]] = {
    'M3':  {'d': 3.0,  'nut_h': 2.4,  'flat_h': 0.5, 'spring_h': 0.8},
    'M4':  {'d': 4.0,  'nut_h': 3.2,  'flat_h': 0.8, 'spring_h': 1.1},
    'M5':  {'d': 5.0,  'nut_h': 4.7,  'flat_h': 1.0, 'spring_h': 1.3},
    'M6':  {'d': 6.0,  'nut_h': 5.2,  'flat_h': 1.6, 'spring_h': 1.6},
    'M8':  {'d': 8.0,  'nut_h': 6.8,  'flat_h': 1.6, 'spring_h': 2.0},
    'M10': {'d': 10.0, 'nut_h': 8.4,  'flat_h': 2.0, 'spring_h': 2.5},
    'M12': {'d': 12.0, 'nut_h': 10.8, 'flat_h': 2.5, 'spring_h': 3.0},
    'M16': {'d': 16.0, 'nut_h': 14.8, 'flat_h': 3.0, 'spring_h': 4.0},
}


def _select_bolt_length_mm(thread: str, clamp_thickness_mm: float, nut_mode: str) -> int:
    spec = _THREAD_STACK_MM[thread]
    if nut_mode == 'tap':
        # 攻丝锁入深度至少 1.5*d，加上被连接件夹紧厚及平弹垫片
        raw_len = clamp_thickness_mm + spec['flat_h'] + spec['spring_h'] + 1.5 * spec['d']
    else:
        # 通孔配螺母：夹紧厚 + 两端平垫/弹垫 + 螺母厚 + 至少 3mm 露头
        raw_len = clamp_thickness_mm + 2.0 * spec['flat_h'] + spec['spring_h'] + spec['nut_h'] + 3.0
    chosen = next((L for L in STANDARD_BOLT_LENGTHS_MM if L >= raw_len - 1e-6), STANDARD_BOLT_LENGTHS_MM[-1])
    return int(chosen)


def _extract_specs_from_input(items_or_audit: Any) -> list[dict[str, Any]]:
    if isinstance(items_or_audit, dict) and 'pairs' in items_or_audit:
        # 从 audit_mated_hole_pairs 输出中按配对孔抽取紧固需求
        parts_lookup: dict[tuple[str, str], dict[str, Any]] = {}
        # 允许直接附带 parts_holes，若无则靠 pair 名称及孔 ID 提取线程（也可在 pairs 内附 issues/thread）
        for p in items_or_audit.get('parts_holes') or ():
            if not isinstance(p, dict):
                continue
            pn = str(p.get('part_name') or '').strip()
            for h in p.get('holes') or ():
                if isinstance(h, dict):
                    parts_lookup[(pn, str(h.get('id') or '').strip())] = h

        counts: dict[tuple[str, str], int] = {}
        for pair in items_or_audit.get('pairs') or ():
            if not isinstance(pair, dict):
                continue
            ha = parts_lookup.get((str(pair.get('part_a') or ''), str(pair.get('hole_a') or ''))) or {}
            hb = parts_lookup.get((str(pair.get('part_b') or ''), str(pair.get('hole_b') or ''))) or {}
            thread = str(pair.get('thread') or ha.get('thread') or hb.get('thread') or '').upper().strip()
            if not thread and pair.get('issues'):
                thread = str(pair['issues'][0].get('thread') or '').upper().strip()
            if thread not in _THREAD_STACK_MM:
                continue
            is_tap = (pair.get('fastener_kind') == 'tap') or (ha.get('kind') == 'tap') or (hb.get('kind') == 'tap')
            mode = 'tap' if is_tap else 'through_nut'
            counts[(thread, mode)] = counts.get((thread, mode), 0) + 1
        return [{'thread': th, 'qty': q, 'nut_mode': md} for (th, md), q in sorted(counts.items())]

    if isinstance(items_or_audit, (list, tuple)):
        return [dict(it) for it in items_or_audit if isinstance(it, dict)]

    raise ValueError('items_or_audit 必须是配孔清单列表或 audit_mated_hole_pairs 结果字典。')


def rollup_fastener_kit(
    items_or_audit: list[dict[str, Any]] | dict[str, Any],
    *,
    clamp_thickness_mm: float = 8.0,
    nut_mode: str = 'through_nut',
    spare_ratio: float = 0.10,
    sets_qty: int = 1,
) -> dict[str, Any]:
    """根据连接螺纹规格、数量与夹紧总厚汇总防漏买紧固件包（内六角螺栓 + 平垫 + 弹垫 + 六角螺母）。"""
    clamp_def = float(clamp_thickness_mm)
    spare = float(spare_ratio)
    sets_val = max(1, int(sets_qty))
    if clamp_def <= 0 or spare < 0 or spare > 1.0:
        raise ValueError('夹紧总厚必须 > 0，现场余量比例必须在 [0, 1.0] 之间。')

    raw_items = _extract_specs_from_input(items_or_audit)
    bolt_acc: dict[tuple[str, int], int] = {}
    flat_acc: dict[str, int] = {}
    spring_acc: dict[str, int] = {}
    nut_acc: dict[str, int] = {}
    unresolved_count = 0

    for item in raw_items:
        th = str(item.get('thread') or '').upper().strip()
        if th not in _THREAD_STACK_MM:
            unresolved_count += 1
            continue
        base_qty = int(item.get('qty') or 1)
        if base_qty < 1:
            continue
        item_clamp = float(item.get('clamp_thickness_mm') or clamp_def)
        item_mode = str(item.get('nut_mode') or nut_mode or 'through_nut').strip().lower()
        if item_mode not in {'through_nut', 'tap'}:
            item_mode = 'through_nut'
        total_points = base_qty * sets_val
        bolt_len = _select_bolt_length_mm(th, item_clamp, item_mode)

        bolt_acc[(th, bolt_len)] = bolt_acc.get((th, bolt_len), 0) + total_points
        spring_acc[th] = spring_acc.get(th, 0) + total_points
        # 通孔螺母副每处需 2 片平垫（螺栓头侧+螺母侧），攻丝仅需 1 片
        flat_mult = 2 if item_mode == 'through_nut' else 1
        flat_acc[th] = flat_acc.get(th, 0) + total_points * flat_mult
        if item_mode == 'through_nut':
            nut_acc[th] = nut_acc.get(th, 0) + total_points

    def _with_spare(qty_val: int) -> int:
        return int(math.ceil(qty_val * (1.0 + spare) - 1e-9))

    bom_rows: list[dict[str, Any]] = []
    spare_note = f'含{int(round(spare * 100))}%装配损耗余量' if spare > 0 else '净数量'
    for (th, length), q in sorted(bolt_acc.items(), key=lambda kv: (int(kv[0][0][1:]), kv[0][1])):
        buy_q = _with_spare(q)
        bom_rows.append({
            'name': f'内六角圆柱头螺钉 {th}×{length}',
            'spec': f'GB/T 70.1 · 8.8级镀锌 · {th}×{length} (净需{q}支 · {spare_note})',
            'qty': buy_q,
            'net_qty': q,
            'remark': '外购件',
        })
    for th, q in sorted(flat_acc.items(), key=lambda kv: int(kv[0][1:])):
        buy_q = _with_spare(q)
        bom_rows.append({
            'name': f'平垫圈 {th}',
            'spec': f'GB/T 97.1 · {th} (净需{q}片 · {spare_note})',
            'qty': buy_q,
            'net_qty': q,
            'remark': '外购件',
        })
    for th, q in sorted(spring_acc.items(), key=lambda kv: int(kv[0][1:])):
        buy_q = _with_spare(q)
        bom_rows.append({
            'name': f'标准弹簧垫圈 {th}',
            'spec': f'GB/T 93 · {th} (净需{q}片 · {spare_note})',
            'qty': buy_q,
            'net_qty': q,
            'remark': '外购件',
        })
    for th, q in sorted(nut_acc.items(), key=lambda kv: int(kv[0][1:])):
        buy_q = _with_spare(q)
        bom_rows.append({
            'name': f'六角螺母 {th}',
            'spec': f'GB/T 6170 · 8级 · {th} (净需{q}颗 · {spare_note})',
            'qty': buy_q,
            'net_qty': q,
            'remark': '外购件',
        })

    return {
        'schema_version': 1,
        'clamp_thickness_mm': round(clamp_def, 2),
        'spare_ratio': round(spare, 3),
        'sets_qty': sets_val,
        'unresolved_items_count': unresolved_count,
        'bom_rows': bom_rows,
        'summary': {
            'sku_count': len(bom_rows),
            'total_pieces_with_spare': sum(r['qty'] for r in bom_rows),
            'total_net_pieces': sum(r['net_qty'] for r in bom_rows),
        },
        'production_approved': False,
    }
