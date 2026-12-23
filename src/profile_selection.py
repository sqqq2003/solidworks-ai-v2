from __future__ import annotations

import math
from dataclasses import dataclass

from cad_analyzer import Primitive, primitive_bounds

# (sx, sy, ex, ey, dx, dy, min_x, max_x, min_y, max_y, edge_scale, inv_dy_or_none)
_EdgeTuple = tuple[float, float, float, float, float, float, float, float, float, float, float, float | None]


class _ProfileBounds:
    __slots__ = (
        "index",
        "points",
        "min_x",
        "min_y",
        "max_x",
        "max_y",
        "area",
        "_edges",
        "_samples",
        "_is_axis_rect",
    )

    def __init__(
        self,
        index: int,
        points: tuple[tuple[float, float], ...],
        min_x: float,
        min_y: float,
        max_x: float,
        max_y: float,
        area: float,
    ) -> None:
        self.index = index
        self.points = points
        self.min_x = min_x
        self.min_y = min_y
        self.max_x = max_x
        self.max_y = max_y
        self.area = area
        self._edges: tuple[_EdgeTuple, ...] | None = None
        self._samples: tuple[tuple[float, float], ...] | None = None
        self._is_axis_rect: bool | None = None

    @property
    def edges(self) -> tuple[_EdgeTuple, ...]:
        val = self._edges
        if val is None:
            val = _build_edges(self.points)
            self._edges = val
        return val

    @property
    def samples(self) -> tuple[tuple[float, float], ...]:
        val = self._samples
        if val is None:
            val = _build_samples(self.points)
            self._samples = val
        return val

    @property
    def is_axis_rect(self) -> bool:
        val = self._is_axis_rect
        if val is not None:
            return val
        rect_area = (self.max_x - self.min_x) * (self.max_y - self.min_y)
        if rect_area <= 1e-9 or abs(self.area - rect_area) > max(rect_area * 1e-6, 1e-6):
            self._is_axis_rect = False
            return False
        min_x, max_x, min_y, max_y = self.min_x, self.max_x, self.min_y, self.max_y
        for sx, sy, _ex, _ey, dx, dy, *_ in self.edges:
            is_vert = abs(dx) <= 1e-9 and (abs(sx - min_x) <= 1e-6 or abs(sx - max_x) <= 1e-6)
            is_horiz = abs(dy) <= 1e-9 and (abs(sy - min_y) <= 1e-6 or abs(sy - max_y) <= 1e-6)
            if not (is_vert or is_horiz):
                self._is_axis_rect = False
                return False
        self._is_axis_rect = True
        return True

    @property
    def centroid(self) -> tuple[float, float]:
        return ((self.min_x + self.max_x) / 2.0, (self.min_y + self.max_y) / 2.0)

    @property
    def diagonal(self) -> float:
        return max(
            ((self.max_x - self.min_x) ** 2 + (self.max_y - self.min_y) ** 2) ** 0.5,
            1.0,
        )


def _signed_area(points: tuple[tuple[float, float], ...]) -> float:
    n = len(points)
    if n < 3:
        return 0.0
    total = 0.0
    px, py = points[-1]
    for x, y in points:
        total += px * y - x * py
        px, py = x, y
    return total / 2.0


def _build_edges(points: tuple[tuple[float, float], ...]) -> tuple[_EdgeTuple, ...]:
    edges: list[_EdgeTuple] = []
    n = len(points)
    for i in range(n):
        sx, sy = points[i]
        ex, ey = points[i + 1] if i + 1 < n else points[0]
        dx = ex - sx
        dy = ey - sy
        min_x = sx if sx <= ex else ex
        max_x = ex if sx <= ex else sx
        min_y = sy if sy <= ey else ey
        max_y = ey if sy <= ey else sy
        adx = dx if dx >= 0.0 else -dx
        ady = dy if dy >= 0.0 else -dy
        scale = adx if adx >= ady else ady
        if scale < 1.0:
            scale = 1.0
        inv_dy = (dx / dy) if (dy > 1e-18 or dy < -1e-18) else None
        edges.append((sx, sy, ex, ey, dx, dy, min_x, max_x, min_y, max_y, scale, inv_dy))
    return tuple(edges)


