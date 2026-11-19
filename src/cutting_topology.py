"""Read-only closure, duplicate, overlap, intersection, and hierarchy checks."""
import math
from collections import Counter, defaultdict


def _angle_delta(a0, a1):
    val = a1 - a0
    while val <= -math.pi:
        val += math.tau
    while val > math.pi:
        val -= math.tau
    return val


def _wcs_arc_sweep(center, start, mid, end):
    a0 = math.atan2(start[1] - center[1], start[0] - center[0])
    a_mid = math.atan2(mid[1] - center[1], mid[0] - center[0])
    a_end = math.atan2(end[1] - center[1], end[0] - center[0])
    d1 = _angle_delta(a0, a_mid)
    d2 = _angle_delta(a_mid, a_end)
    sweep = d1 + d2
    if abs(sweep) < 1e-10:
        sweep = _angle_delta(a0, a_end)
    return a0, sweep


def _point_on_arc(pt, center, radius, a0, sweep, tol_mm):
    ang = math.atan2(pt[1] - center[1], pt[0] - center[0])
    ang_pad = tol_mm / max(radius, 1e-6)
    if sweep >= 0:
        offset = (ang - a0) % math.tau
        if offset > math.tau - ang_pad:
            offset -= math.tau
        return -ang_pad <= offset <= sweep + ang_pad
    offset = (a0 - ang) % math.tau
    if offset > math.tau - ang_pad:
        offset -= math.tau
    return -ang_pad <= offset <= (-sweep) + ang_pad


def _arc_angular_overlap(a0, sw0, b0, sw1):
    """Return angular overlap (radians >= 0) between two directed arcs on [0, 2pi)."""
    def ccw_interval(start, sweep):
        if sweep >= 0:
            s, span = start % math.tau, min(sweep, math.tau)
        else:
            s, span = (start + sweep) % math.tau, min(-sweep, math.tau)
        e = s + span
        if e <= math.tau:
            return [(s, e)]
        return [(s, math.tau), (0.0, e - math.tau)]

    total = 0.0
    for s1, e1 in ccw_interval(a0, sw0):
        for s2, e2 in ccw_interval(b0, sw1):
            ov = min(e1, e2) - max(s1, s2)
            if ov > 0:
                total += ov
    return total


def _seg_distance_and_point(a0, a1, b0, b1):
    def pt_seg(p, s, e):
        dx, dy = e[0] - s[0], e[1] - s[1]
        sq = dx * dx + dy * dy
        if sq <= 1e-24:
            return math.dist(p, s), s
        t = max(0.0, min(1.0, ((p[0] - s[0]) * dx + (p[1] - s[1]) * dy) / sq))
        q = (s[0] + t * dx, s[1] + t * dy)
        return math.dist(p, q), q

    ux, uy = a1[0] - a0[0], a1[1] - a0[1]
    vx, vy = b1[0] - b0[0], b1[1] - b0[1]
    wx, wy = b0[0] - a0[0], b0[1] - a0[1]
    denom = ux * vy - uy * vx
    if abs(denom) > 1e-18:
        t = (wx * vy - wy * vx) / denom
        u = (wx * uy - wy * ux) / denom
        if 0.0 <= t <= 1.0 and 0.0 <= u <= 1.0:
            return 0.0, (a0[0] + t * ux, a0[1] + t * uy)
    best_d, best_p = pt_seg(a0, b0, b1)
    for cand_p, s, e in ((a1, b0, b1), (b0, a0, a1), (b1, a0, a1)):
        d, q = pt_seg(cand_p, s, e)
        if d < best_d:
            best_d, best_p = d, ((cand_p[0] + q[0]) * 0.5, (cand_p[1] + q[1]) * 0.5)
    return best_d, best_p


def _point_in_polygon(pt, poly):
    x, y = pt
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y):
            x_int = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
            if x < x_int:
                inside = not inside
    return inside


