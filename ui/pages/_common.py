# -*- coding: utf-8 -*-
"""嵌入式单窗页面的公共基础控件与主题辅助（顶层无 tkinter / COM 导入）。"""

from __future__ import annotations

from typing import Any, Callable


class StyledPageBase:
    """为 4 个嵌入式页面提供统一的卡片/按钮/主题切换与 Frame 代理语义。"""

    def __init__(self, parent: Any, ctx: Any, tokens: dict[str, str], *, callbacks: dict[str, Callable[..., Any]] | None = None) -> None:
        import tkinter as tk
        from tkinter import ttk

        self.tk = tk
        self.ttk = ttk
        self.ctx = ctx
        self.tokens = dict(tokens)
        self.callbacks = dict(callbacks or {})
        self.frame = tk.Frame(parent, bg=self.tokens['BG'])
        self._busy_flag = False

        # 检测桌面字体
        try:
            from tkinter import font as tkfont
            families = set(tkfont.families(self.frame))
        except Exception:
            families = set()
        self.family = next(
            (f for f in ('Microsoft YaHei UI', 'Microsoft YaHei', 'PingFang SC', 'Noto Sans CJK SC', 'Segoe UI') if f in families),
            'TkDefaultFont',
        )
        self.mono_family = next(
            (f for f in ('Cascadia Code', 'Consolas', 'Courier New') if f in families),
            self.family,
        )

    # ---- Frame 代理，兼容按 Frame 管理的调用方 ----
    def pack(self, **kw: Any) -> Any:
        return self.frame.pack(**kw)

    def pack_forget(self) -> Any:
        return self.frame.pack_forget()

    def grid(self, **kw: Any) -> Any:
        return self.frame.grid(**kw)

    def grid_remove(self) -> Any:
        return self.frame.grid_remove()

    def destroy(self) -> Any:
        return self.frame.destroy()

    def winfo_exists(self) -> bool:
        return bool(self.frame.winfo_exists())

    def winfo_ismapped(self) -> bool:
        return bool(self.frame.winfo_ismapped())

    def winfo_children(self) -> list[Any]:
        return list(self.frame.winfo_children())

    def is_busy(self) -> bool:
        return bool(self._busy_flag)

    def accept_handoff(self, payload: dict[str, Any] | None = None) -> None:
        """接收跨页跳转参数；子类按需覆盖。"""
        return None

    def _c(self, key: str) -> str:
        return self.tokens[key]

    def _invoke_callback(self, name: str, *args: Any, **kwargs: Any) -> Any:
        fn = self.callbacks.get(name)
        if callable(fn):
            return fn(*args, **kwargs)
        return None

    def _journal(self, event: str, **details: Any) -> None:
        j = getattr(self.ctx, 'journal', None)
        if j is not None and hasattr(j, 'record'):
            try:
                j.record(event, **details)
            except Exception:
                pass

    def _journal_exc(self, event: str, exc: Exception, **details: Any) -> None:
        j = getattr(self.ctx, 'journal', None)
        if j is not None and hasattr(j, 'exception'):
            try:
                j.exception(event, exc, **details)
            except Exception:
                pass

    # ---- 控件构建辅助 ----
    def card(self, parent: Any, *, padx: int = 16, pady: int = 12) -> Any:
        return self.tk.Frame(
            parent,
            bg=self._c('SURFACE'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=padx,
            pady=pady,
        )

    def label(
        self,
        parent: Any,
        text: str = '',
        *,
        size: int = 10,
        bold: bool = False,
        color_key: str = 'INK',
        bg_key: str = 'SURFACE',
        **kw: Any,
    ) -> Any:
        return self.tk.Label(
            parent,
            text=text,
            bg=self._c(bg_key),
            fg=self._c(color_key),
            font=(self.family, size, 'bold' if bold else 'normal'),
            **kw,
        )

    def button(
        self,
        parent: Any,
        text: str,
        command: Callable[[], Any],
        *,
        variant: str = 'ghost',
        padx: int = 12,
        pady: int = 5,
        size: int = 9,
    ) -> Any:
        """统一扁平工业风按钮（primary / ghost / accent / chip）。"""
        t = self.tokens
        if variant == 'primary':
            bg, fg, hover, pressed, border = t['BTN_BG'], t['BTN_INK'], t['BTN_HOVER'], t['BTN_PRESSED'], t['BTN_BG']
        elif variant == 'accent':
            bg, fg, hover, pressed, border = t['ACCENT_SOFT'], t['ACCENT'], t['ACCENT_SOFT'], t['SURFACE3'], t['ACCENT']
        elif variant == 'chip':
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK'], t['ACCENT_SOFT'], t['SURFACE3'], t['LINE_STRONG']
        else:
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK2'], t['SURFACE3'], t['LINE'], t['LINE_STRONG']

        btn = self.tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            disabledforeground=t['INK3'],
            relief='flat',
            bd=0,
            highlightthickness=1,
            highlightbackground=border,
            highlightcolor=t['ACCENT'],
            padx=padx,
            pady=pady,
            cursor='hand2',
            font=(self.family, size, 'bold' if variant == 'primary' else 'normal'),
            takefocus=True,
        )
        btn._idle_bg = bg
        btn._hover_bg = hover
        btn._pressed_bg = pressed
        btn._inside = False

        def enabled() -> bool:
            return str(btn.cget('state')) != 'disabled'

        def on_enter(_e: Any) -> None:
            btn._inside = True
            if enabled():
                btn.configure(bg=btn._hover_bg)

        def on_leave(_e: Any) -> None:
            btn._inside = False
            btn.configure(bg=btn._idle_bg)

        def on_press(_e: Any) -> None:
            if enabled():
                btn.configure(bg=btn._pressed_bg)

        def on_release(_e: Any) -> None:
            if enabled():
                btn.configure(bg=btn._hover_bg if btn._inside else btn._idle_bg)

        btn.bind('<Enter>', on_enter)
        btn.bind('<Leave>', on_leave)
        btn.bind('<ButtonPress-1>', on_press)
        btn.bind('<ButtonRelease-1>', on_release)
        return btn

    def set_button_variant(self, btn: Any, variant: str) -> None:
        t = self.tokens
        if variant == 'primary':
            bg, fg, hover, pressed, border = t['BTN_BG'], t['BTN_INK'], t['BTN_HOVER'], t['BTN_PRESSED'], t['BTN_BG']
        elif variant == 'accent':
            bg, fg, hover, pressed, border = t['ACCENT_SOFT'], t['ACCENT'], t['ACCENT_SOFT'], t['SURFACE3'], t['ACCENT']
        elif variant == 'chip':
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK'], t['ACCENT_SOFT'], t['SURFACE3'], t['LINE_STRONG']
        else:
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK2'], t['SURFACE3'], t['LINE'], t['LINE_STRONG']
        btn._idle_bg = bg
        btn._hover_bg = hover
        btn._pressed_bg = pressed
        btn.configure(
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            disabledforeground=t['INK3'],
            highlightbackground=border,
            highlightcolor=t['ACCENT'],
            font=(self.family, 9, 'bold' if variant in {'primary', 'accent'} else 'normal'),
        )

    def kpi_pill(self, parent: Any, title: str, initial: str = '0', *, tone: str = 'neutral') -> tuple[Any, Any, Any]:
        """构建紧凑指标卡片，返回 (frame, title_label, value_label)。"""
        t = self.tokens
        bg = {
            'ok': t['OK_SOFT'],
            'warn': t['WARN_SOFT'],
            'danger': t['DANGER_SOFT'],
            'accent': t['ACCENT_SOFT'],
        }.get(tone, t['SURFACE2'])
        fg = {
            'ok': t['OK'],
            'warn': t['WARN'],
            'danger': t['DANGER'],
            'accent': t['ACCENT'],
        }.get(tone, t['INK'])
        box = self.tk.Frame(parent, bg=bg, padx=12, pady=7, highlightbackground=t['LINE'], highlightthickness=1)
        val_var = self.tk.StringVar(value=initial)
        val_lbl = self.tk.Label(box, textvariable=val_var, bg=bg, fg=fg, font=(self.family, 12, 'bold'))
        val_lbl.pack(anchor='w')
        ttl_lbl = self.tk.Label(box, text=title, bg=bg, fg=t['INK2'], font=(self.family, 8))
        ttl_lbl.pack(anchor='w')
        return box, val_var, (ttl_lbl, val_lbl)

    def apply_theme(self, new_tokens: dict[str, str]) -> None:
        """按旧 Token → 新 Token 映射重染本页控件树与 Canvas 图元。"""
        tk = self.tk
        old_tokens = self.tokens
        mapping: dict[str, str] = {}
        for k, v in old_tokens.items():
            if k in new_tokens:
                mapping.setdefault(v, new_tokens[k])
        self.tokens = dict(new_tokens)

        color_opts = (
            'background', 'foreground', 'activebackground', 'activeforeground',
            'disabledforeground', 'highlightbackground', 'highlightcolor',
            'selectbackground', 'selectforeground', 'insertbackground',
        )

        def walk(w: Any):
            yield w
            for child in w.winfo_children():
                yield from walk(child)

        for widget in walk(self.frame):
            for opt in color_opts:
                try:
                    cur = str(widget.cget(opt))
                except (tk.TclError, AttributeError, ValueError):
                    continue
                if cur in mapping:
                    try:
                        widget.configure(**{opt: mapping[cur]})
                    except (tk.TclError, AttributeError, ValueError):
                        pass
            if isinstance(widget, tk.Canvas):
                for item in widget.find_all():
                    for opt in ('fill', 'outline', 'activefill', 'activeoutline'):
                        try:
                            cur = str(widget.itemcget(item, opt))
                        except (tk.TclError, AttributeError, ValueError):
                            continue
                        if cur in mapping:
                            try:
                                widget.itemconfigure(item, **{opt: mapping[cur]})
                            except (tk.TclError, AttributeError, ValueError):
                                pass
            if hasattr(widget, '_idle_bg'):
                for attr in ('_idle_bg', '_hover_bg', '_pressed_bg'):
                    val = getattr(widget, attr, None)
                    if isinstance(val, str) and val in mapping:
                        setattr(widget, attr, mapping[val])

        # 浅色下 BTN_INK == SURFACE（#FFFFFF），切深色后按需纠正主按钮前景色
        if new_tokens['BTN_INK'] != new_tokens['SURFACE']:
            for widget in walk(self.frame):
                if isinstance(widget, tk.Button) and getattr(widget, '_idle_bg', None) == new_tokens['BTN_BG']:
                    try:
                        widget.configure(fg=new_tokens['BTN_INK'], activeforeground=new_tokens['BTN_INK'])
                    except tk.TclError:
                        pass

        self._on_theme_applied(new_tokens)

    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        """子类可重绘 Canvas 或刷新 Treeview tag 颜色。"""
        return None