def _build_samples(points: tuple[tuple[float, float], ...]) -> tuple[tuple[float, float], ...]:
    samples: list[tuple[float, float]] = []
    n = len(points)
    for i in range(n):
        sx, sy = points[i]
        ex, ey = points[i + 1] if i + 1 < n else points[0]
        samples.append((sx, sy))
        samples.append(((sx + ex) * 0.5, (sy + ey) * 0.5))
    return tuple(samples)


def _contains_point_edges(
    point: tuple[float, float],
    edges: tuple[_EdgeTuple, ...],
    tolerance: float,
) -> bool:
    x, y = point
    inside = False
    for sx, sy, ex, ey, dx, dy, min_x, max_x, min_y, max_y, scale, inv_dy in edges:
        if y < min_y - tolerance or y > max_y + tolerance or x > max_x + tolerance:
            continue
        if x >= min_x - tolerance:
            cross = (x - sx) * dy - (y - sy) * dx
            if cross < 0.0:
                cross = -cross
            if cross <= tolerance * scale:
                return True
        if (sy > y) != (ey > y):
            if inv_dy is not None and x < sx + (y - sy) * inv_dy:
                inside = not inside
    return inside


def _contains_point(
    point: tuple[float, float],
    polygon: tuple[tuple[float, float], ...],
    tolerance: float,
) -> bool:
    return _contains_point_edges(point, _build_edges(polygon), tolerance)


def _profile_bounds(index: int, profile: Primitive) -> _ProfileBounds | None:
    if not profile.closed or profile.is_bend or len(profile.points) < 4:
        return None
    points = profile.points
    if points[0] == points[-1]:
        points = points[:-1]
    if len(points) < 3:
        return None
    area = abs(_signed_area(points))
    if area <= 1e-9:
        return None
    min_x, min_y, max_x, max_y = primitive_bounds(profile)
    return _ProfileBounds(
        index,
        points,
        min_x,
        min_y,
        max_x,
        max_y,
        area,
    )


def _sample_points(inner: _ProfileBounds) -> tuple[tuple[float, float], ...]:
    return inner.samples


def _aabb_contains(
    inner: _ProfileBounds,
    outer: _ProfileBounds,
    *,
    margin: float = 0.0,
) -> bool:
    return (
        outer.min_x - margin <= inner.min_x
        and outer.min_y - margin <= inner.min_y
        and outer.max_x + margin >= inner.max_x
        and outer.max_y + margin >= inner.max_y
    )


def _contains_profile(inner: _ProfileBounds, outer: _ProfileBounds) -> bool:
    """严格一点的包含：用于孔/槽切除与缩短同步。"""

    if (
        outer.index == inner.index
        or outer.area <= inner.area * (1 + 1e-9)
        or not _aabb_contains(inner, outer, margin=0.0)
    ):
        return False
    if outer.is_axis_rect:
        return True
    # CAD 导出常有 0.1~0.5 mm 缝；按外轮廓对角线放宽。
    tolerance = max(outer.diagonal * 2e-3, 0.5)
    i_min_x, i_min_y, i_max_x, i_max_y = inner.min_x, inner.min_y, inner.max_x, inner.max_y
    y_lo = i_min_y - tolerance
    y_hi = i_max_y + tolerance
    x_lo = i_min_x - tolerance
    x_hi = i_max_x + tolerance

    # Only outer edges overlapping inner's y-band and extending to/right of inner can touch or cross rays.
    active_edges: list[_EdgeTuple] = []
    all_strict_right_spanning = True
    for edge in outer.edges:
        # edge = (sx, sy, ex, ey, dx, dy, min_x, max_x, min_y, max_y, scale, inv_dy)
        e_min_x, e_max_x, e_min_y, e_max_y = edge[6], edge[7], edge[8], edge[9]
        if e_max_y < y_lo or e_min_y > y_hi or e_max_x < x_lo:
            continue
        active_edges.append(edge)
        if all_strict_right_spanning:
            if not (
                edge[11] is not None
                and e_min_x > x_hi
                and e_min_y < i_min_y
                and e_max_y > i_max_y
            ):
                all_strict_right_spanning = False

    if not active_edges:
        return False
    if all_strict_right_spanning:
        return (len(active_edges) & 1) == 1

    samples = inner.samples
    total = len(samples)
    if not total:
        return False
    needed = max(1, int(total * 0.85 + 0.999))
    max_misses = total - needed
    edges_tuple = tuple(active_edges)
    hits = 0
    misses = 0
    for point in samples:
        if _contains_point_edges(point, edges_tuple, tolerance):
            hits += 1
            if hits >= needed:
                return True
        else:
            misses += 1
            if misses > max_misses:
                return False
    return hits >= needed


