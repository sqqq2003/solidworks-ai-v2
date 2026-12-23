# -*- coding: utf-8 -*-
"""DXF 激光下料图拓扑体检与安全净化器（去重线/去碎线/去非切割标注/微缺口闭合，严禁改动原件）。"""

from __future__ import annotations

from collections import Counter
import json
import math
from pathlib import Path
from typing import Any

from cad_checkpoint import digest_file
from cutting_topology import audit_cutting_topology
from dxf_extract.geometry import UNITS_TO_MM

_NON_CUTTING_TYPES = frozenset({
    'TEXT', 'MTEXT', 'DIMENSION', 'LEADER', 'MLEADER',
    'HATCH', 'SOLID', 'TRACE', 'POINT', 'XLINE', 'RAY',
    'VIEWPORT', 'ATTDEF', 'ATTRIB',
})

_NON_CUTTING_LAYER_KEYWORDS = (
    'BEND', '折弯', 'DIM', '标注', 'TEXT', '文字', 'NOTE', '注释',
    'FRAME', '图框', 'BORDER', 'TITLE', 'CENTER', '中心线', 'DEFPOINTS',
)


def _is_non_cutting_entity(entity: Any) -> bool:
    kind = entity.dxftype()
    if kind in _NON_CUTTING_TYPES:
        return True
    layer = str(entity.dxf.get('layer', '0') or '0').upper()
    if any(k in layer for k in _NON_CUTTING_LAYER_KEYWORDS):
        return True
    ltype = str(entity.dxf.get('linetype', 'BYLAYER') or 'BYLAYER').upper()
    if any(k in ltype for k in ('HIDDEN', 'DASH', 'CENTER')):
        return True
    try:
        color = int(entity.dxf.get('color', 256) or 256)
        if color == 1 and ('BEND' in layer or '折弯' in layer):
            return True
    except (TypeError, ValueError):
        pass
    return False


def _qpt(pt: tuple[float, float], tol: float) -> tuple[int, int]:
    step = max(tol * 0.5, 1e-4)
    return (round(pt[0] / step), round(pt[1] / step))


def _arc_length_mm(radius: float, start_deg: float, end_deg: float) -> float:
    span = (end_deg - start_deg) % 360.0
    if span <= 1e-9:
        return 0.0
    return radius * math.radians(span)


def _arc_endpoints(c: tuple[float, float], r: float, a0_deg: float, a1_deg: float) -> tuple[tuple[float, float], tuple[float, float]]:
    r0 = math.radians(a0_deg)
    r1 = math.radians(a1_deg)
    return (
        (c[0] + r * math.cos(r0), c[1] + r * math.sin(r0)),
        (c[0] + r * math.cos(r1), c[1] + r * math.sin(r1)),
    )


def _populate_clean_msp(
    msp: Any,
    lines: list[dict[str, Any]],
    arcs: list[dict[str, Any]],
    circles: list[dict[str, Any]],
) -> None:
    for ln in lines:
        msp.add_line(ln['p'], ln['q'], dxfattribs={'layer': 'CUT'})
    for ac in arcs:
        msp.add_arc(
            ac['c'],
            ac['r'],
            ac['start_deg'],
            ac['end_deg'],
            dxfattribs={'layer': 'CUT'},
        )
    for ci in circles:
        msp.add_circle(ci['c'], ci['r'], dxfattribs={'layer': 'CUT'})


