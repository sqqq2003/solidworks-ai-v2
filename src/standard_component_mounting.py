# -*- coding: utf-8 -*-
"""标准件安装接口库、支架自动配孔预览、规格切换零残留清理与隔离 DXF 写入（原图只读）。"""

from __future__ import annotations

import copy
import json
import math
from pathlib import Path
from typing import Any

from cad_checkpoint import digest_file

# 厂用标准件安装接口目录（参考典型封装，投产前请对照采购型号样本核对）
MOUNTING_INTERFACE_CATALOG: dict[str, dict[str, Any]] = {
    'CY3B/MY1B-16': {
        'category': 'rodless_cylinder',
        'name': '无杆气缸 CY3B/MY1B-16',
        'body_width_mm': 54.0,
        'base_length_mm': 130.0,
        'mounts_per_end': 2,
        'end_hole_span_y_mm': 34.0,
        'end_hole_inset_x_mm': 12.0,
        'hole_diameter_mm': 4.5,
        'hole_kind': 'through',
        'thread': 'M4',
        'fastener_spec': 'M4×12 内六角圆柱头螺钉 + 弹平垫',
    },
    'CY3B/MY1B-20': {
        'category': 'rodless_cylinder',
        'name': '无杆气缸 CY3B/MY1B-20',
        'body_width_mm': 66.0,
        'base_length_mm': 154.0,
        'mounts_per_end': 2,
        'end_hole_span_y_mm': 44.0,
        'end_hole_inset_x_mm': 14.0,
        'hole_diameter_mm': 5.5,
        'hole_kind': 'through',
        'thread': 'M5',
        'fastener_spec': 'M5×14 内六角圆柱头螺钉 + 弹平垫',
    },
    'CY3B/MY1B-25': {
        'category': 'rodless_cylinder',
        'name': '无杆气缸 CY3B/MY1B-25',
        'body_width_mm': 76.0,
        'base_length_mm': 176.0,
        'mounts_per_end': 2,
        'end_hole_span_y_mm': 52.0,
        'end_hole_inset_x_mm': 16.0,
        'hole_diameter_mm': 5.5,
        'hole_kind': 'through',
        'thread': 'M5',
        'fastener_spec': 'M5×16 内六角圆柱头螺钉 + 弹平垫',
    },
    'CY3B/MY1B-32': {
        'category': 'rodless_cylinder',
        'name': '无杆气缸 CY3B/MY1B-32',
        'body_width_mm': 94.0,
        'base_length_mm': 206.0,
        'mounts_per_end': 2,
        'end_hole_span_y_mm': 66.0,
        'end_hole_inset_x_mm': 18.0,
        'hole_diameter_mm': 6.6,
        'hole_kind': 'through',
        'thread': 'M6',
        'fastener_spec': 'M6×18 内六角圆柱头螺钉 + 弹平垫',
    },
    'CY3B/MY1B-40': {
        'category': 'rodless_cylinder',
        'name': '无杆气缸 CY3B/MY1B-40',
        'body_width_mm': 110.0,
        'base_length_mm': 240.0,
        'mounts_per_end': 2,
        'end_hole_span_y_mm': 80.0,
        'end_hole_inset_x_mm': 22.0,
        'hole_diameter_mm': 6.6,
        'hole_kind': 'through',
        'thread': 'M6',
        'fastener_spec': 'M6×20 内六角圆柱头螺钉 + 弹平垫',
    },
    'CY3B/MY1B-50': {
        'category': 'rodless_cylinder',
        'name': '无杆气缸 CY3B/MY1B-50',
        'body_width_mm': 134.0,
        'base_length_mm': 280.0,
        'mounts_per_end': 2,
        'end_hole_span_y_mm': 100.0,
        'end_hole_inset_x_mm': 26.0,
        'hole_diameter_mm': 9.0,
        'hole_kind': 'through',
        'thread': 'M8',
        'fastener_spec': 'M8×25 内六角圆柱头螺钉 + 弹平垫',
    },
    'CY3B/MY1B-63': {
        'category': 'rodless_cylinder',
        'name': '无杆气缸 CY3B/MY1B-63',
        'body_width_mm': 158.0,
        'base_length_mm': 320.0,
        'mounts_per_end': 2,
        'end_hole_span_y_mm': 122.0,
        'end_hole_inset_x_mm': 30.0,
        'hole_diameter_mm': 11.0,
        'hole_kind': 'through',
        'thread': 'M10',
        'fastener_spec': 'M10×30 内六角圆柱头螺钉 + 弹平垫',
    },
    'HGH15CA': {
        'category': 'linear_guide',
        'name': '线性滑块 HGH15CA',
        'body_width_mm': 34.0,
        'body_length_mm': 61.4,
        'pattern_xy_mm': [(13.0, 13.0), (-13.0, 13.0), (13.0, -13.0), (-13.0, -13.0)],
        'hole_diameter_mm': 4.5,
        'hole_kind': 'through',
        'thread': 'M4',
        'fastener_spec': 'M4×12 内六角圆柱头螺钉',
    },
    'HGH20CA': {
        'category': 'linear_guide',
        'name': '线性滑块 HGH20CA',
        'body_width_mm': 44.0,
        'body_length_mm': 77.5,
        'pattern_xy_mm': [(18.0, 16.0), (-18.0, 16.0), (18.0, -16.0), (-18.0, -16.0)],
        'hole_diameter_mm': 5.5,
        'hole_kind': 'through',
        'thread': 'M5',
        'fastener_spec': 'M5×16 内六角圆柱头螺钉',
    },
    '400W-FOOT-STD': {
        'category': 'gearmotor',
        'name': '卧式减速电机底脚 (400W 参考)',
        'body_width_mm': 120.0,
        'body_length_mm': 150.0,
        'pattern_xy_mm': [(50.0, 45.0), (-50.0, 45.0), (50.0, -45.0), (-50.0, -45.0)],
        'hole_diameter_mm': 9.0,
        'hole_kind': 'through',
        'thread': 'M8',
        'fastener_spec': 'M8×25 外六角螺栓 + 螺母 + 弹平垫',
    },
    'GH22-MOTOR': {
        'category': 'gearmotor',
        'name': 'GH22 卧式齿轮减速电机 (130×65底脚)',
        'body_width_mm': 105.0,
        'body_length_mm': 165.0,
        'pattern_xy_mm': [(65.0, 32.5), (-65.0, 32.5), (65.0, -32.5), (-65.0, -32.5)],
        'hole_diameter_mm': 11.0,
        'slot_length_mm': 30.0,
        'hole_kind': 'slot',
        'thread': 'M10',
        'fastener_spec': 'M10×30 外六角螺栓 + 螺母 + 弹平垫 (适配 4×Ø11×30 腰槽)',
    },
    'SHF25': {
        'category': 'shaft_support',
        'name': '法兰轴支座 SHF25 (Ø25光轴)',
        'body_width_mm': 42.0,
        'body_length_mm': 70.0,
        'bore_diameter_mm': 25.0,
        'pass_through_diameter_mm': 26.0,
        'pattern_xy_mm': [(28.0, 0.0), (-28.0, 0.0)],
        'hole_diameter_mm': 7.0,
        'hole_kind': 'through',
        'thread': 'M6',
        'fastener_spec': 'M6×20 内六角圆柱头螺钉 + 弹平垫',
    },
    'SCS25LUU': {
        'category': 'linear_bearing',
        'name': '加长型铝座直线滑块 SCS25LUU (Ø25光轴)',
        'body_width_mm': 76.0,
        'body_length_mm': 119.0,
        'pattern_xy_mm': [(45.0, 27.0), (-45.0, 27.0), (45.0, -27.0), (-45.0, -27.0)],
        'hole_diameter_mm': 9.0,
        'hole_kind': 'through',
        'thread': 'M8',
        'fastener_spec': 'M8×25 内六角圆柱头螺钉 + 弹平垫',
    },
}