def _loosely_enclosed(
    inner: _ProfileBounds,
    outer: _ProfileBounds,
    *,
    contains_fn=None,
) -> bool:
    """宽松包含：从外轮廓候选里隐藏内部孔、槽、方，以及嵌在外框里的细节。"""

    if (
        outer.index == inner.index
        or outer.area <= inner.area * 1.15
        or not _aabb_contains(inner, outer, margin=0.0)
    ):
        return False
    if (contains_fn(inner, outer) if contains_fn is not None else _contains_profile(inner, outer)):
        return True
    # 包围盒明显落在外轮廓内，且面积显著更小 → 视为内部细节，不参与钣金外轮廓。
    inset = max(outer.diagonal * 0.01, 0.2)
    if not _aabb_contains(inner, outer, margin=-inset):
        return False
    if inner.area > outer.area * 0.55:
        return False
    tolerance = max(outer.diagonal * 2e-3, 0.5)
    if _contains_point_edges(inner.centroid, outer.edges, tolerance):
        return True
    # C 形等开口轮廓：内部孔洞的质心可能落在材料外，但仍在外框包围盒内。
    return _aabb_contains(inner, outer, margin=-inset)


def _make_enclosure_cache():
    """Per-call memoization of strict/loose containment pairs without cross-call global state."""
    contains_memo: dict[tuple[int, int], bool] = {}
    loose_memo: dict[tuple[int, int], bool] = {}

    def contains(inner: _ProfileBounds, outer: _ProfileBounds) -> bool:
        key = (inner.index, outer.index)
        cached = contains_memo.get(key)
        if cached is not None:
            return cached
        res = _contains_profile(inner, outer)
        contains_memo[key] = res
        return res

    def loose(inner: _ProfileBounds, outer: _ProfileBounds) -> bool:
        key = (inner.index, outer.index)
        cached = loose_memo.get(key)
        if cached is not None:
            return cached
        res = _loosely_enclosed(inner, outer, contains_fn=contains)
        loose_memo[key] = res
        return res

    def enclosed(inner: _ProfileBounds, outer: _ProfileBounds) -> bool:
        return contains(inner, outer) or loose(inner, outer)

    return contains, loose, enclosed


def _is_round(bounds: _ProfileBounds) -> bool:
    width = bounds.max_x - bounds.min_x
    height = bounds.max_y - bounds.min_y
    short = min(width, height)
    if short <= 1e-6:
        return False
    if max(width, height) / short > 1.25:
        return False
    ellipse = math.pi * (width / 2.0) * (height / 2.0)
    return bounds.area >= ellipse * 0.7


def _looks_like_part(bounds: _ProfileBounds) -> bool:
    """能单独做成一块钣金的闭合外形，排除圆孔和很小的槽。"""

    width = bounds.max_x - bounds.min_x
    height = bounds.max_y - bounds.min_y
    return (
        bounds.area >= 700.0
        and min(width, height) >= 16.0
        and not _is_round(bounds)
    )


