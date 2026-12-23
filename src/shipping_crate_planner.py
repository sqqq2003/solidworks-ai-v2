# -*- coding: utf-8 -*-
"""设备分段发货拆解、免熏蒸木箱/托盘外廓核算与货车/海运集装箱超宽超高预警器。"""

from __future__ import annotations

import html
import math
from pathlib import Path
from typing import Any

VEHICLE_CONTAINERS: dict[str, dict[str, Any]] = {
    '4.2m货车': {
        'code': '4.2m货车', 'inner_l_mm': 4150, 'inner_w_mm': 2050, 'inner_h_mm': 2000,
        'door_w_mm': 2000, 'door_h_mm': 1950, 'max_payload_kg': 4000,
    },
    '6.8m货车': {
        'code': '6.8m货车', 'inner_l_mm': 6750, 'inner_w_mm': 2400, 'inner_h_mm': 2500,
        'door_w_mm': 2380, 'door_h_mm': 2450, 'max_payload_kg': 9500,
    },
    '9.6m货车': {
        'code': '9.6m货车', 'inner_l_mm': 9550, 'inner_w_mm': 2420, 'inner_h_mm': 2600,
        'door_w_mm': 2400, 'door_h_mm': 2550, 'max_payload_kg': 17500,
    },
    '20GP集装箱': {
        'code': '20GP集装箱', 'inner_l_mm': 5898, 'inner_w_mm': 2352, 'inner_h_mm': 2393,
        'door_w_mm': 2340, 'door_h_mm': 2280, 'max_payload_kg': 21500,
    },
    '40GP集装箱': {
        'code': '40GP集装箱', 'inner_l_mm': 12032, 'inner_w_mm': 2352, 'inner_h_mm': 2393,
        'door_w_mm': 2340, 'door_h_mm': 2280, 'max_payload_kg': 26000,
    },
    '40HQ高柜': {
        'code': '40HQ高柜', 'inner_l_mm': 12032, 'inner_w_mm': 2352, 'inner_h_mm': 2698,
        'door_w_mm': 2340, 'door_h_mm': 2585, 'max_payload_kg': 26000,
    },
}

_VEHICLE_ALIASES: dict[str, str] = {
    '4.2m': '4.2m货车',
    '4.2m_truck': '4.2m货车',
    '6.8m': '6.8m货车',
    '6.8m_truck': '6.8m货车',
    '9.6m': '9.6m货车',
    '9.6m_truck': '9.6m货车',
    '20gp': '20GP集装箱',
    '40gp': '40GP集装箱',
    '40hq': '40HQ高柜',
    '40hc': '40HQ高柜',
}

PACKAGING_STYLES: dict[str, dict[str, Any]] = {
    'wooden_crate': {
        'label': '出口免熏蒸胶合板全封闭木箱',
        'inner_pad_l_mm': 160.0,
        'inner_pad_w_mm': 160.0,
        'inner_pad_h_mm': 80.0,
        'wall_l_mm': 120.0,
        'wall_w_mm': 120.0,
        'skid_and_lid_h_mm': 175.0,
        'panel_kg_per_m2': 9.5,
        'skid_kg_per_m': 18.0,
    },
    'wooden_pallet': {
        'label': '免熏蒸木托盘 + 防锈膜/珍珠棉缠绕',
        'inner_pad_l_mm': 80.0,
        'inner_pad_w_mm': 80.0,
        'inner_pad_h_mm': 20.0,
        'wall_l_mm': 20.0,
        'wall_w_mm': 20.0,
        'skid_and_lid_h_mm': 130.0,
        'panel_kg_per_m2': 1.2,
        'skid_kg_per_m': 16.0,
    },
    'bare_skid': {
        'label': '槽钢/方木底托裸装（国内专车直达）',
        'inner_pad_l_mm': 40.0,
        'inner_pad_w_mm': 40.0,
        'inner_pad_h_mm': 0.0,
        'wall_l_mm': 20.0,
        'wall_w_mm': 20.0,
        'skid_and_lid_h_mm': 100.0,
        'panel_kg_per_m2': 0.0,
        'skid_kg_per_m': 14.0,
    },
}