def list_mounting_components() -> list[dict[str, str]]:
    return [
        {'id': cid, 'name': spec['name'], 'category': spec['category']}
        for cid, spec in MOUNTING_INTERFACE_CATALOG.items()
    ]


def _rotate_translate(lx: float, ly: float, origin_xy: tuple[float, float], angle_deg: float) -> tuple[float, float]:
    rad = math.radians(angle_deg)
    ca, sa = math.cos(rad), math.sin(rad)
    wx = float(origin_xy[0]) + lx * ca - ly * sa
    wy = float(origin_xy[1]) + lx * sa + ly * ca
    return round(wx, 3), round(wy, 3)


def _layer_tag_for(component_tag: str) -> str:
    safe = ''.join(ch if ch.isalnum() or ch in ('_', '-') else '_' for ch in str(component_tag or 'MOUNT'))
    return f'SWAI_MOUNT_{safe}'


def preview_component_mounting(
    component_id: str,
    *,
    stroke_mm: float = 0.0,
    origin_xy: tuple[float, float] = (0.0, 0.0),
    angle_deg: float = 0.0,
    target_plate_size_mm: tuple[float, float] | None = None,
    existing_holes: list[dict[str, Any]] | tuple[dict[str, Any], ...] = (),
    component_tag: str | None = None,
    previous_component_tag: str | None = None,
) -> dict[str, Any]:
    """纯内存生成标准件安装孔位、实体外形包络、行程扫掠区与板边适装性预览（绝不写文件）。"""
    cid = str(component_id or '').strip()
    if cid not in MOUNTING_INTERFACE_CATALOG:
        raise ValueError(f'未知标准件安装规格：{component_id}（支持：{", ".join(MOUNTING_INTERFACE_CATALOG)}）')
    spec = MOUNTING_INTERFACE_CATALOG[cid]
    cat = spec['category']
    ox, oy = float(origin_xy[0]), float(origin_xy[1])
    ang = float(angle_deg)
    if not (math.isfinite(ox) and math.isfinite(oy) and math.isfinite(ang)):
        raise ValueError('安装原点与旋转角度必须是有限数值')

    tag = str(component_tag or cid).strip()
    local_holes: list[tuple[str, float, float]] = []
    if cat == 'rodless_cylinder':
        st = float(stroke_mm)
        if not math.isfinite(st) or st <= 0:
            raise ValueError('无杆气缸安装配孔必须指定有效行程 stroke_mm (> 0 mm)')
        total_len = spec['base_length_mm'] + st
        half_len = total_len / 2.0
        body_w = spec['body_width_mm']
        hy = spec['end_hole_span_y_mm'] / 2.0
        x_end = half_len - spec['end_hole_inset_x_mm']
        local_holes = [
            ('L1', -x_end, hy),
            ('L2', -x_end, -hy),
            ('R1', x_end, hy),
            ('R2', x_end, -hy),
        ]
        # 以左端回程原点居中或整体中心对齐
        body_corners_local = [
            (-half_len, -body_w / 2.0),
            (half_len, -body_w / 2.0),
            (half_len, body_w / 2.0),
            (-half_len, body_w / 2.0),
        ]
        stroke_half = st / 2.0
        sweep_corners_local = [
            (-stroke_half, -body_w / 2.0 + 4.0),
            (stroke_half, -body_w / 2.0 + 4.0),
            (stroke_half, body_w / 2.0 - 4.0),
            (-stroke_half, body_w / 2.0 - 4.0),
        ]
    else:
        body_w = spec['body_width_mm']
        total_len = spec['body_length_mm']
        half_len = total_len / 2.0
        local_holes = [(f'M{i + 1}', pt[0], pt[1]) for i, pt in enumerate(spec['pattern_xy_mm'])]
        body_corners_local = [
            (-half_len, -body_w / 2.0),
            (half_len, -body_w / 2.0),
            (half_len, body_w / 2.0),
            (-half_len, body_w / 2.0),
        ]
        sweep_corners_local = []

    dia = float(spec['hole_diameter_mm'])
    slot_len = float(spec['slot_length_mm']) if spec.get('slot_length_mm') else None
    holes_to_add: list[dict[str, Any]] = []
    for hid, lx, ly in local_holes:
        wx, wy = _rotate_translate(lx, ly, (ox, oy), ang)
        hole_item: dict[str, Any] = {
            'hole_id': f'{tag}:{hid}',
            'component_tag': tag,
            'layer': _layer_tag_for(tag),
            'owner_part': 'bracket',
            'x_mm': wx,
            'y_mm': wy,
            'diameter_mm': dia,
            'radius_mm': round(dia / 2.0, 3),
            'kind': spec['hole_kind'],
            'thread': spec['thread'],
            'fastener_spec': spec['fastener_spec'],
            'datum_ref': f'相对于安装原点 ({ox:g}, {oy:g}) @ {ang:g}°',
        }
        if slot_len is not None:
            hole_item['slot_length_mm'] = slot_len
        holes_to_add.append(hole_item)

    holes_to_remove: list[dict[str, Any]] = []
    kept_existing: list[dict[str, Any]] = []
    prev_tag = str(previous_component_tag or '').strip()
    for eh in existing_holes or ():
        if not isinstance(eh, dict):
            continue
        eh_tag = str(eh.get('component_tag') or '').strip()
        if prev_tag and eh_tag == prev_tag:
            holes_to_remove.append(dict(eh))
        else:
            kept_existing.append(copy.deepcopy(eh))

    resulting_holes = kept_existing + copy.deepcopy(holes_to_add)

    plate_fit_issues: list[str] = []
    if target_plate_size_mm is not None:
        pw, ph = float(target_plate_size_mm[0]), float(target_plate_size_mm[1])
        if pw <= 0 or ph <= 0:
            raise ValueError('安装底板尺寸必须 > 0 mm')
        min_margin = max(1.5 * dia, 4.0)
        r_h = dia / 2.0
        for h in holes_to_add:
            left_m = h['x_mm'] - r_h
            right_m = pw - (h['x_mm'] + r_h)
            bot_m = h['y_mm'] - r_h
            top_m = ph - (h['y_mm'] + r_h)
            worst_m = min(left_m, right_m, bot_m, top_m)
            if worst_m < 0:
                plate_fit_issues.append(f"安装孔 {h['hole_id']} ({h['x_mm']:g}, {h['y_mm']:g}) 超出板材范围 {pw:g}×{ph:g} mm")
            elif worst_m < min_margin:
                plate_fit_issues.append(
                    f"安装孔 {h['hole_id']} 距板边仅 {worst_m:.2f} mm < 推荐安全边 {min_margin:g} mm"
                )

    body_poly = [list(_rotate_translate(px, py, (ox, oy), ang)) for px, py in body_corners_local]
    sweep_poly = [list(_rotate_translate(px, py, (ox, oy), ang)) for px, py in sweep_corners_local] if sweep_corners_local else []

    fastener_bom_rows = [
        {
            'name': spec['fastener_spec'],
            'spec': f"适配 {spec['name']} 安装配孔 (Ø{dia:g} mm)",
            'qty': len(holes_to_add),
            'remark': '外购件',
        }
    ]

    return {
        'schema_version': 1,
        'component_id': cid,
        'component_name': spec['name'],
        'component_tag': tag,
        'previous_component_tag': prev_tag or None,
        'catalog_source': '参考厂用安装接口表（投产前请对照厂家样本复核）',
        'origin_xy_mm': [ox, oy],
        'angle_deg': ang,
        'stroke_mm': float(stroke_mm) if cat == 'rodless_cylinder' else 0.0,
        'total_length_mm': round(total_len, 2),
        'body_width_mm': body_w,
        'body_envelope_mm': body_poly,
        'stroke_envelope_mm': sweep_poly,
        'holes_to_remove': holes_to_remove,
        'holes_to_add': holes_to_add,
        'resulting_holes': resulting_holes,
        'plate_fit_ok': len(plate_fit_issues) == 0,
        'plate_fit_issues': plate_fit_issues,
        'fastener_bom_rows': fastener_bom_rows,
        'cad_written': False,
        'production_approved': False,
    }


