# -*- coding: utf-8 -*-
"""Apple macOS Sequoia × iOS 26 Liquid Glass 渲染引擎与 Win11 DWM 原生窗框集成。

设计约束：
- 顶层禁止导入 tkinter / win32com，无界面/无 PIL 环境可安全导入并自动降级。
- 模块级 LRU 缓存仅缓存纯 ``PIL.Image`` 对象，严禁缓存 ``ImageTk.PhotoImage``，
  避免跨 Tk 根窗口生命周期（例如单元测试反复创建/销毁 Tk）触发 TclError。
- 2× 超采样抗锯齿绘制圆角胶囊按钮、悬浮 Bento 卡片、双层软阴影（Ambient + Contact）、
  顶部菲涅尔高光弧、主按钮底部焦散与焦点蓝环。
"""

from __future__ import annotations

from functools import lru_cache
import sys
from typing import Any, Callable

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk

    HAS_PIL = True
except Exception:  # pragma: no cover - 无 Pillow 环境优雅降级
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFilter = None  # type: ignore[assignment]
    ImageTk = None  # type: ignore[assignment]
    HAS_PIL = False


def hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    """将 #RRGGBB 或 #RGB 转为 (r, g, b)。非法值返回中性浅灰。"""
    s = str(hex_str or '').strip().lstrip('#')
    if len(s) == 3:
        s = ''.join(ch * 2 for ch in s)
    if len(s) != 6:
        return (239, 239, 244)
    try:
        return (int(s[0:2], 16), int(s[2:4], 16), int(s[4:6], 16))
    except ValueError:
        return (239, 239, 244)


def rgb_to_hex(rgb: tuple[int, int, int]) -> str:
    """将 (r, g, b) 转为大写 #RRGGBB。"""
    r, g, b = (max(0, min(255, int(round(c)))) for c in rgb)
    return f'#{r:02X}{g:02X}{b:02X}'


def blend_rgb(
    c1: tuple[int, int, int],
    c2: tuple[int, int, int],
    t: float,
) -> tuple[int, int, int]:
    """线性混合两个 RGB 颜色，t=0 返回 c1，t=1 返回 c2。"""
    t = max(0.0, min(1.0, float(t)))
    return (
        int(round(c1[0] + (c2[0] - c1[0]) * t)),
        int(round(c1[1] + (c2[1] - c1[1]) * t)),
        int(round(c1[2] + (c2[2] - c1[2]) * t)),
    )


def is_dark_hex(hex_str: str) -> bool:
    """根据感知亮度判断色值是否属于深色模式。"""
    r, g, b = hex_to_rgb(hex_str)
    luminance = (0.299 * r + 0.587 * g + 0.114 * b) / 255.0
    return luminance < 0.45


def _colorref(hex_str: str) -> int:
    """将 #RRGGBB 转为 Win32 COLORREF (0x00BBGGRR)。"""
    r, g, b = hex_to_rgb(hex_str)
    return r | (g << 8) | (b << 16)


def apply_dwm_chrome(window: Any, theme_name: str, palette: dict[str, str]) -> bool:
    """为 Windows 11 顶层 Tk/Toplevel 窗口应用原生圆角与同色标题栏。

    关键细节：Tk 的 ``winfo_id()`` 是客户区子 HWND，必须取 ``GetParent()``
    才是包含标题栏与边框的真实顶层 HWND。
    """
    if sys.platform != 'win32':
        return False
    try:
        import ctypes

        child_hwnd = int(window.winfo_id())
        if not child_hwnd:
            window.update_idletasks()
            child_hwnd = int(window.winfo_id())
        if not child_hwnd:
            return False
        user32 = ctypes.windll.user32
        dwmapi = ctypes.windll.dwmapi
        hwnd = int(user32.GetParent(child_hwnd)) or child_hwnd

        dark_flag = ctypes.c_int(1 if str(theme_name).lower() == 'dark' else 0)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Win11 / Win10 2004+)
        dwmapi.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(dark_flag), ctypes.sizeof(dark_flag))

        # DWMWA_WINDOW_CORNER_PREFERENCE = 33, DWMWCP_ROUND = 2
        corner_pref = ctypes.c_int(2)
        dwmapi.DwmSetWindowAttribute(hwnd, 33, ctypes.byref(corner_pref), ctypes.sizeof(corner_pref))

        # DWMWA_BORDER_COLOR = 34
        if 'LINE' in palette:
            border_color = ctypes.c_uint32(_colorref(palette['LINE']))
            dwmapi.DwmSetWindowAttribute(hwnd, 34, ctypes.byref(border_color), ctypes.sizeof(border_color))

        # DWMWA_CAPTION_COLOR = 35
        if 'NAV' in palette:
            caption_color = ctypes.c_uint32(_colorref(palette['NAV']))
            dwmapi.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption_color), ctypes.sizeof(caption_color))

        # DWMWA_TEXT_COLOR = 36
        if 'INK' in palette:
            text_color = ctypes.c_uint32(_colorref(palette['INK']))
            dwmapi.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_color), ctypes.sizeof(text_color))

        return True
    except Exception:
        return False


