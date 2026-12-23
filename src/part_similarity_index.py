# -*- coding: utf-8 -*-
"""历史钣金零件库增量几何索引与相似件检索（同件异名 / 孔距微调 / 左右镜像件）。"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
from typing import Any

DEFAULT_INDEX_FILENAME = '.sw_ai_part_similarity_index.json'


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def extract_candidate_fingerprint(
    cand: dict[str, Any],
    *,
    source_path: str = '',
    rel_path: str = '',
) -> dict[str, Any] | None:
    """从 sheet_batch_review 候选字典提取尺寸、折弯与孔群标准化几何指纹。"""
    if not isinstance(cand, dict) or cand.get('text_frame'):
        return None
    bounds = cand.get('bounds_mm')
    if not bounds or len(bounds) != 4:
        return None
    min_x, min_y, max_x, max_y = (float(v) for v in bounds)
    w = abs(max_x - min_x)
    h = abs(max_y - min_y)
    if w <= 1e-6 or h <= 1e-6:
        return None

    cx = (min_x + max_x) / 2.0
    cy = (min_y + max_y) / 2.0
    rotated_90 = h > w
    long_mm = round(max(w, h), 3)
    short_mm = round(min(w, h), 3)

    hole_points: list[tuple[float, float, float]] = []
    hole_diams: list[float] = []
    for hole in cand.get('holes') or ():
        if not isinstance(hole, dict):
            continue
        kind = str(hole.get('kind') or '').lower()
        if kind == 'circle' or ('cx' in hole and 'cy' in hole and 'r' in hole):
            hx, hy = float(hole['cx']), float(hole['cy'])
            dia = round(abs(float(hole['r'])) * 2.0, 2)
        elif hole.get('points'):
            pts = hole['points']
            xs = [float(p[0]) for p in pts]
            ys = [float(p[1]) for p in pts]
            hx, hy = (min(xs) + max(xs)) / 2.0, (min(ys) + max(ys)) / 2.0
            dia = round(max(max(xs) - min(xs), max(ys) - min(ys)), 2)
        else:
            continue
        dx, dy = hx - cx, hy - cy
        if rotated_90:
            # 顺时针旋转 90 度使长边沿水平轴
            nx, ny = dy, -dx
        else:
            nx, ny = dx, dy
        hole_points.append((round(nx, 3), round(ny, 3), dia))
        hole_diams.append(dia)

    hole_points.sort()
    hole_diams.sort()

    pitches: list[float] = []
    n_h = len(hole_points)
    for i in range(n_h):
        for j in range(i + 1, n_h):
            pitches.append(round(math.hypot(hole_points[i][0] - hole_points[j][0], hole_points[i][1] - hole_points[j][1]), 3))
    pitches.sort()

    bend_count = int(cand.get('candidate_bend_count') if cand.get('candidate_bend_count') is not None else len(cand.get('bend_segments') or ()))
    thk = cand.get('thickness_mm')
    thk_val = round(float(thk), 3) if isinstance(thk, (int, float)) and not isinstance(thk, bool) and math.isfinite(float(thk)) else None

    return {
        'part_no': str(cand.get('part_no') or cand.get('label') or f"P{cand.get('profile', '')}"),
        'source_path': source_path,
        'rel_path': rel_path,
        'long_mm': long_mm,
        'short_mm': short_mm,
        'thickness_mm': thk_val,
        'bend_count': bend_count,
        'hole_count': n_h,
        'hole_diameters_mm': hole_diams,
        'hole_points_local': [[p[0], p[1], p[2]] for p in hole_points],
        'pairwise_pitches_mm': pitches,
    }


def _inspect_dxf_fingerprints(dxf_path: Path, rel_path: str) -> list[dict[str, Any]]:
    from sheet_batch_review import inspect_sheet_batch

    rep = inspect_sheet_batch(dxf_path)
    out: list[dict[str, Any]] = []
    for cand in rep.get('candidates') or ():
        fp = extract_candidate_fingerprint(cand, source_path=str(dxf_path), rel_path=rel_path)
        if fp is not None:
            out.append(fp)
    return out


def build_or_update_part_index(
    library_dir: str | Path,
    *,
    index_path: str | Path | None = None,
    max_files: int = 500,
) -> dict[str, Any]:
    """扫描历史图纸库并按文件大小与 mtime 增量更新几何特征索引。"""
    lib_root = Path(library_dir).expanduser().resolve(strict=True)
    if not lib_root.is_dir():
        raise ValueError(f'历史零件库目录不存在：{library_dir}')
    idx_file = Path(index_path).expanduser().resolve() if index_path else (lib_root / DEFAULT_INDEX_FILENAME)

    existing_entries: dict[str, dict[str, Any]] = {}
    if idx_file.is_file():
        try:
            loaded = json.loads(idx_file.read_text(encoding='utf-8-sig'))
            if isinstance(loaded, dict) and isinstance(loaded.get('entries'), dict):
                existing_entries = loaded['entries']
        except Exception:
            existing_entries = {}

    dxf_files = sorted(
        (p for p in lib_root.rglob('*') if p.is_file() and p.suffix.casefold() == '.dxf'),
        key=lambda p: p.relative_to(lib_root).as_posix().casefold(),
    )
    if len(dxf_files) > max_files:
        dxf_files = dxf_files[:max_files]

    new_entries: dict[str, dict[str, Any]] = {}
    reused_count = 0
    updated_count = 0
    skipped_errors: list[dict[str, str]] = []

    for dxf in dxf_files:
        rel = dxf.relative_to(lib_root).as_posix()
        st = dxf.stat()
        prev = existing_entries.get(rel)
        if (
            isinstance(prev, dict)
            and prev.get('size_bytes') == st.st_size
            and prev.get('mtime_ns') == st.st_mtime_ns
            and isinstance(prev.get('parts'), list)
        ):
            new_entries[rel] = prev
            reused_count += 1
            continue
        try:
            parts = _inspect_dxf_fingerprints(dxf, rel)
            new_entries[rel] = {
                'rel_path': rel,
                'source_path': str(dxf),
                'size_bytes': st.st_size,
                'mtime_ns': st.st_mtime_ns,
                'sha256': _sha256_file(dxf),
                'parts': parts,
            }
            updated_count += 1
        except Exception as exc:
            skipped_errors.append({'rel_path': rel, 'error': str(exc)})

    payload = {
        'schema_version': 1,
        'library_dir': str(lib_root),
        'entries': new_entries,
        'file_count': len(new_entries),
        'part_count': sum(len(e.get('parts') or ()) for e in new_entries.values()),
        'reused_count': reused_count,
        'updated_count': updated_count,
        'skipped_errors': skipped_errors,
        'production_approved': False,
    }
    idx_file.parent.mkdir(parents=True, exist_ok=True)
    idx_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')
    payload['index_path'] = str(idx_file)
    return payload


def _point_set_max_dev(
    pts_a: list[list[float]],
    pts_b: list[list[float]],
    transform: tuple[int, int],
) -> float:
    """Greedy bijective max point deviation under (sx, sy) reflection/rotation of pts_b."""
    if len(pts_a) != len(pts_b):
        return float('inf')
    if not pts_a:
        return 0.0
    sx, sy = transform
    rem = list(range(len(pts_b)))
    worst = 0.0
    for ax, ay, _ad in pts_a:
        best_idx = -1
        best_d = float('inf')
        for r_pos, bi in enumerate(rem):
            bx, by, _bd = pts_b[bi]
            d = math.hypot(ax - sx * bx, ay - sy * by)
            if d < best_d:
                best_d = d
                best_idx = r_pos
        if best_idx < 0:
            return float('inf')
        rem.pop(best_idx)
        worst = max(worst, best_d)
    return worst


def _compare_fingerprints(
    q: dict[str, Any],
    cand: dict[str, Any],
    *,
    dim_tol_mm: float,
    pitch_tol_mm: float,
) -> dict[str, Any] | None:
    dl = abs(q['long_mm'] - cand['long_mm'])
    ds = abs(q['short_mm'] - cand['short_mm'])
    max_dim_diff = max(dl, ds)
    near_outline_limit = max(dim_tol_mm * 5.0, 20.0)
    if max_dim_diff > near_outline_limit:
        return None

    thk_note = ''
    if q['thickness_mm'] is not None and cand['thickness_mm'] is not None:
        if abs(q['thickness_mm'] - cand['thickness_mm']) > 0.15:
            thk_note = f"板厚差 {cand['thickness_mm']:g} vs {q['thickness_mm']:g} mm"

    same_outline = max_dim_diff <= dim_tol_mm
    same_bends = q['bend_count'] == cand['bend_count']
    same_holes_cnt = q['hole_count'] == cand['hole_count']
    diams_close = same_holes_cnt and all(
        abs(a - b) <= 0.35 for a, b in zip(q['hole_diameters_mm'], cand['hole_diameters_mm'])
    )

    q_pts = q['hole_points_local']
    c_pts = cand['hole_points_local']

    if same_outline and same_bends and diams_close:
        direct_dev = min(_point_set_max_dev(q_pts, c_pts, (1, 1)), _point_set_max_dev(q_pts, c_pts, (-1, -1)))
        mirror_dev = min(_point_set_max_dev(q_pts, c_pts, (-1, 1)), _point_set_max_dev(q_pts, c_pts, (1, -1)))

        if direct_dev <= pitch_tol_mm and not thk_note:
            score = round(100.0 - max_dim_diff * 2.0 - direct_dev * 2.0, 1)
            return {
                'match_type': 'identical_alias',
                'match_label': '同件异名（可直接复用）',
                'score': max(90.0, score),
                'diff_summary': (
                    f"外形 {cand['long_mm']:g}×{cand['short_mm']:g} mm · {cand['hole_count']}孔 · "
                    f"{cand['bend_count']}折弯一致（最大孔偏 {direct_dev:g} mm）"
                ),
            }
        if mirror_dev <= pitch_tol_mm and direct_dev > pitch_tol_mm and not thk_note:
            score = round(95.0 - max_dim_diff * 2.0 - mirror_dev * 2.0, 1)
            return {
                'match_type': 'mirror_hand',
                'match_label': '左右镜像件（对称手）',
                'score': max(85.0, score),
                'diff_summary': (
                    f"外形 {cand['long_mm']:g}×{cand['short_mm']:g} mm · 镜像孔最大偏 {mirror_dev:g} mm"
                    f"（非对称原向偏 {direct_dev:g} mm）"
                ),
            }

    if same_outline:
        diffs: list[str] = []
        if not same_bends:
            diffs.append(f"折弯 {cand['bend_count']} vs {q['bend_count']}")
        if not same_holes_cnt:
            diffs.append(f"孔数 {cand['hole_count']} vs {q['hole_count']}")
        elif not diams_close:
            diffs.append('孔径序列不同')
        else:
            direct_dev = min(_point_set_max_dev(q_pts, c_pts, (1, 1)), _point_set_max_dev(q_pts, c_pts, (-1, -1)))
            diffs.append(f"孔距/孔位偏 Δ{direct_dev:g} mm")
        if thk_note:
            diffs.append(thk_note)
        return {
            'match_type': 'pitch_variant',
            'match_label': '同外形孔距/特征差异',
            'score': max(55.0, round(86.0 - max_dim_diff * 3.0 - len(diffs) * 4.0, 1)),
            'diff_summary': f"外形相近 {cand['long_mm']:g}×{cand['short_mm']:g} mm：" + '；'.join(diffs),
        }

    return {
        'match_type': 'near_outline',
        'match_label': '外形相近旧件',
        'score': max(30.0, round(75.0 - max_dim_diff * 2.0, 1)),
        'diff_summary': (
            f"外形 {cand['long_mm']:g}×{cand['short_mm']:g} mm"
            f"（长宽差 Δ{dl:g} / Δ{ds:g} mm · {cand['hole_count']}孔）"
        ),
    }


def search_similar_parts(
    query: dict[str, Any] | str | Path,
    library_dir: str | Path,
    *,
    index_path: str | Path | None = None,
    dim_tol_mm: float = 2.0,
    pitch_tol_mm: float = 0.5,
    top_k: int = 10,
) -> dict[str, Any]:
    """在本地历史零件库中检索同件异名、左右镜像件或孔距微调历史零件。"""
    exclude_path: Path | None = None
    if isinstance(query, (str, Path)):
        q_path = Path(query).expanduser().resolve(strict=True)
        exclude_path = q_path
        fps = _inspect_dxf_fingerprints(q_path, q_path.name)
        if not fps:
            raise ValueError(f'图纸中未识别出有效钣金实体轮廓：{q_path.name}')
        q_fp = max(fps, key=lambda f: f['long_mm'] * f['short_mm'])
    elif isinstance(query, dict):
        if 'long_mm' in query and 'hole_points_local' in query:
            q_fp = query
        else:
            q_fp = extract_candidate_fingerprint(query)
            if q_fp is None:
                raise ValueError('当前选中轮廓缺少有效包围盒，无法执行相似件匹配。')
            if query.get('source_path'):
                try:
                    exclude_path = Path(str(query['source_path'])).expanduser().resolve()
                except Exception:
                    exclude_path = None
    else:
        raise ValueError('query 必须是 DXF 文件路径或候选零件字典。')

    idx_data = build_or_update_part_index(library_dir, index_path=index_path)
    matches: list[dict[str, Any]] = []

    for entry in (idx_data.get('entries') or {}).values():
        ep = Path(str(entry.get('source_path') or '')).resolve() if entry.get('source_path') else None
        if exclude_path is not None and ep is not None and ep == exclude_path:
            continue
        for cand in entry.get('parts') or ():
            cmp_res = _compare_fingerprints(q_fp, cand, dim_tol_mm=dim_tol_mm, pitch_tol_mm=pitch_tol_mm)
            if cmp_res is None:
                continue
            matches.append({
                **cmp_res,
                'source_path': entry.get('source_path', ''),
                'rel_path': entry.get('rel_path', ''),
                'part_no': cand.get('part_no', ''),
                'long_mm': cand.get('long_mm'),
                'short_mm': cand.get('short_mm'),
                'thickness_mm': cand.get('thickness_mm'),
                'bend_count': cand.get('bend_count'),
                'hole_count': cand.get('hole_count'),
            })

    matches.sort(key=lambda m: (-float(m['score']), str(m['rel_path'])))
    if top_k > 0:
        matches = matches[:top_k]

    return {
        'schema_version': 1,
        'library_dir': idx_data['library_dir'],
        'index_path': idx_data['index_path'],
        'indexed_files': idx_data['file_count'],
        'indexed_parts': idx_data['part_count'],
        'reused_count': idx_data['reused_count'],
        'updated_count': idx_data['updated_count'],
        'query_summary': (
            f"{q_fp['part_no']} ({q_fp['long_mm']:g}×{q_fp['short_mm']:g} mm · "
            f"{q_fp['hole_count']}孔 · {q_fp['bend_count']}折弯)"
        ),
        'match_count': len(matches),
        'matches': matches,
        'production_approved': False,
    }