def _directly_inside(
    inner: _ProfileBounds,
    outer: _ProfileBounds,
    metadata: list[_ProfileBounds],
    *,
    enclosed_fn=None,
) -> bool:
    check_enclosed = enclosed_fn if enclosed_fn is not None else (
        lambda a, b: _contains_profile(a, b) or _loosely_enclosed(a, b)
    )
    if not check_enclosed(inner, outer):
        return False
    for other in metadata:
        if other.index in (inner.index, outer.index):
            continue
        if other.area <= inner.area or outer.area <= other.area * (1 + 1e-9):
            continue
        if not _aabb_contains(inner, other, margin=0.0) or not _aabb_contains(other, outer, margin=0.0):
            continue
        if not check_enclosed(other, outer):
            continue
        if check_enclosed(inner, other):
            return False
    return True


def _is_sheet_frame(
    container: _ProfileBounds,
    metadata: list[_ProfileBounds],
    *,
    enclosed_fn=None,
    part_candidates: list[_ProfileBounds] | None = None,
) -> bool:
    """图框：里面放着两块以上互不包含的零件，本身不是要折的那一块。"""

    pool = part_candidates if part_candidates is not None else [
        item for item in metadata if _looks_like_part(item)
    ]
    aabb_hits = [
        inner
        for inner in pool
        if inner.index != container.index
        and container.area > inner.area * (1 + 1e-9)
        and _aabb_contains(inner, container, margin=0.0)
    ]
    if len(aabb_hits) < 2:
        return False
    sibling_count = 0
    for inner in aabb_hits:
        if _directly_inside(inner, container, metadata, enclosed_fn=enclosed_fn):
            sibling_count += 1
            if sibling_count >= 2:
                return True
    return False


def _metadata(profiles: tuple[Primitive, ...]) -> list[_ProfileBounds]:
    return [
        bounds
        for index, profile in enumerate(profiles)
        if (bounds := _profile_bounds(index, profile)) is not None
    ]


def is_sheet_frame_index(
    profiles: tuple[Primitive, ...],
    profile_index: int,
) -> bool:
    """整张图框不是一块钣金，不能拿去生成。"""

    metadata = _metadata(profiles)
    selected = next(
        (item for item in metadata if item.index == profile_index),
        None,
    )
    if selected is None:
        return False
    _, _, enclosed_fn = _make_enclosure_cache()
    return _is_sheet_frame(selected, metadata, enclosed_fn=enclosed_fn)


def candidate_profile_indices(
    profiles: tuple[Primitive, ...],
    *,
    include_enclosed: bool = False,
) -> tuple[int, ...]:
    """Return outer part boundaries, hiding closed loops enclosed as holes or details."""
    metadata = _metadata(profiles)

    if include_enclosed:
        return tuple(profile.index for profile in metadata)

    _, loose_fn, enclosed_fn = _make_enclosure_cache()
    part_candidates = [item for item in metadata if _looks_like_part(item)]
    frames = {
        item.index
        for item in metadata
        if _is_sheet_frame(item, metadata, enclosed_fn=enclosed_fn, part_candidates=part_candidates)
    }
    non_frames = [item for item in metadata if item.index not in frames]
    visible: list[int] = []
    for inner in non_frames:
        has_part_container = False
        for outer in non_frames:
            if (
                outer.index != inner.index
                and outer.area > inner.area * 1.15
                and _aabb_contains(inner, outer, margin=0.0)
                and loose_fn(inner, outer)
            ):
                has_part_container = True
                break
        if has_part_container:
            continue
        visible.append(inner.index)
    return tuple(visible)


def contained_hole_indices(
    profiles: tuple[Primitive, ...],
    outer_index: int,
) -> tuple[int, ...]:
    """Return every closed contour contained inside the selected outer profile."""
    if not 0 <= outer_index < len(profiles):
        raise IndexError("轮廓编号无效。")
    # _profile_bounds 对退化轮廓（点数不足、零面积）会返回 None 并被过滤掉。
    # 这时 outer_index 可能不在 bounds 里，裸 next() 会抛 StopIteration，
    # 而调用方（出图前统计折弯线）没有兜底，整个分析结果就装配不起来 ——
    # 表现出来就是「图纸分析完了，但轮廓列表是空的、点画布也没反应」。
    selected = _profile_bounds(outer_index, profiles[outer_index])
    if selected is None:
        return ()
    s_min_x, s_min_y, s_max_x, s_max_y = selected.min_x, selected.min_y, selected.max_x, selected.max_y
    holes: list[int] = []
    for index, profile in enumerate(profiles):
        if index == outer_index:
            continue
        if not profile.closed or profile.is_bend or len(profile.points) < 4:
            continue
        min_x, min_y, max_x, max_y = primitive_bounds(profile)
        if not (s_min_x <= min_x and s_min_y <= min_y and s_max_x >= max_x and s_max_y >= max_y):
            continue
        inner = _profile_bounds(index, profile)
        if inner is None:
            continue
        if not _contains_profile(inner, selected):
            continue
        holes.append(inner.index)
    return tuple(holes)