def apply_mounting_holes_to_bracket_dxf(
    source_dxf: str | Path,
    out_dxf: str | Path,
    mounting_preview: dict[str, Any],
    *,
    replace_previous_tag: str | None = None,
) -> dict[str, Any]:
    """在支架 DXF 的隔离新副本中写入安装孔群（换规格先清旧层再写新层，原 DXF 严格只读）。"""
    import ezdxf

    src = Path(source_dxf).expanduser().resolve(strict=True)
    if not src.is_file() or src.suffix.casefold() != '.dxf':
        raise ValueError(f'请提供有效的支架 DXF 文件：{source_dxf}')
    dst = Path(out_dxf).expanduser().resolve()
    if dst == src or dst.exists():
        raise ValueError(f'输出 DXF 必须是新建文件，禁止覆盖原图或已存在文件：{dst}')

    src_sha_before = digest_file(src)
    doc = ezdxf.readfile(str(src))
    msp = doc.modelspace()

    prev_tag = str(replace_previous_tag or mounting_preview.get('previous_component_tag') or '').strip()
    removed_entities = 0
    if prev_tag:
        prev_layer = _layer_tag_for(prev_tag)
        for ent in list(msp):
            if str(getattr(ent.dxf, 'layer', '') or '') == prev_layer:
                msp.delete_entity(ent)
                removed_entities += 1

    layer_name = _layer_tag_for(str(mounting_preview.get('component_tag') or 'MOUNT'))
    if layer_name not in doc.layers:
        doc.layers.add(layer_name, color=1)  # ACI 1 (红) 醒目标识安装配孔

    added_holes = list(mounting_preview.get('holes_to_add') or ())
    for h in added_holes:
        msp.add_circle(
            (float(h['x_mm']), float(h['y_mm'])),
            radius=float(h['diameter_mm']) / 2.0,
            dxfattribs={'layer': layer_name},
        )

    dst.parent.mkdir(parents=True, exist_ok=True)
    doc.saveas(str(dst))

    src_sha_after = digest_file(src)
    if src_sha_after != src_sha_before:
        raise RuntimeError(f'支架原图在写入副本期间发生变化：{src}')

    manifest = {
        'schema_version': 1,
        'source_dxf': str(src),
        'source_sha256': src_sha_before,
        'source_unchanged': True,
        'output_dxf': str(dst),
        'output_sha256': digest_file(dst),
        'component_id': mounting_preview.get('component_id'),
        'component_tag': mounting_preview.get('component_tag'),
        'layer': layer_name,
        'removed_old_entities': removed_entities,
        'added_hole_count': len(added_holes),
        'holes': added_holes,
        'fastener_bom_rows': mounting_preview.get('fastener_bom_rows') or [],
        'production_approved': False,
    }
    manifest_path = dst.with_name(f'{dst.stem}_mounting_manifest.json')
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    manifest['manifest_path'] = str(manifest_path)
    return manifest
