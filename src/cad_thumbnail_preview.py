# -*- coding: utf-8 -*-
"""零 SolidWorks 3D 模型（.SLDPRT/.SLDASM/.SLDDRW/.STEP）缩略图抽取与 STEP 几何复杂度速览器。"""

from __future__ import annotations

import io
import os
from pathlib import Path
import re
from typing import Any

from cad_checkpoint import digest_file

_PNG_HEADER = b'\x89PNG\r\n\x1a\n'
_PNG_IEND = b'IEND\xaeB`\x82'


def default_thumb_cache_dir() -> Path:
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
    root = Path(base) if base else Path.home()
    return root / 'SolidWorksAI' / 'thumb-cache'


def _extract_valid_png_from_bytes(raw: bytes) -> bytes | None:
    from PIL import Image

    pos = 0
    while True:
        start = raw.find(_PNG_HEADER, pos)
        if start < 0:
            return None
        end = raw.find(_PNG_IEND, start + len(_PNG_HEADER))
        if end < 0:
            return None
        candidate = raw[start : end + len(_PNG_IEND)]
        if 128 <= len(candidate) <= 8 * 1024 * 1024:
            try:
                with Image.open(io.BytesIO(candidate)) as im:
                    im.verify()
                return candidate
            except Exception:
                pass
        pos = start + len(_PNG_HEADER)


def _try_extract_ole_preview_png(src: Path) -> bytes | None:
    try:
        import olefile
    except Exception:
        return None
    try:
        with olefile.OleFileIO(str(src)) as ole:
            for stream_parts in ole.listdir():
                joined = '/'.join(stream_parts).casefold()
                if 'previewpng' in joined or ('preview' in joined and 'png' in joined):
                    data = ole.openstream(stream_parts).read()
                    png = _extract_valid_png_from_bytes(data)
                    if png:
                        return png
            for stream_parts in ole.listdir():
                joined = '/'.join(stream_parts).casefold()
                if 'preview' in joined or 'thumb' in joined:
                    data = ole.openstream(stream_parts).read()
                    png = _extract_valid_png_from_bytes(data)
                    if png:
                        return png
    except Exception:
        return None
    return None


def _parse_step_metadata(src: Path) -> dict[str, Any]:
    txt = src.read_text(encoding='utf-8', errors='ignore')
    m_desc = re.search(r"FILE_DESCRIPTION\s*\(\s*\((.*?)\)", txt, re.DOTALL | re.IGNORECASE)
    m_name = re.search(r"FILE_NAME\s*\(\s*'([^']*)'", txt, re.IGNORECASE)
    products = re.findall(r"PRODUCT\s*\(\s*'([^']*)'", txt, re.IGNORECASE)
    solids = len(re.findall(r'\bMANIFOLD_SOLID_BREP\b', txt, re.IGNORECASE))
    faces = len(re.findall(r'\bADVANCED_FACE\b', txt, re.IGNORECASE))
    return {
        'file_description': (m_desc.group(1).replace("'", '').strip()[:120] if m_desc else ''),
        'header_name': (m_name.group(1).strip() if m_name else ''),
        'product_names': list(dict.fromkeys(p.strip() for p in products if p.strip()))[:8],
        'manifold_solid_count': solids,
        'advanced_face_count': faces,
        'heavy_geometry_warning': faces > 5000,
    }


def _render_info_card_png(
    out_png: Path,
    *,
    filename: str,
    badge: str,
    lines: list[str],
    warning_line: str = '',
) -> None:
    from PIL import Image, ImageDraw

    w, h = 420, 260
    img = Image.new('RGB', (w, h), (248, 250, 252))
    draw = ImageDraw.Draw(img)
    draw.rectangle([0, 0, w - 1, h - 1], outline=(203, 213, 225), width=2)
    draw.rectangle([0, 0, w, 46], fill=(30, 41, 59))
    draw.text((14, 15), f'{badge}  |  {filename[:38]}', fill=(248, 250, 252))

    y = 64
    for ln in lines[:6]:
        draw.text((16, y), ln[:52], fill=(15, 23, 42))
        y += 24
    if warning_line:
        draw.rectangle([14, 212, w - 14, 246], fill=(254, 243, 199), outline=(245, 158, 11))
        draw.text((22, 222), warning_line[:50], fill=(180, 83, 9))
    img.save(str(out_png))


