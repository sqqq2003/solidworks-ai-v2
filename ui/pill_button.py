# -*- coding: utf-8 -*-
"""可复用的 PillButton 控件：Canvas 自绘圆角 pill 形按钮。

从 desktop.py 中抽取，供 desktop.py 和 ui/pages/_common.py 共用，
消除首页 PillButton 与子页面原生方角 tk.Button 的视觉割裂。

用法::

    # desktop.py（通过模块级全局色值）
    from ui.pill_button import PillButton, round_rect_points
    btn = PillButton(parent, text='OK', command=cb,
                     theme_getter=lambda k: globals()[k])

    # _common.py（通过 tokens dict）
    btn = PillButton(parent, text='OK', command=cb,
                     theme_getter=lambda k: self.tokens[k])

theme_getter(key) 在每次重绘时被调用，保证主题切换后色值立即跟踪。
"""
from __future__ import annotations

import math
import tkinter as _tk
from typing import Callable


def round_rect_points(x1: float, y1: float, x2: float, y2: float, radius: float) -> list[float]:
    """用离散圆弧点拼一个精确的圆角矩形；单个 polygon，四角无接缝。"""
    r = max(0, min(radius, (x2 - x1) / 2, (y2 - y1) / 2))
    if r <= 0:
        return [x1, y1, x2, y1, x2, y2, x1, y2]
    points: list[float] = []
    for cx, cy, start in ((x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0), (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)):
        for step in range(0, 91, 10):
            angle = math.radians(start + step)
            points.extend((cx + r * math.cos(angle), cy + r * math.sin(angle)))
    return points


