# -*- coding: utf-8 -*-
"""总装 .SLDASM 只读圆柱孔位与间隙自动抽取器 → 直通 Phase B1 对接孔与间隙公差链审核。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from assembly_mate_clearance_audit import audit_mated_hole_pairs
from cad_checkpoint import digest_file


def _transform_point(m: tuple[float, ...] | list[float], p: tuple[float, float, float]) -> tuple[float, float, float]:
    # IMathTransform.ArrayData: [R00, R10, R20, R01, R11, R21, R02, R12, R22, tx, ty, tz, scale, ...]
    px, py, pz = p
    wx = m[0] * px + m[3] * py + m[6] * pz + m[9]
    wy = m[1] * px + m[4] * py + m[7] * pz + m[10]
    wz = m[2] * px + m[5] * py + m[8] * pz + m[11]
    return wx, wy, wz


def _transform_dir(m: tuple[float, ...] | list[float], d: tuple[float, float, float]) -> tuple[float, float, float]:
    dx, dy, dz = d
    wx = m[0] * dx + m[3] * dy + m[6] * dz
    wy = m[1] * dx + m[4] * dy + m[7] * dz
    wz = m[2] * dx + m[5] * dy + m[8] * dz
    norm = math.sqrt(wx * wx + wy * wy + wz * wz) or 1.0
    return wx / norm, wy / norm, wz / norm


def _dominant_axis(v: tuple[float, float, float]) -> str:
    ax = [abs(v[0]), abs(v[1]), abs(v[2])]
    idx = max(range(3), key=ax.__getitem__)
    return ('X', 'Y', 'Z')[idx]


def _proj_2d_by_axis(pt_mm: tuple[float, float, float], axis_name: str) -> tuple[float, float]:
    if axis_name == 'X':
        return pt_mm[1], pt_mm[2]
    if axis_name == 'Y':
        return pt_mm[0], pt_mm[2]
    return pt_mm[0], pt_mm[1]


def _normalize_offline_snapshot(
    fx: dict[str, Any],
    *,
    max_hole_diameter_mm: float = 40.0,
) -> dict[str, Any]:
    parts_raw = fx.get('components') or fx.get('parts') or ()
    parts_holes: list[dict[str, Any]] = []
    roller_spans: list[dict[str, Any]] = []
    frame_widths: list[dict[str, Any]] = []

    for p_idx, comp in enumerate(parts_raw, start=1):
        if not isinstance(comp, dict):
            continue
        pname = str(comp.get('name') or comp.get('part_name') or f'零件{p_idx}').strip()
        holes: list[dict[str, Any]] = []
        seen_xy: set[tuple[int, int, int]] = set()
        for h_idx, c in enumerate(comp.get('holes') or comp.get('cylinders') or (), start=1):
            if not isinstance(c, dict):
                continue
            dia = float(c.get('diameter_mm') or 0.0)
            if not (0.5 <= dia <= max_hole_diameter_mm):
                continue
            if 'x' in c and 'y' in c:
                px, py = float(c['x']), float(c['y'])
                axis_tag = str(c.get('axis_name') or 'Z')
            elif 'origin_mm' in c:
                om = c['origin_mm']
                ax_v = tuple(float(v) for v in (c.get('axis') or (0.0, 0.0, 1.0)))
                axis_tag = _dominant_axis(ax_v)
                px, py = _proj_2d_by_axis((float(om[0]), float(om[1]), float(om[2])), axis_tag)
            else:
                continue
            key = (int(round(px * 10)), int(round(py * 10)), int(round(dia * 10)))
            if key in seen_xy:
                continue
            seen_xy.add(key)
            holes.append({
                'id': str(c.get('id') or f'{pname}-H{h_idx}'),
                'x': round(px, 3),
                'y': round(py, 3),
                'diameter_mm': round(dia, 3),
                'kind': str(c.get('kind') or 'through'),
                'thread': c.get('thread'),
                'axis': axis_tag,
            })
        if holes:
            parts_holes.append({'part_name': pname, 'holes': holes})

        spans = comp.get('span_mm')
        if spans and len(spans) == 3:
            s_vals = [float(v) for v in spans]
            lname = pname.lower()
            if '滚筒' in pname or 'roller' in lname:
                roller_spans.append({'name': pname, 'length_mm': round(max(s_vals), 3)})
            elif '机架' in pname or '侧板' in pname or 'frame' in lname or 'side' in lname:
                frame_widths.append({'name': pname, 'span_mm': [round(v, 3) for v in s_vals]})

    hole_audit = (
        audit_mated_hole_pairs(parts_holes)
        if len(parts_holes) >= 2
        else {
            'schema_version': 1,
            'pair_count': 0,
            'issue_count': 0,
            'unmatched_count': sum(len(p['holes']) for p in parts_holes),
            'passed': True,
            'pairs': [],
            'issues': [],
            'unmatched_holes': [h for p in parts_holes for h in p['holes']],
            'note': '抽取出包含圆柱孔的零件不足 2 个，暂无法进行跨零件对孔检查',
            'production_approved': False,
        }
    )

    clearance_candidates: list[dict[str, Any]] = []
    if frame_widths and roller_spans:
        clearance_candidates.append({
            'chain_name': '机架/侧板 vs 滚筒长度（实机包围盒参考，须核对公差）',
            'frame_candidates': frame_widths[:4],
            'roller_candidates': roller_spans[:4],
        })

    return {
        'schema_version': 1,
        'assembly_path': str(fx.get('assembly_path') or ''),
        'assembly_sha256': str(fx.get('assembly_sha256') or ''),
        'component_count': len(parts_raw),
        'parts_with_holes_count': len(parts_holes),
        'parts_holes': parts_holes,
        'hole_audit': hole_audit,
        'clearance_candidates': clearance_candidates,
        'offline': bool(fx.get('offline', True)),
        'production_approved': False,
    }


def _collect_assembly_holes_sw2025(
    asm_file: Path,
    sw_exe: Path,
    *,
    max_components: int = 80,
    max_hole_diameter_mm: float = 40.0,
    reuse_existing: bool = True,
) -> dict[str, Any]:
    import solidworks_generator as sw
    from owned_document_lifetime import adopt_leased_reference_documents
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    before_sha = digest_file(asm_file)

    def _run() -> dict[str, Any]:
        with select_sw_session(sw_exe, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            opened = app.OpenDoc6(str(asm_file), 2, 3, '', 0, 0)
            raw_asm = opened[0] if isinstance(opened, tuple) else opened
            if raw_asm is None:
                raise RuntimeError(f'无法以只读方式打开装配体：{asm_file}')
            asm_model = sw._as_interface(module, raw_asm, 'IModelDoc2')
            asm_doc = sw._as_interface(module, raw_asm, 'IAssemblyDoc')
            asm_title = str(sw._com_read(asm_model, 'GetTitle'))
            lease.note_owned_document(asm_title, handle_id=id(raw_asm))
            adopt_leased_reference_documents(lease, app)

            comps_data: list[dict[str, Any]] = []
            try:
                raw_comps = list(asm_doc.GetComponents(False) or ())[:max_components]
                for rc in raw_comps:
                    try:
                        comp = sw._as_interface(module, rc, 'IComponent2')
                        if hasattr(comp, 'IsSuppressed') and bool(comp.IsSuppressed()):
                            continue
                        comp_name = str(sw._com_read(comp, 'Name2') or 'Part')
                        c_model = comp.GetModelDoc2()
                        if c_model is None:
                            continue
                        m_doc = sw._as_interface(module, c_model, 'IModelDoc2')
                        if int(sw._com_read(m_doc, 'GetType')) != 1:
                            continue
                        tr = sw._com_read(comp, 'Transform2')
                        arr = tuple(float(v) for v in tr.ArrayData) if tr is not None else (
                            1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0,
                        )
                        p_doc = sw._as_interface(module, c_model, 'IPartDoc')
                        bodies = p_doc.GetBodies2(sw.SW_BODY_TYPE_SOLID, False) or ()
                        cyls: list[dict[str, Any]] = []
                        boxes: list[tuple[float, ...]] = []
                        for rb in bodies:
                            faces = sw._as_interface(module, rb, 'IBody2').GetFaces() or ()
                            for rf in faces:
                                face = sw._as_interface(module, rf, 'IFace2')
                                fbox = tuple(float(v) * 1000.0 for v in sw._com_read(face, 'GetBox'))
                                if len(fbox) == 6 and all(math.isfinite(x) for x in fbox):
                                    w_lo = _transform_point(arr, (fbox[0] / 1000.0, fbox[1] / 1000.0, fbox[2] / 1000.0))
                                    w_hi = _transform_point(arr, (fbox[3] / 1000.0, fbox[4] / 1000.0, fbox[5] / 1000.0))
                                    boxes.append((
                                        min(w_lo[0], w_hi[0]) * 1000.0, min(w_lo[1], w_hi[1]) * 1000.0, min(w_lo[2], w_hi[2]) * 1000.0,
                                        max(w_lo[0], w_hi[0]) * 1000.0, max(w_lo[1], w_hi[1]) * 1000.0, max(w_lo[2], w_hi[2]) * 1000.0,
                                    ))
                                surf = sw._as_interface(module, sw._com_read(face, 'GetSurface'), 'ISurface')
                                if sw._com_read(surf, 'IsCylinder'):
                                    params = sw._com_read(surf, 'CylinderParams')
                                    if params and len(params) >= 7:
                                        dia = abs(float(params[6])) * 2000.0
                                        if dia <= max_hole_diameter_mm:
                                            w_org = _transform_point(arr, (float(params[0]), float(params[1]), float(params[2])))
                                            w_ax = _transform_dir(arr, (float(params[3]), float(params[4]), float(params[5])))
                                            cyls.append({
                                                'diameter_mm': round(dia, 3),
                                                'origin_mm': [round(w_org[0] * 1000.0, 3), round(w_org[1] * 1000.0, 3), round(w_org[2] * 1000.0, 3)],
                                                'axis': list(w_ax),
                                            })
                        span_mm = None
                        if boxes:
                            span_mm = [
                                round(max(b[3] for b in boxes) - min(b[0] for b in boxes), 3),
                                round(max(b[4] for b in boxes) - min(b[1] for b in boxes), 3),
                                round(max(b[5] for b in boxes) - min(b[2] for b in boxes), 3),
                            ]
                        comps_data.append({'name': comp_name, 'cylinders': cyls, 'span_mm': span_mm})
                    except Exception:
                        continue
            finally:
                try:
                    adopt_leased_reference_documents(lease, app)
                except Exception:
                    pass
                close_owned_document(lease, app, asm_title)
                for child_t in list(lease.owned_docs):
                    close_owned_document(lease, app, child_t)
            return {
                'assembly_path': str(asm_file),
                'assembly_sha256': before_sha,
                'components': comps_data,
                'offline': False,
            }

    fx = run_on_task_sta(_run, timeout=300, task_name='extract-assembly-holes')
    if digest_file(asm_file) != before_sha:
        raise RuntimeError(f'只读抽孔期间总装文件哈希发生变化：{asm_file}')
    return _normalize_offline_snapshot(fx, max_hole_diameter_mm=max_hole_diameter_mm)


def extract_assembly_holes_and_clearances(
    asm_path: str | Path | None = None,
    *,
    sw_exe: str | Path | None = None,
    max_components: int = 80,
    max_hole_diameter_mm: float = 40.0,
    reuse_existing: bool = True,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """从总装 .SLDASM（或离线夹具快照）只读抽取各组件圆柱孔位与包围盒跨度，直通 B1 审核。"""
    if offline_fixture is not None:
        fx = offline_fixture if isinstance(offline_fixture, dict) else json.loads(
            Path(offline_fixture).expanduser().resolve(strict=True).read_text(encoding='utf-8-sig')
        )
        if not isinstance(fx, dict):
            raise ValueError('offline_fixture 必须是 JSON 对象')
        return _normalize_offline_snapshot(fx, max_hole_diameter_mm=max_hole_diameter_mm)

    if not asm_path or not sw_exe:
        raise ValueError('实机抽取总装孔位需要同时提供装配路径与 SLDWORKS.exe（或提供 offline_fixture）。')
    asm_file = Path(asm_path).expanduser().resolve(strict=True)
    if asm_file.suffix.casefold() != '.sldasm':
        raise ValueError(f'总装抽孔仅支持 .SLDASM 文件：{asm_file.name}')
    sw_file = Path(sw_exe).expanduser().resolve(strict=True)
    return _collect_assembly_holes_sw2025(
        asm_file,
        sw_file,
        max_components=max_components,
        max_hole_diameter_mm=max_hole_diameter_mm,
        reuse_existing=reuse_existing,
    )