def extract_cad_thumbnail_and_info(
    file_path: str | Path,
    *,
    cache_dir: str | Path | None = None,
) -> dict[str, Any]:
    """零 SolidWorks 抽取 .SLDPRT/.SLDASM/.SLDDRW 内嵌缩略图或解析 .STEP 复杂度概览图（绝对只读）。"""
    src = Path(file_path).expanduser().resolve(strict=True)
    sha_before = digest_file(src)
    ext = src.suffix.casefold()
    c_dir = Path(cache_dir).expanduser().resolve() if cache_dir is not None else default_thumb_cache_dir()
    c_dir.mkdir(parents=True, exist_ok=True)
    out_png = c_dir / f'{sha_before[:16]}_{src.stem[:24]}.png'

    meta: dict[str, Any] = {
        'filename': src.name,
        'extension': ext,
        'size_kb': round(src.stat().st_size / 1024.0, 1),
    }
    thumb_source = 'fallback_card'

    if ext in {'.sldprt', '.sldasm', '.slddrw'}:
        png_bytes = _try_extract_ole_preview_png(src)
        if png_bytes:
            out_png.write_bytes(png_bytes)
            thumb_source = 'ole_png'
        else:
            raw_head = src.read_bytes()
            png_bytes = _extract_valid_png_from_bytes(raw_head)
            if png_bytes:
                out_png.write_bytes(png_bytes)
                thumb_source = 'embedded_png'
            else:
                _render_info_card_png(
                    out_png,
                    filename=src.name,
                    badge='SOLIDWORKS',
                    lines=[
                        f"Type: {ext.upper().lstrip('.')}",
                        f"Size: {meta['size_kb']} KB",
                        f"SHA256: {sha_before[:16]}...",
                        'No embedded PNG thumbnail stream found.',
                    ],
                )
    elif ext in {'.step', '.stp'}:
        step_meta = _parse_step_metadata(src)
        meta.update(step_meta)
        thumb_source = 'step_card'
        warn_msg = (
            f"Heavy STEP ({step_meta['advanced_face_count']} faces) - Defeature suggested"
            if step_meta['heavy_geometry_warning']
            else ''
        )
        _render_info_card_png(
            out_png,
            filename=src.name,
            badge='STEP AP203/214',
            lines=[
                f"Solids (BREP): {step_meta['manifold_solid_count']}",
                f"Faces (ADVANCED_FACE): {step_meta['advanced_face_count']}",
                f"Size: {meta['size_kb']} KB",
                f"Products: {', '.join(step_meta['product_names'][:3]) or '-'}",
            ],
            warning_line=warn_msg,
        )
    else:
        _render_info_card_png(
            out_png,
            filename=src.name,
            badge=ext.upper().lstrip('.') or 'CAD',
            lines=[
                f"Format: {ext}",
                f"Size: {meta['size_kb']} KB",
                f"SHA256: {sha_before[:16]}...",
            ],
        )

    sha_after = digest_file(src)
    if sha_after != sha_before:
        raise RuntimeError(f'缩略图提取期间检测到源文件哈希变动：{src}')

    return {
        'schema_version': 1,
        'kind': 'cad_thumbnail_info',
        'file_path': str(src),
        'thumbnail_png': str(out_png),
        'thumbnail_source': thumb_source,
        'metadata': meta,
        'source_sha256': sha_after,
        'source_unchanged': True,
        'production_approved': False,
    }