class PillButton(_tk.Button):
    """Tk 原生 Button 画不出圆角；这里保留完整的 Button 语义
    （text / command / state / invoke / cget / 键盘焦点），只在其上叠一层自绘 Canvas
    负责 pill 形状与文字。业务绑定和回归测试读到的仍是同一个 tk.Button 实例。

    Parameters
    ----------
    theme_getter : callable(key) -> str
        返回主题色值的函数，key 包括 INK2, INK3, SURFACE3, ACCENT 等。
        每次重绘时调用，保证切换主题后即时跟踪。
    """

    _REDRAW_KEYS = frozenset((
        'bg', 'background', 'fg', 'foreground', 'text', 'font', 'anchor',
        'justify', 'padx', 'pady', 'state', 'highlightbackground', 'disabledforeground',
        'activebackground', 'activeforeground', 'width', 'height', 'wraplength',
    ))

    def __init__(self, master: _tk.Misc, *, theme_getter: Callable[[str], str] | None = None, **kw):
        super().__init__(master, **kw)
        self._sw_radius: float | None = None
        self._sw_border: str | None = None
        self._sw_pressed: bool = False
        self._sw_marker: bool = False
        self._sw_quiet: bool = False
        self._sw_glass_style: str | None = None
        self._sw_photo = None
        self._sw_photo_cache: dict[tuple, object] = {}
        self._sw_last_bg_key: tuple | None = None
        self._sw_last_text_key: tuple | None = None
        self._sw_last_attr_sig: tuple | None = None
        self._sw_bg_item: int | None = None
        self._sw_text_item: int | None = None
        self._sw_used_pil: bool = False
        self._sw_dirty: bool = True
        self._sw_cfg_after: str | None = None
        self._sw_theme_getter = theme_getter
        try:
            parent_bg = master.cget('bg')
        except Exception:
            parent_bg = '#EFEFF4'
        surface = _tk.Canvas(self, bg=parent_bg, highlightthickness=0, bd=0, takefocus=0)
        # 外扩 1px 盖住 Button 自身的边框带，否则四角会露出直角底色。
        surface.place(x=-1, y=-1, relwidth=1, relheight=1, width=2, height=2)
        self._sw_surface = surface
        # Canvas 收到鼠标事件时，同时执行 Button 上绑定的 hover / press / release 回调。
        surface.bindtags((str(surface), str(self), str(self.winfo_toplevel()), 'all'))
        surface.bind('<ButtonPress-1>', self._surface_press)
        surface.bind('<ButtonRelease-1>', self._surface_release)
        surface.bind('<Destroy>', self._on_surface_destroy, add='+')
        self.bind('<Configure>', self._on_configure, add='+')
        self.bind('<Map>', self._on_map, add='+')
        # 键盘 Tab 到按钮时画出焦点环，否则键盘用户看不到当前位置。
        self.bind('<FocusIn>', lambda event: self._schedule_redraw(), add='+')
        self.bind('<FocusOut>', lambda event: self._schedule_redraw(), add='+')
        self._schedule_redraw()

    def _cancel_deferred(self):
        aid = getattr(self, '_sw_cfg_after', None)
        if aid is not None:
            self._sw_cfg_after = None
            try:
                self.after_cancel(aid)
            except Exception:
                pass

    def _on_surface_destroy(self, _event=None):
        self._cancel_deferred()
        self._sw_photo = None
        self._sw_photo_cache.clear()
        self._sw_bg_item = None
        self._sw_text_item = None
        self._sw_last_bg_key = None
        self._sw_last_text_key = None
        self._sw_last_attr_sig = None

    def _on_configure(self, _event=None):
        try:
            if not self.winfo_exists():
                return
            if not self.winfo_ismapped():
                self._sw_dirty = True
                return
            if self._sw_last_bg_key is None:
                self._schedule_redraw()
                return
            if self._sw_cfg_after is None:
                self._sw_cfg_after = self.after_idle(self._flush_deferred_redraw)
        except Exception:
            pass

    def _flush_deferred_redraw(self):
        self._sw_cfg_after = None
        try:
            if not self.winfo_exists() or not self._sw_surface.winfo_exists():
                return
            if not self.winfo_ismapped():
                self._sw_dirty = True
                return
            self._redraw()
        except Exception:
            pass

    def _on_map(self, _event=None):
        import sys
        if sys.platform == 'win32' and not getattr(self, '_sw_clip_applied', False):
            try:
                import ctypes
                hwnd = int(self.winfo_id())
                if hwnd:
                    GWL_STYLE = -16
                    WS_CLIPCHILDREN = 0x02000000
                    style = ctypes.windll.user32.GetWindowLongW(hwnd, GWL_STYLE)
                    if not (style & WS_CLIPCHILDREN):
                        ctypes.windll.user32.SetWindowLongW(hwnd, GWL_STYLE, style | WS_CLIPCHILDREN)
                    self._sw_clip_applied = True
            except Exception:
                self._sw_clip_applied = True
        if self._sw_dirty or self._sw_last_bg_key is None:
            self._schedule_redraw()

    def _attr_sig(self) -> tuple:
        return (self._sw_border, self._sw_marker, self._sw_quiet, self._sw_glass_style, self._sw_radius, self._sw_pressed)

    def _t(self, key: str) -> str:
        """查询当前主题色值。"""
        getter = self._sw_theme_getter
        if getter is not None:
            try:
                return str(getter(key))
            except (KeyError, TypeError, AttributeError):
                pass
        # fallback: 返回一个安全的灰色
        return '#8E8E93'

    def configure(self, cnf=None, **kw):
        merged = dict(cnf) if isinstance(cnf, dict) else {}
        merged.update(kw)
        redraw_keys = self._REDRAW_KEYS.intersection(merged) if merged else ()
        if not redraw_keys:
            return super().configure(cnf, **kw)

        changed = self._sw_dirty or self._sw_last_bg_key is None or self._attr_sig() != self._sw_last_attr_sig
        if not changed:
            for k in redraw_keys:
                try:
                    cur = self.cget(k)
                    val = merged[k]
                    if str(cur) != str(val):
                        changed = True
                        break
                except Exception:
                    changed = True
                    break
        result = super().configure(cnf, **kw)
        if changed:
            self._schedule_redraw()
        return result
    config = configure

    def _surface_press(self, event):
        if str(self.cget('state')) == 'disabled':
            return
        self._sw_pressed = True
        pressed_bg = getattr(self, '_pressed_bg', None) or getattr(self, 'pressed_bg', None)
        if pressed_bg:
            try:
                if str(self.cget('bg')) != str(pressed_bg):
                    super().configure(bg=pressed_bg)
            except Exception:
                pass
        self._schedule_redraw()

    def _surface_release(self, event):
        pressed = self._sw_pressed
        self._sw_pressed = False
        try:
            enabled = str(self.cget('state')) != 'disabled'
        except Exception:
            return
        if enabled:
            inside = bool(getattr(self, '_inside', getattr(self, 'inside', False)))
            target_bg = (
                (getattr(self, '_hover_bg', None) or getattr(self, 'hover_bg', None))
                if inside
                else (getattr(self, '_idle_bg', None) or getattr(self, 'idle_bg', None))
            )
            if target_bg:
                try:
                    if str(self.cget('bg')) != str(target_bg):
                        super().configure(bg=target_bg)
                except Exception:
                    pass
        self._schedule_redraw()
        if pressed and enabled:
            self.invoke()

    def _schedule_redraw(self):
        # 仅在控件可见时同步重绘；不可见时置脏，等 <Map> 懒补绘，消除隐藏页与构造期风暴。
        try:
            if not self.winfo_exists() or not self._sw_surface.winfo_exists():
                return
            if not self.winfo_ismapped():
                self._sw_dirty = True
                return
            self._cancel_deferred()
            self._redraw()
        except Exception:
            pass

    def _resolve_parent_bg(self) -> str:
        for getter in (
            getattr(self, '_sw_parent_bg_getter', None),
            getattr(self.master, '_sw_glass_fill_getter', None),
        ):
            if callable(getter):
                try:
                    val = str(getter())
                    if val.startswith('#'):
                        return val
                except Exception:
                    pass
        try:
            bg = str(self.master.cget('bg'))
            if bg.startswith('#'):
                return bg
        except Exception:
            pass
        return self._t('BG')

    def _resolve_glass_style(self, fill: str, border: str, state: str, quiet: bool) -> str:
        explicit = getattr(self, '_sw_glass_style', None)
        if explicit and state != 'disabled':
            return str(explicit)
        if state == 'disabled':
            return 'flat'
        btn_set = {
            self._t('BTN_BG').upper(),
            self._t('BTN_HOVER').upper(),
            self._t('BTN_PRESSED').upper(),
        }
        if fill.upper() in btn_set:
            return 'primary'
        if quiet and border.upper() == fill.upper():
            return 'flat'
        return 'clear'

    def _redraw(self):
        surface = self._sw_surface
        if not self.winfo_ismapped():
            self._sw_dirty = True
            return
        width, height = surface.winfo_width(), surface.winfo_height()
        if width < 2 or height < 2:
            self._sw_dirty = True
            return
        parent_bg = self._resolve_parent_bg()
        state = str(self.cget('state'))
        quiet = bool(getattr(self, '_sw_quiet', False))
        if state == 'disabled':
            # 普通按钮：第三级灰阶底 + 二级文字色。导航类（quiet）保持原底色、只降文字对比，
            # 避免任务运行时整列导航变成一排灰块。
            fill, ink = (str(self.cget('bg')), self._t('INK3')) if quiet else (self._t('SURFACE3'), self._t('INK3'))
        else:
            fill = str(self.cget('bg'))
            ink = str(self.cget('fg'))
        border = fill if state == 'disabled' else str(self._sw_border or fill)
        try:
            focused = state != 'disabled' and self.focus_get() is self
        except Exception:
            focused = False
        radius = self._sw_radius
        if radius is None:
            radius = height / 2 if height <= 56 else 14
        accent = self._t('ACCENT')
        marker_hex = accent if getattr(self, '_sw_marker', False) else None
        pressed = bool(getattr(self, '_sw_pressed', False)) and state != 'disabled'
        glass_style = self._resolve_glass_style(fill, border, state, quiet)

        from ui.apple_ui import HAS_PIL, ImageTk, is_dark_hex, render_glass_pill_image

        dark_mode = is_dark_hex(self._t('BG'))
        bg_key = (
            width,
            height,
            int(round(radius)),
            fill.upper(),
            border.upper(),
            parent_bg.upper(),
            glass_style,
            focused,
            accent.upper(),
            pressed,
            dark_mode,
            str(marker_hex or '').upper(),
        )
        text_val = str(self.cget('text'))
        font_val = self.cget('font')
        anchor = str(self.cget('anchor'))
        justify = str(self.cget('justify'))
        left = anchor.startswith('w')
        drop = 1 if pressed else 0
        tx = round(14 if left else width / 2)
        ty = round(height / 2 + drop)
        text_anchor = 'w' if left else 'center'
        text_key = (text_val, ink.upper(), str(font_val), text_anchor, justify, tx, ty)

        if not self._sw_dirty and bg_key == self._sw_last_bg_key and text_key == self._sw_last_text_key:
            self._sw_last_attr_sig = self._attr_sig()
            return

        if bg_key != self._sw_last_bg_key or self._sw_bg_item is None:
            try:
                if str(surface.cget('bg')).upper() != parent_bg.upper():
                    surface.configure(bg=parent_bg)
            except Exception:
                pass

            drawn_pil = False
            try:
                if HAS_PIL and ImageTk is not None:
                    photo = self._sw_photo_cache.get(bg_key)
                    if photo is None:
                        img = render_glass_pill_image(
                            width, height, radius, fill, border, parent_bg,
                            style=glass_style,
                            focused=focused,
                            accent_hex=accent,
                            pressed=pressed,
                            dark_mode=dark_mode,
                            marker_hex=marker_hex,
                        )
                        if img is not None:
                            photo = ImageTk.PhotoImage(img, master=surface)
                            if len(self._sw_photo_cache) >= 4:
                                self._sw_photo_cache.pop(next(iter(self._sw_photo_cache)))
                            self._sw_photo_cache[bg_key] = photo
                    if photo is not None:
                        self._sw_photo = photo
                        if self._sw_used_pil and self._sw_bg_item is not None:
                            surface.itemconfigure(self._sw_bg_item, image=photo)
                        else:
                            surface.delete('all')
                            self._sw_bg_item = surface.create_image(0, 0, anchor='nw', image=photo)
                            self._sw_text_item = None
                            self._sw_used_pil = True
                        drawn_pil = True
            except Exception:
                drawn_pil = False

            if not drawn_pil:
                self._sw_photo = None
                self._sw_used_pil = False
                inset = 2 if focused else 1
                surface.delete('all')
                self._sw_bg_item = surface.create_polygon(
                    round_rect_points(inset, inset, width - inset, height - inset, radius),
                    fill=fill, outline=accent if focused else border, width=2 if focused else 1,
                )
                if marker_hex:
                    surface.create_polygon(round_rect_points(4, height * 0.25, 8, height * 0.75, 2), fill=marker_hex, outline='')
                self._sw_text_item = None

            self._sw_last_bg_key = bg_key

        if text_key != self._sw_last_text_key or self._sw_text_item is None:
            if self._sw_text_item is not None:
                surface.coords(self._sw_text_item, tx, ty)
                surface.itemconfigure(
                    self._sw_text_item,
                    text=text_val,
                    fill=ink,
                    font=font_val,
                    justify=justify,
                    anchor=text_anchor,
                )
            else:
                self._sw_text_item = surface.create_text(
                    tx, ty,
                    text=text_val,
                    fill=ink,
                    font=font_val,
                    justify=justify,
                    anchor=text_anchor,
                )
            self._sw_last_text_key = text_key

        self._sw_dirty = False
        self._sw_last_attr_sig = self._attr_sig()
