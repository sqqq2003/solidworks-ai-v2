# -*- coding: utf-8 -*-
"""高速 DXF -> PNG 工程图预览渲染与基于内容 SHA256 的磁盘缓存。"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
import shutil
import time
import tempfile
from typing import Any, Iterable
import warnings

from ezdxf.addons.drawing.backend import BackendInterface

_DEFAULT_SIZE = (1600, 920)
_DEFAULT_BG = '#212830'
_CACHE_VERSION = 'v2'


def _parse_rgb_tuple(bg_hex: str) -> tuple[int, int, int]:
    raw = str(bg_hex or _DEFAULT_BG).strip().lstrip('#')
    if len(raw) >= 6:
        try:
            return (int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16))
        except ValueError:
            pass
    return (33, 40, 48)


def _resolve_ink(properties: Any) -> tuple[tuple[int, int, int], bool]:
    rgb = getattr(properties, 'rgb', None)
    if rgb is not None and len(rgb) >= 3:
        r, g, b = int(rgb[0]), int(rgb[1]), int(rgb[2])
    else:
        raw = str(getattr(properties, 'color', '#FFFFFF') or '#FFFFFF').lstrip('#')
        if len(raw) >= 6:
            try:
                r, g, b = int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
            except ValueError:
                r, g, b = 238, 242, 246
        else:
            r, g, b = 238, 242, 246
    is_red = r >= 160 and g <= 90 and b <= 90
    if is_red:
        return (255, 48, 48), True
    if r < 45 and g < 45 and b < 45:
        return (238, 242, 246), False
    return (r, g, b), False


def get_preview_cache_dir() -> Path | None:
    override = str(os.environ.get('SW_AI_PREVIEW_CACHE_DIR') or '').strip()
    if override:
        return Path(override).expanduser()
    try:
        from user_settings import settings_directory

        return settings_directory() / 'preview_cache'
    except Exception:
        return Path(tempfile.gettempdir()) / 'CadSheetMetalTool' / 'preview_cache'


def compute_preview_cache_key(dxf_bytes: bytes, size: tuple[int, int], bg_hex: str) -> str:
    h = hashlib.sha256()
    h.update(dxf_bytes)
    h.update(f'|{int(size[0])}x{int(size[1])}|{bg_hex.strip().lower()}|{_CACHE_VERSION}'.encode('utf-8'))
    return h.hexdigest()


class PillowFastBackend(BackendInterface):
    """Lightweight Pillow backend for recorded ezdxf drawing commands."""

    def __init__(
        self,
        *,
        size: tuple[int, int] = _DEFAULT_SIZE,
        bg_hex: str = _DEFAULT_BG,
        scale: float = 1.0,
        ox: float = 0.0,
        oy: float = 0.0,
    ) -> None:
        from PIL import Image, ImageDraw

        self.width = max(64, int(size[0]))
        self.height = max(64, int(size[1]))
        self.bg_rgb = _parse_rgb_tuple(bg_hex)
        self.scale = float(scale)
        self.ox = float(ox)
        self.oy = float(oy)
        self.flat_dist = max(0.05, 0.65 / max(1e-6, self.scale))
        self.image = Image.new('RGB', (self.width, self.height), self.bg_rgb)
        self.draw = ImageDraw.Draw(self.image)

    def _to_px(self, pt: Any) -> tuple[float, float]:
        if hasattr(pt, 'x'):
            x, y = float(pt.x), float(pt.y)
        else:
            x, y = float(pt[0]), float(pt[1])
        return (x * self.scale + self.ox, self.oy - y * self.scale)

    def configure(self, config: Any) -> None:
        pass

    def set_background(self, color: Any) -> None:
        pass

    def enter_entity(self, entity: Any, properties: Any) -> None:
        pass

    def exit_entity(self, entity: Any) -> None:
        pass

    def clear(self) -> None:
        self.draw.rectangle((0, 0, self.width, self.height), fill=self.bg_rgb)

    def finalize(self) -> None:
        pass

    def draw_point(self, pos: Any, properties: Any) -> None:
        col, _ = _resolve_ink(properties)
        px, py = self._to_px(pos)
        self.draw.rectangle((px - 1, py - 1, px + 1, py + 1), fill=col)

    def draw_line(self, start: Any, end: Any, properties: Any) -> None:
        col, is_red = _resolve_ink(properties)
        w = 2 if is_red else 2
        self.draw.line((self._to_px(start), self._to_px(end)), fill=col, width=w)

    def draw_solid_lines(self, lines: Iterable[tuple[Any, Any]], properties: Any) -> None:
        col, is_red = _resolve_ink(properties)
        w = 2 if is_red else 2
        for start, end in lines:
            self.draw.line((self._to_px(start), self._to_px(end)), fill=col, width=w)

    def _draw_single_path(self, path: Any, col: tuple[int, int, int], width: int) -> None:
        if hasattr(path, 'has_sub_paths') and path.has_sub_paths:
            for sub in path.sub_paths():
                self._draw_single_path(sub, col, width)
            return
        pts = [self._to_px(v) for v in path.flattening(self.flat_dist)]
        if len(pts) >= 2:
            self.draw.line(pts, fill=col, width=width)
        elif len(pts) == 1:
            px, py = pts[0]
            self.draw.point((px, py), fill=col)

    def draw_path(self, path: Any, properties: Any) -> None:
        col, is_red = _resolve_ink(properties)
        self._draw_single_path(path, col, 2)

    def draw_filled_polygon(self, points: Any, properties: Any) -> None:
        col, _ = _resolve_ink(properties)
        raw_pts = points.vertices() if hasattr(points, 'vertices') else points
        pts = [self._to_px(p) for p in raw_pts]
        if len(pts) >= 3:
            self.draw.polygon(pts, fill=col)
        elif len(pts) == 2:
            self.draw.line(pts, fill=col, width=1)

    def draw_filled_paths(self, paths: Iterable[Any], properties: Any) -> None:
        col, is_red = _resolve_ink(properties)
        for p in paths:
            if hasattr(p, 'has_sub_paths') and p.has_sub_paths:
                for sub in p.sub_paths():
                    pts = [self._to_px(v) for v in sub.flattening(self.flat_dist)]
                    if len(pts) >= 3:
                        self.draw.polygon(pts, fill=col)
                    elif len(pts) >= 2:
                        self.draw.line(pts, fill=col, width=2 if is_red else 1)
            else:
                pts = [self._to_px(v) for v in p.flattening(self.flat_dist)]
                if len(pts) >= 3:
                    self.draw.polygon(pts, fill=col)
                elif len(pts) >= 2:
                    self.draw.line(pts, fill=col, width=2 if is_red else 1)

    def draw_image(self, image_data: Any, properties: Any) -> None:
        pass


def render_dxf_preview_fast(
    dxf_path: str | Path,
    png_path: str | Path,
    *,
    doc: Any = None,
    size: tuple[int, int] = _DEFAULT_SIZE,
    bg_hex: str = _DEFAULT_BG,
    use_cache: bool = True,
) -> dict[str, Any]:
    """Render a DXF sheet into PNG swiftly via Recorder + Pillow with SHA256 disk caching."""
    t0 = time.perf_counter()
    src = Path(dxf_path)
    dst = Path(png_path)
    dst.parent.mkdir(parents=True, exist_ok=True)

    cache_file: Path | None = None
    if use_cache and src.is_file():
        try:
            cache_key = compute_preview_cache_key(src.read_bytes(), size, bg_hex)
            cache_dir = get_preview_cache_dir()
            if cache_dir is not None:
                cache_file = cache_dir / f'{cache_key}.png'
                if cache_file.is_file() and cache_file.stat().st_size > 0:
                    shutil.copy2(cache_file, dst)
                    return {
                        'ok': True,
                        'cached': True,
                        'engine': 'pillow_fast',
                        'elapsed_ms': round((time.perf_counter() - t0) * 1000.0, 2),
                    }
        except Exception:
            cache_file = None

    import ezdxf
    from ezdxf.addons.drawing import Frontend, RenderContext
    from ezdxf.addons.drawing.recorder import Recorder

    with warnings.catch_warnings():
        warnings.filterwarnings('ignore', category=DeprecationWarning, module=r'ezdxf(\.|$)')
        dxf_doc = doc if doc is not None else ezdxf.readfile(str(src))
        msp = dxf_doc.modelspace()
        recorder = Recorder()
        ctx = RenderContext(dxf_doc)
        Frontend(ctx, recorder).draw_layout(msp, finalize=True)
        player = recorder.player()
        ext = player.bbox()

    w_px, h_px = max(64, int(size[0])), max(64, int(size[1]))
    scale = 1.0
    ox = 0.0
    oy = float(h_px)
    if ext.has_data:
        x0, y0 = float(ext.extmin.x), float(ext.extmin.y)
        x1, y1 = float(ext.extmax.x), float(ext.extmax.y)
        dx = max(100.0, x1 - x0)
        dy = max(100.0, y1 - y0)
        margin = 0.035
        usable_w = w_px * (1.0 - 2.0 * margin)
        usable_h = h_px * (1.0 - 2.0 * margin)
        scale = min(usable_w / dx, usable_h / dy)
        ox = (w_px - dx * scale) * 0.5 - x0 * scale
        oy = (h_px + dy * scale) * 0.5 + y0 * scale

    backend = PillowFastBackend(size=(w_px, h_px), bg_hex=bg_hex, scale=scale, ox=ox, oy=oy)
    player.replay(backend)

    tmp_dst = dst.with_name(f'.tmp_{dst.stem}_{os.getpid()}.png')
    try:
        backend.image.save(str(tmp_dst), format='PNG', compress_level=1)
        os.replace(tmp_dst, dst)
    finally:
        if tmp_dst.exists():
            try:
                tmp_dst.unlink()
            except OSError:
                pass

    if use_cache and cache_file is not None and dst.is_file():
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            tmp_cache = cache_file.with_name(f'.tmp_{cache_file.stem}_{os.getpid()}.png')
            shutil.copy2(dst, tmp_cache)
            os.replace(tmp_cache, cache_file)
        except Exception:
            pass

    return {
        'ok': True,
        'cached': False,
        'engine': 'pillow_fast',
        'elapsed_ms': round((time.perf_counter() - t0) * 1000.0, 2),
    }
