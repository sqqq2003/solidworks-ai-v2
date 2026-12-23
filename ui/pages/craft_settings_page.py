# -*- coding: utf-8 -*-
"""本厂工艺参数配置中心页面（Apple macOS Pro × Liquid Glass 嵌入式工作台子页，顶层无 tkinter / PIL / COM 导入）。"""

from __future__ import annotations

import copy
import math
from pathlib import Path
from typing import Any

from ui.pages._common import StyledPageBase


_VDIE_CHOICES: tuple[str, ...] = (
    '自动推荐',
    'V6 (6mm)',
    'V8 (8mm)',
    'V10 (10mm)',
    'V12 (12mm)',
    'V16 (16mm)',
    'V20 (20mm)',
    'V25 (25mm)',
    'V32 (32mm)',
    'V40 (40mm)',
    'V50 (50mm)',
    'V63 (63mm)',
)

_TAB_SPECS: tuple[tuple[str, str], ...] = (
    ('bend', '折弯扣除与计算'),
    ('materials', '材料与导出'),
    ('nesting', '排料与费率'),
)


def _parse_vdie_choice(raw: str) -> float | None:
    txt = str(raw or '').strip().upper()
    if not txt or '自动' in txt:
        return None
    if txt.startswith('V'):
        txt = txt[1:]
    head = txt.split('(', 1)[0].replace('MM', '').strip()
    try:
        val = float(head)
        return val if (math.isfinite(val) and val > 0) else None
    except ValueError:
        return None