def outermost_containing_profile_index(
    profiles: tuple[Primitive, ...],
    profile_index: int,
) -> int:
    """若所选是内部孔/槽，升到包住它的最外闭合轮廓。"""

    if not 0 <= profile_index < len(profiles):
        raise IndexError("轮廓编号无效。")
    bounds = _metadata(profiles)
    selected = next(
        (item for item in bounds if item.index == profile_index),
        None,
    )
    if selected is None:
        return profile_index
    _, _, enclosed_fn = _make_enclosure_cache()
    containers = [
        candidate
        for candidate in bounds
        if candidate.index != selected.index
        and candidate.area > selected.area
        and _aabb_contains(selected, candidate, margin=0.0)
        and enclosed_fn(selected, candidate)
    ]
    if not containers:
        return profile_index
    # 图框里的零件不要升到图框；孔仍然升到包住它的那块零件。
    part_candidates = [item for item in bounds if _looks_like_part(item)]
    frames = {
        item.index
        for item in bounds
        if _is_sheet_frame(item, bounds, enclosed_fn=enclosed_fn, part_candidates=part_candidates)
    }
    chosen = profile_index
    for container in sorted(containers, key=lambda item: item.area):
        if container.index in frames and _looks_like_part(selected):
            break
        chosen = container.index
        selected = container
    return chosen


def sort_profile_indices_by_area(
    profiles: tuple[Primitive, ...],
    indices: tuple[int, ...],
    *,
    descending: bool = True,
) -> tuple[int, ...]:
    def area_of(index: int) -> float:
        bounds = _profile_bounds(index, profiles[index])
        return bounds.area if bounds is not None else 0.0

    return tuple(
        sorted(indices, key=area_of, reverse=descending)
    )


def point_hits_profile(
    point: tuple[float, float],
    profile: Primitive,
    *,
    edge_tolerance: float,
) -> tuple[bool, float]:
    """点击是否命中轮廓：面内或边距内。返回 (命中, 到边的距离)。"""

    points = profile.points
    if len(points) >= 2 and points[0] == points[-1]:
        closed_points = points[:-1]
    else:
        closed_points = points
    if len(closed_points) < 2:
        return False, float("inf")

    closest = float("inf")
    for start, end in zip(points, points[1:] + (points[:1] if profile.closed else ())):
        dx, dy = end[0] - start[0], end[1] - start[1]
        length_squared = dx * dx + dy * dy
        if length_squared <= 1e-18:
            distance = ((point[0] - start[0]) ** 2 + (point[1] - start[1]) ** 2) ** 0.5
        else:
            projection = max(
                0.0,
                min(
                    1.0,
                    ((point[0] - start[0]) * dx + (point[1] - start[1]) * dy)
                    / length_squared,
                ),
            )
            closest_point = (
                start[0] + projection * dx,
                start[1] + projection * dy,
            )
            distance = (
                (point[0] - closest_point[0]) ** 2
                + (point[1] - closest_point[1]) ** 2
            ) ** 0.5
        closest = min(closest, distance)

    if closest <= edge_tolerance:
        return True, closest
    if profile.closed and len(closed_points) >= 3:
        tolerance = max(edge_tolerance, 1e-6)
        if _contains_point(point, closed_points, tolerance):
            return True, closest
    return False, closest


def profile_area(profile: Primitive) -> float:
    bounds = _profile_bounds(0, profile)
    return bounds.area if bounds is not None else 0.0