def audit_cutting_topology(entities, unit_factor, *, join_mm=1e-5, max_primitives=40000):
    issues = set()
    locations = []

    def locate(issue, point):
        issues.add(issue)
        if len(locations) < 100:
            row = {'issue': issue, 'xy_mm': [round(v, 6) for v in point]}
            if row not in locations:
                locations.append(row)

    keys = set()
    degrees = Counter()
    adj = defaultdict(set)
    node_edges = defaultdict(list)
    cells = defaultdict(list)
    nodes = []
    prims = []
    count = 0
    circles = 0
    eps = join_mm / unit_factor
    tol_mm = max(join_mm * 2.0, 1e-5)

    def point(value):
        p = tuple(float(v) for v in value)
        if len(p) != 3 or not all(math.isfinite(v) for v in p) or abs(p[2]) * unit_factor > join_mm:
            raise ValueError('non_planar_or_invalid_cutting_geometry')
        return p[:2]

    def to_mm(p):
        return (p[0] * unit_factor, p[1] * unit_factor)

    def node(p):
        cell = tuple(math.floor(v / eps) for v in p)
        matches = []
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for i in cells[(cell[0] + dx, cell[1] + dy)]:
                    if math.dist(p, nodes[i]) <= eps:
                        matches.append(i)
        if len(matches) > 1:
            issues.add('ambiguous_cutting_endpoint_join')
        if matches:
            return matches[0]
        i = len(nodes)
        nodes.append(p)
        cells[cell].append(i)
        return i

    def quant(p):
        return tuple(round(v / eps) for v in p)

    def add_key(key):
        if key in keys:
            issues.add('duplicate_cutting_primitive')
            return True
        keys.add(key)
        return False

    def arc_bbox(c, r, a0, sweep, p_mm, q_mm):
        pts = [p_mm, q_mm]
        for ang in (0.0, math.pi * 0.5, math.pi, math.pi * 1.5):
            if _point_on_arc((c[0] + r * math.cos(ang), c[1] + r * math.sin(ang)), c, r, a0, sweep, 0.0):
                pts.append((c[0] + r * math.cos(ang), c[1] + r * math.sin(ang)))
        return (
            min(pt[0] for pt in pts),
            min(pt[1] for pt in pts),
            max(pt[0] for pt in pts),
            max(pt[1] for pt in pts),
        )

    def visit(e):
        nonlocal count, circles
        count += 1
        if count > max_primitives:
            raise ValueError('cutting_primitive_budget_exceeded')
        kind = e.dxftype()
        if abs(float(e.dxf.get('thickness', 0))) > eps:
            raise ValueError('non_planar_or_invalid_cutting_geometry')
        if kind in ('LWPOLYLINE', 'POLYLINE'):
            if (kind == 'POLYLINE' and not e.is_2d_polyline) or e.has_width:
                raise ValueError('unsupported_cutting_polyline_width_or_dimension')
            for child in e.virtual_entities():
                visit(child)
            return
        if kind == 'LINE':
            p, q = point(e.dxf.start), point(e.dxf.end)
            if math.dist(p, q) <= eps:
                raise ValueError('degenerate_cutting_primitive')
            key = ('line', *sorted((quant(p), quant(q))))
            dup = add_key(key)
            na, nb = node(p), node(q)
            if na == nb:
                raise ValueError('degenerate_cutting_primitive')
            degrees[na] += 1
            degrees[nb] += 1
            adj[na].add(nb)
            adj[nb].add(na)
            p_mm, q_mm = to_mm(p), to_mm(q)
            idx = len(prims)
            prims.append({
                'kind': 'line', 'key': key, 'dup': dup,
                'p': p_mm, 'q': q_mm, 'nodes': (na, nb),
                'bbox': (min(p_mm[0], q_mm[0]), min(p_mm[1], q_mm[1]),
                         max(p_mm[0], q_mm[0]), max(p_mm[1], q_mm[1])),
            })
            node_edges[na].append(idx)
            node_edges[nb].append(idx)
            return

        normal = tuple(float(v) for v in e.dxf.extrusion)
        if abs(normal[0]) > 1e-10 or abs(normal[1]) > 1e-10 or abs(abs(normal[2]) - 1) > 1e-10:
            raise ValueError('non_planar_or_invalid_cutting_geometry')
        center = point(e.ocs().to_wcs(e.dxf.center))
        radius = float(e.dxf.radius)
        if not math.isfinite(radius) or radius <= eps:
            raise ValueError('degenerate_cutting_primitive')
        c_mm = to_mm(center)
        r_mm = radius * unit_factor
        if kind == 'CIRCLE':
            key = ('circle', quant(center), round(radius / eps))
            dup = add_key(key)
            circles += 1
            prims.append({
                'kind': 'circle', 'key': key, 'dup': dup,
                'c': c_mm, 'r': r_mm, 'nodes': (),
                'bbox': (c_mm[0] - r_mm, c_mm[1] - r_mm, c_mm[0] + r_mm, c_mm[1] + r_mm),
            })
            return

        start = float(e.dxf.start_angle)
        end = float(e.dxf.end_angle)
        if not math.isfinite(start) or not math.isfinite(end):
            raise ValueError('degenerate_cutting_primitive')
        span = (end - start) % 360
        if span < 1e-10:
            raise ValueError('degenerate_cutting_primitive')
        p, q = point(e.start_point), point(e.end_point)
        mid = point(e.vertices([start + span / 2]).__next__())
        key = ('arc', quant(center), round(radius / eps), *sorted((quant(p), quant(q))), quant(mid))
        dup = add_key(key)
        na, nb = node(p), node(q)
        if na == nb:
            raise ValueError('degenerate_cutting_primitive')
        degrees[na] += 1
        degrees[nb] += 1
        adj[na].add(nb)
        adj[nb].add(na)
        p_mm, q_mm, mid_mm = to_mm(p), to_mm(q), to_mm(mid)
        a0, sweep = _wcs_arc_sweep(c_mm, p_mm, mid_mm, q_mm)
        idx = len(prims)
        prims.append({
            'kind': 'arc', 'key': key, 'dup': dup,
            'c': c_mm, 'r': r_mm, 'a0': a0, 'sweep': sweep,
            'p': p_mm, 'q': q_mm, 'mid': mid_mm, 'nodes': (na, nb),
            'bbox': arc_bbox(c_mm, r_mm, a0, sweep, p_mm, q_mm),
        })
        node_edges[na].append(idx)
        node_edges[nb].append(idx)

    for entity in entities:
        try:
            visit(entity)
        except (ValueError, TypeError, AttributeError, OverflowError) as error:
            issues.add(str(error) if isinstance(error, ValueError) else 'invalid_cutting_primitive')
            if count > max_primitives:
                break

    for index, degree in sorted(degrees.items()):
        if degree != 2:
            locate('open_or_branched_cutting_path', to_mm(nodes[index]))

    # Pairwise overlap and self/ring intersection checks using sweep-and-prune on X.
    def shared_node_positions(u, v):
        shared = set(u['nodes']) & set(v['nodes'])
        return [to_mm(nodes[n]) for n in shared]

    def check_line_arc_or_circle(ln, ac):
        a0, a1 = ln['p'], ln['q']
        c, r = ac['c'], ac['r']
        ux, uy = a1[0] - a0[0], a1[1] - a0[1]
        L2 = ux * ux + uy * uy
        L = math.sqrt(L2)
        if L <= 1e-12:
            return
        fx, fy = a0[0] - c[0], a0[1] - c[1]
        t_proj = -(fx * ux + fy * uy) / L2
        px, py = a0[0] + t_proj * ux, a0[1] + t_proj * uy
        d_perp = math.hypot(px - c[0], py - c[1])
        if d_perp > r + tol_mm:
            return
        pad_t = tol_mm / L
        candidates = []
        if d_perp >= r - tol_mm:
            if -pad_t <= t_proj <= 1.0 + pad_t:
                tc = max(0.0, min(1.0, t_proj))
                candidates.append((a0[0] + tc * ux, a0[1] + tc * uy))
        else:
            dt = math.sqrt(max(0.0, r * r - d_perp * d_perp)) / L
            for t in (t_proj - dt, t_proj + dt):
                if -pad_t <= t <= 1.0 + pad_t:
                    tc = max(0.0, min(1.0, t))
                    candidates.append((a0[0] + tc * ux, a0[1] + tc * uy))
        shared_pts = shared_node_positions(ln, ac) if ac['kind'] == 'arc' else []
        tangent_guard = max(0.05, 4.0 * math.sqrt(max(r, 1.0) * join_mm))
        for pt in candidates:
            if abs(math.dist(pt, c) - r) > tol_mm * 3:
                continue
            if ac['kind'] == 'arc' and not _point_on_arc(pt, c, r, ac['a0'], ac['sweep'], tol_mm * 2):
                continue
            if shared_pts and any(math.dist(pt, sp) <= tangent_guard for sp in shared_pts):
                continue
            locate('self_or_ring_intersecting_cutting_path', pt)
            return

    def check_pair(u, v):
        if u['key'] == v['key']:
            return
        ku, kv = u['kind'], v['kind']
        if ku == 'line' and kv == 'line':
            a0, a1 = u['p'], u['q']
            b0, b1 = v['p'], v['q']
            ux, uy = a1[0] - a0[0], a1[1] - a0[1]
            La = math.hypot(ux, uy)
            if La <= 1e-12:
                return
            db0 = abs(ux * (b0[1] - a0[1]) - uy * (b0[0] - a0[0])) / La
            db1 = abs(ux * (b1[1] - a0[1]) - uy * (b1[0] - a0[0])) / La
            if db0 <= tol_mm and db1 <= tol_mm:
                t0 = ((b0[0] - a0[0]) * ux + (b0[1] - a0[1]) * uy) / La
                t1 = ((b1[0] - a0[0]) * ux + (b1[1] - a0[1]) * uy) / La
                ov = min(La, max(t0, t1)) - max(0.0, min(t0, t1))
                if ov > tol_mm * 2:
                    issues.add('overlapping_cutting_primitives')
                return
            d, pt = _seg_distance_and_point(a0, a1, b0, b1)
            if d <= tol_mm:
                shared_pts = shared_node_positions(u, v)
                if shared_pts and any(math.dist(pt, sp) <= tol_mm * 4 for sp in shared_pts):
                    return
                locate('self_or_ring_intersecting_cutting_path', pt)
            return

        if ku == 'line' and kv in ('arc', 'circle'):
            check_line_arc_or_circle(u, v)
            return
        if kv == 'line' and ku in ('arc', 'circle'):
            check_line_arc_or_circle(v, u)
            return

        # Both are arc or circle
        c1, r1 = u['c'], u['r']
        c2, r2 = v['c'], v['r']
        dc = math.dist(c1, c2)
        if dc <= tol_mm * 2 and abs(r1 - r2) <= tol_mm * 2:
            if ku == 'circle' or kv == 'circle':
                issues.add('overlapping_cutting_primitives')
                return
            ov_ang = _arc_angular_overlap(u['a0'], u['sweep'], v['a0'], v['sweep'])
            if ov_ang * max(r1, 1e-6) > tol_mm * 2:
                issues.add('overlapping_cutting_primitives')
            return
        if dc > r1 + r2 + tol_mm or dc < abs(r1 - r2) - tol_mm or dc <= 1e-12:
            return
        a_dist = (r1 * r1 - r2 * r2 + dc * dc) / (2.0 * dc)
        h_sq = r1 * r1 - a_dist * a_dist
        ex, ey = (c2[0] - c1[0]) / dc, (c2[1] - c1[1]) / dc
        mx, my = c1[0] + a_dist * ex, c1[1] + a_dist * ey
        if h_sq <= 0.0:
            candidates = [(mx, my)]
        else:
            h = math.sqrt(h_sq)
            candidates = [(mx - h * ey, my + h * ex), (mx + h * ey, my - h * ex)]
        shared_pts = shared_node_positions(u, v) if (ku == 'arc' and kv == 'arc') else []
        tangent_guard = max(0.05, 4.0 * math.sqrt(max(r1, r2, 1.0) * join_mm))
        for pt in candidates:
            if ku == 'arc' and not _point_on_arc(pt, c1, r1, u['a0'], u['sweep'], tol_mm * 2):
                continue
            if kv == 'arc' and not _point_on_arc(pt, c2, r2, v['a0'], v['sweep'], tol_mm * 2):
                continue
            if shared_pts and any(math.dist(pt, sp) <= tangent_guard for sp in shared_pts):
                continue
            locate('self_or_ring_intersecting_cutting_path', pt)
            return

    if count <= max_primitives:
        order = sorted(range(len(prims)), key=lambda idx: prims[idx]['bbox'][0])
        active = []
        pair_checks = 0
        max_pair_checks = 500000
        for idx in order:
            cur = prims[idx]
            bx0, by0, bx1, by1 = cur['bbox']
            active = [j for j in active if prims[j]['bbox'][2] + tol_mm >= bx0]
            for j in active:
                other = prims[j]
                if other['bbox'][1] - tol_mm <= by1 and other['bbox'][3] + tol_mm >= by0:
                    pair_checks += 1
                    if pair_checks > max_pair_checks:
                        issues.add('cutting_primitive_budget_exceeded')
                        break
                    check_pair(other, cur)
            if pair_checks > max_pair_checks:
                break
            active.append(idx)

    remaining = set(degrees)
    components = []
    while remaining:
        seed = remaining.pop()
        comp_nodes = {seed}
        stack = [seed]
        while stack:
            for neighbour in adj[stack.pop()]:
                if neighbour in remaining:
                    remaining.remove(neighbour)
                    comp_nodes.add(neighbour)
                    stack.append(neighbour)
        components.append(comp_nodes)

    loops = circles + len(components)
    if not loops:
        issues.add('no_closed_cutting_path')

    # Verify Jordan contour nesting hierarchy when closed and intersection-free:
    # single-part cutting files must have 1 outer contour and no islands inside holes (depth >= 2).
    if not issues and loops > 1 and loops <= 2000:
        loop_polys = []
        loop_samples = []
        for prim in prims:
            if prim['kind'] == 'circle':
                c, r = prim['c'], prim['r']
                steps = max(32, min(256, int(math.ceil(math.pi / math.acos(max(-1.0, 1.0 - 0.005 / max(r, 0.01)))))))
                poly = [(c[0] + r * math.cos(math.tau * k / steps), c[1] + r * math.sin(math.tau * k / steps)) for k in range(steps)]
                loop_polys.append((prim['bbox'], poly))
                loop_samples.append((c[0] + r, c[1]))
        for comp_nodes in components:
            start_node = min(comp_nodes)
            cur_node = start_node
            prev_edge = None
            poly = []
            visited_steps = 0
            while visited_steps < len(comp_nodes) + 1:
                edges_here = [ei for ei in node_edges[cur_node] if ei != prev_edge]
                if not edges_here:
                    break
                ei = edges_here[0]
                edge = prims[ei]
                na, nb = edge['nodes']
                forward = (cur_node == na)
                next_node = nb if forward else na
                if edge['kind'] == 'line':
                    poly.append(edge['p'] if forward else edge['q'])
                else:
                    c, r = edge['c'], edge['r']
                    a_start = edge['a0'] if forward else (edge['a0'] + edge['sweep'])
                    sw = edge['sweep'] if forward else -edge['sweep']
                    steps = max(4, min(128, int(math.ceil(abs(sw) / max(0.05, 2.0 * math.acos(max(-1.0, 1.0 - 0.005 / max(r, 0.01))))))))
                    for k in range(steps):
                        ang = a_start + sw * (k / steps)
                        poly.append((c[0] + r * math.cos(ang), c[1] + r * math.sin(ang)))
                prev_edge = ei
                cur_node = next_node
                visited_steps += 1
                if cur_node == start_node:
                    break
            if len(poly) >= 3:
                xs = [pt[0] for pt in poly]
                ys = [pt[1] for pt in poly]
                loop_polys.append(((min(xs), min(ys), max(xs), max(ys)), poly))
                loop_samples.append(poly[0])
        if len(loop_polys) == loops:
            depths = []
            for i, sample in enumerate(loop_samples):
                depth = 0
                sx, sy = sample
                for j, (bbox_j, poly_j) in enumerate(loop_polys):
                    if i == j:
                        continue
                    if sx < bbox_j[0] or sx > bbox_j[2] or sy < bbox_j[1] or sy > bbox_j[3]:
                        continue
                    if _point_in_polygon(sample, poly_j):
                        depth += 1
                depths.append(depth)
            outer_count = sum(1 for d in depths if d == 0)
            if outer_count != 1:
                issues.add('multiple_disjoint_outer_contours')
            if any(d >= 2 for d in depths):
                issues.add('nested_island_or_wrong_contour_hierarchy')

    return {
        'verified': not issues,
        'issues': sorted(issues),
        'issue_locations': locations,
        'closed_loop_count': loops if not issues else None,
        'primitive_count': count,
        'endpoint_tolerance_mm': join_mm,
        'scope': 'XY_closure_duplicates_overlaps_intersections_and_hierarchy',
        'self_intersections_verified': True,
        'hole_geometry_verified': False,
        'manufacturing_approved': False,
    }