def _vertical_gradient(
    width: int,
    height: int,
    top_rgb: tuple[int, int, int],
    bot_rgb: tuple[int, int, int],
    *,
    caustic_rgba: tuple[int, int, int, int] | None = None,
) -> Any:
    """生成纵向平滑渐变 RGBA 图（可选底部柔和内部焦散提亮）。"""
    strip = Image.new('RGBA', (1, max(1, height)))
    px = strip.load()
    denom = max(1, height - 1)
    for y in range(height):
        t = y / denom
        rgb = blend_rgb(top_rgb, bot_rgb, t)
        px[0, y] = (rgb[0], rgb[1], rgb[2], 255)
    grad = strip.resize((max(1, width), max(1, height)), Image.Resampling.NEAREST)
    if caustic_rgba is not None and height >= 8 and width >= 12:
        glow = Image.new('RGBA', (width, height), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        cx = width // 2
        cy = int(height * 0.92)
        rx = max(4, int(width * 0.36))
        ry = max(3, int(height * 0.42))
        gd.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=caustic_rgba)
        glow = glow.filter(ImageFilter.GaussianBlur(radius=max(1.5, height * 0.16)))
        grad = Image.alpha_composite(grad, glow)
    return grad


def _make_rounded_mask(
    size: tuple[int, int],
    box: tuple[int, int, int, int],
    radius: float,
) -> Any:
    mask = Image.new('L', size, 0)
    d = ImageDraw.Draw(mask)
    d.rounded_rectangle(box, radius=max(0.0, radius), fill=255)
    return mask