def audit_and_clean_laser_dxf(
    dxf_path: str | Path,
    out_dxf_path: str | Path | None = None,
    *,
    merge_tol_mm: float = 0.05,
    gap_close_tol_mm: float = 0.15,
    min_seg_mm: float = 0.05,
    strip_non_cutting: bool = True,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Audit cutting topology of a laser DXF and optionally emit a cleaned sibling copy."""
    import ezdxf

    src = Path(dxf_path).expanduser().resolve(strict=True)
    if not src.is_file():
        raise FileNotFoundError(f'DXF 文件不存在：{dxf_path}')
    before_sha = digest_file(src)

    if out_dxf_path is None:
        out_path = (src.parent / f'{src.stem}_laser_clean.dxf').resolve()
    else:
        out_path = Path(out_dxf_path).expanduser().resolve()
    if not dry_run and out_path == src:
        raise ValueError('安全护栏：净化输出路径不能与原 DXF 路径相同，禁止覆盖原文件。')

    doc = ezdxf.readfile(str(src))
    msp = doc.modelspace()
    unit_info = UNITS_TO_MM.get(doc.units)
    unit_factor = float(unit_info[0]) if unit_info else 1.0

    raw_entities = list(msp)
    cut_candidates = [e for e in raw_entities if e.dxftype() in {'LINE', 'ARC', 'CIRCLE', 'LWPOLYLINE', 'POLYLINE'}]
    try:
        before_audit = audit_cutting_topology(cut_candidates, unit_factor)
    except Exception as exc:
        before_audit = {'verified': False, 'issues': [str(exc)], 'issue_locations': []}

    removed_non_cutting = 0
    removed_tiny_segments = 0
    removed_duplicates = 0

    raw_lines: list[dict[str, Any]] = []
    raw_arcs: list[dict[str, Any]] = []
    raw_circles: list[dict[str, Any]] = []

    def _collect_primitive(ent: Any) -> None:
        nonlocal removed_tiny_segments
        kind = ent.dxftype()
        if kind in {'LWPOLYLINE', 'POLYLINE'}:
            for child in ent.virtual_entities():
                _collect_primitive(child)
            return
        if kind == 'LINE':
            p = (float(ent.dxf.start[0]) * unit_factor, float(ent.dxf.start[1]) * unit_factor)
            q = (float(ent.dxf.end[0]) * unit_factor, float(ent.dxf.end[1]) * unit_factor)
            if not (all(math.isfinite(v) for v in p + q)) or math.dist(p, q) < min_seg_mm:
                removed_tiny_segments += 1
                return
            raw_lines.append({'p': p, 'q': q})
            return
        if kind == 'CIRCLE':
            c_wcs = ent.ocs().to_wcs(ent.dxf.center)
            c = (float(c_wcs[0]) * unit_factor, float(c_wcs[1]) * unit_factor)
            r = float(ent.dxf.radius) * unit_factor
            if not (math.isfinite(r) and r >= min_seg_mm * 0.5):
                removed_tiny_segments += 1
                return
            raw_circles.append({'c': c, 'r': r})
            return
        if kind == 'ARC':
            c_wcs = ent.ocs().to_wcs(ent.dxf.center)
            c = (float(c_wcs[0]) * unit_factor, float(c_wcs[1]) * unit_factor)
            r = float(ent.dxf.radius) * unit_factor
            s_deg = float(ent.dxf.start_angle) % 360.0
            e_deg = float(ent.dxf.end_angle) % 360.0
            if not (math.isfinite(r) and r >= min_seg_mm * 0.5) or _arc_length_mm(r, s_deg, e_deg) < min_seg_mm:
                removed_tiny_segments += 1
                return
            raw_arcs.append({'c': c, 'r': r, 'start_deg': s_deg, 'end_deg': e_deg})
            return

    for ent in raw_entities:
        if strip_non_cutting and _is_non_cutting_entity(ent):
            removed_non_cutting += 1
            continue
        if ent.dxftype() not in {'LINE', 'ARC', 'CIRCLE', 'LWPOLYLINE', 'POLYLINE'}:
            removed_non_cutting += 1
            continue
        _collect_primitive(ent)

    # Deduplicate lines (endpoint-order insensitive within merge_tol_mm)
    seen_lines: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    clean_lines: list[dict[str, Any]] = []
    for ln in raw_lines:
        ka, kb = _qpt(ln['p'], merge_tol_mm), _qpt(ln['q'], merge_tol_mm)
        key = (ka, kb) if ka <= kb else (kb, ka)
        if key in seen_lines:
            removed_duplicates += 1
            continue
        seen_lines.add(key)
        clean_lines.append(ln)

    # Deduplicate circles
    seen_circles: set[tuple[tuple[int, int], int]] = set()
    clean_circles: list[dict[str, Any]] = []
    step_r = max(merge_tol_mm * 0.5, 1e-4)
    for ci in raw_circles:
        key_c = (_qpt(ci['c'], merge_tol_mm), round(ci['r'] / step_r))
        if key_c in seen_circles:
            removed_duplicates += 1
            continue
        seen_circles.add(key_c)
        clean_circles.append(ci)

    # Deduplicate arcs
    seen_arcs: set[tuple[Any, ...]] = set()
    clean_arcs: list[dict[str, Any]] = []
    for ac in raw_arcs:
        p0, p1 = _arc_endpoints(ac['c'], ac['r'], ac['start_deg'], ac['end_deg'])
        q0, q1 = _qpt(p0, merge_tol_mm), _qpt(p1, merge_tol_mm)
        ends = (q0, q1) if q0 <= q1 else (q1, q0)
        mid_deg = (ac['start_deg'] + ((ac['end_deg'] - ac['start_deg']) % 360.0) * 0.5) % 360.0
        mid_pt, _ = _arc_endpoints(ac['c'], ac['r'], mid_deg, mid_deg)
        key_a = (_qpt(ac['c'], merge_tol_mm), round(ac['r'] / step_r), ends[0], ends[1], _qpt(mid_pt, merge_tol_mm))
        if key_a in seen_arcs:
            removed_duplicates += 1
            continue
        seen_arcs.add(key_a)
        clean_arcs.append(ac)

    # Detect open (degree-1) endpoints and bridge micro-gaps <= gap_close_tol_mm
    snap_eps = 1e-5
    endpoint_refs: list[dict[str, Any]] = []
    for idx, ln in enumerate(clean_lines):
        endpoint_refs.append({'kind': 'line', 'idx': idx, 'end': 'p', 'pt': ln['p']})
        endpoint_refs.append({'kind': 'line', 'idx': idx, 'end': 'q', 'pt': ln['q']})
    for idx, ac in enumerate(clean_arcs):
        p0, p1 = _arc_endpoints(ac['c'], ac['r'], ac['start_deg'], ac['end_deg'])
        endpoint_refs.append({'kind': 'arc', 'idx': idx, 'end': 'start', 'pt': p0})
        endpoint_refs.append({'kind': 'arc', 'idx': idx, 'end': 'end', 'pt': p1})

    # Cluster endpoints already touching within snap_eps to compute vertex degree
    clusters: list[dict[str, Any]] = []
    for ref in endpoint_refs:
        matched_cluster = None
        for cl in clusters:
            if math.dist(ref['pt'], cl['pt']) <= snap_eps:
                matched_cluster = cl
                break
        if matched_cluster is not None:
            matched_cluster['refs'].append(ref)
        else:
            clusters.append({'pt': ref['pt'], 'refs': [ref]})

    open_clusters = [cl for cl in clusters if len(cl['refs']) == 1]
    paired: set[int] = set()
    closed_micro_gaps: list[dict[str, Any]] = []

    cand_pairs: list[tuple[float, int, int]] = []
    for i in range(len(open_clusters)):
        for j in range(i + 1, len(open_clusters)):
            d = math.dist(open_clusters[i]['pt'], open_clusters[j]['pt'])
            if snap_eps < d <= gap_close_tol_mm:
                cand_pairs.append((d, i, j))
    cand_pairs.sort(key=lambda item: item[0])

    for d, i, j in cand_pairs:
        if i in paired or j in paired:
            continue
        paired.add(i)
        paired.add(j)
        ref_a = open_clusters[i]['refs'][0]
        ref_b = open_clusters[j]['refs'][0]
        pa, pb = ref_a['pt'], ref_b['pt']
        if ref_a['kind'] == 'line' and ref_b['kind'] == 'line':
            mid = ((pa[0] + pb[0]) * 0.5, (pa[1] + pb[1]) * 0.5)
            clean_lines[ref_a['idx']][ref_a['end']] = mid
            clean_lines[ref_b['idx']][ref_b['end']] = mid
            closed_micro_gaps.append({'xy_mm': [round(mid[0], 4), round(mid[1], 4)], 'gap_mm': round(d, 4)})
        elif ref_a['kind'] == 'line' and ref_b['kind'] == 'arc':
            clean_lines[ref_a['idx']][ref_a['end']] = pb
            closed_micro_gaps.append({'xy_mm': [round(pb[0], 4), round(pb[1], 4)], 'gap_mm': round(d, 4)})
        elif ref_b['kind'] == 'line' and ref_a['kind'] == 'arc':
            clean_lines[ref_b['idx']][ref_b['end']] = pa
            closed_micro_gaps.append({'xy_mm': [round(pa[0], 4), round(pa[1], 4)], 'gap_mm': round(d, 4)})
        else:
            # Both arc endpoints: insert a tiny connecting line segment
            clean_lines.append({'p': pa, 'q': pb})
            closed_micro_gaps.append({'xy_mm': [round(pa[0], 4), round(pa[1], 4)], 'gap_mm': round(d, 4)})

    clean_doc = ezdxf.new('R2010')
    clean_doc.units = 4  # mm
    clean_msp = clean_doc.modelspace()
    _populate_clean_msp(clean_msp, clean_lines, clean_arcs, clean_circles)

    if not dry_run:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        clean_doc.saveas(str(out_path))

    if digest_file(src) != before_sha:
        raise RuntimeError(f'安全校验失败：原 DXF 哈希发生变化 {src}')

    after_entities = list(clean_msp)
    try:
        after_audit = audit_cutting_topology(after_entities, 1.0)
    except Exception as exc:
        after_audit = {'verified': False, 'issues': [str(exc)], 'issue_locations': []}

    cut_len_mm = sum(math.dist(ln['p'], ln['q']) for ln in clean_lines)
    cut_len_mm += sum(_arc_length_mm(ac['r'], ac['start_deg'], ac['end_deg']) for ac in clean_arcs)
    cut_len_mm += sum(2.0 * math.pi * ci['r'] for ci in clean_circles)

    loop_cnt = after_audit.get('closed_loop_count')
    pierce_cnt = int(loop_cnt) if loop_cnt is not None else len(clean_circles)

    return {
        'schema_version': 1,
        'kind': 'dxf_laser_cleaner',
        'source_path': str(src),
        'source_sha256': before_sha,
        'output_path': '' if dry_run else str(out_path),
        'output_sha256': '' if dry_run else digest_file(out_path),
        'source_unchanged': True,
        'dry_run': bool(dry_run),
        'before_audit': before_audit,
        'after_audit': after_audit,
        'removed_non_cutting': removed_non_cutting,
        'removed_tiny_segments': removed_tiny_segments,
        'removed_duplicates': removed_duplicates,
        'closed_micro_gaps': closed_micro_gaps,
        'closed_micro_gap_count': len(closed_micro_gaps),
        'remaining_primitive_count': len(after_entities),
        'total_cut_length_m': round(cut_len_mm / 1000.0, 3),
        'pierce_count': pierce_cnt,
        'clean_passed': bool(after_audit.get('verified')),
        'production_approved': False,
    }


def batch_clean_laser_dxf_dir(
    source_dir: str | Path,
    out_dir: str | Path,
    *,
    merge_tol_mm: float = 0.05,
    gap_close_tol_mm: float = 0.15,
    min_seg_mm: float = 0.05,
    strip_non_cutting: bool = True,
) -> dict[str, Any]:
    """Batch clean a directory of laser DXF files into a fresh output directory."""
    src_root = Path(source_dir).expanduser().resolve(strict=True)
    if not src_root.is_dir():
        raise NotADirectoryError(f'源目录不存在：{source_dir}')
    dst_root = Path(out_dir).expanduser().resolve()
    if dst_root == src_root:
        raise ValueError('安全护栏：批量净化输出目录不能与源目录相同。')
    dst_root.mkdir(parents=True, exist_ok=True)

    items: list[dict[str, Any]] = []
    for fp in sorted(src_root.rglob('*.dxf'), key=lambda p: p.as_posix().casefold()):
        lname = fp.name.casefold()
        if lname.endswith('_bend_ref.dxf') or lname.endswith('_laser_clean.dxf'):
            continue
        rel = fp.relative_to(src_root)
        target_p = dst_root / rel
        target_p.parent.mkdir(parents=True, exist_ok=True)
        res = audit_and_clean_laser_dxf(
            fp,
            target_p,
            merge_tol_mm=merge_tol_mm,
            gap_close_tol_mm=gap_close_tol_mm,
            min_seg_mm=min_seg_mm,
            strip_non_cutting=strip_non_cutting,
            dry_run=False,
        )
        res['rel_path'] = rel.as_posix()
        items.append(res)

    passed = sum(1 for it in items if it['clean_passed'])
    tot_dups = sum(int(it['removed_duplicates']) for it in items)
    tot_gaps = sum(int(it['closed_micro_gap_count']) for it in items)
    manifest = {
        'schema_version': 1,
        'kind': 'batch_dxf_laser_clean',
        'source_dir': str(src_root),
        'output_dir': str(dst_root),
        'total_files': len(items),
        'passed_count': passed,
        'needs_manual_fix_count': len(items) - passed,
        'total_duplicates_removed': tot_dups,
        'total_gaps_closed': tot_gaps,
        'items': items,
        'production_approved': False,
    }
    (dst_root / 'laser_clean_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest
