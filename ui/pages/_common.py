# -*- coding: utf-8 -*-
"""嵌入式单窗页面的公共基础控件与主题辅助（顶层无 tkinter / COM 导入）。"""

from __future__ import annotations

from pathlib import Path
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
        if key in self.tokens:
            return self.tokens[key]
        if key == 'SURFACE_ELEVATED':
            return self.tokens.get('SURFACE', '#FFFFFF')
        if key == 'STRIPE':
            return self.tokens.get('SURFACE2', '#F5F7FA')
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
        if padx >= 6 and pady >= 6:
            from ui.apple_ui import attach_glass_bg, is_dark_hex

            box = self.tk.Frame(
                parent,
                bg=self._c('BG'),
                highlightthickness=0,
                bd=0,
                padx=max(padx, 14),
                pady=max(pady, 10),
            )
            attach_glass_bg(
                box,
                radius=12,
                fill_getter=lambda: self._c('SURFACE'),
                border_getter=lambda: self._c('LINE'),
                parent_bg_getter=lambda: self._c('BG'),
                dark_getter=lambda: is_dark_hex(self._c('BG')),
                shadow=True,
                top_highlight=True,
                shadow_pad=3,
            )
            return box
        return self.tk.Frame(
            parent,
            bg=self._c('SURFACE'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=padx,
            pady=pady,
        )

    def subcard(self, parent: Any, *, padx: int = 12, pady: int = 8) -> Any:
        from ui.apple_ui import attach_glass_bg, is_dark_hex

        box = self.tk.Frame(
            parent,
            bg=self._c('SURFACE'),
            highlightthickness=0,
            bd=0,
            padx=max(padx, 12),
            pady=max(pady, 8),
        )
        attach_glass_bg(
            box,
            radius=10,
            fill_getter=lambda: self._c('SURFACE2'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('SURFACE'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=False,
            top_highlight=True,
            shadow_pad=1,
        )
        return box

    def banner(
        self,
        parent: Any,
        text: str = '',
        *,
        textvariable: Any = None,
        tone: str = 'warn',
        padx: int = 10,
        pady: int = 5,
    ) -> tuple[Any, Any]:
        t = self.tokens
        styles = {
            'warn': (t.get('WARN_SOFT', t['SURFACE2']), t.get('WARN_BORDER', t['WARN']), t['WARN']),
            'ok': (t['OK_SOFT'], t['ACCENT'], t['OK']),
            'danger': (t['DANGER_SOFT'], t.get('DANGER_BORDER', t['DANGER']), t['DANGER']),
            'info': (t['ACCENT_SOFT'], t['ACCENT'], t['ACCENT']),
        }
        bg, border, fg = styles.get(tone, (t['SURFACE2'], t['LINE'], t['INK2']))
        box = self.tk.Frame(parent, bg=bg, highlightbackground=border, highlightthickness=1, padx=0, pady=0)
        stripe = self.tk.Frame(box, bg=border, width=3)
        stripe.pack(side='left', fill='y')
        inner = self.tk.Frame(box, bg=bg, padx=padx, pady=pady)
        inner.pack(side='left', fill='x', expand=True)
        lbl = self.tk.Label(
            inner,
            text=text,
            textvariable=textvariable,
            bg=bg,
            fg=fg,
            font=(self.family, 9, 'bold' if tone in {'warn', 'danger'} else 'normal'),
            anchor='w',
            justify='left',
        )
        lbl.pack(side='left', fill='x', expand=True)
        return box, lbl

    def _badge_palette(self, tone: str) -> tuple[str, str]:
        t = self.tokens
        norm = str(tone or 'neutral').lower()
        if norm in {'pass', 'ok'}:
            return t['OK_SOFT'], t['OK']
        if norm in {'pending', 'warn'}:
            return t['WARN_SOFT'], t['WARN']
        if norm in {'fail', 'danger'}:
            return t['DANGER_SOFT'], t['DANGER']
        if norm == 'accent':
            return t['ACCENT_SOFT'], t['ACCENT']
        return t['SURFACE2'], t['INK2']

    def badge(
        self,
        parent: Any,
        text: str = '',
        *,
        tone: str = 'neutral',
        padx: int = 9,
        pady: int = 2,
        size: int = 8,
    ) -> Any:
        bg, fg = self._badge_palette(tone)
        lbl = self.tk.Label(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            padx=padx,
            pady=pady,
            font=(self.family, size, 'bold'),
        )
        lbl._badge_tone = tone
        return lbl

    def set_badge_tone(self, lbl: Any, text: str, tone: str = 'neutral') -> None:
        bg, fg = self._badge_palette(tone)
        lbl._badge_tone = tone
        lbl.configure(text=text, bg=bg, fg=fg)

    def numeric_entry(
        self,
        parent: Any,
        textvariable: Any,
        *,
        width: int = 9,
        missing: bool = False,
        **kw: Any,
    ) -> Any:
        style = 'Missing.TEntry' if missing else 'Num.TEntry'
        return self.ttk.Entry(parent, textvariable=textvariable, width=width, justify='right', style=style, **kw)

    def set_entry_missing(self, entry: Any, missing: bool, *, numeric: bool = False) -> None:
        base_style = 'Num.TEntry' if numeric else 'TEntry'
        entry.configure(style='Missing.TEntry' if missing else base_style)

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
        """统一 PillButton 圆角按钮（primary / ghost / accent / outline_accent / chip）。"""
        from ui.pill_button import PillButton

        t = self.tokens
        if variant == 'primary':
            bg, fg, hover, pressed, border = t['BTN_BG'], t['BTN_INK'], t['BTN_HOVER'], t['BTN_PRESSED'], t['BTN_BG']
        elif variant == 'outline_accent':
            bg, fg, hover, pressed, border = t['SURFACE'], t['ACCENT'], t['ACCENT_SOFT'], t['SURFACE3'], t['ACCENT']
        elif variant == 'accent':
            bg, fg, hover, pressed, border = t['ACCENT_SOFT'], t['ACCENT'], t['ACCENT_SOFT'], t['SURFACE3'], t['ACCENT']
        elif variant == 'chip':
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK'], t['ACCENT_SOFT'], t['SURFACE3'], t['LINE_STRONG']
        else:
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK2'], t['SURFACE3'], t['LINE'], t['LINE_STRONG']

        btn = PillButton(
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
            highlightthickness=0,
            highlightbackground=border,
            highlightcolor=t['ACCENT'],
            padx=padx,
            pady=pady,
            cursor='hand2',
            font=(self.family, size, 'bold' if variant in {'primary', 'outline_accent'} else 'normal'),
            takefocus=True,
            theme_getter=lambda k, _self=self: _self.tokens[k],
        )
        btn._sw_border = border
        btn._idle_bg = bg
        btn._hover_bg = hover
        btn._pressed_bg = pressed
        btn._variant = variant
        btn._inside = False
        # PillButton 的 Canvas 自动处理圆角绘制，不需要 highlightthickness

        def enabled() -> bool:
            try:
                return bool(btn.winfo_exists()) and str(btn.cget('state')) != 'disabled'
            except Exception:
                return False

        def on_enter(_e: Any) -> None:
            btn._inside = True
            if enabled():
                btn.configure(bg=btn._hover_bg)

        def on_leave(_e: Any) -> None:
            btn._inside = False
            try:
                if btn.winfo_exists():
                    btn.configure(bg=btn._idle_bg)
            except Exception:
                pass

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
        elif variant == 'outline_accent':
            bg, fg, hover, pressed, border = t['SURFACE'], t['ACCENT'], t['ACCENT_SOFT'], t['SURFACE3'], t['ACCENT']
        elif variant == 'accent':
            bg, fg, hover, pressed, border = t['ACCENT_SOFT'], t['ACCENT'], t['ACCENT_SOFT'], t['SURFACE3'], t['ACCENT']
        elif variant == 'chip':
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK'], t['ACCENT_SOFT'], t['SURFACE3'], t['LINE_STRONG']
        else:
            bg, fg, hover, pressed, border = t['SURFACE2'], t['INK2'], t['SURFACE3'], t['LINE'], t['LINE_STRONG']
        btn._idle_bg = bg
        btn._hover_bg = hover
        btn._pressed_bg = pressed
        btn._variant = variant
        if hasattr(btn, '_sw_border'):
            btn._sw_border = border
        btn.configure(
            bg=bg,
            fg=fg,
            activebackground=hover,
            activeforeground=fg,
            disabledforeground=t['INK3'],
            highlightbackground=border,
            highlightcolor=t['ACCENT'],
            font=(self.family, 9, 'bold' if variant in {'primary', 'accent', 'outline_accent'} else 'normal'),
        )

    def kpi_pill(self, parent: Any, title: str, initial: str = '0', *, tone: str = 'neutral') -> tuple[Any, Any, Any]:
        """构建圆角 Apple Bento 指标卡片，返回 (frame, title_label, value_label)。"""
        from ui.apple_ui import attach_glass_bg, is_dark_hex

        t = self.tokens
        bg_key = {
            'ok': 'OK_SOFT',
            'warn': 'WARN_SOFT',
            'danger': 'DANGER_SOFT',
            'accent': 'ACCENT_SOFT',
        }.get(tone, 'SURFACE2')
        fg_key = {
            'ok': 'OK',
            'warn': 'WARN',
            'danger': 'DANGER',
            'accent': 'ACCENT',
        }.get(tone, 'INK')
        border_key = {
            'ok': 'ACCENT',
            'warn': 'WARN_BORDER',
            'danger': 'DANGER_BORDER',
            'accent': 'ACCENT',
        }.get(tone, 'LINE')
        bg = t[bg_key]
        fg = t[fg_key]
        box = self.tk.Frame(parent, bg=t['BG'], padx=14, pady=9, highlightthickness=0, bd=0)
        attach_glass_bg(
            box,
            radius=12,
            fill_getter=lambda _k=bg_key: self._c(_k),
            border_getter=lambda _k=border_key: self.tokens.get(_k, self._c('LINE')),
            parent_bg_getter=lambda: self._c('BG'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=True,
            top_highlight=True,
            shadow_pad=2,
        )
        val_var = self.tk.StringVar(value=initial)
        val_lbl = self.tk.Label(box, textvariable=val_var, bg=bg, fg=fg, font=(self.family, 14, 'bold'))
        val_lbl.pack(anchor='w')
        ttl_lbl = self.tk.Label(box, text=title, bg=bg, fg=t['INK2'], font=(self.family, 8))
        ttl_lbl.pack(anchor='w')
        return box, val_var, (ttl_lbl, val_lbl)

    def apply_tree_stripes(self, tree: Any) -> None:
        """为 Treeview 可见行应用交替斑马纹，同时保留原有语义 tag（warn/ok/failed 等）。"""
        stripe_bg = self.tokens.get('STRIPE', self.tokens.get('SURFACE2', '#F5F7FA'))
        try:
            tree.tag_configure('stripe', background=stripe_bg)
        except Exception:
            return
        for idx, iid in enumerate(tree.get_children('')):
            raw = tree.item(iid, 'tags') or ()
            tags = [tag for tag in (raw if isinstance(raw, (list, tuple)) else (raw,)) if tag and tag != 'stripe']
            if idx % 2 == 1:
                tags.append('stripe')
            tree.item(iid, tags=tuple(tags))

    def apply_theme(self, new_tokens: dict[str, str]) -> None:
        """按旧 Token → 新 Token 映射重染本页控件树与 Canvas 图元。"""
        from ui.pill_button import PillButton

        tk = self.tk
        mapping: dict[str, str] = {}
        for k, v in self.tokens.items():
            if k in new_tokens:
                mapping.setdefault(v, new_tokens[k])
        # 就地刷新 dict，确保任意仍持有 self.tokens 引用的闭包同步感知新主题。
        self.tokens.clear()
        self.tokens.update(new_tokens)

        color_opts = (
            'background', 'foreground', 'activebackground', 'activeforeground',
            'disabledforeground', 'highlightbackground', 'highlightcolor',
            'selectbackground', 'selectforeground', 'insertbackground',
        )

        def walk(w: Any):
            if getattr(w, '_sw_is_glass_canvas', False) or w is getattr(w.master, '_glass_canvas', None):
                return
            yield w
            if isinstance(w, PillButton):
                return
            for child in w.winfo_children():
                yield from walk(child)

        glass_widgets: list[Any] = []
        fix_primary = new_tokens['BTN_INK'] != new_tokens['SURFACE']
        for widget in walk(self.frame):
            updates: dict[str, Any] = {}
            for opt in color_opts:
                try:
                    cur = str(widget.cget(opt))
                except (tk.TclError, AttributeError, ValueError):
                    continue
                if cur in mapping:
                    updates[opt] = mapping[cur]
            is_pill = isinstance(widget, PillButton)
            if hasattr(widget, '_idle_bg'):
                for attr in ('_idle_bg', '_hover_bg', '_pressed_bg'):
                    val = getattr(widget, attr, None)
                    if isinstance(val, str) and val in mapping:
                        setattr(widget, attr, mapping[val])
                border_val = getattr(widget, '_sw_border', None)
                if isinstance(border_val, str) and border_val in mapping:
                    widget._sw_border = mapping[border_val]
            if is_pill:
                if fix_primary and getattr(widget, '_idle_bg', None) == new_tokens['BTN_BG']:
                    updates['foreground'] = new_tokens['BTN_INK']
                    updates['activeforeground'] = new_tokens['BTN_INK']
                if hasattr(widget, '_sw_photo_cache'):
                    widget._sw_photo_cache.clear()
                widget._sw_dirty = True
            if updates:
                try:
                    widget.configure(**updates)
                except (tk.TclError, AttributeError, ValueError):
                    for opt, val in updates.items():
                        try:
                            widget.configure(**{opt: val})
                        except (tk.TclError, AttributeError, ValueError):
                            pass
            if is_pill and getattr(widget, '_sw_dirty', False):
                try:
                    widget._schedule_redraw()
                except Exception:
                    pass
            if isinstance(widget, tk.Canvas):
                for item in widget.find_all():
                    item_updates: dict[str, str] = {}
                    for opt in ('fill', 'outline', 'activefill', 'activeoutline'):
                        try:
                            cur = str(widget.itemcget(item, opt))
                        except (tk.TclError, AttributeError, ValueError):
                            continue
                        if cur in mapping:
                            item_updates[opt] = mapping[cur]
                    if item_updates:
                        try:
                            widget.itemconfigure(item, **item_updates)
                        except (tk.TclError, AttributeError, ValueError):
                            pass
            if callable(getattr(widget, '_refresh_glass', None)):
                glass_widgets.append(widget)

        # 刷新所有圆角玻璃卡片背景缓存（隐藏页会自动延迟到 <Map> 再绘）
        for widget in glass_widgets:
            try:
                widget._refresh_glass()
            except Exception:
                pass

        self._on_theme_applied(new_tokens)

    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        """子类可重绘 Canvas 或刷新 Treeview tag 颜色。"""
        return None

    def attach_tree_tooltip(
        self,
        tree: Any,
        *,
        row_detail_getter: Callable[[str], str] | None = None,
        delay_ms: int = 320,
    ) -> None:
        """为 Treeview 绑定轻量悬浮详情提示，鼠标悬停即看被省略列全文。"""
        tk = self.tk
        state: dict[str, Any] = {'after_id': None, 'win': None, 'row': None}

        def hide(_e: Any = None) -> None:
            aid = state.get('after_id')
            if aid is not None:
                try:
                    tree.after_cancel(aid)
                except (tk.TclError, ValueError):
                    pass
                state['after_id'] = None
            win = state.get('win')
            if win is not None:
                try:
                    if win.winfo_exists():
                        win.destroy()
                except tk.TclError:
                    pass
                state['win'] = None
            state['row'] = None

        def show(row_id: str, x_root: int, y_root: int) -> None:
            state['after_id'] = None
            if not tree.winfo_exists():
                return
            try:
                text = row_detail_getter(row_id) if row_detail_getter is not None else ''
                if not text:
                    vals = tree.item(row_id, 'values') or ()
                    text = ' | '.join(str(v) for v in vals if str(v).strip())
            except tk.TclError:
                return
            if not text:
                return
            hide()
            t = self.tokens
            tip = tk.Toplevel(tree)
            tip.wm_overrideredirect(True)
            try:
                tip.wm_geometry(f'+{int(x_root) + 14}+{int(y_root) + 16}')
            except tk.TclError:
                tip.destroy()
                return
            wrap = tk.Frame(
                tip,
                bg=t['SURFACE_ELEVATED'],
                highlightbackground=t['LINE_STRONG'],
                highlightthickness=1,
                padx=12,
                pady=7,
            )
            wrap.pack(fill='both', expand=True)
            tk.Label(
                wrap,
                text=text,
                bg=t['SURFACE_ELEVATED'],
                fg=t['INK'],
                font=(self.family, 8),
                justify='left',
                wraplength=440,
            ).pack(anchor='w')
            state['win'] = tip
            state['row'] = row_id

        def on_motion(event: Any) -> None:
            row_id = tree.identify_row(event.y)
            if not row_id:
                hide()
                return
            if row_id == state.get('row') and state.get('win') is not None:
                return
            hide()
            state['row'] = row_id
            state['after_id'] = tree.after(
                max(50, int(delay_ms)),
                lambda r=row_id, xr=event.x_root, yr=event.y_root: show(r, xr, yr),
            )

        tree.bind('<Motion>', on_motion, add='+')
        tree.bind('<Leave>', hide, add='+')
        tree.bind('<ButtonPress>', hide, add='+')
        tree.bind('<MouseWheel>', hide, add='+')
        tree.bind('<Destroy>', hide, add='+')

    def build_page_toolbox_menu_button(
        self,
        parent: Any,
        *,
        page_key: str,
        label: str | None = None,
        variant: str = 'outline_accent',
        padx: int = 10,
        pady: int = 3,
        size: int = 8,
    ) -> Any:
        """基于插件注册表生成当前页面的动态「🧰 工程工具箱 ▾」分类下拉菜单按钮。"""
        from ui.tool_plugin_registry import invoke_tool_plugin, invoke_tool_plugin_on_page, list_tool_plugins

        menu = self.tk.Menu(parent, tearoff=False)

        def _run_plugin(plugin_id: str) -> Any:
            wb = getattr(self.ctx, 'workbench', None)
            if wb is not None:
                return invoke_tool_plugin(wb, plugin_id)
            return invoke_tool_plugin_on_page(self, plugin_id)

        def _populate() -> None:
            menu.delete(0, 'end')
            plugins = list_tool_plugins(page=page_key)
            grouped: dict[str, list[Any]] = {}
            for sp in plugins:
                grouped.setdefault(sp.category, []).append(sp)
            for idx, (cat, items) in enumerate(grouped.items()):
                if idx > 0:
                    menu.add_separator()
                menu.add_command(label=f'── {cat} ──', state='disabled')
                for sp in items:
                    menu.add_command(label=f'  {sp.short_label}', command=lambda pid=sp.id: _run_plugin(pid))
            wb = getattr(self.ctx, 'workbench', None)
            if wb is not None and hasattr(wb, 'open_command_palette'):
                menu.add_separator()
                menu.add_command(label='🔍 全局快搜全部工程工具 (Ctrl+K)…', command=wb.open_command_palette)

        menu.configure(postcommand=_populate)

        def _popup() -> None:
            try:
                menu.tk_popup(btn.winfo_rootx(), btn.winfo_rooty() + btn.winfo_height())
            finally:
                menu.grab_release()

        btn = self.button(parent, label or '🧰 工程工具箱 ▾', _popup, variant=variant, padx=padx, pady=pady, size=size)
        btn._toolbox_menu = menu
        btn._populate_toolbox_menu = _populate
        return btn

    def open_similar_parts_dialog(
        self,
        query_obj: Any,
        *,
        default_library: str = '',
        library_dir: str | None = None,
    ) -> dict[str, Any] | None:
        """打开本地历史零件库相似件检索窗口（委派至 `ui.dialogs.common_dialogs`）。"""
        from ui.dialogs.common_dialogs import open_similar_parts_dialog

        return open_similar_parts_dialog(
            self,
            query_obj,
            default_library=default_library,
            library_dir=library_dir,
        )

    def open_batch_custom_properties_dialog(
        self,
        sources: list[str | Path] | str | Path,
        *,
        order_hint: str = '',
        offline_fixture: dict[str, Any] | str | Path | None = None,
    ) -> dict[str, Any]:
        """打开模型自定义属性只读巡检与安全隔离副本批量补齐工作台（委派至 `ui.dialogs.common_dialogs`）。"""
        from ui.dialogs.common_dialogs import open_batch_custom_properties_dialog

        return open_batch_custom_properties_dialog(
            self,
            sources,
            order_hint=order_hint,
            offline_fixture=offline_fixture,
        )