@lru_cache(maxsize=1024)
def _render_glass_pill_cached(
    width: int,
    height: int,
    radius: int,
    fill_hex: str,
    border_hex: str,
    parent_bg_hex: str,
    style: str,
    focused: bool,
    accent_hex: str,
    pressed: bool,
    dark_mode: bool,
    marker_hex: str,
) -> Any:
    """2× 超采样缓存渲染 Liquid Glass 胶囊按钮底图（纯 PIL.Image，RGB）。"""
    S = 2
    W, H = max(2, width) * S, max(2, height) * S
    base_rgb = hex_to_rgb(parent_bg_hex)
    fill_rgb = hex_to_rgb(fill_hex)
    border_rgb = hex_to_rgb(border_hex)
    accent_rgb = hex_to_rgb(accent_hex)

    canvas = Image.new('RGBA', (W, H), (*base_rgb, 255))

    # 几何内边距（留出柔和双层阴影呼吸空间）
    if style == 'flat':
        pad_x, pad_top, pad_bot = 1 * S, 1 * S, 1 * S
    elif style == 'primary':
        pad_x, pad_top, pad_bot = 2 * S, 1 * S, 3 * S
    elif style == 'segment_active':
        pad_x, pad_top, pad_bot = 2 * S, 1 * S, 2 * S
    else:  # 'clear'
        pad_x, pad_top, pad_bot = 1 * S, 1 * S, 2 * S

    if pressed:
        # 按压微缩放 + 下沉阻尼感
        pad_x += 1 * S
        pad_top += 2 * S
        pad_bot = max(1 * S, pad_bot - 1 * S)
    if focused:
        pad_x = max(pad_x, 2 * S)
        pad_top = max(pad_top, 2 * S)
        pad_bot = max(pad_bot, 2 * S)

    x1, y1 = pad_x, pad_top
    x2, y2 = W - 1 - pad_x, H - 1 - pad_bot
    if x2 <= x1 + 2:
        x1, x2 = 0, W - 1
    if y2 <= y1 + 2:
        y1, y2 = 0, H - 1

    eff_r = min(max(0.0, radius * S), (x2 - x1) / 2.0, (y2 - y1) / 2.0)

    # 1. 双层软阴影（Ambient + Contact）
    if style in ('primary', 'segment_active', 'clear'):
        sh_layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        sd = ImageDraw.Draw(sh_layer)
        if style == 'primary':
            amb_col = (28, 108, 225, 36 if pressed else 52) if not dark_mode else (10, 122, 255, 42 if pressed else 58)
            con_col = (18, 88, 195, 42 if pressed else 34) if not dark_mode else (0, 0, 0, 72)
            sd.rounded_rectangle((x1, y1 + 1 * S, x2, y2 + (1 if pressed else 2) * S), radius=eff_r, fill=amb_col)
            sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(radius=1.8 * S))
            canvas = Image.alpha_composite(canvas, sh_layer)
            con_layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
            cd = ImageDraw.Draw(con_layer)
            cd.rounded_rectangle((x1, y1 + 1 * S, x2, y2 + 1 * S), radius=eff_r, fill=con_col)
            con_layer = con_layer.filter(ImageFilter.GaussianBlur(radius=0.7 * S))
            canvas = Image.alpha_composite(canvas, con_layer)
        elif style == 'segment_active':
            amb_col = (29, 29, 31, 22) if not dark_mode else (0, 0, 0, 68)
            sd.rounded_rectangle((x1, y1 + 1 * S, x2, y2 + 1 * S), radius=eff_r, fill=amb_col)
            sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(radius=1.2 * S))
            canvas = Image.alpha_composite(canvas, sh_layer)
        else:
            con_col = (29, 29, 31, 14 if not pressed else 20) if not dark_mode else (0, 0, 0, 48)
            sd.rounded_rectangle((x1, y1 + 1 * S, x2, y2 + 1 * S), radius=eff_r, fill=con_col)
            sh_layer = sh_layer.filter(ImageFilter.GaussianBlur(radius=0.9 * S))
            canvas = Image.alpha_composite(canvas, sh_layer)

    # 2. 光学渐变主体填充 + 内部焦散
    bw, bh = x2 - x1 + 1, y2 - y1 + 1
    if style == 'primary':
        top_c = blend_rgb(fill_rgb, (255, 255, 255), 0.14 if not pressed else 0.04)
        bot_c = blend_rgb(fill_rgb, (0, 56, 150), 0.06 if not pressed else 0.10)
        caustic = (255, 255, 255, 42) if not pressed else (255, 255, 255, 22)
        body_grad = _vertical_gradient(bw, bh, top_c, bot_c, caustic_rgba=caustic)
    elif style == 'segment_active':
        top_c = blend_rgb(fill_rgb, (255, 255, 255), 0.25 if not dark_mode else 0.10)
        bot_c = blend_rgb(fill_rgb, (238, 238, 244) if not dark_mode else (36, 36, 42), 0.18 if not dark_mode else 0.22)
        body_grad = _vertical_gradient(bw, bh, top_c, bot_c)
    elif style == 'clear':
        if dark_mode:
            top_c = blend_rgb(fill_rgb, (255, 255, 255), 0.05)
            bot_c = blend_rgb(fill_rgb, (0, 0, 0), 0.06)
        else:
            top_c = blend_rgb(fill_rgb, (255, 255, 255), 0.28)
            bot_c = blend_rgb(fill_rgb, (226, 226, 234), 0.12 if not pressed else 0.24)
        body_grad = _vertical_gradient(bw, bh, top_c, bot_c)
    else:
        body_grad = Image.new('RGBA', (bw, bh), (*fill_rgb, 255))

    mask = _make_rounded_mask((bw, bh), (0, 0, bw - 1, bh - 1), eff_r)
    canvas.paste(body_grad, (x1, y1), mask)

    # 3. 顶部菲涅尔高光内描边（增强玻璃曲面立体感）
    overlay = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    if style in ('primary', 'segment_active', 'clear'):
        hi_alpha = 95 if style == 'primary' else (210 if (style == 'segment_active' and not dark_mode) else (44 if dark_mode else 155))
        if pressed:
            hi_alpha = int(hi_alpha * 0.55)
        inner_pad = S
        inner_r = max(0.0, eff_r - inner_pad)
        if x2 - x1 > 4 * S and y2 - y1 > 4 * S:
            od.rounded_rectangle(
                (x1 + inner_pad, y1 + inner_pad, x2 - inner_pad, y2 - inner_pad),
                radius=inner_r,
                outline=(255, 255, 255, hi_alpha),
                width=S,
            )
            # 仅保留上半部菲涅尔亮弧，底部渐隐避免白圈感
            fade_mask = Image.new('L', (W, H), 0)
            fd = ImageDraw.Draw(fade_mask)
            mid_y = y1 + int((y2 - y1) * 0.58)
            fd.rectangle((0, 0, W, mid_y), fill=255)
            fade_mask = fade_mask.filter(ImageFilter.GaussianBlur(radius=2.2 * S))
            ov_r, ov_g, ov_b, ov_a = overlay.split()
            from PIL import ImageChops

            ov_a = ImageChops.multiply(ov_a, fade_mask)
            overlay = Image.merge('RGBA', (ov_r, ov_g, ov_b, ov_a))
            canvas = Image.alpha_composite(canvas, overlay)

    # 4. 极细外描边与焦点蓝环
    stroke_layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    std = ImageDraw.Draw(stroke_layer)
    if focused:
        std.rounded_rectangle((x1, y1, x2, y2), radius=eff_r, outline=(*accent_rgb, 240), width=2 * S)
    elif style == 'primary':
        rim = blend_rgb(fill_rgb, (0, 62, 168), 0.18) if not dark_mode else blend_rgb(fill_rgb, (255, 255, 255), 0.18)
        std.rounded_rectangle((x1, y1, x2, y2), radius=eff_r, outline=(*rim, 140), width=1)
    elif style != 'flat' or border_rgb != fill_rgb:
        std.rounded_rectangle((x1, y1, x2, y2), radius=eff_r, outline=(*border_rgb, 225), width=max(1, int(round(0.9 * S))))
    canvas = Image.alpha_composite(canvas, stroke_layer)

    # 5. 左侧圆角激活竖条（侧栏选中指示器）
    if marker_hex:
        mk_layer = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        md = ImageDraw.Draw(mk_layer)
        mh = max(6 * S, int((y2 - y1) * 0.48))
        my1 = (y1 + y2 - mh) // 2
        mx1 = x1 + 3 * S
        mx2 = mx1 + max(2 * S, int(3.2 * S))
        md.rounded_rectangle((mx1, my1, mx2, my1 + mh), radius=(mx2 - mx1) / 2.0, fill=(*hex_to_rgb(marker_hex), 255))
        canvas = Image.alpha_composite(canvas, mk_layer)

    out = canvas.convert('RGB').resize((max(1, width), max(1, height)), Image.Resampling.LANCZOS)
    return out