def resolve_vehicle_spec(vehicle: str) -> dict[str, Any]:
    raw = str(vehicle or '6.8m货车').strip()
    if raw in VEHICLE_CONTAINERS:
        return dict(VEHICLE_CONTAINERS[raw])
    alias = _VEHICLE_ALIASES.get(raw.casefold())
    if alias and alias in VEHICLE_CONTAINERS:
        return dict(VEHICLE_CONTAINERS[alias])
    raise ValueError(f"不支持的车型/柜型 {vehicle!r}，可选：{', '.join(VEHICLE_CONTAINERS)}")


def plan_shipping_crates(
    length_mm: float,
    width_mm: float,
    height_mm: float,
    net_weight_kg: float,
    *,
    max_section_length_mm: float = 2250.0,
    vehicle: str = '6.8m货车',
    packaging: str = 'wooden_crate',
    sets_qty: int = 1,
    order: str = '',
    output_html: str | Path | None = None,
) -> dict[str, Any]:
    """计算长线体/整机分段拆解、每箱内径/外廓尺寸、毛重、叉车孔距与车厢/集装箱门框超限预警。"""
    l_mm = float(length_mm)
    w_mm = float(width_mm)
    h_mm = float(height_mm)
    net_kg = float(net_weight_kg)
    max_sec_mm = float(max_section_length_mm)
    sets_i = max(1, int(sets_qty))
    if l_mm <= 0 or w_mm <= 0 or h_mm <= 0 or net_kg <= 0 or max_sec_mm < 400:
        raise ValueError('设备长/宽/高、净重必须大于 0，且单段最大拆分长度不少于 400 mm')

    veh = resolve_vehicle_spec(vehicle)
    pkg_key = str(packaging or 'wooden_crate').strip().lower()
    if pkg_key not in PACKAGING_STYLES:
        raise ValueError(f"不支持的包装形式 {packaging!r}，可选：{', '.join(PACKAGING_STYLES)}")
    pkg = PACKAGING_STYLES[pkg_key]

    section_count_per_set = max(1, int(math.ceil(l_mm / max_sec_mm)))
    base_sec_len = round(l_mm / section_count_per_set, 1)
    sec_net_kg = net_kg / section_count_per_set

    crates: list[dict[str, Any]] = []
    for set_idx in range(1, sets_i + 1):
        for sec_idx in range(1, section_count_per_set + 1):
            inner_l = round(base_sec_len + pkg['inner_pad_l_mm'])
            inner_w = round(w_mm + pkg['inner_pad_w_mm'])
            inner_h = round(h_mm + pkg['inner_pad_h_mm'])
            outer_l = round(inner_l + pkg['wall_l_mm'])
            outer_w = round(inner_w + pkg['wall_w_mm'])
            outer_h = round(inner_h + pkg['skid_and_lid_h_mm'])

            l_m, w_m, h_m = outer_l / 1000.0, outer_w / 1000.0, outer_h / 1000.0
            surf_m2 = 2.0 * (l_m * h_m + w_m * h_m) + l_m * w_m
            tare_kg = round(surf_m2 * pkg['panel_kg_per_m2'] + l_m * pkg['skid_kg_per_m'], 1)
            gross_kg = round(sec_net_kg + tare_kg, 1)
            cbm = round(l_m * w_m * h_m, 3)
            fork_pitch = 750 if outer_l <= 1500 else (900 if outer_l <= 2400 else 1100)

            crates.append({
                'crate_no': f"{set_idx}-{sec_idx}" if sets_i > 1 else f'#{sec_idx}',
                'machine_section_length_mm': base_sec_len,
                'inner_dims_mm': [inner_l, inner_w, inner_h],
                'outer_dims_mm': [outer_l, outer_w, outer_h],
                'net_weight_kg': round(sec_net_kg, 1),
                'tare_weight_kg': tare_kg,
                'gross_weight_kg': gross_kg,
                'volume_cbm': cbm,
                'forklift_pocket_center_mm': fork_pitch,
            })

    sample_outer_l, sample_outer_w, sample_outer_h = crates[0]['outer_dims_mm']
    total_crates = len(crates)
    total_gross_kg = round(sum(c['gross_weight_kg'] for c in crates), 1)
    total_net_kg = round(net_kg * sets_i, 1)
    total_cbm = round(sum(c['volume_cbm'] for c in crates), 3)

    # 排箱占车长测算：若宽度允许双排并列（留 40mm 间隙），可折半排长
    can_side_by_side = (2 * sample_outer_w + 40) <= veh['inner_w_mm']
    rows_along_length = math.ceil(total_crates / 2) if can_side_by_side else total_crates
    required_floor_length_mm = rows_along_length * sample_outer_l + max(0, rows_along_length - 1) * 30

    door_w_limit = veh['door_w_mm'] - 30
    door_h_limit = veh['door_h_mm'] - 30
    inner_l_limit = veh['inner_l_mm'] - 50

    over_width = sample_outer_w > door_w_limit
    over_height = sample_outer_h > door_h_limit
    over_length = required_floor_length_mm > inner_l_limit
    over_weight = total_gross_kg > veh['max_payload_kg']
    vehicles_needed = max(
        1,
        math.ceil(required_floor_length_mm / max(1.0, float(inner_l_limit))),
        math.ceil(total_gross_kg / max(1.0, float(veh['max_payload_kg']))),
    )

    alerts: list[str] = []
    design_reminders: list[str] = []
    if section_count_per_set > 1:
        design_reminders.append(
            f'整机长 {l_mm:g} mm 拆分为 {section_count_per_set} 段（单段 {base_sec_len:g} mm），三维模型分段处须预留 4-M12 对接连接板、Φ8 定位销孔与航空插头/快插气路断开点！'
        )
    if over_width:
        alerts.append(
            f"【超宽红牌预警】木箱外宽 {sample_outer_w} mm 超过 {veh['code']} 门框安全净宽 {door_w_limit} mm（门宽 {veh['door_w_mm']} mm），必须将外伸电机/电控箱/护栏拆下单独装箱！"
        )
    if over_height:
        alerts.append(
            f"【超高红牌预警】木箱外高 {sample_outer_h} mm 超过 {veh['code']} 门楣安全净高 {door_h_limit} mm（门高 {veh['door_h_mm']} mm，注意集装箱门楣低于箱内净高！），建议将支腿脚杯设为可拆式调节套筒或改选 40HQ 高柜/平板车！"
        )
    if over_length:
        alerts.append(
            f"【排箱超长提醒】共 {total_crates} 箱需占车底长 {required_floor_length_mm} mm > 单车可用长 {inner_l_limit} mm，预计需分 {vehicles_needed} 车/柜装运。"
        )
    if over_weight:
        alerts.append(
            f"【超重提醒】总毛重 {total_gross_kg:g} kg 超过单台 {veh['code']} 核载 {veh['max_payload_kg']} kg。"
        )
    if sample_outer_l > 2300:
        design_reminders.append(
            f'单箱外长 {sample_outer_l} mm > 2300 mm，若从集装箱尾门叉车直推入柜需配加长叉套或底部滚杠拖入。'
        )

    result: dict[str, Any] = {
        'order': str(order or '').strip(),
        'vehicle': veh,
        'packaging': pkg_key,
        'packaging_label': pkg['label'],
        'sets_qty': sets_i,
        'section_count_per_machine': section_count_per_set,
        'total_crates': total_crates,
        'crates': crates,
        'totals': {
            'total_net_weight_kg': total_net_kg,
            'total_gross_weight_kg': total_gross_kg,
            'total_volume_cbm': total_cbm,
            'required_floor_length_mm': required_floor_length_mm,
            'side_by_side_stowing': can_side_by_side,
            'estimated_vehicles_needed': vehicles_needed,
        },
        'flags': {
            'over_width': over_width,
            'over_height': over_height,
            'over_length': over_length,
            'over_weight': over_weight,
            'fits_single_vehicle': not (over_width or over_height or over_length or over_weight),
        },
        'alerts': alerts,
        'design_reminders': design_reminders,
        'estimation_only': True,
        'production_approved': False,
    }

    if output_html is not None:
        html_path = Path(output_html).expanduser().resolve()
        html_path.parent.mkdir(parents=True, exist_ok=True)
        html_path.write_text(_render_packing_html(result), encoding='utf-8')
        result['html_path'] = str(html_path)

    return result