class CraftSettingsPage(StyledPageBase):
    """集中管理本厂折弯扣除规则、展开/校准计算、材料密度与排料费率偏好。"""

    def __init__(
        self,
        parent: Any,
        ctx: Any,
        tokens: dict[str, str],
        *,
        callbacks: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(parent, ctx, tokens, callbacks=callbacks)
        tk, ttk = self.tk, self.ttk

        self._cfg: dict[str, Any] = {}
        self._dirty: bool = False
        self._populating: bool = False
        self._active_tab: str = 'bend'
        self._last_calibrated_rule: dict[str, Any] | None = None
        self._last_non90_rule: dict[str, Any] | None = None
        self._last_ref_rule: dict[str, Any] | None = None
        self._seg_buttons: dict[str, Any] = {}
        self._tab_frames: dict[str, Any] = {}
        self._kpi_value_labels: list[Any] = []
        self._kpi_tone_key: str = 'INK'
        self._pill_badges: list[tuple[Any, Any, str]] = []
        self._rules_badge_tone: str = 'ok'
        self._rule_conv_tone: str = 'INK2'
        self._ref_note_tone: str = 'INK2'

        self._configure_craft_tree_style()

        self.frame.configure(padx=14, pady=0)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(2, weight=1)

        # ==== 0. 顶部吸顶 Apple 分段工作台栏 ====
        self._build_sticky_header()
        tk.Frame(self.frame, bg=self._c('LINE'), height=1).grid(row=1, column=0, sticky='ew')

        # ==== 1. 主体滚动视口（支持滚轮与 3 分段互斥展示） ====
        body_wrap = tk.Frame(self.frame, bg=self._c('BG'))
        body_wrap.grid(row=2, column=0, sticky='nsew')
        body_wrap.columnconfigure(0, weight=1)
        body_wrap.rowconfigure(0, weight=1)

        self.v_canvas = tk.Canvas(body_wrap, bg=self._c('BG'), highlightthickness=0, bd=0)
        self.v_canvas.grid(row=0, column=0, sticky='nsew')
        self._v_scroll = ttk.Scrollbar(body_wrap, orient='vertical', command=self.v_canvas.yview)
        self._v_scroll.grid(row=0, column=1, sticky='ns', pady=6)
        self.v_canvas.configure(yscrollcommand=self._v_scroll.set)

        self.inner = tk.Frame(self.v_canvas, bg=self._c('BG'), padx=0, pady=8)
        self._win_id = self.v_canvas.create_window((0, 0), window=self.inner, anchor='nw')
        self.v_canvas.bind('<Configure>', self._on_canvas_configure, add='+')
        self.inner.bind('<Configure>', self._update_scrollregion, add='+')

        # 3 个分段视图在 __init__ 一次性全部构建完成，确保任意测试无需切 tab 即可读写全部控件与变量
        self.tab_bend = tk.Frame(self.inner, bg=self._c('BG'))
        self.tab_materials = tk.Frame(self.inner, bg=self._c('BG'))
        self.tab_nesting = tk.Frame(self.inner, bg=self._c('BG'))
        self._tab_frames = {
            'bend': self.tab_bend,
            'materials': self.tab_materials,
            'nesting': self.tab_nesting,
        }

        self._build_bend_tab()
        self._build_materials_tab()
        self._build_nesting_tab()

        # ==== 2. 底部吸底极简反馈状态条 ====
        self._build_status_footer()

        # 绑定滚轮与脏态追踪
        self._bind_mousewheel_tree(self.inner)
        self.v_canvas.bind('<MouseWheel>', self._on_mousewheel, add='+')
        self.v_canvas.bind('<Button-4>', self._on_mousewheel, add='+')
        self.v_canvas.bind('<Button-5>', self._on_mousewheel, add='+')
        self._bind_dirty_traces()

        # 默认展示「折弯扣除与计算」分段
        self.switch_craft_tab('bend')

        # 加载磁盘工艺配置并刷新行业参考计算器
        self.reload_from_disk()
        self.run_reference_calc_from_ui()
        self._update_stock_summary()

    # ------------------------------------------------------------------
    # 主题与样式工具
    # ------------------------------------------------------------------
    def _t(self, key: str, fallback: str = 'SURFACE2') -> str:
        if key in self.tokens:
            return self.tokens[key]
        return self._c(fallback)

    def _pill_badge(
        self,
        parent: Any,
        text: str,
        *,
        tone: str = 'neutral',
        parent_bg_key: str = 'SURFACE',
        padx: int = 10,
        pady: int = 3,
        size: int = 8,
    ) -> tuple[Any, Any]:
        """构建 Apple 圆角状态胶囊徽章，返回 (capsule_frame, label) 以兼容 .cget('text') 契约。"""
        from ui.apple_ui import attach_glass_bg, is_dark_hex

        box = self.tk.Frame(parent, bg=self._c(parent_bg_key), padx=padx, pady=pady, highlightthickness=0, bd=0)
        tone_holder = [tone]
        attach_glass_bg(
            box,
            radius=11,
            fill_getter=lambda _th=tone_holder: self._badge_palette(_th[0])[0],
            border_getter=lambda _th=tone_holder: self._badge_palette(_th[0])[0],
            parent_bg_getter=lambda _pk=parent_bg_key: self._c(_pk),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        bg, fg = self._badge_palette(tone)
        lbl = self.tk.Label(box, text=text, bg=bg, fg=fg, font=(self.family, size, 'bold'))
        lbl._badge_tone = tone
        lbl._tone_holder = tone_holder
        lbl._pill_frame = box
        lbl._pill_parent_bg = parent_bg_key
        lbl.pack()
        lbl.lift()
        self._pill_badges.append((box, lbl, parent_bg_key))
        return box, lbl

    def _update_pill_badge(self, lbl: Any, text: str, tone: str) -> None:
        tone_holder = getattr(lbl, '_tone_holder', None)
        if isinstance(tone_holder, list) and tone_holder:
            tone_holder[0] = tone
        self.set_badge_tone(lbl, text, tone)
        box = getattr(lbl, '_pill_frame', None)
        if box is not None and callable(getattr(box, '_refresh_glass', None)):
            try:
                box._refresh_glass()
                lbl.lift()
            except Exception:
                pass

    def _configure_craft_tree_style(self) -> None:
        style = self.ttk.Style(self.frame)
        t = self.tokens
        style.configure(
            'Craft.Treeview',
            rowheight=32,
            background=t['SURFACE'],
            fieldbackground=t['SURFACE'],
            foreground=t['INK'],
            borderwidth=0,
            bordercolor=t['LINE'],
            lightcolor=t['LINE'],
            darkcolor=t['LINE'],
            relief='flat',
            font=(self.family, 9),
        )
        style.configure(
            'Craft.Treeview.Heading',
            font=(self.family, 9, 'bold'),
            background=t['SURFACE2'],
            foreground=t['INK2'],
            relief='flat',
            padding=(6, 7),
        )
        style.map(
            'Craft.Treeview',
            background=[('selected', t['ACCENT_SOFT'])],
            foreground=[('selected', t['INK'])],
        )
        style.map(
            'Craft.Treeview.Heading',
            background=[('active', t['SURFACE3'])],
            foreground=[('active', t['INK'])],
        )
        # 深浅色自适应 Apple 复选框（彻底消除深色模式下纯白黑叉串色）
        style.configure(
            'Craft.TCheckbutton',
            background=t['SURFACE'],
            foreground=t['INK2'],
            font=(self.family, 9),
            padding=(4, 2),
        )
        try:
            style.configure(
                'Craft.TCheckbutton',
                indicatorbackground=t['SURFACE2'],
                indicatorforeground=t['BTN_INK'],
                upperbordercolor=t['LINE_STRONG'],
                lowerbordercolor=t['LINE_STRONG'],
                focuscolor=t['SURFACE'],
            )
            style.map(
                'Craft.TCheckbutton',
                background=[('active', t['SURFACE'])],
                foreground=[('active', t['INK'])],
                indicatorbackground=[('selected', t['ACCENT']), ('active', t['SURFACE3'])],
                indicatorforeground=[('selected', t['BTN_INK'])],
                upperbordercolor=[('selected', t['ACCENT']), ('active', t['ACCENT'])],
                lowerbordercolor=[('selected', t['ACCENT']), ('active', t['ACCENT'])],
            )
        except Exception:
            style.map(
                'Craft.TCheckbutton',
                background=[('active', t['SURFACE'])],
                foreground=[('active', t['INK'])],
            )

    def _set_btn_state(self, btn: Any, state: str) -> None:
        """避免对 PillButton 重复写入相同 state 触发 Windows 原生 Button 重绘覆盖圆角层。"""
        try:
            if btn is not None and btn.winfo_exists() and str(btn.cget('state')) != str(state):
                btn.configure(state=state)
        except Exception:
            pass

    def _bind_auto_wrap(self, container: Any, label: Any, *, pad: int = 24, min_w: int = 160) -> None:
        def _sync(event: Any = None) -> None:
            w = int(getattr(event, 'width', 0) or 0)
            if w <= 1:
                try:
                    w = int(container.winfo_width() or 0)
                except Exception:
                    w = 0
            if w > min_w:
                try:
                    label.configure(wraplength=max(min_w, w - pad))
                except Exception:
                    pass

        container.bind('<Configure>', _sync, add='+')

    def _on_canvas_configure(self, event: Any) -> None:
        w = int(getattr(event, 'width', 0) or 0)
        if w > 1:
            self.v_canvas.itemconfigure(self._win_id, width=w)
        self._update_scrollregion()

    def _update_scrollregion(self, _event: Any = None) -> None:
        try:
            bbox = self.v_canvas.bbox('all')
            if bbox:
                self.v_canvas.configure(scrollregion=bbox)
        except Exception:
            pass

    def _on_mousewheel(self, event: Any) -> str:
        try:
            first, last = self.v_canvas.yview()
            if first <= 0.0 and last >= 1.0:
                return ''
        except Exception:
            return ''
        delta = getattr(event, 'delta', 0)
        direction = -1 if getattr(event, 'num', None) == 4 or delta > 0 else 1
        try:
            self.v_canvas.yview_scroll(direction * 3, 'units')
        except Exception:
            pass
        return 'break'

    def _bind_mousewheel_tree(self, root_widget: Any) -> None:
        tk, ttk = self.tk, self.ttk
        skip_types = (ttk.Treeview, ttk.Combobox, tk.Text, tk.Listbox)

        def _walk(w: Any) -> None:
            if isinstance(w, skip_types):
                return
            for ev in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
                try:
                    w.bind(ev, self._on_mousewheel, add='+')
                except Exception:
                    pass
            try:
                children = w.winfo_children()
            except Exception:
                return
            for child in children:
                _walk(child)

        _walk(root_widget)

    # ------------------------------------------------------------------
    # 0. 顶部吸顶 Apple 分段工作台栏
    # ------------------------------------------------------------------
    def _build_sticky_header(self) -> None:
        from ui.apple_ui import attach_glass_bg, is_dark_hex
        from ui.pill_button import PillButton

        tk = self.tk
        self.header_bar = tk.Frame(self.frame, bg=self._c('BG'), pady=8)
        self.header_bar.grid(row=0, column=0, sticky='ew')

        # 左侧：简洁标题 + Apple 分段胶囊选项卡
        left_group = tk.Frame(self.header_bar, bg=self._c('BG'))
        left_group.pack(side='left', fill='y')

        self.header_title = tk.Label(
            left_group,
            text='工艺与折弯系数中心',
            bg=self._c('BG'),
            fg=self._c('INK'),
            font=(self.family, 13, 'bold'),
        )
        self.header_title.pack(side='left', padx=(0, 14))

        self.seg_track = tk.Frame(left_group, bg=self._c('BG'), padx=4, pady=3, highlightthickness=0, bd=0)
        self.seg_track.pack(side='left')
        attach_glass_bg(
            self.seg_track,
            radius=13,
            fill_getter=lambda: self._t('NAV_TRACK', 'SURFACE2'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('BG'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        self._seg_inner = tk.Frame(self.seg_track, bg=self._t('NAV_TRACK', 'SURFACE2'))
        self._seg_inner.pack()

        for idx, (t_key, t_label) in enumerate(_TAB_SPECS):
            btn = PillButton(
                self._seg_inner,
                text=t_label,
                command=lambda k=t_key: self.switch_craft_tab(k),
                bg=self._t('NAV_TRACK', 'SURFACE2'),
                fg=self._t('NAV_INK', 'INK2'),
                activebackground=self._t('NAV_HOVER', 'SURFACE3'),
                activeforeground=self._t('NAV_INK', 'INK2'),
                disabledforeground=self._c('INK3'),
                relief='flat',
                bd=0,
                highlightthickness=0,
                padx=11,
                pady=4,
                cursor='hand2',
                font=(self.family, 9),
                takefocus=True,
                theme_getter=lambda k, _self=self: _self.tokens[k],
            )
            btn._sw_radius = 10
            btn._sw_quiet = True
            btn._sw_glass_style = 'flat'
            btn._inside = False

            def _bind_seg_hover(b: Any) -> None:
                def on_enter(_e: Any) -> None:
                    b._inside = True
                    if str(b.cget('state')) != 'disabled':
                        b.configure(bg=b._hover_bg)

                def on_leave(_e: Any) -> None:
                    b._inside = False
                    try:
                        if b.winfo_exists():
                            b.configure(bg=b._idle_bg)
                    except Exception:
                        pass

                b.bind('<Enter>', on_enter)
                b.bind('<Leave>', on_leave)

            _bind_seg_hover(btn)
            btn.pack(side='left', padx=(0, 0 if idx == len(_TAB_SPECS) - 1 else 2))
            self._seg_buttons[t_key] = btn

        # 右侧：状态徽章 + 恢复默认清透胶囊 + 主蓝 Liquid Glass 保存工艺配置
        right_group = tk.Frame(self.header_bar, bg=self._c('BG'))
        right_group.pack(side='right', fill='y')

        self.save_btn = self.button(
            right_group,
            '保存工艺配置',
            self.save_craft_config_from_ui,
            variant='primary',
            padx=14,
            pady=5,
            size=9,
        )
        self.save_btn.pack(side='right')
        self.quick_save_btn = self.save_btn

        self.reset_header_btn = self.button(
            right_group,
            '恢复默认',
            self.reset_defaults,
            variant='chip',
            padx=11,
            pady=5,
            size=9,
        )
        self.reset_header_btn.pack(side='right', padx=(0, 8))

        dirty_box, self.dirty_badge = self._pill_badge(
            right_group, '已同步', tone='ok', parent_bg_key='BG', padx=11, pady=5, size=8
        )
        dirty_box.pack(side='right', padx=(0, 8))

        self._refresh_segment_buttons()

    def _refresh_segment_buttons(self) -> None:
        nav_track = self._t('NAV_TRACK', 'SURFACE2')
        nav_active = self._t('NAV_ACTIVE', 'SURFACE')
        nav_hover = self._t('NAV_HOVER', 'SURFACE3')
        nav_ink = self._t('NAV_INK', 'INK2')
        nav_ink_active = self._t('NAV_INK_ACTIVE', 'ACCENT')
        line_c = self._c('LINE')

        if hasattr(self, '_seg_inner'):
            self._seg_inner.configure(bg=nav_track)

        for key, btn in self._seg_buttons.items():
            on = (key == self._active_tab)
            bg = nav_active if on else nav_track
            fg = nav_ink_active if on else nav_ink
            hover = nav_active if on else nav_hover
            border = line_c if on else nav_track
            btn._sw_glass_style = 'segment_active' if on else 'flat'
            btn._sw_border = border
            btn._idle_bg = bg
            btn._hover_bg = hover
            btn._pressed_bg = nav_active
            btn._sw_dirty = True
            btn.configure(
                bg=bg,
                fg=fg,
                activebackground=hover,
                activeforeground=fg,
                highlightbackground=border,
                font=(self.family, 9, 'bold' if on else 'normal'),
            )

    def switch_craft_tab(self, key: str) -> None:
        target = key if key in self._tab_frames else 'bend'
        self._active_tab = target
        for k, frm in self._tab_frames.items():
            if k == target:
                frm.pack(fill='x', expand=True)
            else:
                frm.pack_forget()
        self._refresh_segment_buttons()
        try:
            self.v_canvas.yview_moveto(0.0)
            self.frame.after_idle(self._update_scrollregion)
        except Exception:
            pass

    def _build_status_footer(self) -> None:
        tk = self.tk
        tk.Frame(self.frame, bg=self._c('LINE'), height=1).grid(row=3, column=0, sticky='ew')
        footer = tk.Frame(self.frame, bg=self._c('BG'), pady=6)
        footer.grid(row=4, column=0, sticky='ew')
        footer.columnconfigure(0, weight=1)

        self.status_var = tk.StringVar(value='就绪')
        self.status_label = tk.Label(
            footer,
            textvariable=self.status_var,
            bg=self._c('BG'),
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
        )
        self.status_label.grid(row=0, column=0, sticky='ew')
        self._bind_auto_wrap(footer, self.status_label, pad=16, min_w=320)

    # ------------------------------------------------------------------
    # 分段 ①：折弯扣除与计算
    # ------------------------------------------------------------------
    def _build_bend_tab(self) -> None:
        from ui.apple_ui import attach_glass_bg, is_dark_hex
        from ui.dialogs.sheet_bend_confirm_dialog import safe_reference_materials

        tk, ttk = self.tk, self.ttk
        v = self.tab_bend
        v.columnconfigure(0, weight=1)

        # ==== 主卡片 A：本厂折弯扣除表 + 实时光学 KPI + 2 行舒展编辑器 ====
        rules_card = self.card(v, padx=14, pady=10)
        rules_card.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        rules_card.columnconfigure(0, weight=1)

        # 表头栏
        rh = tk.Frame(rules_card, bg=self._c('SURFACE'))
        rh.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        self.label(rh, '本厂折弯扣除表', size=11, bold=True, color_key='INK').pack(side='left')
        self.label(
            rh,
            'SW 中心折弯线 · 每弯扣除 · 只读基底来自 factory_bend_rules.json，自定义保存在本地设置',
            size=8,
            color_key='INK3',
        ).pack(side='left', padx=(10, 0))
        rules_badge_box, self.rules_summary_badge = self._pill_badge(
            rh, '3 条已确认', tone='ok', parent_bg_key='SURFACE', padx=10, pady=2, size=8
        )
        rules_badge_box.pack(side='right')

        # 清爽的 rules_tree（rowheight=32，动态高度 3~5 行消除底部大块留白，零截断动态列宽）
        self._rules_tree_wrap = tk.Frame(rules_card, bg=self._c('SURFACE'))
        self._rules_tree_wrap.grid(row=1, column=0, sticky='ew')
        self._rules_tree_wrap.columnconfigure(0, weight=1)

        r_cols = ('id', 'thickness', 'radius', 'angle', 'deduction', 'equiv_k', 'bd_ratio', 'confirmed', 'source')
        self.rules_tree = ttk.Treeview(
            self._rules_tree_wrap,
            columns=r_cols,
            show='headings',
            height=3,
            selectmode='browse',
            style='Craft.Treeview',
        )
        self._rules_col_specs = (
            ('id', '规则 ID', 144, 'w'),
            ('thickness', '板厚 mm', 84, 'center'),
            ('radius', '内R mm', 78, 'center'),
            ('angle', '角度 °', 72, 'center'),
            ('deduction', '扣除 BD(mm)', 116, 'center'),
            ('equiv_k', '等效 K', 70, 'center'),
            ('bd_ratio', 'BD/T 倍数', 90, 'center'),
            ('confirmed', '状态', 66, 'center'),
            ('source', '来源说明', 102, 'w'),
        )
        for rk, rh_txt, rw, anc in self._rules_col_specs:
            self.rules_tree.heading(rk, text=rh_txt, anchor=anc)
            self.rules_tree.column(rk, width=rw, minwidth=(92 if rk == 'source' else rw), anchor=anc, stretch=(rk == 'source'))
        self.rules_tree.grid(row=0, column=0, sticky='ew')
        rs = ttk.Scrollbar(self._rules_tree_wrap, orient='vertical', command=self.rules_tree.yview)
        rs.grid(row=0, column=1, sticky='ns')
        self.rules_tree.configure(yscrollcommand=rs.set)
        self.rules_tree.bind('<<TreeviewSelect>>', self._on_rule_select)
        self._rules_tree_wrap.bind('<Configure>', self._resize_rules_tree_columns, add='+')
        self.attach_tree_tooltip(self.rules_tree)

        # 分割线
        tk.Frame(rules_card, bg=self._c('LINE'), height=1).grid(row=2, column=0, sticky='ew', pady=(7, 7))

        # 实时光学指标读数条（4 枚精致小 KPI 胶囊）
        kpi_strip = tk.Frame(rules_card, bg=self._c('SURFACE'))
        kpi_strip.grid(row=3, column=0, sticky='ew', pady=(0, 6))
        for col_i in range(4):
            kpi_strip.columnconfigure(col_i, weight=1, uniform='rule_kpi')

        self.kpi_k_var = tk.StringVar(value='—')
        self.kpi_ba_var = tk.StringVar(value='—')
        self.kpi_ratio_var = tk.StringVar(value='—')
        self.kpi_ossb_var = tk.StringVar(value='—')

        for col_i, (k_title, k_var) in enumerate((
            ('等效 K', self.kpi_k_var),
            ('折弯补偿 BA', self.kpi_ba_var),
            ('扣除倍数 BD/T', self.kpi_ratio_var),
            ('外侧回退 OSSB', self.kpi_ossb_var),
        )):
            pad_r = 0 if col_i == 3 else 8
            pill = tk.Frame(kpi_strip, bg=self._c('SURFACE'), padx=12, pady=6, highlightthickness=0, bd=0)
            pill.grid(row=0, column=col_i, sticky='ew', padx=(0, pad_r))
            attach_glass_bg(
                pill,
                radius=10,
                fill_getter=lambda: self._c('SURFACE2'),
                border_getter=lambda: self._c('LINE'),
                parent_bg_getter=lambda: self._c('SURFACE'),
                dark_getter=lambda: is_dark_hex(self._c('BG')),
                shadow=False,
                top_highlight=True,
                shadow_pad=0,
            )
            inner_pill = tk.Frame(pill, bg=self._c('SURFACE2'))
            inner_pill.pack(fill='x')
            tk.Label(
                inner_pill,
                text=k_title,
                bg=self._c('SURFACE2'),
                fg=self._c('INK2'),
                font=(self.family, 8),
                anchor='w',
            ).pack(side='left')
            val_lbl = tk.Label(
                inner_pill,
                textvariable=k_var,
                bg=self._c('SURFACE2'),
                fg=self._c('INK'),
                font=(self.mono_family, 10, 'bold'),
                anchor='e',
            )
            val_lbl.pack(side='right')
            self._kpi_value_labels.append(val_lbl)

        # 实时换算摘要 / 物理告警行（有效数值态隐藏以消除与 4 枚 KPI 重复，仅在引导/告警/报错时显示；rule_conv_var 始终实时更新）
        self.rule_conv_var = tk.StringVar(
            value='点击上方规则行载入编辑，或输入板厚、内R、角度与扣除 BD 实时换算等效 K / BA / BD÷T。'
        )
        self._conv_wrap = tk.Frame(rules_card, bg=self._c('SURFACE'))
        self._conv_wrap.grid(row=4, column=0, sticky='ew', pady=(0, 6))
        self._conv_wrap.columnconfigure(0, weight=1)
        self.rule_conv_label = self.label(
            self._conv_wrap,
            '',
            textvariable=self.rule_conv_var,
            size=8,
            color_key='INK2',
            anchor='w',
            justify='left',
        )
        self.rule_conv_label.grid(row=0, column=0, sticky='ew')
        self._bind_auto_wrap(self._conv_wrap, self.rule_conv_label, pad=8, min_w=320)

        # 编辑表单变量
        self.rule_id_var = tk.StringVar()
        self.rule_t_var = tk.StringVar()
        self.rule_r_var = tk.StringVar(value='1')
        self.rule_a_var = tk.StringVar(value='90')
        self.rule_bd_var = tk.StringVar()
        self.rule_k_helper_var = tk.StringVar()
        self.rule_confirmed_var = tk.BooleanVar(value=True)
        self.rule_source_var = tk.StringVar(value='工艺参数页自定义规则')

        # 第 1 行（核心几何）：板厚 / 内R / 角度 / 每弯扣除 BD + 右侧「由 K 反算 BD」小工具
        row1 = tk.Frame(rules_card, bg=self._c('SURFACE'))
        row1.grid(row=5, column=0, sticky='ew', pady=(0, 6))
        row1.columnconfigure(4, weight=1)

        for col_i, (lbl_txt, var, w) in enumerate((
            ('板厚 (mm)', self.rule_t_var, 10),
            ('内R (mm)', self.rule_r_var, 9),
            ('角度 (°)', self.rule_a_var, 9),
            ('每弯扣除 BD (mm)', self.rule_bd_var, 11),
        )):
            grp = tk.Frame(row1, bg=self._c('SURFACE'))
            grp.grid(row=0, column=col_i, sticky='sw', padx=(0, 12))
            self.label(grp, lbl_txt, size=8, color_key='INK2').pack(anchor='w', pady=(0, 2))
            self.numeric_entry(grp, var, width=w).pack(anchor='w')

        # 竖向分隔与右侧 K 反算小工具
        tk.Frame(row1, bg=self._c('LINE'), width=1).grid(row=0, column=5, sticky='ns', padx=(6, 12), pady=2)
        k_tool = tk.Frame(row1, bg=self._c('SURFACE'))
        k_tool.grid(row=0, column=6, sticky='se')
        self.label(k_tool, '由 K 反算 BD（填等效 K）', size=8, color_key='INK2').pack(anchor='w', pady=(0, 2))
        k_tool_row = tk.Frame(k_tool, bg=self._c('SURFACE'))
        k_tool_row.pack(anchor='w')
        self.numeric_entry(k_tool_row, self.rule_k_helper_var, width=7).pack(side='left', padx=(0, 6))
        self.button(
            k_tool_row,
            '由 K 反算 BD',
            self.fill_rule_bd_from_k,
            variant='chip',
            padx=10,
            pady=3,
            size=8,
        ).pack(side='left')

        for _v in (self.rule_t_var, self.rule_r_var, self.rule_a_var, self.rule_bd_var):
            _v.trace_add('write', self._update_rule_editor_preview)

        # 第 2 行（管理操作）：规则 ID / 来源说明 / 已工程确认 + 右侧删除选中 + 新增/更新规则
        row2 = tk.Frame(rules_card, bg=self._c('SURFACE'))
        row2.grid(row=6, column=0, sticky='ew', pady=(0, 7))
        row2.columnconfigure(1, weight=1)

        id_grp = tk.Frame(row2, bg=self._c('SURFACE'))
        id_grp.grid(row=0, column=0, sticky='sw', padx=(0, 12))
        self.label(id_grp, '规则 ID（留空自动生成）', size=8, color_key='INK2').pack(anchor='w', pady=(0, 2))
        ttk.Entry(id_grp, textvariable=self.rule_id_var, width=20).pack(anchor='w')

        src_grp = tk.Frame(row2, bg=self._c('SURFACE'))
        src_grp.grid(row=0, column=1, sticky='sew', padx=(0, 12))
        self.label(src_grp, '来源说明', size=8, color_key='INK2').pack(anchor='w', pady=(0, 2))
        ttk.Entry(src_grp, textvariable=self.rule_source_var).pack(fill='x')

        chk_wrap = tk.Frame(row2, bg=self._c('SURFACE'))
        chk_wrap.grid(row=0, column=2, sticky='s', padx=(0, 10), pady=(0, 2))
        ttk.Checkbutton(
            chk_wrap,
            text='已工程确认',
            variable=self.rule_confirmed_var,
            style='Craft.TCheckbutton',
        ).pack(side='left')

        act_wrap = tk.Frame(row2, bg=self._c('SURFACE'))
        act_wrap.grid(row=0, column=3, sticky='se', pady=(0, 1))
        self.button(
            act_wrap,
            '删除选中',
            self.delete_selected_rule,
            variant='chip',
            padx=11,
            pady=4,
            size=9,
        ).pack(side='left', padx=(0, 8))
        self.upsert_rule_btn = self.button(
            act_wrap,
            '新增 / 更新规则',
            self.upsert_rule_from_ui,
            variant='accent',
            padx=13,
            pady=4,
            size=9,
        )
        self.upsert_rule_btn.configure(font=(self.family, 9, 'bold'))
        self.upsert_rule_btn.pack(side='left')

        # 简洁工具行：按材料族一键填充行业参考待确认草稿
        tk.Frame(rules_card, bg=self._c('LINE'), height=1).grid(row=7, column=0, sticky='ew', pady=(0, 6))
        tool_row = tk.Frame(rules_card, bg=self._c('SURFACE'))
        tool_row.grid(row=8, column=0, sticky='ew')

        preset_mats = safe_reference_materials()
        self.preset_material_var = tk.StringVar(value=preset_mats[0])
        self.label(tool_row, '常用板厚参考草稿：', size=8, color_key='INK2').pack(side='left', padx=(0, 6))
        ttk.Combobox(
            tool_row,
            textvariable=self.preset_material_var,
            values=preset_mats,
            state='readonly',
            width=16,
        ).pack(side='left', padx=(0, 8))
        self.preset_draft_btn = self.button(
            tool_row,
            '按行业参考一键填充待确认草稿',
            self.load_reference_presets_as_drafts,
            variant='chip',
            padx=11,
            pady=3,
            size=8,
        )
        self.preset_draft_btn.pack(side='left')
        self.label(
            tool_row,
            '草稿强制「待确认」，绝不自动放行投产',
            size=8,
            color_key='INK3',
        ).pack(side='right')

        # ==== 底部双栏对称 Bento 卡片 B ====
        bento_row = tk.Frame(v, bg=self._c('BG'))
        bento_row.grid(row=1, column=0, sticky='ew')
        bento_row.columnconfigure(0, weight=1, uniform='bend_bento')
        bento_row.columnconfigure(1, weight=1, uniform='bend_bento')

        self._build_blank_calc_bento(bento_row)
        self._build_ref_and_non90_bento(bento_row)

    def _build_blank_calc_bento(self, parent: Any) -> None:
        tk, ttk = self.tk, self.ttk

        card = self.card(parent, padx=16, pady=12)
        card.grid(row=0, column=0, sticky='nsew', padx=(0, 6))
        card.columnconfigure(0, weight=1)

        # 变量初始化（100% 兼容现有契约）
        self.calc_t_var = tk.StringVar(value='2')
        self.calc_r_var = tk.StringVar(value='1')
        self.calc_angle_var = tk.StringVar(value='90')
        self.calc_legs_var = tk.StringVar(value='30, 120, 30')
        self.calc_bd_override_var = tk.StringVar(value='')
        self.calc_k_override_var = tk.StringVar(value='')
        self.calc_measured_flat_var = tk.StringVar(value='')
        self.calc_result_var = tk.StringVar(
            value='输入外尺寸各段边长（逗号分隔，如 U 型槽 30, 120, 30）点击「试算展开料长」，或填入实测展开总长反推每弯 BD。'
        )

        # 卡片头
        hdr = tk.Frame(card, bg=self._c('SURFACE'))
        hdr.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        self.label(hdr, '展开料长试算 & 实测反算校准', size=10, bold=True, color_key='INK').pack(side='left')
        b_box, _ = self._pill_badge(hdr, '严匹配本厂表', tone='neutral', parent_bg_key='SURFACE', padx=9, pady=2, size=8)
        b_box.pack(side='right')

        # 几何输入 3 等分
        geo_row = tk.Frame(card, bg=self._c('SURFACE'))
        geo_row.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        for i in range(3):
            geo_row.columnconfigure(i, weight=1, uniform='calc_geo')

        for col_i, (lbl_txt, var) in enumerate((
            ('板厚 (mm)', self.calc_t_var),
            ('内R (mm)', self.calc_r_var),
            ('折弯角 (°)', self.calc_angle_var),
        )):
            cell = tk.Frame(geo_row, bg=self._c('SURFACE'))
            cell.grid(row=0, column=col_i, sticky='ew', padx=(0, 0 if col_i == 2 else 8))
            self.label(cell, lbl_txt, size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
            self.numeric_entry(cell, var, width=8).pack(fill='x')

        # 外边长序列行
        legs_grp = tk.Frame(card, bg=self._c('SURFACE'))
        legs_grp.grid(row=2, column=0, sticky='ew', pady=(0, 8))
        self.label(legs_grp, '各段外边长序列 (mm，逗号分隔，如 30, 120, 30)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        ttk.Entry(legs_grp, textvariable=self.calc_legs_var).pack(fill='x')

        # 临时 BD / 临时 K + 试算按钮
        ov_row = tk.Frame(card, bg=self._c('SURFACE'))
        ov_row.grid(row=3, column=0, sticky='ew', pady=(0, 10))
        ov_row.columnconfigure(0, weight=1)
        ov_row.columnconfigure(1, weight=1)

        bd_grp = tk.Frame(ov_row, bg=self._c('SURFACE'))
        bd_grp.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.label(bd_grp, '临时 BD (mm)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        self.numeric_entry(bd_grp, self.calc_bd_override_var, width=7).pack(fill='x')

        k_grp = tk.Frame(ov_row, bg=self._c('SURFACE'))
        k_grp.grid(row=0, column=1, sticky='ew', padx=(0, 10))
        self.label(k_grp, '临时 K (二选一)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        self.numeric_entry(k_grp, self.calc_k_override_var, width=7).pack(fill='x')

        btn_wrap = tk.Frame(ov_row, bg=self._c('SURFACE'))
        btn_wrap.grid(row=0, column=2, sticky='se', pady=(0, 1))
        self.button(
            btn_wrap,
            '试算展开料长',
            self.run_blank_calc_from_ui,
            variant='accent',
            padx=12,
            pady=4,
            size=9,
        ).pack(side='left')

        # 分隔线 + 车间试折实测反算校准区
        tk.Frame(card, bg=self._c('LINE'), height=1).grid(row=4, column=0, sticky='ew', pady=(0, 9))
        self.label(card, '车间试折实测反算校准（由实测展开总长反推每弯 BD 与等效 K）', size=8, bold=True, color_key='INK2').grid(
            row=5, column=0, sticky='w', pady=(0, 5)
        )

        cal_row = tk.Frame(card, bg=self._c('SURFACE'))
        cal_row.grid(row=6, column=0, sticky='ew', pady=(0, 10))
        cal_row.columnconfigure(0, weight=1)

        meas_grp = tk.Frame(cal_row, bg=self._c('SURFACE'))
        meas_grp.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.label(meas_grp, '实测展开总长 (mm)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        self.numeric_entry(meas_grp, self.calc_measured_flat_var, width=9).pack(fill='x')

        cal_btns = tk.Frame(cal_row, bg=self._c('SURFACE'))
        cal_btns.grid(row=0, column=1, sticky='se', pady=(0, 1))
        self.button(
            cal_btns,
            '反推 BD / K',
            self.run_bend_calibration_from_ui,
            variant='outline_accent',
            padx=10,
            pady=4,
            size=8,
        ).pack(side='left', padx=(0, 6))
        self.apply_calib_btn = self.button(
            cal_btns,
            '回填为草稿规则',
            self.apply_calibrated_rule_to_editor,
            variant='chip',
            padx=10,
            pady=4,
            size=8,
        )
        self.apply_calib_btn.configure(state='disabled')
        self.apply_calib_btn.pack(side='left')

        # 清晰结果展示区
        res_box = tk.Frame(
            card,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=12,
            pady=10,
        )
        res_box.grid(row=7, column=0, sticky='nsew')
        card.rowconfigure(7, weight=1)
        res_box.columnconfigure(0, weight=1)
        self.calc_result_label = tk.Label(
            res_box,
            textvariable=self.calc_result_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK'),
            font=(self.family, 9),
            anchor='nw',
            justify='left',
            wraplength=340,
        )
        self.calc_result_label.grid(row=0, column=0, sticky='nsew')
        self._bind_auto_wrap(res_box, self.calc_result_label, pad=26, min_w=180)

    def _build_ref_and_non90_bento(self, parent: Any) -> None:
        from ui.dialogs.sheet_bend_confirm_dialog import safe_reference_materials

        tk, ttk = self.tk, self.ttk

        card = self.card(parent, padx=16, pady=12)
        card.grid(row=0, column=1, sticky='nsew', padx=(6, 0))
        card.columnconfigure(0, weight=1)

        # 卡片头
        hdr = tk.Frame(card, bg=self._c('SURFACE'))
        hdr.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        self.label(hdr, '行业 V 口参考 & 非 90° 角度换算', size=10, bold=True, color_key='INK').pack(side='left')
        ref_b_box, _ = self._pill_badge(hdr, '仅供参考 · 须试折', tone='warn', parent_bg_key='SURFACE', padx=9, pady=2, size=8)
        ref_b_box.pack(side='right')

        # ---- 上半区：行业下模 V 口参考计算器 ----
        mats = safe_reference_materials()
        self.ref_material_var = tk.StringVar(value=mats[0])
        self.ref_vdie_var = tk.StringVar(value=_VDIE_CHOICES[0])
        self.ref_t_var = tk.StringVar(value='2')
        self.ref_r_var = tk.StringVar(value='1')
        self.ref_vdie_out_var = tk.StringVar(value='—')
        self.ref_k_out_var = tk.StringVar(value='—')
        self.ref_bd_out_var = tk.StringVar(value='—')
        self.ref_note_var = tk.StringVar(value='选择材料、板厚与下模 V 口，实时查看工程参考区间。')

        ref_r1 = tk.Frame(card, bg=self._c('SURFACE'))
        ref_r1.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        ref_r1.columnconfigure(0, weight=3, uniform='ref_top')
        ref_r1.columnconfigure(1, weight=2, uniform='ref_top')

        m_grp = tk.Frame(ref_r1, bg=self._c('SURFACE'))
        m_grp.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.label(m_grp, '材料族', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        ref_mat_cb = ttk.Combobox(m_grp, textvariable=self.ref_material_var, values=mats, state='readonly')
        ref_mat_cb.pack(fill='x')

        v_grp = tk.Frame(ref_r1, bg=self._c('SURFACE'))
        v_grp.grid(row=0, column=1, sticky='ew')
        self.label(v_grp, '下模 V 口', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        ref_v_cb = ttk.Combobox(v_grp, textvariable=self.ref_vdie_var, values=_VDIE_CHOICES, state='readonly')
        ref_v_cb.pack(fill='x')

        ref_r2 = tk.Frame(card, bg=self._c('SURFACE'))
        ref_r2.grid(row=2, column=0, sticky='ew', pady=(0, 8))
        ref_r2.columnconfigure(0, weight=1)
        ref_r2.columnconfigure(1, weight=1)

        rt_grp = tk.Frame(ref_r2, bg=self._c('SURFACE'))
        rt_grp.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.label(rt_grp, '板厚 (mm)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        self.numeric_entry(rt_grp, self.ref_t_var, width=7).pack(fill='x')

        rr_grp = tk.Frame(ref_r2, bg=self._c('SURFACE'))
        rr_grp.grid(row=0, column=1, sticky='ew', padx=(0, 10))
        self.label(rr_grp, '内R (留空=自然R)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        self.numeric_entry(rr_grp, self.ref_r_var, width=7).pack(fill='x')

        ref_act = tk.Frame(ref_r2, bg=self._c('SURFACE'))
        ref_act.grid(row=0, column=2, sticky='se', pady=(0, 1))
        self.apply_ref_btn = self.button(
            ref_act,
            '填入草稿 ↑',
            self.apply_reference_rule_to_editor,
            variant='chip',
            padx=10,
            pady=4,
            size=8,
        )
        self.apply_ref_btn.pack(side='left')

        # 实时行业参考指标托盘
        ref_box = tk.Frame(
            card,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=10,
            pady=8,
        )
        ref_box.grid(row=3, column=0, sticky='ew', pady=(0, 10))
        ref_box.columnconfigure(0, weight=1)

        ref_metrics = tk.Frame(ref_box, bg=self._c('SURFACE2'))
        ref_metrics.grid(row=0, column=0, sticky='ew', pady=(0, 5))
        for i in range(3):
            ref_metrics.columnconfigure(i, weight=1, uniform='ref_m')

        for i, (m_title, m_var) in enumerate((
            ('推荐 V 口 / 自然R', self.ref_vdie_out_var),
            ('参考 K 区间', self.ref_k_out_var),
            ('参考 BD / BA (mm)', self.ref_bd_out_var),
        )):
            mc = tk.Frame(ref_metrics, bg=self._c('SURFACE2'))
            mc.grid(row=0, column=i, sticky='ew', padx=(0, 0 if i == 2 else 8))
            tk.Label(mc, text=m_title, bg=self._c('SURFACE2'), fg=self._c('INK3'), font=(self.family, 8), anchor='w').pack(anchor='w')
            tk.Label(mc, textvariable=m_var, bg=self._c('SURFACE2'), fg=self._c('INK'), font=(self.family, 9, 'bold'), anchor='w').pack(anchor='w', pady=(2, 0))

        self.ref_note_label = tk.Label(
            ref_box,
            textvariable=self.ref_note_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
            wraplength=340,
        )
        self.ref_note_label.grid(row=1, column=0, sticky='ew')
        self._bind_auto_wrap(ref_box, self.ref_note_label, pad=22, min_w=180)

        for _rv in (self.ref_material_var, self.ref_vdie_var, self.ref_t_var, self.ref_r_var):
            _rv.trace_add('write', lambda *_a: self.run_reference_calc_from_ui())

        # ---- 下半区：非 90° 角度参考换算 ----
        tk.Frame(card, bg=self._c('LINE'), height=1).grid(row=4, column=0, sticky='ew', pady=(0, 9))
        self.label(card, '非 90° 折弯角参考换算（由 90° 扣数反推 K 并换算任意角度）', size=8, bold=True, color_key='INK2').grid(
            row=5, column=0, sticky='w', pady=(0, 6)
        )

        self.angle_conv_90_bd_var = tk.StringVar(value='')
        self.angle_conv_target_var = tk.StringVar(value='120')
        self.angle_conv_result_var = tk.StringVar(
            value='按本厂 90° 实测 BD（留空自动查厂表）反推等效 K，换算任意非 90° 参考 BD / BA（仅作参考草稿）。'
        )

        ang_r1 = tk.Frame(card, bg=self._c('SURFACE'))
        ang_r1.grid(row=6, column=0, sticky='ew', pady=(0, 7))
        ang_r1.columnconfigure(0, weight=1)
        ang_r1.columnconfigure(1, weight=1)

        a90_grp = tk.Frame(ang_r1, bg=self._c('SURFACE'))
        a90_grp.grid(row=0, column=0, sticky='ew', padx=(0, 8))
        self.label(a90_grp, '90° 基准 BD (留空查厂表)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        self.numeric_entry(a90_grp, self.angle_conv_90_bd_var, width=8).pack(fill='x')

        atgt_grp = tk.Frame(ang_r1, bg=self._c('SURFACE'))
        atgt_grp.grid(row=0, column=1, sticky='ew', padx=(0, 10))
        self.label(atgt_grp, '目标折弯角 (°)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        self.numeric_entry(atgt_grp, self.angle_conv_target_var, width=7).pack(fill='x')

        ang_go = tk.Frame(ang_r1, bg=self._c('SURFACE'))
        ang_go.grid(row=0, column=2, sticky='se', pady=(0, 1))
        self.button(
            ang_go,
            '换算参考',
            self.run_non90_angle_conversion_from_ui,
            variant='accent',
            padx=11,
            pady=4,
            size=8,
        ).pack(side='left')

        # 快捷角度胶囊 + 一键填入草稿
        ang_r2 = tk.Frame(card, bg=self._c('SURFACE'))
        ang_r2.grid(row=7, column=0, sticky='ew', pady=(0, 8))
        for deg in ('30', '45', '60', '120', '135'):
            self.button(
                ang_r2,
                f'{deg}°',
                lambda d=deg: (self.angle_conv_target_var.set(d), self.run_non90_angle_conversion_from_ui()),
                variant='chip',
                padx=7,
                pady=2,
                size=8,
            ).pack(side='left', padx=(0, 4))
        self.apply_non90_btn = self.button(
            ang_r2,
            '填入草稿 ↑',
            self.apply_non90_rule_to_editor,
            variant='chip',
            padx=10,
            pady=2,
            size=8,
        )
        self.apply_non90_btn.configure(state='disabled')
        self.apply_non90_btn.pack(side='right')

        ang_res_box = tk.Frame(
            card,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=10,
            pady=8,
        )
        ang_res_box.grid(row=8, column=0, sticky='nsew')
        card.rowconfigure(8, weight=1)
        ang_res_box.columnconfigure(0, weight=1)
        self.angle_conv_label = tk.Label(
            ang_res_box,
            textvariable=self.angle_conv_result_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='nw',
            justify='left',
            wraplength=340,
        )
        self.angle_conv_label.grid(row=0, column=0, sticky='nsew')
        self._bind_auto_wrap(ang_res_box, self.angle_conv_label, pad=22, min_w=180)

    # ------------------------------------------------------------------
    # 分段 ②：材料与导出
    # ------------------------------------------------------------------
    def _build_materials_tab(self) -> None:
        tk, ttk = self.tk, self.ttk
        v = self.tab_materials
        v.columnconfigure(0, weight=1)

        bento = tk.Frame(v, bg=self._c('BG'))
        bento.grid(row=0, column=0, sticky='ew', pady=(0, 12))
        bento.columnconfigure(0, weight=1, uniform='mat_bento')
        bento.columnconfigure(1, weight=1, uniform='mat_bento')

        # 左卡：本厂常用材料与密度库
        mat_card = self.card(bento, padx=16, pady=12)
        mat_card.grid(row=0, column=0, sticky='nsew', padx=(0, 6))
        mat_card.columnconfigure(0, weight=1)

        mh = tk.Frame(mat_card, bg=self._c('SURFACE'))
        mh.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        self.label(mh, '材料密度库', size=11, bold=True, color_key='INK').pack(side='left')
        self.label(mh, '用于零件重量与套料成本测算', size=8, color_key='INK3').pack(side='right')

        self._mat_tree_wrap = tk.Frame(mat_card, bg=self._c('SURFACE'))
        self._mat_tree_wrap.grid(row=1, column=0, sticky='ew')
        self._mat_tree_wrap.columnconfigure(0, weight=1)
        self.materials_tree = ttk.Treeview(
            self._mat_tree_wrap,
            columns=('name', 'density', 'default'),
            show='headings',
            height=5,
            selectmode='browse',
            style='Craft.Treeview',
        )
        for mk, mh_txt, mw, anc in (
            ('name', '材料名称', 180, 'w'),
            ('density', '密度 (g/cm³)', 106, 'center'),
            ('default', '默认', 60, 'center'),
        ):
            self.materials_tree.heading(mk, text=mh_txt, anchor=anc)
            self.materials_tree.column(mk, width=mw, minwidth=mw, anchor=anc, stretch=(mk == 'name'))
        self.materials_tree.grid(row=0, column=0, sticky='ew')
        ms = ttk.Scrollbar(self._mat_tree_wrap, orient='vertical', command=self.materials_tree.yview)
        ms.grid(row=0, column=1, sticky='ns')
        self.materials_tree.configure(yscrollcommand=ms.set)
        self.materials_tree.bind('<<TreeviewSelect>>', self._on_material_select)
        self._mat_tree_wrap.bind('<Configure>', self._resize_materials_tree_columns, add='+')

        tk.Frame(mat_card, bg=self._c('LINE'), height=1).grid(row=2, column=0, sticky='ew', pady=(10, 10))

        self.mat_name_var = tk.StringVar()
        self.mat_density_var = tk.StringVar(value='7.85')
        self.mat_default_var = tk.BooleanVar(value=True)

        m_r1 = tk.Frame(mat_card, bg=self._c('SURFACE'))
        m_r1.grid(row=3, column=0, sticky='ew', pady=(0, 8))
        m_r1.columnconfigure(0, weight=3)
        m_r1.columnconfigure(1, weight=2)

        mn_grp = tk.Frame(m_r1, bg=self._c('SURFACE'))
        mn_grp.grid(row=0, column=0, sticky='ew', padx=(0, 10))
        self.label(mn_grp, '材料名称', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        ttk.Entry(mn_grp, textvariable=self.mat_name_var).pack(fill='x')

        md_grp = tk.Frame(m_r1, bg=self._c('SURFACE'))
        md_grp.grid(row=0, column=1, sticky='ew')
        self.label(md_grp, '密度 (g/cm³)', size=8, color_key='INK2').pack(anchor='w', pady=(0, 3))
        self.numeric_entry(md_grp, self.mat_density_var, width=9).pack(fill='x')

        m_r2 = tk.Frame(mat_card, bg=self._c('SURFACE'))
        m_r2.grid(row=4, column=0, sticky='ew')
        ttk.Checkbutton(m_r2, text='设为默认材料', variable=self.mat_default_var, style='Craft.TCheckbutton').pack(side='left')
        self.button(
            m_r2,
            '添加 / 更新材料',
            self.upsert_material_from_ui,
            variant='accent',
            padx=12,
            pady=4,
            size=9,
        ).pack(side='right')

        # 右卡：批量激光 DXF 与出图默认偏好
        exp_card = self.card(bento, padx=16, pady=12)
        exp_card.grid(row=0, column=1, sticky='nsew', padx=(6, 0))
        exp_card.columnconfigure(1, weight=1)

        eh = tk.Frame(exp_card, bg=self._c('SURFACE'))
        eh.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        self.label(eh, '批量导出与出图偏好', size=11, bold=True, color_key='INK').pack(side='left')
        self.label(eh, '自动同步至激光与五图管线', size=8, color_key='INK3').pack(side='right')

        self.group_by_thickness_var = tk.BooleanVar(value=True)
        self.export_bend_ref_var = tk.BooleanVar(value=True)
        self.filename_pattern_var = tk.StringVar(value='{thickness}T-{name}-x{qty}.dxf')
        self.bar_stock_var = tk.StringVar(value='6000')
        self.chutu_tpl_dir_var = tk.StringVar(value='')
        self.drawing_prefix_var = tk.StringVar(value='')
        self.tolerance_note_var = tk.StringVar(value='未注公差按 GB/T 1804-m（待工程确认）')

        chk_box = tk.Frame(exp_card, bg=self._c('SURFACE'))
        chk_box.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(0, 8))
        ttk.Checkbutton(
            chk_box,
            text='激光 DXF 按板厚建子文件夹 (2T / 3T / 4T)',
            variable=self.group_by_thickness_var,
            style='Craft.TCheckbutton',
        ).pack(anchor='w', pady=2)
        ttk.Checkbutton(
            chk_box,
            text='有折弯零件同时导出折弯参考 DXF',
            variable=self.export_bend_ref_var,
            style='Craft.TCheckbutton',
        ).pack(anchor='w', pady=2)

        tk.Frame(exp_card, bg=self._c('LINE'), height=1).grid(row=2, column=0, columnspan=2, sticky='ew', pady=(2, 10))

        form_rows: tuple[tuple[str, Any, bool, bool], ...] = (
            ('DXF 命名规则', self.filename_pattern_var, False, False),
            ('定尺型材 (mm)', self.bar_stock_var, True, False),
            ('Chutu 模板目录', self.chutu_tpl_dir_var, False, True),
            ('图号前缀', self.drawing_prefix_var, False, False),
            ('默认公差备注', self.tolerance_note_var, False, False),
        )
        for r_idx, (lbl_txt, var, is_num, has_browse) in enumerate(form_rows, start=3):
            self.label(exp_card, lbl_txt, size=9, color_key='INK2').grid(row=r_idx, column=0, sticky='w', pady=5, padx=(0, 10))
            if has_browse:
                dir_row = tk.Frame(exp_card, bg=self._c('SURFACE'))
                dir_row.grid(row=r_idx, column=1, sticky='ew', pady=5)
                dir_row.columnconfigure(0, weight=1)
                ttk.Entry(dir_row, textvariable=var).grid(row=0, column=0, sticky='ew', padx=(0, 6))
                self.button(dir_row, '浏览…', self._browse_chutu_template_dir, variant='chip', padx=9, pady=3, size=8).grid(row=0, column=1)
            elif is_num:
                self.numeric_entry(exp_card, var, width=12).grid(row=r_idx, column=1, sticky='w', pady=5)
            else:
                ttk.Entry(exp_card, textvariable=var).grid(row=r_idx, column=1, sticky='ew', pady=5)

        hint_lbl = self.label(
            exp_card,
            '占位符：{thickness} 板厚 · {name} 零件名（必含）· {qty} 数量',
            size=8,
            color_key='INK3',
            anchor='w',
            justify='left',
            wraplength=320,
        )
        hint_lbl.grid(row=8, column=0, columnspan=2, sticky='ew', pady=(6, 0))
        self._bind_auto_wrap(exp_card, hint_lbl, pad=36, min_w=180)

        # 底部横向卡片：团队配置共享与 JSON 备份
        share_card = self.card(v, padx=16, pady=12)
        share_card.grid(row=1, column=0, sticky='ew')
        share_row = tk.Frame(share_card, bg=self._c('SURFACE'))
        share_row.pack(fill='x')

        share_btns = tk.Frame(share_row, bg=self._c('SURFACE'))
        share_btns.pack(side='right', padx=(12, 0))
        self.button(
            share_btns,
            '导出工艺 JSON…',
            self.export_config_dialog,
            variant='chip',
            padx=12,
            pady=4,
            size=9,
        ).pack(side='left', padx=(0, 8))
        self.button(
            share_btns,
            '导入工艺 JSON…',
            self.import_config_dialog,
            variant='outline_accent',
            padx=12,
            pady=4,
            size=9,
        ).pack(side='left')

        share_txt = tk.Frame(share_row, bg=self._c('SURFACE'))
        share_txt.pack(side='left', fill='x', expand=True)
        self.label(share_txt, '配置共享与迁移', size=10, bold=True, color_key='INK').pack(anchor='w')
        share_desc_lbl = self.label(
            share_txt,
            '将当前折弯扣除规则、材料密度与导出偏好导出为独立 JSON 文件，便于在车间或团队电脑间一键复用。',
            size=8,
            color_key='INK3',
            anchor='w',
            justify='left',
            wraplength=360,
        )
        share_desc_lbl.pack(anchor='w', fill='x', pady=(2, 0))
        self._bind_auto_wrap(share_txt, share_desc_lbl, pad=8, min_w=180)

    # ------------------------------------------------------------------
    # 分段 ③：排料与费率
    # ------------------------------------------------------------------
    def _build_nesting_tab(self) -> None:
        tk = self.tk
        v = self.tab_nesting
        v.columnconfigure(0, weight=1)

        self.stock_w_var = tk.StringVar(value='1250')
        self.stock_l_var = tk.StringVar(value='2500')
        self.kerf_var = tk.StringVar(value='4')
        self.sheet_margin_var = tk.StringVar(value='10')
        self.mat_price_var = tk.StringVar(value='6.0')
        self.laser_price_var = tk.StringVar(value='2.0')
        self.pierce_price_var = tk.StringVar(value='0.15')
        self.bend_price_var = tk.StringVar(value='1.5')
        self.stock_summary_var = tk.StringVar(value='')

        bento = tk.Frame(v, bg=self._c('BG'))
        bento.grid(row=0, column=0, sticky='ew')
        bento.columnconfigure(0, weight=1, uniform='nest_bento')
        bento.columnconfigure(1, weight=1, uniform='nest_bento')

        # 左卡：标准整板套料规格
        nest_card = self.card(bento, padx=16, pady=14)
        nest_card.grid(row=0, column=0, sticky='nsew', padx=(0, 6))
        nest_card.columnconfigure(0, weight=1)

        self.label(nest_card, '整板套料几何规格', size=11, bold=True, color_key='INK').grid(row=0, column=0, sticky='w')
        self.label(
            nest_card,
            '用于整机激光下料套料排布与板材利用率测算（单位：mm）',
            size=8,
            color_key='INK3',
        ).grid(row=1, column=0, sticky='w', pady=(2, 12))

        n_grid = tk.Frame(nest_card, bg=self._c('SURFACE'))
        n_grid.grid(row=2, column=0, sticky='ew', pady=(0, 12))
        n_grid.columnconfigure(0, weight=1, uniform='ng')
        n_grid.columnconfigure(1, weight=1, uniform='ng')

        for idx, (lbl_txt, var) in enumerate((
            ('标准整板宽 (mm)', self.stock_w_var),
            ('标准整板长 (mm)', self.stock_l_var),
            ('激光割缝宽 (mm)', self.kerf_var),
            ('板材四周留边 (mm)', self.sheet_margin_var),
        )):
            r_i, c_i = divmod(idx, 2)
            cell = tk.Frame(n_grid, bg=self._c('SURFACE'))
            cell.grid(row=r_i, column=c_i, sticky='ew', padx=(0, 12 if c_i == 0 else 0), pady=(0, 10 if r_i == 0 else 0))
            self.label(cell, lbl_txt, size=9, color_key='INK2').pack(anchor='w', pady=(0, 4))
            self.numeric_entry(cell, var, width=14).pack(fill='x')

        sum_box = tk.Frame(
            nest_card,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=12,
            pady=9,
        )
        sum_box.grid(row=3, column=0, sticky='ew')
        sum_lbl = tk.Label(
            sum_box,
            textvariable=self.stock_summary_var,
            bg=self._c('SURFACE2'),
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
            wraplength=340,
        )
        sum_lbl.pack(fill='x')
        self._bind_auto_wrap(sum_box, sum_lbl, pad=24, min_w=180)

        for _sv in (self.stock_w_var, self.stock_l_var, self.kerf_var, self.sheet_margin_var):
            _sv.trace_add('write', lambda *_a: self._update_stock_summary())

        # 右卡：外协加工报价参考单价
        cost_card = self.card(bento, padx=16, pady=14)
        cost_card.grid(row=0, column=1, sticky='nsew', padx=(6, 0))
        cost_card.columnconfigure(0, weight=1)

        self.label(cost_card, '外协加工报价估算单价', size=11, bold=True, color_key='INK').grid(row=0, column=0, sticky='w')
        self.label(
            cost_card,
            '供 Excel 成本汇总页自动估算使用，请按本厂实际外协价微调',
            size=8,
            color_key='INK3',
        ).grid(row=1, column=0, sticky='w', pady=(2, 12))

        c_grid = tk.Frame(cost_card, bg=self._c('SURFACE'))
        c_grid.grid(row=2, column=0, sticky='ew', pady=(0, 12))
        c_grid.columnconfigure(0, weight=1, uniform='cg')
        c_grid.columnconfigure(1, weight=1, uniform='cg')

        for idx, (lbl_txt, var) in enumerate((
            ('默认材料单价 (元 / kg)', self.mat_price_var),
            ('默认激光切割 (元 / m)', self.laser_price_var),
            ('激光穿孔费 (元 / 孔)', self.pierce_price_var),
            ('折弯加工费 (元 / 刀)', self.bend_price_var),
        )):
            r_i, c_i = divmod(idx, 2)
            cell = tk.Frame(c_grid, bg=self._c('SURFACE'))
            cell.grid(row=r_i, column=c_i, sticky='ew', padx=(0, 12 if c_i == 0 else 0), pady=(0, 10 if r_i == 0 else 0))
            self.label(cell, lbl_txt, size=9, color_key='INK2').pack(anchor='w', pady=(0, 4))
            self.numeric_entry(cell, var, width=14).pack(fill='x')

        note_box = tk.Frame(
            cost_card,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=12,
            pady=9,
        )
        note_box.grid(row=3, column=0, sticky='ew')
        note_lbl = tk.Label(
            note_box,
            text='说明：上述单价仅作内部方案报价估算参考，修改后请点击顶部「保存工艺配置」同步生效。',
            bg=self._c('SURFACE2'),
            fg=self._c('INK2'),
            font=(self.family, 8),
            anchor='w',
            justify='left',
            wraplength=340,
        )
        note_lbl.pack(fill='x')
        self._bind_auto_wrap(note_box, note_lbl, pad=24, min_w=180)

    # ------------------------------------------------------------------
    # 动态列宽与辅助交互
    # ------------------------------------------------------------------
    def _resize_rules_tree_columns(self, event: Any = None) -> None:
        w = int(getattr(event, 'width', 0) or 0)
        if w <= 200:
            try:
                w = int(self._rules_tree_wrap.winfo_width() or 0)
            except Exception:
                return
        if w <= 200:
            return
        avail = max(822, w - 18)
        base_sum = sum(spec[2] for spec in self._rules_col_specs)
        extra = max(0, avail - base_sum)
        for rk, _title, min_w, _anc in self._rules_col_specs:
            # 全部多余宽度优先分配给「来源说明」，避免「规则 ID」浪费留白而来源被截断
            col_w = (min_w + extra) if rk == 'source' else min_w
            try:
                self.rules_tree.column(rk, width=col_w)
            except Exception:
                pass

    def _resize_materials_tree_columns(self, event: Any = None) -> None:
        w = int(getattr(event, 'width', 0) or 0)
        if w <= 160:
            try:
                w = int(self._mat_tree_wrap.winfo_width() or 0)
            except Exception:
                return
        if w <= 160:
            return
        avail = max(320, w - 20)
        name_w = max(140, avail - 106 - 60)
        try:
            self.materials_tree.column('name', width=name_w)
            self.materials_tree.column('density', width=106)
            self.materials_tree.column('default', width=60)
        except Exception:
            pass

    def _browse_chutu_template_dir(self) -> None:
        from tkinter import filedialog

        initial = self.chutu_tpl_dir_var.get().strip() or str(Path.home())
        chosen = filedialog.askdirectory(parent=self.frame, title='选择 Chutu 出图模板目录', initialdir=initial)
        if chosen:
            self.chutu_tpl_dir_var.set(chosen)

    def _update_stock_summary(self) -> None:
        if not hasattr(self, 'stock_summary_var'):
            return
        try:
            w = float(self.stock_w_var.get().strip())
            l_val = float(self.stock_l_var.get().strip())
            k = float(self.kerf_var.get().strip())
            m = float(self.sheet_margin_var.get().strip())
            if w <= 0 or l_val <= 0 or k < 0 or m < 0:
                raise ValueError
            area_m2 = (w * l_val) / 1_000_000.0
            net_w = max(0.0, w - 2.0 * m)
            net_l = max(0.0, l_val - 2.0 * m)
            self.stock_summary_var.set(
                f'整板面积：{area_m2:.3f} m² · 扣除留边后有效排料净区：{net_w:g} × {net_l:g} mm（割缝 {k:g} mm）'
            )
        except Exception:
            self.stock_summary_var.set('请输入大于 0 的整板长宽及非负割缝 / 留边数值。')

    def _bind_dirty_traces(self) -> None:
        def _mark_dirty(*_args: Any) -> None:
            if not self._populating:
                self._set_dirty(True)

        for var in (
            self.group_by_thickness_var,
            self.export_bend_ref_var,
            self.filename_pattern_var,
            self.bar_stock_var,
            self.chutu_tpl_dir_var,
            self.drawing_prefix_var,
            self.tolerance_note_var,
            self.stock_w_var,
            self.stock_l_var,
            self.kerf_var,
            self.sheet_margin_var,
            self.mat_price_var,
            self.laser_price_var,
            self.pierce_price_var,
            self.bend_price_var,
        ):
            var.trace_add('write', _mark_dirty)

    # ------------------------------------------------------------------
    # 主题刷新回调（确保浅色/深色双主题切换零串色）
    # ------------------------------------------------------------------
    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        self._configure_craft_tree_style()
        self.rules_tree.tag_configure('confirmed', foreground=tokens['OK'])
        self.rules_tree.tag_configure('pending', foreground=tokens['WARN'])
        self.apply_tree_stripes(self.rules_tree)
        self.apply_tree_stripes(self.materials_tree)
        self._refresh_segment_buttons()
        if hasattr(self, 'dirty_badge'):
            self._update_pill_badge(
                self.dirty_badge,
                '● 有未保存修改' if self._dirty else '已同步',
                'warn' if self._dirty else 'ok',
            )
        if hasattr(self, 'rules_summary_badge'):
            self._update_pill_badge(
                self.rules_summary_badge,
                str(self.rules_summary_badge.cget('text')),
                self._rules_badge_tone,
            )
        for box, lbl, _pk in self._pill_badges:
            try:
                tone = getattr(lbl, '_badge_tone', 'neutral')
                self.set_badge_tone(lbl, str(lbl.cget('text')), tone)
                if callable(getattr(box, '_refresh_glass', None)):
                    box._refresh_glass()
                lbl.lift()
            except Exception:
                pass
        if hasattr(self, 'rule_conv_label'):
            self.rule_conv_label.configure(fg=self._c(self._rule_conv_tone))
        if hasattr(self, 'ref_note_label'):
            self.ref_note_label.configure(fg=self._c(self._ref_note_tone))
        kpi_fg = self._c(self._kpi_tone_key)
        for lbl in self._kpi_value_labels:
            try:
                lbl.configure(fg=kpi_fg)
            except Exception:
                pass

    # ------------------------------------------------------------------
    # 状态与配置读写（100% 保持既有契约）
    # ------------------------------------------------------------------
    def _set_dirty(self, dirty: bool) -> None:
        self._dirty = bool(dirty)
        if hasattr(self, 'dirty_badge'):
            if self._dirty:
                self._update_pill_badge(self.dirty_badge, '● 有未保存修改', 'warn')
            else:
                self._update_pill_badge(self.dirty_badge, '已同步', 'ok')

    def _populate_ui_from_cfg(self, cfg: dict[str, Any]) -> None:
        from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters

        self._populating = True
        try:
            self._cfg = copy.deepcopy(cfg)
            self.rules_tree.delete(*self.rules_tree.get_children())
            confirmed_cnt = 0
            pending_cnt = 0
            for idx, row in enumerate(self._cfg.get('bend_rules') or ()):
                conf = bool(row.get('confirmed'))
                if conf:
                    confirmed_cnt += 1
                else:
                    pending_cnt += 1
                t_val = float(row.get('thickness_mm', 0))
                r_val = float(row.get('radius_mm', 1))
                a_val = float(row.get('angle_degrees', 90))
                bd_val = float(row.get('deduction_mm', 0))
                eq_k_str = '—'
                ratio_str = '—'
                try:
                    if t_val > 0:
                        conv = safe_convert_bend_parameters(
                            thickness_mm=t_val,
                            radius_mm=r_val,
                            angle_degrees=a_val,
                            bend_deduction_mm=bd_val,
                        )
                        eq_k_str = f"{conv['k_factor']:.3f}"
                        ratio_str = f"{conv['deduction_factor']:.2f}×t"
                except Exception:
                    pass
                self.rules_tree.insert(
                    '',
                    'end',
                    iid=str(idx),
                    values=(
                        row.get('id', ''),
                        f'{t_val:g}',
                        f'{r_val:g}',
                        f'{a_val:g}',
                        f'{bd_val:g}',
                        eq_k_str,
                        ratio_str,
                        '已确认' if conf else '待确认',
                        row.get('source', ''),
                    ),
                    tags=('confirmed' if conf else 'pending',),
                )
            self.rules_tree.tag_configure('confirmed', foreground=self._c('OK'))
            self.rules_tree.tag_configure('pending', foreground=self._c('WARN'))
            self.apply_tree_stripes(self.rules_tree)
            # 表格行数随规则条数自适应 3~5 行，默认 3 条时零空白且把首屏空间留给双栏 Bento
            rule_rows = len(self._cfg.get('bend_rules') or ())
            self.rules_tree.configure(height=min(max(rule_rows, 3), 5))

            if hasattr(self, 'rules_summary_badge'):
                if pending_cnt > 0:
                    self._rules_badge_tone = 'warn'
                    self._update_pill_badge(self.rules_summary_badge, f'{confirmed_cnt} 已确认 · {pending_cnt} 待确认', 'warn')
                else:
                    self._rules_badge_tone = 'ok'
                    self._update_pill_badge(self.rules_summary_badge, f'{confirmed_cnt} 条已确认', 'ok')

            self.materials_tree.delete(*self.materials_tree.get_children())
            for idx, mat in enumerate(self._cfg.get('materials') or ()):
                self.materials_tree.insert(
                    '',
                    'end',
                    iid=str(idx),
                    values=(
                        mat.get('name', ''),
                        f"{float(mat.get('density_g_cm3', 7.85)):g}",
                        '是' if mat.get('default') else '',
                    ),
                )
            self.apply_tree_stripes(self.materials_tree)

            prefs = self._cfg.get('export_prefs') or {}
            self.group_by_thickness_var.set(bool(prefs.get('group_by_thickness', True)))
            self.export_bend_ref_var.set(bool(prefs.get('export_bend_reference', True)))
            self.filename_pattern_var.set(str(prefs.get('filename_pattern', '{thickness}T-{name}-x{qty}.dxf')))
            self.bar_stock_var.set(f"{float(prefs.get('bar_stock_length_mm', 6000.0)):g}")
            self.chutu_tpl_dir_var.set(str(prefs.get('default_chutu_template_dir', '')))
            self.drawing_prefix_var.set(str(prefs.get('default_drawing_prefix', '')))
            self.tolerance_note_var.set(str(prefs.get('default_tolerance_note', '')))

            cr = self._cfg.get('cost_rates') or {}
            if hasattr(self, 'stock_w_var'):
                self.stock_w_var.set(f"{float(cr.get('stock_sheet_width_mm', 1250.0)):g}")
                self.stock_l_var.set(f"{float(cr.get('stock_sheet_length_mm', 2500.0)):g}")
                self.kerf_var.set(f"{float(cr.get('kerf_mm', 4.0)):g}")
                self.sheet_margin_var.set(f"{float(cr.get('sheet_margin_mm', 10.0)):g}")
                self.mat_price_var.set(f"{float(cr.get('default_material_rmb_per_kg', 6.0)):g}")
                self.laser_price_var.set(f"{float(cr.get('default_laser_rmb_per_meter', 2.0)):g}")
                self.pierce_price_var.set(f"{float(cr.get('pierce_rmb_each', 0.15)):g}")
                self.bend_price_var.set(f"{float(cr.get('bend_rmb_per_hit', 1.5)):g}")
        finally:
            self._populating = False
        self._update_stock_summary()

    def reload_from_disk(self) -> dict[str, Any]:
        from factory_craft_settings import load_craft_config

        cfg = load_craft_config()
        self._populate_ui_from_cfg(cfg)
        self._set_dirty(False)
        self.status_var.set(f"已加载本厂工艺参数（{len(cfg.get('bend_rules') or ())} 条折弯规则）。")
        return cfg

    # ------------------------------------------------------------------
    # 折弯规则编辑与实时换算
    # ------------------------------------------------------------------
    def _set_kpi_strip(self, k_txt: str, ba_txt: str, ratio_txt: str, ossb_txt: str, *, tone_key: str) -> None:
        self._kpi_tone_key = tone_key
        if hasattr(self, 'kpi_k_var'):
            self.kpi_k_var.set(k_txt)
            self.kpi_ba_var.set(ba_txt)
            self.kpi_ratio_var.set(ratio_txt)
            self.kpi_ossb_var.set(ossb_txt)
        fg = self._c(tone_key)
        for lbl in self._kpi_value_labels:
            try:
                lbl.configure(fg=fg)
            except Exception:
                pass

    def _update_rule_editor_preview(self, *_args: Any) -> None:
        if not hasattr(self, 'rule_conv_var') or not hasattr(self, 'rule_conv_label'):
            return
        t_raw = self.rule_t_var.get().strip()
        r_raw = self.rule_r_var.get().strip()
        a_raw = self.rule_a_var.get().strip()
        bd_raw = self.rule_bd_var.get().strip()
        if not (t_raw and r_raw and a_raw and bd_raw):
            self._set_kpi_strip('—', '—', '—', '—', tone_key='INK2')
            self._rule_conv_tone = 'INK2'
            self.rule_conv_var.set('点击上方规则行载入编辑，或输入板厚、内R、角度与扣除 BD 实时换算等效 K / BA / BD÷T。')
            self.rule_conv_label.configure(fg=self._c('INK2'))
            if hasattr(self, '_conv_wrap'):
                self._conv_wrap.grid()
            return
        try:
            from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters

            conv = safe_convert_bend_parameters(
                thickness_mm=float(t_raw),
                radius_mm=float(r_raw),
                angle_degrees=float(a_raw),
                bend_deduction_mm=float(bd_raw),
            )
            warns = list(conv.get('physical_warnings') or ())
            k_s = f"{conv['k_factor']:.3f}"
            ba_s = f"{conv['bend_allowance_mm']:.2f} mm"
            rat_s = f"{conv['deduction_factor']:.2f}×t"
            ossb_s = f"{conv['outside_setback_mm']:.2f} mm"
            if warns:
                self._set_kpi_strip(k_s, ba_s, rat_s, ossb_s, tone_key='DANGER')
                self._rule_conv_tone = 'DANGER'
                self.rule_conv_var.set(
                    f"⚠ 等效 K = {conv['k_factor']:.3f} · BA={conv['bend_allowance_mm']:.2f}mm · BD/T={conv['deduction_factor']:.2f}×t ｜ {warns[0]}"
                )
                self.rule_conv_label.configure(fg=self._c('DANGER'))
                if hasattr(self, '_conv_wrap'):
                    self._conv_wrap.grid()
            else:
                self._set_kpi_strip(k_s, ba_s, rat_s, ossb_s, tone_key='ACCENT')
                self._rule_conv_tone = 'OK'
                self.rule_conv_var.set(
                    f"实时换算：等效 K = {conv['k_factor']:.3f}  ·  折弯补偿 BA = {conv['bend_allowance_mm']:.2f} mm  ·  "
                    f"扣除倍数 = {conv['deduction_factor']:.2f}×t  ·  OSSB = {conv['outside_setback_mm']:.2f} mm"
                )
                self.rule_conv_label.configure(fg=self._c('OK'))
                # 有效态由上方 4 枚 KPI 胶囊直观呈现，收起重复绿字并释放垂直空间
                if hasattr(self, '_conv_wrap'):
                    self._conv_wrap.grid_remove()
        except Exception as exc:
            self._set_kpi_strip('—', '—', '—', '—', tone_key='WARN')
            self._rule_conv_tone = 'WARN'
            self.rule_conv_var.set(f'参数格式有误：{exc}')
            self.rule_conv_label.configure(fg=self._c('WARN'))
            if hasattr(self, '_conv_wrap'):
                self._conv_wrap.grid()

    def fill_rule_bd_from_k(self) -> float | None:
        """根据规则编辑器中的 (板厚, 内R, 角度) 与输入的 K 因子反算每弯扣除 BD 并回填。"""
        from tkinter import messagebox
        from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters

        try:
            t_val = float(self.rule_t_var.get().strip())
            r_val = float(self.rule_r_var.get().strip())
            a_val = float(self.rule_a_var.get().strip())
            k_val = float(self.rule_k_helper_var.get().strip())
            conv = safe_convert_bend_parameters(
                thickness_mm=t_val,
                radius_mm=r_val,
                angle_degrees=a_val,
                k_factor=k_val,
            )
        except Exception as exc:
            messagebox.showwarning('无法按 K 反算 BD', str(exc), parent=self.frame)
            return None
        bd_val = round(float(conv['bend_deduction_mm']), 3)
        self.rule_bd_var.set(f'{bd_val:g}')
        self.status_var.set(
            f"已按 K={k_val:g} 反算出每弯扣除 BD={bd_val:g} mm（BA={conv['bend_allowance_mm']:.2f} mm），核对后请点击「新增 / 更新规则」。"
        )
        return bd_val

    def load_reference_presets_as_drafts(
        self,
        *,
        material: str | None = None,
        thicknesses: tuple[float, ...] = (1.0, 1.2, 1.5, 2.0, 2.5, 3.0, 4.0, 5.0, 6.0, 8.0),
    ) -> list[dict[str, Any]]:
        """按行业参考生成常用板厚待确认草稿（强制 confirmed=False，跳过已有规格，绝不覆盖已确认厂表）。"""
        from factory_craft_settings import validate_craft_config
        from ui.dialogs.sheet_bend_confirm_dialog import safe_recommend_bend_parameters

        mat = str(material or (self.preset_material_var.get() if hasattr(self, 'preset_material_var') else '碳钢板 (Q235B)')).strip()
        try:
            from bend_reference_calc import list_reference_presets

            presets = list_reference_presets(material=mat, thicknesses=thicknesses, radius_mm=1.0, angle_degrees=90.0)
        except Exception:
            presets = [
                safe_recommend_bend_parameters(t, material=mat, radius_mm=1.0, angle_degrees=90.0)['suggested_rule']
                for t in thicknesses
            ]

        candidate = copy.deepcopy(self._cfg)
        existing = [dict(r) for r in (candidate.get('bend_rules') or ())]
        seen_ids = {str(r.get('id') or '') for r in existing}
        added: list[dict[str, Any]] = []
        base_mat = existing[0].get('material', '本厂固定工艺（材料牌号待确认）') if existing else '本厂固定工艺（材料牌号待确认）'
        base_proc = existing[0].get('process', '本厂-R1-90度-每弯扣除') if existing else '本厂-R1-90度-每弯扣除'

        for item in presets:
            rule_src = item.get('suggested_rule') if isinstance(item, dict) and 'suggested_rule' in item else item
            if not isinstance(rule_src, dict):
                continue
            t_v = float(rule_src['thickness_mm'])
            r_v = float(rule_src.get('radius_mm', 1.0))
            a_v = float(rule_src.get('angle_degrees', 90.0))
            bd_v = float(rule_src.get('deduction_mm', rule_src.get('bend_deduction_mm', 0.0)))
            already = any(
                math.isclose(float(r['thickness_mm']), t_v, rel_tol=0.0, abs_tol=1e-3)
                and math.isclose(float(r['radius_mm']), r_v, rel_tol=0.0, abs_tol=1e-3)
                and math.isclose(float(r['angle_degrees']), a_v, rel_tol=0.0, abs_tol=1e-3)
                for r in existing
            )
            if already:
                continue
            rid = str(rule_src.get('id') or f'draft-t{t_v:g}-r{r_v:g}-a{a_v:g}').strip()
            if rid in seen_ids:
                rid = f'{rid}-draft'
            seen_ids.add(rid)
            draft_rule = {
                'id': rid,
                'material': base_mat,
                'process': base_proc,
                'thickness_mm': t_v,
                'radius_mm': r_v,
                'angle_degrees': a_v,
                'deduction_mm': round(bd_v, 2),
                'direction': 'both',
                'position': 'centerline',
                'per_bend': True,
                'source': f'行业参考草稿 ({mat}，待车间试折确认)',
                'confirmed': False,
            }
            existing.append(draft_rule)
            added.append(draft_rule)

        if added:
            candidate['bend_rules'] = existing
            validated = validate_craft_config(candidate)
            self._populate_ui_from_cfg(validated)
            self._set_dirty(True)
            self.status_var.set(
                f'已填充 {len(added)} 条 {mat} 行业参考草稿（均为「待确认」状态，绝不自动放行；请试折核对并勾选「已工程确认」后保存）。'
            )
        else:
            self.status_var.set('常用板厚规格均已存在于当前扣除表中，未新增重复草稿。')
        return added

    def _on_rule_select(self, _event: Any = None) -> None:
        sel = self.rules_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        rules = self._cfg.get('bend_rules') or ()
        if not (0 <= idx < len(rules)):
            return
        r = rules[idx]
        self.rule_id_var.set(str(r.get('id', '')))
        self.rule_t_var.set(f"{float(r.get('thickness_mm', 0)):g}")
        self.rule_r_var.set(f"{float(r.get('radius_mm', 1)):g}")
        self.rule_a_var.set(f"{float(r.get('angle_degrees', 90)):g}")
        self.rule_bd_var.set(f"{float(r.get('deduction_mm', 0)):g}")
        self.rule_confirmed_var.set(bool(r.get('confirmed', True)))
        self.rule_source_var.set(str(r.get('source', '')))

    def _on_material_select(self, _event: Any = None) -> None:
        sel = self.materials_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        mats = self._cfg.get('materials') or ()
        if not (0 <= idx < len(mats)):
            return
        m = mats[idx]
        self.mat_name_var.set(str(m.get('name', '')))
        self.mat_density_var.set(f"{float(m.get('density_g_cm3', 7.85)):g}")
        self.mat_default_var.set(bool(m.get('default', False)))

    def upsert_bend_rule(
        self,
        *,
        rule_id: str,
        thickness_mm: float | str,
        radius_mm: float | str = 1.0,
        angle_degrees: float | str = 90.0,
        deduction_mm: float | str,
        confirmed: bool = True,
        source: str = '工艺参数页自定义规则',
    ) -> dict[str, Any]:
        from factory_craft_settings import validate_craft_config

        rid = str(rule_id or '').strip()
        if not rid:
            t_num = float(thickness_mm)
            r_num = float(radius_mm)
            a_num = float(angle_degrees)
            rid = f'factory-t{t_num:g}-r{r_num:g}-a{a_num:g}'
        new_rule = {
            'id': rid,
            'material': '本厂固定工艺（材料牌号待确认）',
            'process': '本厂-R1-90度-每弯扣除',
            'thickness_mm': float(thickness_mm),
            'radius_mm': float(radius_mm),
            'angle_degrees': float(angle_degrees),
            'deduction_mm': float(deduction_mm),
            'direction': 'both',
            'position': 'centerline',
            'per_bend': True,
            'source': str(source or '').strip() or '工艺参数页自定义规则',
            'confirmed': bool(confirmed),
        }
        candidate = copy.deepcopy(self._cfg)
        rules = [dict(r) for r in (candidate.get('bend_rules') or ())]
        replaced = False
        for i, existing in enumerate(rules):
            if existing.get('id') == rid:
                rules[i] = new_rule
                replaced = True
                break
        if not replaced:
            rules.append(new_rule)
        candidate['bend_rules'] = rules
        validated = validate_craft_config(candidate)
        self._populate_ui_from_cfg(validated)
        self._set_dirty(True)
        self.status_var.set(f'已更新折弯规则 {rid}（请点击右上角「保存工艺配置」写入本地设置）。')
        return new_rule

    def upsert_rule_from_ui(self) -> None:
        from tkinter import messagebox

        try:
            self.upsert_bend_rule(
                rule_id=self.rule_id_var.get(),
                thickness_mm=self.rule_t_var.get(),
                radius_mm=self.rule_r_var.get(),
                angle_degrees=self.rule_a_var.get(),
                deduction_mm=self.rule_bd_var.get(),
                confirmed=bool(self.rule_confirmed_var.get()),
                source=self.rule_source_var.get(),
            )
        except Exception as exc:
            messagebox.showwarning('规则参数无效', str(exc), parent=self.frame)

    def delete_selected_rule(self) -> None:
        from tkinter import messagebox

        sel = self.rules_tree.selection()
        if not sel:
            messagebox.showinfo('未选中规则', '请先在折弯扣除表中选中一条规则。', parent=self.frame)
            return
        idx = int(sel[0])
        rules = list(self._cfg.get('bend_rules') or ())
        if not (0 <= idx < len(rules)):
            return
        removed = rules.pop(idx)
        self._cfg['bend_rules'] = rules
        self._populate_ui_from_cfg(self._cfg)
        self._set_dirty(True)
        self.status_var.set(f"已从草稿移除规则 {removed.get('id')}（请点击「保存工艺配置」生效）。")

    def upsert_material_from_ui(self) -> None:
        from tkinter import messagebox
        from factory_craft_settings import validate_craft_config

        name = self.mat_name_var.get().strip()
        if not name:
            messagebox.showwarning('材料名称为空', '请输入材料名称。', parent=self.frame)
            return
        try:
            dens = float(self.mat_density_var.get().strip())
        except ValueError:
            messagebox.showwarning('密度无效', '密度必须是大于 0 的数字 (g/cm³)。', parent=self.frame)
            return
        is_def = bool(self.mat_default_var.get())
        candidate = copy.deepcopy(self._cfg)
        mats = [dict(m) for m in (candidate.get('materials') or ())]
        if is_def:
            for m in mats:
                m['default'] = False
        hit = next((m for m in mats if m.get('name') == name), None)
        if hit is not None:
            hit['density_g_cm3'] = dens
            hit['default'] = is_def
        else:
            mats.append({'name': name, 'density_g_cm3': dens, 'default': is_def})
        candidate['materials'] = mats
        try:
            validated = validate_craft_config(candidate)
        except Exception as exc:
            messagebox.showwarning('材料配置无效', str(exc), parent=self.frame)
            return
        self._populate_ui_from_cfg(validated)
        self._set_dirty(True)
        self.status_var.set(f'已暂存材料 {name}（{dens:g} g/cm³），请点击「保存工艺配置」写入本地设置。')

    def save_current_config(self) -> dict[str, Any]:
        from factory_craft_settings import save_craft_config

        candidate = copy.deepcopy(self._cfg)
        candidate['export_prefs'] = {
            'group_by_thickness': bool(self.group_by_thickness_var.get()),
            'export_bend_reference': bool(self.export_bend_ref_var.get()),
            'filename_pattern': self.filename_pattern_var.get().strip(),
            'bar_stock_length_mm': float(self.bar_stock_var.get().strip()),
            'default_chutu_template_dir': self.chutu_tpl_dir_var.get().strip(),
            'default_drawing_prefix': self.drawing_prefix_var.get().strip(),
            'default_tolerance_note': self.tolerance_note_var.get().strip(),
        }
        cur_cr = dict(candidate.get('cost_rates') or {})
        cur_cr.update({
            'stock_sheet_width_mm': float(self.stock_w_var.get().strip()),
            'stock_sheet_length_mm': float(self.stock_l_var.get().strip()),
            'kerf_mm': float(self.kerf_var.get().strip()),
            'sheet_margin_mm': float(self.sheet_margin_var.get().strip()),
            'default_material_rmb_per_kg': float(self.mat_price_var.get().strip()),
            'default_laser_rmb_per_meter': float(self.laser_price_var.get().strip()),
            'pierce_rmb_each': float(self.pierce_price_var.get().strip()),
            'bend_rmb_per_hit': float(self.bend_price_var.get().strip()),
        })
        candidate['cost_rates'] = cur_cr
        saved = save_craft_config(candidate)
        self._populate_ui_from_cfg(saved)
        self._set_dirty(False)
        if hasattr(self.ctx, 'notify_craft_updated'):
            self.ctx.notify_craft_updated()
        self.status_var.set(f"已保存本厂工艺配置（{len(saved.get('bend_rules') or ())} 条折弯规则，已同步至各业务工作台）。")
        self._journal('craft_settings_saved', rules=len(saved.get('bend_rules') or ()))
        return saved

    def save_craft_config_from_ui(self) -> None:
        from tkinter import messagebox

        try:
            self.save_current_config()
        except Exception as exc:
            messagebox.showwarning('保存失败', str(exc), parent=self.frame)

    def reset_to_defaults(self) -> dict[str, Any]:
        from factory_craft_settings import reset_craft_config

        clean = reset_craft_config()
        self._populate_ui_from_cfg(clean)
        self._set_dirty(False)
        if hasattr(self.ctx, 'notify_craft_updated'):
            self.ctx.notify_craft_updated()
        self.status_var.set('已恢复出厂默认工艺参数（2 / 3 / 4 mm -> 3.3 / 5.0 / 6.8 mm）。')
        return clean

    def reset_defaults(self) -> None:
        from tkinter import messagebox

        if messagebox.askyesno('恢复默认工艺', '确认清除自定义覆盖，恢复出厂默认工艺参数吗？', parent=self.frame):
            self.reset_to_defaults()

    def export_config_dialog(self) -> None:
        from tkinter import filedialog, messagebox
        from factory_craft_settings import export_craft_config_file

        chosen = filedialog.asksaveasfilename(
            parent=self.frame,
            title='导出工艺参数 JSON',
            defaultextension='.json',
            initialfile='factory_craft_settings.json',
            filetypes=[('JSON 文件', '*.json')],
        )
        if not chosen:
            return
        try:
            saved = self.save_current_config()
            out = export_craft_config_file(chosen, saved)
            self.status_var.set(f'已导出工艺配置：{out}')
        except Exception as exc:
            messagebox.showerror('导出失败', str(exc), parent=self.frame)

    def import_config_dialog(self) -> None:
        from tkinter import filedialog, messagebox
        from factory_craft_settings import import_craft_config_file

        chosen = filedialog.askopenfilename(
            parent=self.frame,
            title='导入工艺参数 JSON',
            filetypes=[('JSON 文件', '*.json')],
        )
        if not chosen:
            return
        try:
            imported = import_craft_config_file(chosen)
            self._populate_ui_from_cfg(imported)
            self._set_dirty(False)
            if hasattr(self.ctx, 'notify_craft_updated'):
                self.ctx.notify_craft_updated()
            self.status_var.set(f'已导入并应用工艺配置：{Path(chosen).name}')
        except Exception as exc:
            messagebox.showerror('导入失败', str(exc), parent=self.frame)

    # ------------------------------------------------------------------
    # 行业 V 口参考计算器（强制 confirmed=False）
    # ------------------------------------------------------------------
    def run_reference_calc_from_ui(self) -> dict[str, Any] | None:
        """调用 bend_reference_calc.recommend_bend_parameters 实时展示参考 V 口、K 区间与参考 BD/BA。"""
        if not hasattr(self, 'ref_t_var'):
            return None
        t_raw = self.ref_t_var.get().strip()
        r_raw = self.ref_r_var.get().strip()
        mat = self.ref_material_var.get().strip() or '碳钢板 (Q235B)'
        vdie_mm = _parse_vdie_choice(self.ref_vdie_var.get())

        if not t_raw:
            self._last_ref_rule = None
            self.ref_vdie_out_var.set('—')
            self.ref_k_out_var.set('—')
            self.ref_bd_out_var.set('—')
            self._ref_note_tone = 'INK2'
            self.ref_note_var.set('请输入板厚 (mm) 以计算行业参考参数。')
            if hasattr(self, 'ref_note_label'):
                self.ref_note_label.configure(fg=self._c('INK2'))
            if hasattr(self, 'apply_ref_btn'):
                self._set_btn_state(self.apply_ref_btn, 'disabled')
            return None

        try:
            t_mm = float(t_raw)
            r_mm = float(r_raw) if r_raw else None
            try:
                from bend_reference_calc import recommend_bend_parameters

                rec = recommend_bend_parameters(
                    t_mm,
                    material=mat,
                    radius_mm=r_mm,
                    angle_degrees=90.0,
                    v_die_mm=vdie_mm,
                )
            except Exception:
                from ui.dialogs.sheet_bend_confirm_dialog import safe_recommend_bend_parameters

                rec = safe_recommend_bend_parameters(
                    t_mm,
                    material=mat,
                    radius_mm=r_mm,
                    angle_degrees=90.0,
                    v_die_mm=vdie_mm,
                )
        except Exception as exc:
            self._last_ref_rule = None
            self.ref_vdie_out_var.set('—')
            self.ref_k_out_var.set('—')
            self.ref_bd_out_var.set('—')
            self._ref_note_tone = 'WARN'
            self.ref_note_var.set(f'参考计算失败：{exc}')
            if hasattr(self, 'ref_note_label'):
                self.ref_note_label.configure(fg=self._c('WARN'))
            if hasattr(self, 'apply_ref_btn'):
                self._set_btn_state(self.apply_ref_btn, 'disabled')
            return None

        rule = dict(rec.get('suggested_rule') or {})
        rule['confirmed'] = False
        self._last_ref_rule = rule

        rec_v = float(rec.get('recommended_v_die_mm', rec.get('v_die_mm', 0.0)))
        used_v = float(rec.get('v_die_mm', rec_v))
        nat_r = float(rec.get('natural_radius_mm', rec.get('radius_mm', 1.0)))
        v_txt = f'V{used_v:g} · R{nat_r:g}' if vdie_mm is not None else f'V{rec_v:g} · R{nat_r:g}'
        self.ref_vdie_out_var.set(v_txt)
        self.ref_k_out_var.set(f"{float(rec['k_min']):.2f}~{float(rec['k_max']):.2f}")
        self.ref_bd_out_var.set(f"{float(rec['bend_deduction_mm']):.2f} / {float(rec['bend_allowance_mm']):.2f}")

        warns = list(rec.get('warnings') or ())
        if warns:
            self._ref_note_tone = 'WARN'
            self.ref_note_var.set(f"⚠ {warns[0]}（典型 K={float(rec['k_typical']):.2f}）")
            if hasattr(self, 'ref_note_label'):
                self.ref_note_label.configure(fg=self._c('WARN'))
        else:
            self._ref_note_tone = 'INK2'
            self.ref_note_var.set(
                f"典型 K={float(rec['k_typical']):.2f} · R/t={float(rec.get('r_over_t', 0)):.2f} · 扣除 {float(rec.get('deduction_factor', 0)):.2f}×t · 仅作行业手册参考，须结合本厂模具试折确认。"
            )
            if hasattr(self, 'ref_note_label'):
                self.ref_note_label.configure(fg=self._c('INK2'))

        if hasattr(self, 'apply_ref_btn'):
            self._set_btn_state(self.apply_ref_btn, 'normal')
        return rec

    def apply_reference_rule_to_editor(self) -> bool:
        """将行业 V 口参考计算结果填入上方规则编辑器（强制 confirmed=False）。"""
        rule = self._last_ref_rule
        if not isinstance(rule, dict):
            return False
        self.rule_id_var.set(str(rule.get('id', '')))
        self.rule_t_var.set(f"{float(rule['thickness_mm']):g}")
        self.rule_r_var.set(f"{float(rule['radius_mm']):g}")
        self.rule_a_var.set(f"{float(rule['angle_degrees']):g}")
        self.rule_bd_var.set(f"{float(rule['deduction_mm']):g}")
        self.rule_confirmed_var.set(False)
        self.rule_source_var.set(str(rule.get('source', '行业 V 口参考草稿（待试折确认）')))
        try:
            self.v_canvas.yview_moveto(0.0)
        except Exception:
            pass
        self.status_var.set(
            f"已将行业 V 口参考草稿 ({float(rule['thickness_mm']):g}mm / R{float(rule['radius_mm']):g} / BD={float(rule['deduction_mm']):g}) 填入编辑器（强制未确认，核对试折后再确认保存）。"
        )
        return True

    # ------------------------------------------------------------------
    # 展开料长试算 / 实测反算校准 / 非 90° 角度换算
    # ------------------------------------------------------------------
    def run_blank_calc_from_ui(self) -> dict[str, Any] | None:
        from sheet_blank_calculator import calculate_multibend_flat_length

        try:
            t_mm = float(self.calc_t_var.get().strip())
            r_mm = float(self.calc_r_var.get().strip())
            ang_deg = float(self.calc_angle_var.get().strip())
            legs_txt = self.calc_legs_var.get().strip()
            bd_raw = self.calc_bd_override_var.get().strip()
            k_raw = self.calc_k_override_var.get().strip() if hasattr(self, 'calc_k_override_var') else ''
            if bd_raw and k_raw:
                raise ValueError('「临时BD」与「临时K」互斥，请仅填其一。')
            exp_bd = float(bd_raw) if bd_raw else None
            exp_k = float(k_raw) if k_raw else None
            res = calculate_multibend_flat_length(
                t_mm,
                legs_txt,
                default_radius_mm=r_mm,
                default_angle_degrees=ang_deg,
                explicit_deduction_mm=exp_bd,
                explicit_k_factor=exp_k,
                craft_config=self._cfg or None,
            )
        except Exception as exc:
            self.calc_result_var.set(f'试算失败：{exc}')
            return None

        if res['status'] == 'pending_confirmation':
            miss = res['missing_bends'][0]
            self.calc_result_var.set(
                f"⚠ 待确认：{miss['reason']} · 请在「临时BD」或「临时K」填入试折参数，或在下方输入车间实测料长反推校准。"
            )
            return res

        b0 = res['bends'][0]
        note = '（本厂已确认规则）' if res['status'] == 'ready' else '（含待确认/临时扣数，仅作估算参考）'
        self.calc_result_var.set(
            f"展开下料总长：{res['flat_length_mm']:.2f} mm {note} · 共 {res['bend_count']} 道折弯 · "
            f"单弯 BD={b0['deduction_mm']:g} mm / BA={b0['bend_allowance_mm']:.2f} mm / 等效 K={b0['derived_k_factor']:.3f}\n"
            f"核对算式：{res['formula_text']}"
        )
        return res

    def run_non90_angle_conversion_from_ui(self) -> dict[str, Any] | None:
        """由 90° 实测 BD 换算任意非 90° 折弯角参考 BD/BA（明确标注参考值，不自动确认）。"""
        from factory_craft_settings import match_craft_bend_rule

        try:
            t_mm = float(self.calc_t_var.get().strip())
            r_mm = float(self.calc_r_var.get().strip())
            target_deg = float(self.angle_conv_target_var.get().strip())
            bd90_raw = self.angle_conv_90_bd_var.get().strip()
            if bd90_raw:
                bd90 = float(bd90_raw)
                basis_src = f'手工输入 90° BD={bd90:g}mm'
            else:
                hit = match_craft_bend_rule(t_mm, r_mm, 90.0, cfg=self._cfg or None)
                if not hit.get('matched'):
                    raise ValueError(f'本厂扣除表未覆盖 90° 基准 ({t_mm:g}mm/R{r_mm:g})，请先填入「90°基准BD」。')
                bd90 = float(hit['deduction_mm'])
                basis_src = f"本厂 90° 规则 {hit.get('rule_id')} (BD={bd90:g}mm)"

            try:
                from bend_allowance import convert_90deg_rule_to_angle

                conv = convert_90deg_rule_to_angle(
                    thickness_mm=t_mm,
                    radius_mm=r_mm,
                    bd_90_mm=bd90,
                    target_angle_degrees=target_deg,
                )
            except ImportError:
                from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters

                c90 = safe_convert_bend_parameters(thickness_mm=t_mm, radius_mm=r_mm, angle_degrees=90.0, bend_deduction_mm=bd90)
                k90 = float(c90['k_factor'])
                ct = safe_convert_bend_parameters(thickness_mm=t_mm, radius_mm=r_mm, angle_degrees=target_deg, k_factor=k90)
                conv = {
                    'derived_k_90': k90,
                    'bend_deduction_mm': ct['bend_deduction_mm'],
                    'bend_allowance_mm': ct['bend_allowance_mm'],
                    'outside_setback_mm': ct['outside_setback_mm'],
                    'deduction_factor': ct['deduction_factor'],
                    'reference_only': True,
                    'confirmed': False,
                    'production_approved': False,
                    'note': '由 90° 实测 BD 反推等效 K 换算，非 90° 折弯回弹差异需车间试折复核。',
                }
        except Exception as exc:
            self._last_non90_rule = None
            if hasattr(self, 'apply_non90_btn'):
                self._set_btn_state(self.apply_non90_btn, 'disabled')
            self.angle_conv_result_var.set(f'非 90° 换算失败：{exc}')
            return None

        rid = f"ref_t{t_mm:g}_r{r_mm:g}_a{target_deg:g}".replace('.', 'p')
        self._last_non90_rule = {
            'id': rid,
            'thickness_mm': t_mm,
            'radius_mm': r_mm,
            'angle_degrees': target_deg,
            'deduction_mm': round(float(conv['bend_deduction_mm']), 2),
            'confirmed': False,
            'source': f'由 {basis_src} 换算至 {target_deg:g}° 参考草稿（待试折核对）',
        }
        if hasattr(self, 'apply_non90_btn'):
            self._set_btn_state(self.apply_non90_btn, 'normal')
        self.angle_conv_result_var.set(
            f"参考换算（{t_mm:g}mm / R{r_mm:g} / {target_deg:g}°，基于 {basis_src} · K90={conv['derived_k_90']:.3f}）：\n"
            f"参考 BD = {conv['bend_deduction_mm']:.2f} mm ({conv['deduction_factor']:.2f}×t) · "
            f"参考 BA = {conv['bend_allowance_mm']:.2f} mm · OSSB = {conv['outside_setback_mm']:.2f} mm（仅供参考，须试折核对）"
        )
        return conv

    def apply_non90_rule_to_editor(self) -> bool:
        rule = self._last_non90_rule
        if not isinstance(rule, dict):
            return False
        self.rule_id_var.set(str(rule.get('id', '')))
        self.rule_t_var.set(f"{float(rule['thickness_mm']):g}")
        self.rule_r_var.set(f"{float(rule['radius_mm']):g}")
        self.rule_a_var.set(f"{float(rule['angle_degrees']):g}")
        self.rule_bd_var.set(f"{float(rule['deduction_mm']):g}")
        self.rule_confirmed_var.set(False)
        self.rule_source_var.set(str(rule.get('source', '非90°换算参考草稿')))
        try:
            self.v_canvas.yview_moveto(0.0)
        except Exception:
            pass
        self.status_var.set(
            f"已将 {rule['angle_degrees']:g}° 参考换算草稿填入上方编辑器（默认未确认，试折核对后再勾选确认并保存）。"
        )
        return True

    def run_bend_calibration_from_ui(self) -> dict[str, Any] | None:
        from sheet_blank_calculator import calibrate_bend_from_measured_flat

        try:
            t_mm = float(self.calc_t_var.get().strip())
            r_mm = float(self.calc_r_var.get().strip())
            ang_deg = float(self.calc_angle_var.get().strip())
            legs_txt = self.calc_legs_var.get().strip()
            meas_mm = float(self.calc_measured_flat_var.get().strip())
            cal = calibrate_bend_from_measured_flat(t_mm, r_mm, ang_deg, legs_txt, meas_mm)
        except Exception as exc:
            self.calc_result_var.set(f'反推失败：{exc}')
            return None

        self._last_calibrated_rule = dict(cal['suggested_rule'])
        if hasattr(self, 'apply_calib_btn'):
            self._set_btn_state(self.apply_calib_btn, 'normal')
        warn_txt = f"\n⚠ {'；'.join(cal['warnings'])}" if cal['warnings'] else ''
        self.calc_result_var.set(
            f"实测反推结果（{cal['bend_count']} 道折弯）：每弯扣除 BD = {cal['per_bend_deduction_mm']:.2f} mm "
            f"（{cal['deduction_to_thickness_ratio']:.2f}×t）· 等效 K = {cal['derived_k_factor']:.3f} · BA = {cal['bend_allowance_mm']:.2f} mm"
            f"{warn_txt}"
        )
        return cal

    def apply_calibrated_rule_to_editor(self) -> bool:
        rule = self._last_calibrated_rule
        if not isinstance(rule, dict):
            return False
        self.rule_id_var.set(str(rule.get('id', '')))
        self.rule_t_var.set(f"{float(rule['thickness_mm']):g}")
        self.rule_r_var.set(f"{float(rule['radius_mm']):g}")
        self.rule_a_var.set(f"{float(rule['angle_degrees']):g}")
        self.rule_bd_var.set(f"{float(rule['deduction_mm']):g}")
        self.rule_confirmed_var.set(False)
        self.rule_source_var.set(str(rule.get('source', '车间试折实测校准')))
        try:
            self.v_canvas.yview_moveto(0.0)
        except Exception:
            pass
        self.status_var.set(
            f"已将试折反推规则 {rule.get('id')} 填入上方编辑器（默认未勾选工程确认，核对无误后点击「新增 / 更新规则」及「保存工艺配置」）。"
        )
        return True