def render_glass_pill_image(
    width: int,
    height: int,
    radius: float,
    fill_hex: str,
    border_hex: str,
    parent_bg_hex: str,
    *,
    style: str = 'clear',
    focused: bool = False,
    accent_hex: str = '#007AFF',
    pressed: bool = False,
    dark_mode: bool = False,
    marker_hex: str | None = None,
) -> Any:
    """渲染抗锯齿 Liquid Glass 胶囊按钮底图（返回 PIL.Image 或 None）。"""
    if not HAS_PIL or width < 2 or height < 2:
        return None
    return _render_glass_pill_cached(
        int(width),
        int(height),
        int(round(radius)),
        str(fill_hex).upper(),
        str(border_hex).upper(),
        str(parent_bg_hex).upper(),
        str(style),
        bool(focused),
        str(accent_hex).upper(),
        bool(pressed),
        bool(dark_mode),
        str(marker_hex or '').upper(),
    )


@lru_cache(maxsize=64)
def _render_card_patch_cached(
    radius: int,
    fill_hex: str,
    border_hex: str,
    parent_bg_hex: str,
    shadow: bool,
    dark_mode: bool,
    top_highlight: bool,
    shadow_pad: int,
) -> tuple[Any, int]:
    """2× 超采样渲染极小 9-slice 卡片模板（~48×48px），兼具 silky 圆角柔阴影与毫秒级合成。"""
    sp_1x = max(0, int(shadow_pad)) if shadow else 0
    m = max(6, int(radius) + sp_1x + 6)
    tw_1x = 2 * m + 4
    th_1x = 2 * m + 4

    S = 2
    W, H = tw_1x * S, th_1x * S
    base_rgb = hex_to_rgb(parent_bg_hex)
    fill_rgb = hex_to_rgb(fill_hex)
    border_rgb = hex_to_rgb(border_hex)

    canvas = Image.new('RGBA', (W, H), (*base_rgb, 255))
    sp = sp_1x * S
    if shadow and sp > 0:
        pad_x = sp
        pad_top = max(S, sp // 2)
        pad_bot = sp
    else:
        pad_x, pad_top, pad_bot = S, S, S

    x1, y1 = pad_x, pad_top
    x2, y2 = W - 1 - pad_x, H - 1 - pad_bot
    eff_r = min(max(0.0, radius * S), (x2 - x1) / 2.0, (y2 - y1) / 2.0)

    if shadow and sp > 0:
        amb = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        ad = ImageDraw.Draw(amb)
        amb_alpha = 18 if not dark_mode else 78
        ad.rounded_rectangle((x1, y1 + S, x2, y2 + max(S, sp // 2)), radius=eff_r, fill=(17, 17, 22, amb_alpha))
        amb = amb.filter(ImageFilter.GaussianBlur(radius=max(1.2, sp * 0.58)))
        canvas = Image.alpha_composite(canvas, amb)

        con = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        cd = ImageDraw.Draw(con)
        con_alpha = 14 if not dark_mode else 60
        cd.rounded_rectangle((x1, y1 + S, x2, y2 + S), radius=eff_r, fill=(17, 17, 22, con_alpha))
        con = con.filter(ImageFilter.GaussianBlur(radius=max(0.8, 0.7 * S)))
        canvas = Image.alpha_composite(canvas, con)

    body = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(body).rounded_rectangle((x1, y1, x2, y2), radius=eff_r, fill=(*fill_rgb, 255))
    canvas = Image.alpha_composite(canvas, body)

    if top_highlight and (x2 - x1) > 8 * S and (y2 - y1) > 6 * S:
        hi = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        hi_alpha = 215 if not dark_mode else 26
        ImageDraw.Draw(hi).rounded_rectangle(
            (x1 + S, y1 + S, x2 - S, y2 - S),
            radius=max(0.0, eff_r - S),
            outline=(255, 255, 255, hi_alpha),
            width=S,
        )
        clip = Image.new('L', (W, H), 0)
        ImageDraw.Draw(clip).rectangle((0, 0, W, y1 + int(min(18 * S, (y2 - y1) * 0.35))), fill=255)
        clip = clip.filter(ImageFilter.GaussianBlur(radius=1.8 * S))
        hr, hg, hb, ha = hi.split()
        from PIL import ImageChops

        ha = ImageChops.multiply(ha, clip)
        canvas = Image.alpha_composite(canvas, Image.merge('RGBA', (hr, hg, hb, ha)))

    rim = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle((x1, y1, x2, y2), radius=eff_r, outline=(*border_rgb, 235), width=max(1, int(round(0.95 * S))))
    canvas = Image.alpha_composite(canvas, rim)

    patch = canvas.convert('RGB').resize((tw_1x, th_1x), Image.Resampling.LANCZOS)
    return patch, m


def _render_small_card_direct(
    width: int,
    height: int,
    radius: int,
    fill_hex: str,
    border_hex: str,
    parent_bg_hex: str,
    shadow: bool,
    dark_mode: bool,
    top_highlight: bool,
    shadow_pad: int,
) -> Any:
    """极小卡片直接 2× 绘制（宽高本身小于 9-slice 模板，耗时 <2ms）。"""
    S = 2
    W, H = max(2, width) * S, max(2, height) * S
    base_rgb = hex_to_rgb(parent_bg_hex)
    fill_rgb = hex_to_rgb(fill_hex)
    border_rgb = hex_to_rgb(border_hex)
    canvas = Image.new('RGBA', (W, H), (*base_rgb, 255))
    sp = max(0, int(shadow_pad)) * S
    if shadow and sp > 0:
        pad_x, pad_top, pad_bot = sp, max(S, sp // 2), sp
    else:
        pad_x, pad_top, pad_bot = S, S, S
    x1, y1 = pad_x, pad_top
    x2, y2 = W - 1 - pad_x, H - 1 - pad_bot
    if x2 <= x1 + 2 or y2 <= y1 + 2:
        x1, y1, x2, y2 = 0, 0, W - 1, H - 1
    eff_r = min(max(0.0, radius * S), (x2 - x1) / 2.0, (y2 - y1) / 2.0)
    if shadow and sp > 0:
        amb = Image.new('RGBA', (W, H), (0, 0, 0, 0))
        ImageDraw.Draw(amb).rounded_rectangle((x1, y1 + S, x2, y2 + max(S, sp // 2)), radius=eff_r, fill=(17, 17, 22, 18 if not dark_mode else 78))
        amb = amb.filter(ImageFilter.GaussianBlur(radius=max(1.2, sp * 0.58)))
        canvas = Image.alpha_composite(canvas, amb)
    body = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(body).rounded_rectangle((x1, y1, x2, y2), radius=eff_r, fill=(*fill_rgb, 255))
    canvas = Image.alpha_composite(canvas, body)
    rim = Image.new('RGBA', (W, H), (0, 0, 0, 0))
    ImageDraw.Draw(rim).rounded_rectangle((x1, y1, x2, y2), radius=eff_r, outline=(*border_rgb, 235), width=max(1, int(round(0.95 * S))))
    canvas = Image.alpha_composite(canvas, rim)
    return canvas.convert('RGB').resize((max(1, width), max(1, height)), Image.Resampling.LANCZOS)


def render_glass_card_image(
    width: int,
    height: int,
    radius: float,
    fill_hex: str,
    border_hex: str,
    parent_bg_hex: str,
    *,
    shadow: bool = True,
    dark_mode: bool = False,
    top_highlight: bool = True,
    shadow_pad: int = 3,
) -> Any:
    """渲染抗锯齿圆角 Bento 玻璃卡片底图（9-slice 极速合成，返回 PIL.Image 或 None）。"""
    if not HAS_PIL or width < 4 or height < 4:
        return None
    w, h = int(width), int(height)
    r = int(round(radius))
    fh, bh, pbg = str(fill_hex).upper(), str(border_hex).upper(), str(parent_bg_hex).upper()
    sp = int(shadow_pad)
    patch, m = _render_card_patch_cached(r, fh, bh, pbg, bool(shadow), bool(dark_mode), bool(top_highlight), sp)
    if w < 2 * m + 4 or h < 2 * m + 4:
        return _render_small_card_direct(w, h, r, fh, bh, pbg, bool(shadow), bool(dark_mode), bool(top_highlight), sp)

    out = Image.new('RGB', (w, h), hex_to_rgb(fh))
    # 4 corners
    out.paste(patch.crop((0, 0, m, m)), (0, 0))
    out.paste(patch.crop((m + 4, 0, 2 * m + 4, m)), (w - m, 0))
    out.paste(patch.crop((0, m + 4, m, 2 * m + 4)), (0, h - m))
    out.paste(patch.crop((m + 4, m + 4, 2 * m + 4, 2 * m + 4)), (w - m, h - m))
    # 4 stretched edges
    iw, ih = w - 2 * m, h - 2 * m
    if iw > 0:
        out.paste(patch.crop((m, 0, m + 4, m)).resize((iw, m), Image.Resampling.NEAREST), (m, 0))
        out.paste(patch.crop((m, m + 4, m + 4, 2 * m + 4)).resize((iw, m), Image.Resampling.NEAREST), (m, h - m))
    if ih > 0:
        out.paste(patch.crop((0, m, m, m + 4)).resize((m, ih), Image.Resampling.NEAREST), (0, m))
        out.paste(patch.crop((m + 4, m, 2 * m + 4, m + 4)).resize((m, ih), Image.Resampling.NEAREST), (w - m, m))
    return out


@lru_cache(maxsize=32)
def _render_squircle_logo_cached(size: int, dark_mode: bool, bg_hex: str) -> Any:
    """2× 超采样渲染 Apple 蓝渐变超圆角 Squircle 应用图标底图。"""
    S = 2
    W = max(12, size) * S
    bg_rgb = hex_to_rgb(bg_hex)
    canvas = Image.new('RGBA', (W, W), (*bg_rgb, 255))

    pad = max(1, S)
    x1, y1, x2, y2 = pad, pad, W - 1 - pad, W - 1 - pad - S
    r = (x2 - x1) * 0.28

    # 轻投影
    sh = Image.new('RGBA', (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(sh).rounded_rectangle((x1, y1 + S, x2, y2 + S), radius=r, fill=(10, 90, 210, 56 if not dark_mode else 84))
    sh = sh.filter(ImageFilter.GaussianBlur(radius=1.1 * S))
    canvas = Image.alpha_composite(canvas, sh)

    top_c = (86, 174, 255) if not dark_mode else (58, 160, 255)
    bot_c = (0, 114, 255) if not dark_mode else (0, 102, 230)
    bw, bh = x2 - x1 + 1, y2 - y1 + 1
    grad = _vertical_gradient(bw, bh, top_c, bot_c, caustic_rgba=(255, 255, 255, 48))
    mask = _make_rounded_mask((bw, bh), (0, 0, bw - 1, bh - 1), r)
    canvas.paste(grad, (x1, y1), mask)

    # 顶部菲涅尔高光边缘
    hi = Image.new('RGBA', (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(hi).rounded_rectangle(
        (x1 + 1, y1 + 1, x2 - 1, y2 - 1),
        radius=max(0.0, r - 1),
        outline=(255, 255, 255, 130),
        width=S,
    )
    clip = Image.new('L', (W, W), 0)
    ImageDraw.Draw(clip).rectangle((0, 0, W, y1 + int(bh * 0.55)), fill=255)
    clip = clip.filter(ImageFilter.GaussianBlur(radius=1.5 * S))
    hr, hg, hb, ha = hi.split()
    from PIL import ImageChops

    ha = ImageChops.multiply(ha, clip)
    canvas = Image.alpha_composite(canvas, Image.merge('RGBA', (hr, hg, hb, ha)))

    return canvas.convert('RGB').resize((max(8, size), max(8, size)), Image.Resampling.LANCZOS)


def render_squircle_logo_image(
    size: int = 28,
    *,
    dark_mode: bool = False,
    parent_bg_hex: str | None = None,
) -> Any:
    """渲染 Apple Squircle 蓝渐变图标底图（不含文字，文字由 Tk Canvas 清晰叠绘）。"""
    if not HAS_PIL:
        return None
    bg = parent_bg_hex or ('#18181B' if dark_mode else '#F4F4F9')
    return _render_squircle_logo_cached(int(size), bool(dark_mode), str(bg).upper())


@lru_cache(maxsize=8)
def _render_app_window_icon_cached(size: int) -> Any:
    """2× 超采样渲染透明底 Apple 蓝渐变 Squircle + 白色 SW 窗口图标（RGBA PIL.Image）。"""
    S = 2
    W = max(16, int(size)) * S
    canvas = Image.new('RGBA', (W, W), (0, 0, 0, 0))
    pad = max(1, int(round(W * 0.04)))
    x1, y1, x2, y2 = pad, pad, W - 1 - pad, W - 1 - pad
    r = (x2 - x1) * 0.28

    top_c = (86, 174, 255)
    bot_c = (0, 108, 245)
    bw, bh = x2 - x1 + 1, y2 - y1 + 1
    grad = _vertical_gradient(bw, bh, top_c, bot_c, caustic_rgba=(255, 255, 255, 54))
    mask = _make_rounded_mask((bw, bh), (0, 0, bw - 1, bh - 1), r)
    canvas.paste(grad, (x1, y1), mask)

    # 顶部菲涅尔高光边缘
    hi = Image.new('RGBA', (W, W), (0, 0, 0, 0))
    ImageDraw.Draw(hi).rounded_rectangle(
        (x1 + 1, y1 + 1, x2 - 1, y2 - 1),
        radius=max(0.0, r - 1),
        outline=(255, 255, 255, 135),
        width=max(1, S // 2),
    )
    clip = Image.new('L', (W, W), 0)
    ImageDraw.Draw(clip).rectangle((0, 0, W, y1 + int(bh * 0.55)), fill=255)
    clip = clip.filter(ImageFilter.GaussianBlur(radius=1.5 * S))
    hr, hg, hb, ha = hi.split()
    from PIL import ImageChops

    ha = ImageChops.multiply(ha, clip)
    canvas = Image.alpha_composite(canvas, Image.merge('RGBA', (hr, hg, hb, ha)))

    # 清晰居中粗体 "SW" 字标
    draw = ImageDraw.Draw(canvas)
    font = None
    try:
        from PIL import ImageFont

        font_sz = max(12, int(round(W * 0.44)))
        for candidate in ('segoeuib.ttf', 'SegoeUI-Bold.ttf', 'arialbd.ttf', 'msyhbd.ttc'):
            try:
                font = ImageFont.truetype(candidate, font_sz)
                break
            except Exception:
                continue
    except Exception:
        font = None

    if font is not None:
        bbox = draw.textbbox((0, 0), 'SW', font=font)
        tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
        tx = (W - tw) / 2.0 - bbox[0]
        ty = (W - th) / 2.0 - bbox[1]
        draw.text((tx, ty), 'SW', fill=(255, 255, 255, 255), font=font)
    else:
        # 矢量折线兜底画法，保证任意无字体环境仍清晰可辨
        sw_w = max(2, int(round(W * 0.08)))
        y_top, y_mid, y_bot = int(W * 0.30), int(W * 0.50), int(W * 0.70)
        sx0, sx1 = int(W * 0.22), int(W * 0.44)
        draw.line([(sx1, y_top), (sx0, y_top), (sx0, y_mid), (sx1, y_mid), (sx1, y_bot), (sx0, y_bot)], fill=(255, 255, 255, 255), width=sw_w)
        wx0, wx1, wx2, wx3 = int(W * 0.50), int(W * 0.59), int(W * 0.69), int(W * 0.78)
        draw.line([(wx0, y_top), (wx1, y_bot), (int((wx1 + wx2) / 2), y_mid), (wx2, y_bot), (wx3, y_top)], fill=(255, 255, 255, 255), width=sw_w)

    return canvas.resize((max(16, int(size)), max(16, int(size))), Image.Resampling.LANCZOS)


def render_app_window_icon_image(size: int = 32) -> Any:
    """渲染应用窗口/任务栏透明底蓝渐变 Squircle "SW" 图标（RGBA PIL.Image 或 None）。"""
    if not HAS_PIL:
        return None
    return _render_app_window_icon_cached(int(size))


def attach_glass_bg(
    frame: Any,
    *,
    radius: float = 12,
    fill_getter: Callable[[], str],
    border_getter: Callable[[], str],
    parent_bg_getter: Callable[[], str],
    dark_getter: Callable[[], bool] | None = None,
    shadow: bool = True,
    top_highlight: bool = True,
    shadow_pad: int = 3,
) -> Any:
    """在 Tk Frame 底层贴合一张 2× 超采样圆角玻璃卡片背景 Canvas。

    不会破坏 Frame 内部的 pack/grid 布局或 ``winfo_children()`` 中的业务控件语义。
    """
    import tkinter as tk

    try:
        init_parent_bg = str(parent_bg_getter())
    except Exception:
        init_parent_bg = '#EFEFF4'

    canvas = tk.Canvas(frame, bg=init_parent_bg, highlightthickness=0, bd=0, takefocus=0)
    try:
        pad_x = int(frame.winfo_pixels(frame.cget('padx'))) if str(frame.cget('padx') or '').strip() else 0
    except Exception:
        pad_x = 0
    try:
        pad_y = int(frame.winfo_pixels(frame.cget('pady'))) if str(frame.cget('pady') or '').strip() else 0
    except Exception:
        pad_y = 0
    # Tk 的 place(relwidth=1, relheight=1) 相对于 Frame 的 padx/pady 内框计算；
    # 必须按负偏移向外扩展，玻璃圆角背景才能完整包裹整个 Frame（包含内边距留白）。
    canvas.place(x=-pad_x, y=-pad_y, relwidth=1, relheight=1, width=2 * pad_x, height=2 * pad_y)
    try:
        canvas.lower()
    except Exception:
        pass
    canvas._sw_glass_photo = None  # type: ignore[attr-defined]
    state: dict[str, Any] = {
        'last_key': None,
        'last_wh': None,
        'after_id': None,
        'img_item': None,
        'dirty': False,
        'fallback': False,
    }

    def _cancel_pending() -> None:
        aid = state['after_id']
        if aid is not None:
            state['after_id'] = None
            try:
                canvas.after_cancel(aid)
            except Exception:
                pass

    def _draw_now(*, force: bool = False) -> None:
        try:
            if not frame.winfo_exists() or not canvas.winfo_exists():
                return
            if not frame.winfo_ismapped():
                state['dirty'] = True
                return
            w = int(frame.winfo_width())
            h = int(frame.winfo_height())
            if w < 6 or h < 6:
                state['dirty'] = True
                return
            fill_hex = str(fill_getter())
            border_hex = str(border_getter())
            parent_bg = str(parent_bg_getter())
            dark_mode = bool(dark_getter()) if dark_getter is not None else is_dark_hex(parent_bg)
            key = (w, h, int(round(radius)), fill_hex.upper(), border_hex.upper(), parent_bg.upper(), dark_mode, shadow, top_highlight, shadow_pad)
            if not force and not state['dirty'] and key == state['last_key']:
                return
            state['last_key'] = key
            state['last_wh'] = (w, h)
            state['dirty'] = False
            try:
                if str(canvas.cget('bg')).upper() != parent_bg.upper():
                    canvas.configure(bg=parent_bg)
            except Exception:
                canvas.configure(bg=parent_bg)
            if HAS_PIL:
                img = render_glass_card_image(
                    w, h, radius, fill_hex, border_hex, parent_bg,
                    shadow=shadow, dark_mode=dark_mode,
                    top_highlight=top_highlight, shadow_pad=shadow_pad,
                )
                if img is not None:
                    photo = ImageTk.PhotoImage(img, master=canvas)
                    canvas._sw_glass_photo = photo  # type: ignore[attr-defined]
                    if state['img_item'] is not None and not state['fallback']:
                        canvas.itemconfigure(state['img_item'], image=photo)
                    else:
                        canvas.delete('all')
                        state['img_item'] = canvas.create_image(0, 0, anchor='nw', image=photo)
                        state['fallback'] = False
                    return
            # 无 PIL 时降级为矢量矩形
            canvas.delete('all')
            canvas.create_rectangle(1, 1, w - 1, h - 1, fill=fill_hex, outline=border_hex, width=1)
            state['img_item'] = None
            state['fallback'] = True
        except Exception:
            pass

    def _debounced_redraw() -> None:
        state['after_id'] = None
        _draw_now(force=False)

    def _on_configure(_event: Any = None) -> None:
        try:
            if not frame.winfo_exists() or not canvas.winfo_exists():
                return
            if not frame.winfo_ismapped():
                state['dirty'] = True
                return
            if state['last_key'] is None:
                _cancel_pending()
                _draw_now(force=False)
                return
            w = int(frame.winfo_width())
            h = int(frame.winfo_height())
            if not state['dirty'] and state['last_wh'] == (w, h):
                return
            _cancel_pending()
            state['after_id'] = canvas.after(90, _debounced_redraw)
        except Exception:
            pass

    def _on_map(_event: Any = None) -> None:
        if state['dirty'] or state['last_key'] is None:
            _cancel_pending()
            _draw_now(force=False)

    def _refresh_glass() -> None:
        _cancel_pending()
        try:
            if frame.winfo_exists() and frame.winfo_ismapped():
                _draw_now(force=True)
            else:
                state['dirty'] = True
                state['last_key'] = None
        except Exception:
            pass

    def _cleanup(_event: Any = None) -> None:
        _cancel_pending()
        canvas._sw_glass_photo = None  # type: ignore[attr-defined]
        state['img_item'] = None

    frame.bind('<Configure>', _on_configure, add='+')
    frame.bind('<Map>', _on_map, add='+')
    canvas.bind('<Destroy>', _cleanup, add='+')
    canvas._sw_is_glass_canvas = True  # type: ignore[attr-defined]
    frame._glass_canvas = canvas  # type: ignore[attr-defined]
    frame._refresh_glass = _refresh_glass  # type: ignore[attr-defined]
    frame._sw_glass_fill_getter = fill_getter  # type: ignore[attr-defined]
    return canvas


def resolve_toplevel(widget: Any) -> Any:
    """安全解析任意 Tk 控件所属顶层窗口（避免误传 Frame 给 transient()）。"""
    if widget is None:
        return None
    try:
        if hasattr(widget, 'winfo_toplevel'):
            return widget.winfo_toplevel()
    except Exception:
        pass
    return widget


def present_modal_dialog(
    win: Any,
    parent: Any,
    *,
    focus_widget: Any = None,
    modal: bool = True,
    theme_name: str | None = None,
    palette: dict[str, str] | None = None,
) -> None:
    """安全展示顶层弹窗：绑定顶层 transient、布局后置顶聚焦并按需加模态 grab。"""
    top = resolve_toplevel(parent)
    try:
        if top is not None and hasattr(top, 'winfo_exists') and top.winfo_exists():
            win.transient(top)
    except Exception:
        pass
    try:
        win.update_idletasks()
    except Exception:
        pass
    if theme_name is not None and palette is not None:
        apply_dwm_chrome(win, theme_name, palette)
    try:
        win.deiconify()
        win.lift()
    except Exception:
        pass
    if modal:
        try:
            win.grab_set()
        except Exception:
            pass
    try:
        if focus_widget is not None and hasattr(focus_widget, 'focus_set'):
            win.focus_force()
            focus_widget.focus_set()
        else:
            win.focus_force()
    except Exception:
        pass


def run_modal_wait(
    win: Any,
    parent: Any,
    *,
    focus_widget: Any = None,
    theme_name: str | None = None,
    palette: dict[str, str] | None = None,
) -> None:
    """安全阻塞等待模态弹窗关闭，确保任何异常/关闭路径均释放 grab 并恢复主窗前置。"""
    present_modal_dialog(
        win,
        parent,
        focus_widget=focus_widget,
        modal=True,
        theme_name=theme_name,
        palette=palette,
    )
    try:
        win.wait_window()
    finally:
        try:
            if win.winfo_exists():
                win.grab_release()
        except Exception:
            pass
        try:
            top = resolve_toplevel(parent)
            if top is not None and top.winfo_exists():
                top.lift()
        except Exception:
            pass