def _render_packing_html(plan: dict[str, Any]) -> str:
    rows_html = []
    for c in plan['crates']:
        il, iw, ih = c['inner_dims_mm']
        ol, ow, oh = c['outer_dims_mm']
        rows_html.append(
            '<tr>'
            f"<td>{html.escape(str(c['crate_no']))}</td>"
            f"<td>{c['machine_section_length_mm']:g}</td>"
            f"<td>{il} × {iw} × {ih}</td>"
            f"<td><strong>{ol} × {ow} × {oh}</strong></td>"
            f"<td>{c['net_weight_kg']:g} / {c['gross_weight_kg']:g}</td>"
            f"<td>{c['volume_cbm']:.3f}</td>"
            f"<td>{c['forklift_pocket_center_mm']} mm</td>"
            '</tr>'
        )
    alert_items = ''.join(f'<li style="color:#b91c1c;font-weight:bold">{html.escape(a)}</li>' for a in plan['alerts'])
    rem_items = ''.join(f'<li>{html.escape(r)}</li>' for r in plan['design_reminders'])
    tot = plan['totals']
    veh = plan['vehicle']
    title = f"设备分段装箱与装车核验单 {html.escape(plan['order'])}"
    return (
        '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
        f'<title>{title}</title>'
        '<style>body{font-family:"Microsoft YaHei",sans-serif;padding:20px;color:#1e293b}'
        'table{border-collapse:collapse;width:100%;margin-top:12px}th,td{border:1px solid #cbd5e1;padding:7px 10px;font-size:13px;text-align:left}'
        'th{background:#f1f5f9}.badge{display:inline-block;padding:3px 8px;border-radius:4px;background:#fef3c7;color:#92400e;font-size:12px}</style></head><body>'
        f'<h2>{title} <span class="badge">物流估算参考 · 未批准投产</span></h2>'
        f"<p>目标车型/柜型：<strong>{html.escape(veh['code'])}</strong>（门框 {veh['door_w_mm']}×{veh['door_h_mm']} mm · 内长 {veh['inner_l_mm']} mm） · "
        f"包装方式：{html.escape(plan['packaging_label'])}</p>"
        f"<p>总箱数：<strong>{plan['total_crates']} 箱</strong> · 总净重 {tot['total_net_weight_kg']:g} kg · "
        f"总毛重 <strong>{tot['total_gross_weight_kg']:g} kg</strong> · 总体积 <strong>{tot['total_volume_cbm']:.3f} CBM</strong> · "
        f"预计车/柜数：{tot['estimated_vehicles_needed']}</p>"
        '<table><thead><tr><th>箱号</th><th>机身分段长(mm)</th><th>木箱内径 L×W×H(mm)</th><th>木箱外廓 L×W×H(mm)</th><th>净重/毛重(kg)</th><th>体积(m³)</th><th>叉车铲孔中心距</th></tr></thead>'
        f"<tbody>{''.join(rows_html)}</tbody></table>"
        f"<ul>{alert_items}{rem_items}<li>装箱前必检：裸露光轴/机加工面涂防锈油、脚杯锁紧螺母备紧、随机备件袋与接线图固定于 #1 箱内壁。</li></ul>"
        '</body></html>'
    )
