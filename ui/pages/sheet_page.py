# -*- coding: utf-8 -*-
"""② 图纸转 3D 钣金产线工作页（左清单 + 右 2D 矢量交互画布 + 底部参数核对生成）。

顶层不导入 tkinter 或 COM。所有写操作必须先经过逐件核对、批次计划与显式确认。
"""

from __future__ import annotations

import copy
from datetime import datetime
import math
import os
from pathlib import Path
from queue import Empty, Queue
import re
from threading import Thread
from typing import Any, Callable
import uuid

from ui.pages._common import StyledPageBase


_RESIZE_MODE_CHOICES: tuple[tuple[str, tuple[str, bool]], ...] = (
    ('仅改长度 · 孔位同比保孔径', ('length_proportional_holes', True)),
    ('仅改长度 · 保持孔位保孔径', ('length_keep_holes', True)),
    ('等比缩放 · 保留原孔径', ('uniform_scale', True)),
    ('等比缩放 · 孔径随外形缩放', ('uniform_scale', False)),
)
_RESIZE_LABEL_BY_KEY: dict[tuple[str, bool], str] = {v: k for k, v in _RESIZE_MODE_CHOICES}
_RESIZE_KEY_BY_LABEL: dict[str, tuple[str, bool]] = {k: v for k, v in _RESIZE_MODE_CHOICES}

_BEND_MODE_CHOICES: tuple[tuple[str, str], ...] = (
    ('本厂扣除表', 'factory_table'),
    ('显式扣除 BD (mm)', 'bend_deduction'),
    ('显式 K 因子', 'k_factor'),
    ('显式补偿 BA (mm)', 'bend_allowance'),
)
_BEND_MODE_KEY_BY_LABEL: dict[str, str] = {k: v for k, v in _BEND_MODE_CHOICES}
_BEND_MODE_LABEL_BY_KEY: dict[str, str] = {v: k for k, v in _BEND_MODE_CHOICES}


class SheetPipelinePage(StyledPageBase):
    """钣金 DXF 识别预检、双向图元核对、参数确认与批量转 3D 生成工作页。"""

    def __init__(
        self,
        parent: Any,
        ctx: Any,
        tokens: dict[str, str],
        *,
        callbacks: dict[str, Callable[..., Any]] | None = None,
    ) -> None:
        super().__init__(parent, ctx, tokens, callbacks=callbacks)
        tk, ttk = self.tk, self.ttk

        self.source_var = tk.StringVar(value='')
        self.thickness_var = tk.StringVar(value='')
        self.radius_var = tk.StringVar(value='1')
        self.angle_var = tk.StringVar(value='90')
        self.bend_mode_var = tk.StringVar(value=_BEND_MODE_CHOICES[0][0])
        self.bend_value_var = tk.StringVar(value='')
        self.bend_preview_var = tk.StringVar(value='本厂表严格匹配')
        self.output_var = tk.StringVar(value='')
        self.delivery_var = tk.BooleanVar(value=False)
        self.confirmed_var = tk.BooleanVar(value=False)
        self.summary_var = tk.StringVar(value='选择 DXF 图纸开始只读轮廓识别；支持在右侧直接缩放、拖拽与点选核对。')
        self.thickness_hint_var = tk.StringVar(value='')

        self.report: dict[str, Any] | None = None
        self._candidates: list[dict[str, Any]] = []
        self._by_profile: dict[int, dict[str, Any]] = {}
        self._iid_by_profile: dict[int, str] = {}
        self._profile_by_iid: dict[str, int] = {}
        self.checked_labels: set[str] = set()
        self.selected_profile: int | None = None
        self.length_drafts: dict[int, str] = {}
        self.confirmed_lengths: set[int] = set()
        self.last_confirmed_length: dict[int, str] = {}
        self.part_resize_modes: dict[int, tuple[str, bool]] = {}
        self.part_thickness_overrides: dict[int, float] = {}
        self.part_bend_overrides: dict[int, dict[str, Any]] = {}
        self.part_text_frame_overrides: dict[int, bool] = {}
        self._sheet_undo_stack: list[dict[str, Any]] = []
        self.length_var = tk.StringVar(value='')
        self.length_status = tk.StringVar(value='')
        self.resize_mode_var = tk.StringVar(value=_RESIZE_MODE_CHOICES[0][0])
        self.part_thickness_var = tk.StringVar(value='')
        self._part_thk_syncing = False
        self.insp_title_var = tk.StringVar(value='未选中零件')
        self.insp_export_var = tk.BooleanVar(value=False)
        self.insp_inside_text_var = tk.StringVar(value='')
        self.insp_diff_var = tk.StringVar(value='请在左侧或画布点选一个零件以预览与编辑尺寸规则。')
        self.insp_evidence_var = tk.StringVar(value='')
        self.insp_bend_detail_var = tk.StringVar(value='')
        self._bend_card_msg_var = tk.StringVar(value='')
        self.insp_bend_headline_var = tk.StringVar(value='点选零件查看折弯扣除')
        self.insp_bend_spec_var = tk.StringVar(value='')
        self.insp_bend_origin_var = tk.StringVar(value='')
        self.insp_bd_val_var = tk.StringVar(value='—')
        self.insp_ba_val_var = tk.StringVar(value='—')
        self.insp_k_val_var = tk.StringVar(value='—')
        self.insp_bend_meta_var = tk.StringVar(value='')
        self._bend_details_open = False
        self._evidence_drawer_open = False
        self._adv_params_open = False
        self._adv_params_user_toggled = False
        self._frame_toolbar_open = False
        self._tooltip_cleanups: list[Callable[[], None]] = []
        self.editor_profile: int | None = None
        self._result_actions_widgets: list[Any] = []
        self._preview_after = None
        self._bend_refresh_after = None
        self._canvas_redraw_after = None
        self._batch_bend_statuses: dict[int, dict[str, Any]] | None = None
        self._live_generating: bool = False
        self._live_completed_profiles: set[int] = set()
        self._live_active_profile: int | None = None
        self._excluded_frame_cursor: int = 0
        self._dfm_cache_key: tuple[Any, ...] | None = None
        self._dfm_cache_val: tuple[dict[str, Any], dict[str, Any]] | None = None
        self._last_chip_values: tuple[str, ...] | None = None
        self._prepared_batch_cache: tuple[str, str, str, Any] | None = None
        self._queue: Queue[tuple[Any, Exception | None]] = Queue()
        self._inspect_token = 0
        self._inspect_poll_id = None

        # 画布视图变换状态
        self._world_bounds: tuple[float, float, float, float] | None = None
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._drag_start: tuple[int, int] | None = None
        self._drag_origin_pan: tuple[float, float] = (0.0, 0.0)
        self._drag_moved = False
        self._last_transform: tuple[float, float, float, float, float] | None = None

        self.quick_thickness_buttons: dict[str, Any] = {}

        # 修改任何影响生成的参数时重置人工确认，避免“改数后沿用旧勾选”
        for var in (
            self.source_var,
            self.thickness_var,
            self.radius_var,
            self.angle_var,
            self.bend_mode_var,
            self.bend_value_var,
            self.output_var,
        ):
            var.trace_add('write', self._invalidate_confirmation)
        self.delivery_var.trace_add('write', self._invalidate_confirmation)
        for var in (self.radius_var, self.angle_var, self.bend_mode_var, self.bend_value_var):
            var.trace_add('write', self._on_bend_params_changed)
        self.part_thickness_var.trace_add('write', self._on_part_thickness_text_edited)

        self.frame.configure(padx=12, pady=8)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(1, weight=1)
        self._configure_page_ttk_styles(self.tokens)

        from ui.apple_ui import attach_glass_bg, is_dark_hex

        # ---- 顶部文件操作栏（单行极简，工程工具收进「更多工具 ▾」） ----
        top_card = self.card(self.frame, padx=12, pady=8)
        top_card.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        top_card.columnconfigure(0, weight=1)
        top_inner = tk.Frame(top_card, bg=self._c('SURFACE'))
        top_inner.grid(row=0, column=0, sticky='ew')
        top_inner.columnconfigure(1, weight=1)

        self.label(top_inner, '钣金图纸', size=9, bold=True, color_key='INK').grid(row=0, column=0, sticky='w')
        ttk.Entry(top_inner, textvariable=self.source_var).grid(row=0, column=1, sticky='ew', padx=(8, 8))
        self.button(top_inner, '选择 DXF…', self.choose_file, variant='accent', padx=11, pady=3, size=8).grid(row=0, column=2, padx=(0, 6))

        self.drawing_menu = tk.Menu(top_inner, tearoff=False)
        self.drawing_menu.add_command(label='重新识别', command=self.inspect_current)
        self.drawing_menu.add_command(label='逐线核对', command=self.open_line_review, state='disabled')
        self.drawing_menu.add_command(label='图纸概览', command=self.open_overview, state='disabled')
        self.drawing_menu.add_command(label='复制识别明细', command=self.copy_review, state='disabled')
        self.drawing_menu.add_separator()
        self.drawing_menu.add_command(label='查找本图外购配件…', command=self.open_accessory_finder_dialog)
        self.drawing_menu.add_command(label='相似旧件…', command=self.find_similar_selected, state='disabled')
        self.drawing_menu.add_command(label='激光体检…', command=self.open_laser_dxf_cleaner_dialog)
        self.drawing_menu.add_command(label='压铆防错…', command=self.open_pem_fastener_audit_dialog)

        def _popup_drawing_menu() -> None:
            try:
                self.drawing_menu.tk_popup(
                    self.drawing_tools_btn.winfo_rootx(),
                    self.drawing_tools_btn.winfo_rooty() + self.drawing_tools_btn.winfo_height(),
                )
            finally:
                self.drawing_menu.grab_release()

        self.drawing_tools_btn = self.button(top_inner, '更多工具 ▾', _popup_drawing_menu, variant='chip', padx=10, pady=3, size=8)
        self.drawing_tools_btn.grid(row=0, column=3)

        # ---- 中部三段式工作区：可选展开清单 | 交互 2D 矢量画布 | 右侧极简检视器 ----
        body = tk.Frame(self.frame, bg=self._c('BG'))
        body.grid(row=1, column=0, sticky='nsew')
        body.columnconfigure(0, weight=1)
        body.columnconfigure(1, weight=0)
        body.rowconfigure(0, weight=1)

        paned = tk.PanedWindow(
            body,
            orient='horizontal',
            bg=self._c('LINE'),
            sashwidth=5,
            bd=0,
            relief='flat',
        )
        paned.grid(row=0, column=0, sticky='nsew')

        left_card = self.card(paned, padx=10, pady=8)
        left_card.columnconfigure(0, weight=1)
        left_card.rowconfigure(2, weight=1)
        lhead = tk.Frame(left_card, bg=self._c('SURFACE'))
        lhead.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 6))
        self._summary_lbl = self.label(lhead, '', textvariable=self.summary_var, size=9, color_key='INK2', wraplength=320, justify='left', anchor='w')
        self._summary_lbl.pack(side='top', fill='x', anchor='w')
        sel_bar = tk.Frame(lhead, bg=self._c('SURFACE'))
        sel_bar.pack(side='top', fill='x', pady=(4, 0))
        self.button(sel_bar, '全选', self.select_all, variant='chip', padx=8, pady=2, size=8).pack(side='left', padx=(0, 4))
        self.button(sel_bar, '全不选', self.select_none, variant='chip', padx=8, pady=2, size=8).pack(side='left', padx=(0, 4))
        self.button(sel_bar, '仅选无警示件', self.select_safe_only, variant='chip', padx=8, pady=2, size=8).pack(side='left')
        left_card.bind('<Configure>', lambda e: self._summary_lbl.configure(wraplength=max(180, e.width - 28)), add='+')

        self.search_var = tk.StringVar(value='')
        self.warn_only_var = tk.BooleanVar(value=False)
        search_bar = tk.Frame(left_card, bg=self._c('SURFACE'))
        search_bar.grid(row=1, column=0, columnspan=2, sticky='ew', pady=(0, 6))
        search_bar.columnconfigure(1, weight=1)
        self.label(search_bar, '筛选', size=8, color_key='INK2').grid(row=0, column=0, sticky='w', padx=(0, 6))
        self.search_entry = ttk.Entry(search_bar, textvariable=self.search_var)
        self.search_entry.grid(row=0, column=1, sticky='ew', padx=(0, 6))
        ttk.Checkbutton(search_bar, text='仅看警示', variable=self.warn_only_var, style='SheetPage.TCheckbutton').grid(row=0, column=2, sticky='e')
        self.search_var.trace_add('write', self._apply_tree_filter)
        self.warn_only_var.trace_add('write', self._apply_tree_filter)

        cols = ('checked', 'part_no', 'size', 'thickness', 'bends', 'qty', 'pending')
        self.tree = ttk.Treeview(left_card, columns=cols, show='headings', height=10, selectmode='browse')
        for key, heading, width in (
            ('checked', '导出', 52),
            ('part_no', '编号', 62),
            ('size', '外形 (mm)', 105),
            ('thickness', '板厚及来源', 120),
            ('bends', '折弯', 46),
            ('qty', '件数', 46),
            ('pending', '待核对说明', 145),
        ):
            self.tree.heading(key, text=heading, anchor='w')
            self.tree.column(key, width=width, anchor='w', stretch=(key == 'pending'))
        self.tree.grid(row=2, column=0, sticky='nsew')
        t_scroll = ttk.Scrollbar(left_card, orient='vertical', command=self.tree.yview)
        t_scroll.grid(row=2, column=1, sticky='ns')
        h_scroll = ttk.Scrollbar(left_card, orient='horizontal', command=self.tree.xview)
        h_scroll.grid(row=3, column=0, sticky='ew')
        self.tree.configure(yscrollcommand=t_scroll.set, xscrollcommand=h_scroll.set)
        self.tree.bind('<<TreeviewSelect>>', self._on_tree_select)
        self.tree.bind('<Return>', self._focus_length)
        self.tree.bind('<Button-1>', self._on_tree_click)
        self.tree.bind('<Button-3>', self._on_tree_right_click)
        self.tree.bind('<Double-1>', self._on_tree_double_click)
        self.tree.bind('<space>', self._on_tree_space)
        self.tree_context_menu = tk.Menu(self.tree, tearoff=False)
        self._tree_ctx_profile: int | None = None
        self.tree_context_menu.add_command(label='勾选 / 取消导出', command=lambda: self._tree_ctx_profile is not None and self._toggle_profile_check(self._tree_ctx_profile))
        self.tree_context_menu.add_command(label='在画布居中定位', command=lambda: self._tree_ctx_profile is not None and self.focus_profile_on_canvas(self._tree_ctx_profile, zoom_to_part=True))
        self.tree_context_menu.add_separator()
        self.tree_context_menu.add_command(label='设为零件（参与生成）', command=lambda: self._tree_ctx_profile is not None and self.set_part_text_frame(self._tree_ctx_profile, False))
        self.tree_context_menu.add_command(label='设为文字框（排除）', command=lambda: self._tree_ctx_profile is not None and self.set_part_text_frame(self._tree_ctx_profile, True))
        self.tree_context_menu.add_command(label='将全部含折弯/板厚文字框设为零件', command=self.promote_likely_text_frames_to_parts)
        self.tree_context_menu.add_separator()
        self.tree_context_menu.add_command(label='填写本件折弯参数…', command=self._ctx_tree_open_bend_confirm)
        self.parts_pane = left_card
        self.workspace_panes = paned

        right_card = self.card(paned, padx=10, pady=8)
        right_card.columnconfigure(0, weight=1)
        right_card.rowconfigure(1, weight=1)
        rhead = tk.Frame(right_card, bg=self._c('SURFACE'))
        rhead.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        # 先 pack 右侧缩放控件，确保展开零件列表或窄屏时缩放/适应按钮永不被挤出裁切
        self.fit_btn = self.button(rhead, '适应', self.fit_canvas, variant='chip', padx=8, pady=2, size=8)
        self.fit_btn.pack(side='right')
        self.button(rhead, '＋', lambda: self.zoom_by(1.25), variant='chip', padx=7, pady=2, size=8).pack(side='right', padx=(0, 4))
        self.zoom_label = tk.StringVar(value='100%')
        self.label(rhead, '', textvariable=self.zoom_label, size=8, color_key='INK2').pack(side='right', padx=3)
        self.button(rhead, '－', lambda: self.zoom_by(0.8), variant='chip', padx=7, pady=2, size=8).pack(side='right')
        self.parts_toggle = self.button(rhead, '零件列表 ›', self._toggle_parts, variant='chip', padx=9, pady=3, size=8)
        self.parts_toggle.pack(side='left')
        self.excluded_frames_btn = self.button(
            rhead,
            '排除 0 框 · 核对',
            self.cycle_excluded_text_frames,
            variant='chip',
            padx=8,
            pady=2,
            size=8,
        )
        tk.Frame(rhead, bg=self._c('LINE'), width=1, height=16).pack(side='left', padx=6)
        self.label(rhead, '展开图', size=10, bold=True, color_key='INK').pack(side='left')
        self._legend_frame = tk.Frame(rhead, bg=self._c('SURFACE'))
        for mark, label, color in (('━', '轮廓', 'CANVAS_LINE'), ('┄', '折弯', 'ACCENT'), ('┆', '文字框', 'INK3'), ('●', '标注', 'WARN')):
            self.label(self._legend_frame, mark, size=8, color_key=color).pack(side='left', padx=(6, 2))
            self.label(self._legend_frame, label, size=8, color_key='INK3').pack(side='left')
        self._legend_frame.pack(side='left')
        rhead.bind('<Configure>', self._sync_rhead_responsive, add='+')

        self.canvas = tk.Canvas(
            right_card,
            bg=self._c('CANVAS_BG'),
            highlightbackground=self._c('LINE'),
            highlightcolor=self._c('ACCENT'),
            takefocus=True,
            highlightthickness=1,
            width=360,
        )
        self.canvas.grid(row=1, column=0, sticky='nsew')
        self.canvas.bind('<Configure>', lambda _e: self._schedule_canvas_redraw())
        self.frame.bind('<Destroy>', self._on_page_destroy, add='+')
        self.canvas.bind('<MouseWheel>', self._on_canvas_wheel)
        self.canvas.bind('<Button-4>', lambda e: self._on_canvas_wheel(e, delta=120))
        self.canvas.bind('<Button-5>', lambda e: self._on_canvas_wheel(e, delta=-120))
        self.canvas.bind('<ButtonPress-1>', self._on_canvas_press)
        self.canvas.bind('<B1-Motion>', self._on_canvas_drag)
        self.canvas.bind('<ButtonRelease-1>', self._on_canvas_release)
        self.canvas.bind('<ButtonPress-2>', self._on_canvas_press)
        self.canvas.bind('<B2-Motion>', self._on_canvas_drag)
        self.canvas.bind('<ButtonRelease-2>', self._on_canvas_release)
        self.canvas.bind('<Double-Button-2>', lambda _e: self.fit_canvas())
        self.canvas.bind('<Button-3>', self._on_canvas_right_click)
        self.canvas.bind('<Motion>', self._preview_selection)
        self.canvas.bind('<Leave>', lambda _e: (self.canvas.delete('preselect'), self.canvas.delete('canvas_hud')))
        self.canvas.bind('<Escape>', self._clear_canvas_selection)
        self.canvas.bind('<Home>', lambda _event: self.fit_canvas())
        self.canvas.bind('<Key-f>', lambda _e: self.fit_canvas())
        self.canvas.bind('<Key-F>', lambda _e: self.fit_canvas())
        self.canvas.bind('<Key-z>', lambda _e: self.selected_profile is not None and self.focus_profile_on_canvas(self.selected_profile, zoom_to_part=True))
        self.canvas.bind('<Key-Z>', lambda _e: self.selected_profile is not None and self.focus_profile_on_canvas(self.selected_profile, zoom_to_part=True))
        self.canvas.bind('<bracketleft>', lambda _e: self.step_part_selection(-1))
        self.canvas.bind('<bracketright>', lambda _e: self.step_part_selection(1))

        # 画布右键快捷菜单（随时切换 文字框 / 零件 或填写折弯参数）
        self.canvas_context_menu = tk.Menu(self.canvas, tearoff=False)
        self._canvas_ctx_profile: int | None = None
        self.canvas_context_menu.add_command(
            label='设为零件（参与生成）',
            command=lambda: self._canvas_ctx_profile is not None and self.set_part_text_frame(self._canvas_ctx_profile, False),
        )
        self.canvas_context_menu.add_command(
            label='设为文字框（排除）',
            command=lambda: self._canvas_ctx_profile is not None and self.set_part_text_frame(self._canvas_ctx_profile, True),
        )
        self.canvas_context_menu.add_command(
            label='将全部含折弯/板厚文字框设为零件',
            command=self.promote_likely_text_frames_to_parts,
        )
        self.canvas_context_menu.add_separator()
        self.canvas_context_menu.add_command(
            label='填写本件折弯参数…',
            command=self._ctx_open_bend_confirm,
        )

        # 画布点击疑似文字框时的轻量浮动选择条
        fbar = self.frame_choice_toolbar = tk.Frame(
            self.canvas,
            bg=self._c('SURFACE_ELEVATED'),
            highlightthickness=0,
            bd=0,
            padx=10,
            pady=6,
        )
        attach_glass_bg(
            fbar,
            radius=10,
            fill_getter=lambda: self._c('SURFACE_ELEVATED'),
            border_getter=lambda: self._c('LINE_STRONG'),
            parent_bg_getter=lambda: self._c('CANVAS_BG'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=True,
            top_highlight=True,
            shadow_pad=2,
        )
        self._frame_choice_msg_lbl = self.label(
            fbar,
            '疑似文字框，是否作为零件？',
            size=8,
            bold=True,
            color_key='INK',
            bg_key='SURFACE_ELEVATED',
        )
        self._frame_choice_msg_lbl.pack(side='left', padx=(0, 8))
        self.frame_as_part_btn = self.button(
            fbar,
            '是零件（参与生成）',
            lambda: self.selected_profile is not None and self.set_part_text_frame(self.selected_profile, False),
            variant='accent',
            padx=9,
            pady=2,
            size=8,
        )
        self.frame_as_part_btn.pack(side='left', padx=(0, 5))
        self.frame_as_text_btn = self.button(
            fbar,
            '是文字框（排除）',
            lambda: self.selected_profile is not None and self.set_part_text_frame(self.selected_profile, True),
            variant='chip',
            padx=9,
            pady=2,
            size=8,
        )
        self.frame_as_text_btn.pack(side='left')
        self.frame_promote_all_btn = self.button(
            fbar,
            '全部含折弯/板厚框设为零件',
            self.promote_likely_text_frames_to_parts,
            variant='outline_accent',
            padx=8,
            pady=2,
            size=8,
        )
        editor = self.length_toolbar = tk.Frame(
            self.canvas,
            bg=self._c('SURFACE_ELEVATED'),
            highlightthickness=0,
            bd=0,
            padx=10,
            pady=6,
        )
        attach_glass_bg(
            editor,
            radius=10,
            fill_getter=lambda: self._c('SURFACE_ELEVATED'),
            border_getter=lambda: self._c('LINE_STRONG'),
            parent_bg_getter=lambda: self._c('CANVAS_BG'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=True,
            top_highlight=True,
            shadow_pad=2,
        )
        self._toolbar_open = False
        self.label(editor, '预览长(mm)', size=8, color_key='INK2', bg_key='SURFACE_ELEVATED').pack(side='left')
        self.length_entry = self.numeric_entry(editor, self.length_var, width=8, exportselection=False)
        self.length_entry.pack(side='left', padx=(6, 6))
        self.button(editor, '确认预览', self._confirm_length, variant='accent', padx=9, pady=2, size=8).pack(side='left', padx=(0, 4))
        self.button(editor, '还原', self._reset_single_length, variant='chip', padx=8, pady=2, size=8).pack(side='left')
        self.label(editor, '', textvariable=self.length_status, size=8, color_key='INK2', bg_key='SURFACE_ELEVATED').pack(side='left', padx=(6, 0))
        self.length_entry.bind('<Return>', self._confirm_length)
        self.length_entry.bind('<Escape>', self._restore_length)
        self.length_var.trace_add('write', self._edit_length)
        paned.add(right_card, minsize=280)

        # ---- 右侧零件参数与工艺检视器（圆角玻璃卡片 · 高频置顶 · Bento 留白） ----
        self.inspector_card = tk.Frame(
            body,
            bg=self._c('SURFACE'),
            highlightthickness=0,
            bd=0,
            padx=6,
            pady=6,
            width=326,
        )
        attach_glass_bg(
            self.inspector_card,
            radius=12,
            fill_getter=lambda: self._c('SURFACE'),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('BG'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=True,
            top_highlight=True,
            shadow_pad=3,
        )
        self.inspector_card.grid(row=0, column=1, sticky='nsew', padx=(8, 0))
        self.inspector_card.grid_propagate(False)
        self.inspector_card.columnconfigure(0, weight=1)
        self.inspector_card.rowconfigure(0, weight=1)

        self._insp_canvas = tk.Canvas(
            self.inspector_card,
            bg=self._c('SURFACE'),
            highlightthickness=0,
            bd=0,
            width=298,
        )
        self._insp_canvas.grid(row=0, column=0, sticky='nsew')
        insp_scroll = ttk.Scrollbar(self.inspector_card, orient='vertical', command=self._insp_canvas.yview)
        insp_scroll.grid(row=0, column=1, sticky='ns')
        self._insp_canvas.configure(yscrollcommand=insp_scroll.set)
        self._insp_body = tk.Frame(self._insp_canvas, bg=self._c('SURFACE'), padx=4, pady=3)
        self._insp_body.columnconfigure(0, weight=1)
        self._insp_win = self._insp_canvas.create_window((0, 0), window=self._insp_body, anchor='nw')
        self._insp_canvas.bind('<Configure>', lambda e: self._insp_canvas.itemconfigure(self._insp_win, width=e.width))
        self._insp_body.bind('<Configure>', lambda _e: self._insp_canvas.configure(scrollregion=self._insp_canvas.bbox('all')))

        insp = self._insp_body
        # 顶部抬头：零件名（加粗醒目） + 状态徽章 + 导出勾选
        insp_head = tk.Frame(insp, bg=self._c('SURFACE'))
        insp_head.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        insp_head.columnconfigure(0, weight=1)
        self.label(
            insp_head,
            '',
            textvariable=self.insp_title_var,
            size=10,
            bold=True,
            color_key='INK',
            anchor='w',
        ).grid(row=0, column=0, sticky='w', padx=(0, 4))
        self.insp_bend_badge = self.badge(insp_head, '未选中', tone='neutral', padx=6, pady=1, size=7)
        self.insp_bend_badge.grid(row=0, column=1, sticky='e', padx=(0, 5))
        self.insp_export_chk = ttk.Checkbutton(
            insp_head,
            text='导出',
            variable=self.insp_export_var,
            command=self._toggle_selected_export,
            style='SheetPage.TCheckbutton',
        )
        self.insp_export_chk.grid(row=0, column=2, sticky='e')

        nav_row = tk.Frame(insp, bg=self._c('SURFACE'))
        nav_row.grid(row=1, column=0, sticky='ew', pady=(0, 5))
        self.insp_prev_btn = self.button(nav_row, '◀', lambda: self.step_part_selection(-1), variant='chip', padx=7, pady=1, size=8)
        self.insp_prev_btn.pack(side='left', padx=(0, 3))
        self.insp_next_btn = self.button(nav_row, '▶', lambda: self.step_part_selection(1), variant='chip', padx=7, pady=1, size=8)
        self.insp_next_btn.pack(side='left', padx=(0, 4))
        self.insp_center_btn = self.button(nav_row, '居中', lambda: self.selected_profile is not None and self.focus_profile_on_canvas(self.selected_profile, zoom_to_part=True), variant='chip', padx=7, pady=1, size=8)
        self.insp_center_btn.pack(side='left')
        self.next_issue_btn = self.button(nav_row, '✓ 全部就绪', self.jump_to_next_pending_part, variant='chip', padx=8, pady=1, size=8)
        self.next_issue_btn.pack(side='right')
        self._attach_tooltip(self.insp_prev_btn, '上一零件 ([)')
        self._attach_tooltip(self.insp_next_btn, '下一零件 (])')
        self._attach_tooltip(self.insp_center_btn, '在画布居中聚焦当前件 (Z)')

        tk.Frame(insp, bg=self._c('LINE'), height=1).grid(row=2, column=0, sticky='ew', pady=(0, 6))

        # 区 ①：身份类型（零件 / 文字框 一键切换）与板厚
        type_row = tk.Frame(insp, bg=self._c('SURFACE'))
        type_row.grid(row=3, column=0, sticky='ew', pady=(0, 2))
        self.label(type_row, '类型', size=8, color_key='INK2').pack(side='left', padx=(0, 8))
        type_seg = tk.Frame(
            type_row,
            bg=self._c('NAV_TRACK'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=2,
            pady=2,
        )
        type_seg.pack(side='left')
        self.insp_type_part_btn = self.button(
            type_seg,
            '零件',
            lambda: self.selected_profile is not None and self.set_part_text_frame(self.selected_profile, False),
            variant='chip',
            padx=12,
            pady=1,
            size=8,
        )
        self.insp_type_part_btn.pack(side='left', padx=(0, 2))
        self.insp_type_frame_btn = self.button(
            type_seg,
            '文字框',
            lambda: self.selected_profile is not None and self.set_part_text_frame(self.selected_profile, True),
            variant='chip',
            padx=12,
            pady=1,
            size=8,
        )
        self.insp_type_frame_btn.pack(side='left')

        self._insp_inside_text_lbl = self.label(
            insp,
            '',
            textvariable=self.insp_inside_text_var,
            size=8,
            color_key='INK3',
            wraplength=286,
            justify='left',
            anchor='w',
        )

        thk_row = tk.Frame(insp, bg=self._c('SURFACE'))
        thk_row.grid(row=5, column=0, sticky='ew', pady=(4, 2))
        self.label(thk_row, '板厚(mm)', size=8, color_key='INK2').pack(side='left')
        self.insp_clear_thk_btn = self.button(thk_row, '清除', self.clear_selected_thickness, variant='chip', padx=7, pady=1, size=8)
        self.insp_clear_thk_btn.pack(side='right')
        self.insp_apply_thk_btn = self.button(thk_row, '应用', self.apply_selected_thickness, variant='chip', padx=8, pady=1, size=8)
        self.insp_apply_thk_btn.pack(side='right', padx=(0, 4))
        self.insp_thickness_entry = self.numeric_entry(thk_row, self.part_thickness_var, width=6)
        self.insp_thickness_entry.pack(side='left', padx=(6, 6), fill='x', expand=True)
        self.insp_thickness_entry.bind('<Return>', lambda _e: (self.apply_selected_thickness(), 'break')[1])

        self.part_thk_chip_frame = tk.Frame(insp, bg=self._c('SURFACE'))
        self.part_thk_chip_frame.grid(row=6, column=0, sticky='ew', pady=(0, 8))

        # 区 ②：本件折弯（大白话主结论 + 二选一切换 + 默认折叠换算详情）
        self.craft_ref_card = self.subcard(insp, padx=11, pady=9)
        self.craft_ref_card.grid(row=7, column=0, sticky='ew', pady=(0, 8))
        self._bend_inner = tk.Frame(self.craft_ref_card, bg=self._c('SURFACE2'))
        self._bend_inner.pack(fill='x', expand=True)

        bend_hdr = tk.Frame(self._bend_inner, bg=self._c('SURFACE2'))
        bend_hdr.pack(fill='x')
        self.label(bend_hdr, '折弯扣除', size=9, bold=True, color_key='INK', bg_key='SURFACE2').pack(side='left')
        self.label(
            bend_hdr,
            '',
            textvariable=self.insp_bend_spec_var,
            size=8,
            bold=True,
            color_key='INK3',
            bg_key='SURFACE2',
        ).pack(side='right')

        # 一眼看懂的大白话主结论
        self._bend_headline_lbl = self.label(
            self._bend_inner,
            '',
            textvariable=self.insp_bend_headline_var,
            size=10,
            bold=True,
            color_key='INK',
            bg_key='SURFACE2',
            anchor='w',
            wraplength=266,
            justify='left',
        )
        self._bend_headline_lbl.pack(anchor='w', pady=(4, 2))

        self._bend_origin_lbl = self.label(
            self._bend_inner,
            '',
            textvariable=self.insp_bend_origin_var,
            size=8,
            color_key='INK3',
            bg_key='SURFACE2',
            anchor='w',
            wraplength=266,
            justify='left',
        )

        # 未覆盖 / 提示行
        self._bend_detail_lbl = self.label(
            self._bend_inner,
            '',
            textvariable=self._bend_card_msg_var,
            size=8,
            color_key='INK2',
            bg_key='SURFACE2',
            wraplength=266,
            justify='left',
            anchor='w',
        )

        # 二选一胶囊：按本厂默认 / 改用其他
        self._insp_bend_choice_row = tk.Frame(self._bend_inner, bg=self._c('SURFACE2'))
        self._insp_bend_seg = tk.Frame(
            self._insp_bend_choice_row,
            bg=self._c('NAV_TRACK'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=2,
            pady=2,
        )
        self._insp_bend_seg.pack(fill='x')
        self._insp_bend_seg.columnconfigure(0, weight=1, uniform='ibseg')
        self._insp_bend_seg.columnconfigure(1, weight=1, uniform='ibseg')
        self.insp_bend_default_btn = self.button(
            self._insp_bend_seg,
            '按本厂默认',
            self._use_default_bend_for_selected,
            variant='chip',
            padx=8,
            pady=2,
            size=8,
        )
        self.insp_bend_default_btn.grid(row=0, column=0, sticky='ew', padx=(0, 2))
        self.insp_bend_custom_btn = self.button(
            self._insp_bend_seg,
            '改用其他',
            self._use_custom_bend_for_selected,
            variant='chip',
            padx=8,
            pady=2,
            size=8,
        )
        self.insp_bend_custom_btn.grid(row=0, column=1, sticky='ew')

        # 缺失规则时的醒目主操作胶囊
        self.insp_config_bend_btn = self.button(
            self._bend_inner,
            '填写扣除值…',
            self.open_bend_confirm_for_selected,
            variant='accent',
            padx=10,
            pady=3,
            size=8,
        )

        # 可折叠的「本厂表与换算详情」
        self._bend_ref_sep = tk.Frame(self._bend_inner, bg=self._c('LINE'), height=1)
        self._bend_ref_sep.pack(fill='x', pady=(7, 4))
        self._bend_details_toggle_btn = self.label(
            self._bend_inner,
            '▸ 查看本厂表与换算详情',
            size=8,
            color_key='INK2',
            bg_key='SURFACE2',
            anchor='w',
            cursor='hand2',
        )
        self._bend_details_toggle_btn.pack(anchor='w')
        self._bend_details_toggle_btn.bind('<Button-1>', lambda _e: self._toggle_bend_details())

        self._bend_details_panel = tk.Frame(self._bend_inner, bg=self._c('SURFACE2'))
        self._bend_metrics_frame = tk.Frame(self._bend_details_panel, bg=self._c('SURFACE2'))
        metrics_grid = tk.Frame(self._bend_metrics_frame, bg=self._c('SURFACE2'))
        metrics_grid.pack(fill='x', pady=(4, 2))
        for col_idx, (m_title, m_var) in enumerate((
            ('扣除 BD', self.insp_bd_val_var),
            ('补偿 BA', self.insp_ba_val_var),
            ('等效 K', self.insp_k_val_var),
        )):
            metrics_grid.columnconfigure(col_idx, weight=1, uniform='bend_metric')
            cell = tk.Frame(metrics_grid, bg=self._c('SURFACE2'))
            cell.grid(row=0, column=col_idx, sticky='ew', padx=(0 if col_idx == 0 else 4, 0))
            self.label(cell, m_title, size=7, color_key='INK3', bg_key='SURFACE2', anchor='w').pack(anchor='w')
            self.label(cell, '', textvariable=m_var, size=9, bold=True, color_key='INK', bg_key='SURFACE2', anchor='w').pack(anchor='w')
        self._bend_meta_lbl = self.label(
            self._bend_metrics_frame,
            '',
            textvariable=self.insp_bend_meta_var,
            size=8,
            color_key='INK3',
            bg_key='SURFACE2',
            anchor='w',
            wraplength=260,
            justify='left',
        )
        self._bend_meta_lbl.pack(anchor='w', pady=(1, 2))

        self.craft_ref_var = tk.StringVar(value='')
        ref_inline = tk.Frame(self._bend_details_panel, bg=self._c('SURFACE2'))
        ref_inline.pack(fill='x', pady=(3, 0))
        self.label(ref_inline, '本厂 R1/90°', size=7, bold=True, color_key='INK3', bg_key='SURFACE2').pack(side='left', padx=(0, 6))
        self.label(
            ref_inline,
            '',
            textvariable=self.craft_ref_var,
            size=8,
            color_key='INK2',
            bg_key='SURFACE2',
            wraplength=192,
            justify='left',
            anchor='w',
        ).pack(side='left', fill='x', expand=True)

        # 区 ③：改长度（常用） + 折叠「缩放规则与原图依据」
        len_hdr = self.label(insp, '修改长度', size=9, bold=True, color_key='INK')
        len_hdr.grid(row=8, column=0, sticky='w', pady=(0, 3))

        len_row = tk.Frame(insp, bg=self._c('SURFACE'))
        len_row.grid(row=9, column=0, sticky='ew', pady=(0, 6))
        self.label(len_row, '目标长(mm)', size=8, color_key='INK2').pack(side='left')
        self.insp_reset_btn = self.button(len_row, '还原', self._reset_single_length, variant='chip', padx=7, pady=1, size=8)
        self.insp_reset_btn.pack(side='right')
        self.insp_confirm_btn = self.button(len_row, '确认', self._confirm_length, variant='accent', padx=8, pady=1, size=8)
        self.insp_confirm_btn.pack(side='right', padx=(0, 4))
        self.insp_length_entry = self.numeric_entry(len_row, self.length_var, width=7)
        self.insp_length_entry.pack(side='left', padx=(5, 5), fill='x', expand=True)
        self.insp_length_entry.bind('<Return>', self._confirm_length)
        self.insp_length_entry.bind('<Escape>', self._restore_length)

        self._evidence_toggle_btn = self.label(
            insp,
            '▸ 缩放规则与原图依据',
            size=8,
            color_key='INK2',
            anchor='w',
            cursor='hand2',
        )
        self._evidence_toggle_btn.grid(row=10, column=0, sticky='w', pady=(2, 2))
        self._evidence_toggle_btn.bind('<Button-1>', lambda _e: self._toggle_evidence_drawer())

        self._evidence_drawer = tk.Frame(insp, bg=self._c('SURFACE'), pady=4)
        self._evidence_drawer.columnconfigure(0, weight=1)

        mode_row = tk.Frame(self._evidence_drawer, bg=self._c('SURFACE'))
        mode_row.grid(row=0, column=0, sticky='ew', pady=(0, 4))
        mode_row.columnconfigure(1, weight=1)
        self.label(mode_row, '缩放规则', size=8, color_key='INK2').grid(row=0, column=0, sticky='w', padx=(0, 3))
        self.resize_mode_combo = ttk.Combobox(
            mode_row,
            textvariable=self.resize_mode_var,
            values=tuple(label for label, _ in _RESIZE_MODE_CHOICES),
            state='readonly',
        )
        self.resize_mode_combo.grid(row=0, column=1, sticky='ew')
        self.resize_mode_combo.bind('<<ComboboxSelected>>', self._on_resize_mode_selected)

        self.label(
            self._evidence_drawer,
            '',
            textvariable=self.insp_diff_var,
            size=8,
            color_key='INK2',
            wraplength=278,
            justify='left',
            anchor='w',
        ).grid(row=1, column=0, sticky='ew', pady=(0, 2))
        self.label(
            self._evidence_drawer,
            '',
            textvariable=self.insp_evidence_var,
            size=8,
            color_key='INK3',
            wraplength=278,
            justify='left',
            anchor='w',
        ).grid(row=2, column=0, sticky='ew')

        # 保留隐藏兼容属性引用，避免旧代码直接读取 AttributeError
        self.insp_line_review_btn = None
        self.insp_similar_btn = None
        self.insp_laser_clean_btn = None
        self.insp_pem_audit_btn = None

        self._bind_insp_wheel(self._insp_canvas)
        self._bind_insp_wheel(self._insp_body)

        self.refresh_craft_reference()
        if hasattr(self.ctx, 'add_craft_listener'):
            self.ctx.add_craft_listener(lambda: self.refresh_craft_reference(invalidate_confirm=True))

        # ---- 底部极简操作栏（核心只留 2 行；低频板厚/内R/角度收进「更多参数 ▾」） ----
        bottom_card = self.card(self.frame, padx=14, pady=8)
        bottom_card.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        bottom_card.columnconfigure(0, weight=1)
        bot_inner = tk.Frame(bottom_card, bg=self._c('SURFACE'))
        bot_inner.grid(row=0, column=0, sticky='ew')
        bot_inner.columnconfigure(0, weight=1)

        # Row 1：折弯一句话控制（[按本厂默认] [改用其他] + 清晰结果 + 右侧「更多参数 ▾」）
        param_row = tk.Frame(bot_inner, bg=self._c('SURFACE'))
        param_row.grid(row=0, column=0, sticky='ew')

        self.label(param_row, '折弯', size=8, bold=True, color_key='INK').pack(side='left', padx=(0, 6))
        self._bend_seg = tk.Frame(
            param_row,
            bg=self._c('NAV_TRACK'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=2,
            pady=2,
        )
        self._bend_seg.pack(side='left')
        self.bend_default_btn = self.button(
            self._bend_seg,
            '按本厂默认',
            lambda: self._switch_global_bend_choice('default'),
            variant='chip',
            padx=10,
            pady=2,
            size=8,
        )
        self.bend_default_btn.pack(side='left', padx=(0, 2))
        self.bend_custom_btn = self.button(
            self._bend_seg,
            '改用其他',
            lambda: self._switch_global_bend_choice('custom'),
            variant='chip',
            padx=10,
            pady=2,
            size=8,
        )
        self.bend_custom_btn.pack(side='left')

        self.adv_params_btn = self.button(
            param_row,
            '更多参数 ▾',
            self._toggle_adv_params,
            variant='chip',
            padx=9,
            pady=2,
            size=8,
        )
        self.adv_params_btn.pack(side='right', padx=(6, 0))

        self.bend_mode_combo = ttk.Combobox(
            param_row,
            textvariable=self.bend_mode_var,
            values=tuple(lbl for lbl, _ in _BEND_MODE_CHOICES),
            state='readonly',
            width=14,
        )
        self.bend_value_entry = self.numeric_entry(param_row, self.bend_value_var, width=6)
        self.bend_value_entry.configure(state='disabled')
        self._param_row = param_row
        self._bend_preview_compact = False
        self._bend_preview_inline_lbl = self.label(
            param_row,
            '',
            textvariable=self.bend_preview_var,
            size=8,
            color_key='INK2',
            anchor='w',
            cursor='hand2',
        )
        self._bend_preview_inline_lbl.pack(side='left', fill='x', expand=True, padx=(10, 0))
        self._bend_preview_inline_lbl.bind('<Button-1>', lambda _e: self._on_bend_status_clicked())
        self.bend_preview_label = self._bend_preview_inline_lbl

        # 窄屏 (<960px 内部宽度) 自动承接折弯实时读数
        self._bend_preview_subrow = tk.Frame(bot_inner, bg=self._c('SURFACE'))
        self._bend_preview_sub_lbl = self.label(
            self._bend_preview_subrow,
            '',
            textvariable=self.bend_preview_var,
            size=8,
            color_key='INK2',
            anchor='w',
            justify='left',
            cursor='hand2',
        )
        self._bend_preview_sub_lbl.pack(side='left', fill='x', expand=True)
        self._bend_preview_sub_lbl.bind('<Button-1>', lambda _e: self._on_bend_status_clicked())

        # 可折叠扩展行（缺板厚件时自动展开，平常保持清爽收起）
        self._adv_params_row = tk.Frame(
            bot_inner,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=10,
            pady=5,
        )
        thk_lbl = self.label(self._adv_params_row, '未识别件板厚', size=8, color_key='INK2', bg_key='SURFACE2')
        thk_lbl.pack(side='left')
        self._attach_tooltip(thk_lbl, '仅用于未识别板厚的零件 (mm)；点击「应用全部」可覆写全部已选件')
        self.thickness_entry = self.numeric_entry(self._adv_params_row, self.thickness_var, width=5)
        self.thickness_entry.pack(side='left', padx=(5, 4))
        for val in ('1.5', '2.0', '3.0', '4.0'):
            btn = self.button(self._adv_params_row, val, lambda v=val: self.set_explicit_thickness(v), variant='chip', padx=5, pady=1, size=8)
            btn.pack(side='left', padx=(0, 2))
            self.quick_thickness_buttons[val] = btn
        self.apply_all_thk_btn = self.button(
            self._adv_params_row,
            '应用全部',
            self.apply_thickness_to_all_selected,
            variant='chip',
            padx=7,
            pady=1,
            size=8,
        )
        self.apply_all_thk_btn.configure(state='disabled')
        self.apply_all_thk_btn.pack(side='left', padx=(3, 0))
        self._attach_tooltip(self.apply_all_thk_btn, '将左侧板厚显式覆写到全部已选零件（可 Ctrl+Z 撤销）')

        tk.Frame(self._adv_params_row, bg=self._c('LINE'), width=1, height=18).pack(side='left', padx=8)

        self.label(self._adv_params_row, '内R', size=8, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.numeric_entry(self._adv_params_row, self.radius_var, width=4).pack(side='left', padx=(3, 6))
        self.label(self._adv_params_row, '角度', size=8, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.numeric_entry(self._adv_params_row, self.angle_var, width=4).pack(side='left', padx=(3, 0))

        dxf_chk = ttk.Checkbutton(self._adv_params_row, text='同时导出下料 DXF', variable=self.delivery_var, style='SheetPage.TCheckbutton')
        dxf_chk.pack(side='right', padx=(8, 0))
        self._attach_tooltip(dxf_chk, '生成 3D 钣金模型时同步导出下料 DXF 与尺寸工艺说明')

        bot_inner.bind('<Configure>', self._on_bottom_bar_configure, add='+')
        self.thickness_var.trace_add('write', self._sync_thickness_missing_style)

        # 按需显示的紧凑提示行（有缺板厚件时右侧出现「逐件标板厚…」按钮）
        self.hint_row = tk.Frame(bot_inner, bg=self._c('SURFACE'))
        self._hint_dot = self.label(self.hint_row, '●', size=7, color_key='WARN')
        self._hint_dot.pack(side='left', padx=(0, 5))
        self.thickness_hint_label = self.label(self.hint_row, '', textvariable=self.thickness_hint_var, size=8, color_key='WARN', anchor='w', justify='left')
        self.thickness_hint_label.pack(side='left', fill='x', expand=True)
        self.per_part_thk_btn = self.button(
            self.hint_row,
            '逐件标板厚…',
            self.open_per_part_thickness_dialog,
            variant='accent',
            padx=9,
            pady=1,
            size=8,
        )

        tk.Frame(bot_inner, bg=self._c('LINE'), height=1).grid(row=4, column=0, sticky='ew', pady=(6, 6))

        # Row 2：导出到 + 撤销/还原 + 核对确认 + 主生成胶囊
        out_row = tk.Frame(bot_inner, bg=self._c('SURFACE'))
        out_row.grid(row=5, column=0, sticky='ew')
        out_row.columnconfigure(1, weight=1)

        self.label(out_row, '导出到', size=8, color_key='INK2').grid(row=0, column=0, sticky='w')
        ttk.Entry(out_row, textvariable=self.output_var).grid(row=0, column=1, sticky='ew', padx=(6, 5))
        self.button(out_row, '更换…', self._choose_output, variant='chip', padx=8, pady=2, size=8).grid(row=0, column=2)

        tk.Frame(out_row, bg=self._c('LINE'), width=1, height=18).grid(row=0, column=3, padx=8)

        self.changed_count = tk.StringVar(value='已改 0 件')
        self.label(out_row, '', textvariable=self.changed_count, size=8, color_key='INK2').grid(row=0, column=4, sticky='w', padx=(0, 6))
        self.undo_sheet_btn = self.button(out_row, '撤销', self.undo_sheet_edit, variant='chip', padx=8, pady=2, size=8)
        self.undo_sheet_btn.configure(state='disabled')
        self.undo_sheet_btn.grid(row=0, column=5, padx=(0, 4))
        self._attach_tooltip(self.undo_sheet_btn, '撤销最近一次修改 (Ctrl+Z)')

        self.reset_lengths_btn = self.button(out_row, '还原', self.reset_all_lengths, variant='chip', padx=8, pady=2, size=8)
        self.reset_lengths_btn.configure(state='disabled')
        self.reset_lengths_btn.grid(row=0, column=6)
        self._attach_tooltip(self.reset_lengths_btn, '还原全部零件长度修改')

        tk.Frame(out_row, bg=self._c('LINE'), width=1, height=18).grid(row=0, column=7, padx=8)

        confirm_chk = ttk.Checkbutton(out_row, text='已核对参数', variable=self.confirmed_var, style='SheetPage.TCheckbutton')
        confirm_chk.grid(row=0, column=8, sticky='w', padx=(0, 10))
        self._attach_tooltip(confirm_chk, '确认已核对勾选零件、板厚与折弯扣除')

        self.generate_btn = self.button(out_row, '生成 3D 钣金模型', self.generate_selected, variant='primary', padx=16, pady=6, size=9)
        self.generate_btn.configure(state='disabled')
        self.generate_btn.grid(row=0, column=9, sticky='e')

        self.result_bar = tk.Frame(
            bot_inner,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=8,
            pady=5,
        )
        self.result_summary_var = tk.StringVar(value='')
        self.result_label = self.label(self.result_bar, '', textvariable=self.result_summary_var, size=8, bold=True, bg_key='SURFACE2', color_key='INK')
        self.result_label.pack(side='left', padx=(0, 8))
        self.result_btn_frame = tk.Frame(self.result_bar, bg=self._c('SURFACE2'))
        self.result_btn_frame.pack(side='left', fill='x', expand=True)
        self.button(self.result_bar, '×', self.hide_generation_result, variant='chip', padx=6, pady=1, size=8).pack(side='right')

        for w in (self.frame, self.tree, self.canvas):
            w.bind('<Control-z>', lambda _e: (self.undo_sheet_edit(), 'break')[1], add='+')

        self.source_var.trace_add('write', self._source_changed)
        self._on_bend_params_changed()
        self._draw_canvas()

    def _sync_rhead_responsive(self, event: Any = None) -> None:
        leg = getattr(self, '_legend_frame', None)
        if leg is None or not leg.winfo_exists():
            return
        w = int(getattr(event, 'width', 0) or 0)
        if w <= 1:
            return
        if w < 640 and leg.winfo_manager():
            leg.pack_forget()
        elif w >= 660 and not leg.winfo_manager():
            leg.pack(side='left')

    def _toggle_parts(self):
        panes = self.workspace_panes
        if str(self.parts_pane) in tuple(map(str, panes.panes())):
            panes.forget(self.parts_pane)
        else:
            avail = max(panes.winfo_width(), 500)
            target_w = min(360, max(220, int(avail * 0.44)))
            panes.add(self.parts_pane, before=panes.panes()[0], minsize=210, width=target_w)
        self._sync_parts_toggle_label()

    def _sync_parts_toggle_label(self) -> None:
        if not hasattr(self, 'parts_toggle') or not hasattr(self, 'workspace_panes'):
            return
        opened = str(self.parts_pane) in tuple(map(str, self.workspace_panes.panes()))
        excluded_frames = [c for c in self._candidates if self._is_text_frame(c)]
        if hasattr(self, 'excluded_frames_btn'):
            if excluded_frames:
                self.excluded_frames_btn.configure(text=f'排除 {len(excluded_frames)} 框 · 核对')
                if hasattr(self, 'set_button_variant'):
                    self.set_button_variant(self.excluded_frames_btn, 'accent')
                if not self.excluded_frames_btn.winfo_manager():
                    self.excluded_frames_btn.pack(side='left', padx=(6, 0), after=self.parts_toggle)
            elif self.excluded_frames_btn.winfo_manager():
                self.excluded_frames_btn.pack_forget()
        if opened:
            self.parts_toggle.configure(text='‹ 收起列表')
        else:
            real = [c for c in self._candidates if not self._is_text_frame(c)]
            sel_cnt = sum(1 for c in real if str(c['label']) in self.checked_labels)
            missing_bend_cnt = len(self._missing_bend_rule_candidates())
            parts = []
            if real:
                parts.append(f'零件列表 {sel_cnt}/{len(real)}')
            else:
                parts.append('零件列表')
            if excluded_frames:
                parts.append(f'· 排除{len(excluded_frames)}框')
            if missing_bend_cnt > 0:
                parts.append(f'(⚠{missing_bend_cnt})')
            parts.append('›')
            self.parts_toggle.configure(text=' '.join(parts))
        self._sync_next_issue_button()

    def _pending_attention_profiles(self) -> list[int]:
        """Return profiles that need operator review (missing/conflict thickness, missing bend, unconfirmed draft, or unreviewed frame)."""
        out: list[int] = []
        for c in self._candidates:
            prof = int(c.get('profile', 0))
            if self._is_text_frame(c):
                if prof not in self.part_text_frame_overrides:
                    out.append(prof)
                continue
            if str(c.get('label') or '') not in self.checked_labels:
                continue
            if (c.get('thickness_mm') is None or c.get('thickness_conflict')) and prof not in self.part_thickness_overrides:
                out.append(prof)
                continue
            if prof in self.length_drafts and prof not in self.confirmed_lengths:
                out.append(prof)
                continue
            st = self._inspect_part_bend_status(c)['status']
            if st in {'missing_rule', 'unconfirmed_rule', 'ambiguous_rules', 'explicit_empty', 'explicit_invalid', 'no_thickness'}:
                out.append(prof)
        return out

    def _sync_next_issue_button(self) -> None:
        btn = getattr(self, 'next_issue_btn', None)
        if btn is None:
            return
        if not self._candidates:
            btn.configure(text='待载入')
            if hasattr(self, 'set_button_variant'):
                self.set_button_variant(btn, 'chip')
            return
        pending = self._pending_attention_profiles()
        if pending:
            btn.configure(text=f'下一待核 ({len(pending)})')
            if hasattr(self, 'set_button_variant'):
                self.set_button_variant(btn, 'accent')
        else:
            btn.configure(text='✓ 全部就绪')
            if hasattr(self, 'set_button_variant'):
                self.set_button_variant(btn, 'chip')

    def focus_profile_on_canvas(self, prof: int, *, zoom_to_part: bool = False) -> bool:
        """Select a contour and pan/optionally zoom the canvas so its bounding box is centered."""
        cand = self._by_profile.get(prof)
        if not cand:
            return False
        self.selected_profile = prof
        if prof in self._iid_by_profile:
            iid = self._iid_by_profile[prof]
            self.tree.selection_remove(*self.tree.selection())
            if iid in self.tree.get_children():
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self.tree.see(iid)
        self._show_length(prof)
        b = cand.get('bounds_mm')
        wb = self._world_bounds
        if b and len(b) == 4 and wb:
            x0, y0, x1, y1 = wb
            cw = max(self.canvas.winfo_width(), 320)
            ch = max(self.canvas.winfo_height(), 220)
            base_scale = min(max(cw - 56, 1) / max(x1 - x0, 1e-6), max(ch - 56, 1) / max(y1 - y0, 1e-6))
            if zoom_to_part:
                pw = max(float(b[2]) - float(b[0]), 1.0)
                ph = max(float(b[3]) - float(b[1]), 1.0)
                fit_part = min(max(cw * 0.62, 1) / pw, max(ch * 0.62, 1) / ph)
                self._zoom = max(0.3, min(12.0, fit_part / max(base_scale, 1e-9)))
            scale = base_scale * self._zoom
            cx = (float(b[0]) + float(b[2])) / 2.0
            cy = (float(b[1]) + float(b[3])) / 2.0
            pad_x = 20.0
            self._pan_x = (cw / 2.0) - (pad_x + (cx - x0) * scale)
            self._pan_y = (ch / 2.0) - (ch - 20.0 - (cy - y0) * scale)
        self._frame_toolbar_open = bool(self._is_text_frame(cand))
        if not self._frame_toolbar_open and hasattr(self, 'frame_choice_toolbar'):
            self.frame_choice_toolbar.place_forget()
        self._refresh_inspector()
        self._draw_canvas()
        return True

    def step_part_selection(self, delta: int) -> int | None:
        if not self._candidates:
            return None
        ordered = [int(c['profile']) for c in self._candidates]
        if self.selected_profile in ordered:
            idx = (ordered.index(self.selected_profile) + int(delta)) % len(ordered)
        else:
            idx = 0
        target = ordered[idx]
        self.focus_profile_on_canvas(target, zoom_to_part=False)
        return target

    def jump_to_next_pending_part(self) -> int | None:
        pending = self._pending_attention_profiles()
        if not pending:
            self.summary_var.set('全部已选零件均已核对就绪，可直接点击「生成 3D 钣金模型」。')
            return None
        if self.selected_profile in pending:
            target = pending[(pending.index(self.selected_profile) + 1) % len(pending)]
        else:
            target = pending[0]
        self.focus_profile_on_canvas(target, zoom_to_part=True)
        return target

    def cycle_excluded_text_frames(self) -> int | None:
        frames = [int(c['profile']) for c in self._candidates if self._is_text_frame(c)]
        if not frames:
            return None
        idx = self._excluded_frame_cursor % len(frames)
        self._excluded_frame_cursor = (idx + 1) % len(frames)
        target = frames[idx]
        self.focus_profile_on_canvas(target, zoom_to_part=True)
        self._frame_toolbar_open = True
        self._draw_canvas()
        return target

    def _apply_tree_filter(self, *_args):
        query = self.search_var.get().strip().casefold()
        for profile, iid in self._iid_by_profile.items():
            candidate = self._by_profile[profile]
            warning = not self._is_text_frame(candidate) and self._effective_has_warning(candidate)
            values = self.tree.item(iid, 'values')
            if (not self.warn_only_var.get() or warning) and any(query in str(v).casefold() for v in values[1:]):
                self.tree.move(iid, '', 'end')
            else:
                self.tree.detach(iid)
        self.apply_tree_stripes(self.tree)

    def _is_text_frame(self, candidate: dict[str, Any]) -> bool:
        prof = int(candidate.get('profile', 0))
        if prof in getattr(self, 'part_text_frame_overrides', {}):
            return bool(self.part_text_frame_overrides[prof])
        return bool(candidate.get('text_frame'))

    def _on_canvas_right_click(self, event: Any) -> None:
        prof = self._profile_at(event.x, event.y)
        if prof is None or prof not in self._by_profile:
            return
        self._canvas_ctx_profile = prof
        cand = self._by_profile[prof]
        if prof in self._iid_by_profile:
            iid = self._iid_by_profile[prof]
            self.tree.selection_remove(*self.tree.selection())
            if iid in self.tree.get_children():
                self.tree.selection_set(iid)
                self.tree.focus(iid)
        self.selected_profile = prof
        self._refresh_inspector()
        self._draw_canvas()
        is_frame = self._is_text_frame(cand)
        has_bends = bool(cand.get('bend_indices')) and not is_frame
        self.canvas_context_menu.entryconfigure('设为零件（参与生成）', state='normal' if is_frame else 'disabled')
        self.canvas_context_menu.entryconfigure('设为文字框（排除）', state='normal' if not is_frame else 'disabled')
        likely_frames = self._likely_sheet_text_frames()
        self.canvas_context_menu.entryconfigure('将全部含折弯/板厚文字框设为零件', state='normal' if likely_frames else 'disabled')
        self.canvas_context_menu.entryconfigure('填写本件折弯参数…', state='normal' if has_bends else 'disabled')
        try:
            self.canvas_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.canvas_context_menu.grab_release()

    def _ctx_open_bend_confirm(self) -> None:
        prof = self._canvas_ctx_profile
        if prof is None or prof not in self._by_profile:
            return
        self.selected_profile = prof
        self.open_bend_confirm_for_selected()

    def _likely_sheet_text_frames(self) -> list[dict[str, Any]]:
        """返回被默认排除为文字框、但具备折弯线或板厚标注等钣金几何特征的候选。"""
        out: list[dict[str, Any]] = []
        for c in self._candidates:
            if not self._is_text_frame(c):
                continue
            bend_cnt = int(c.get('bend_count') or len(c.get('bend_segments') or ()) or len(c.get('bend_indices') or ()))
            if bend_cnt > 0 or c.get('thickness_mm') is not None:
                out.append(c)
        return out

    def promote_likely_text_frames_to_parts(self) -> int:
        """一键将全部含折弯线或板厚标注的疑似文字框转为实体零件（支持单步 Ctrl+Z 撤销）。"""
        targets = self._likely_sheet_text_frames()
        if not targets:
            return 0
        self._push_sheet_undo_snapshot()
        promoted = 0
        for cand in targets:
            prof = int(cand['profile'])
            self.part_text_frame_overrides[prof] = False
            label = str(cand.get('label') or '')
            if label and not cand.get('line_role_pending'):
                self.checked_labels.add(label)
            promoted += 1
        self._frame_toolbar_open = False
        if hasattr(self, 'frame_choice_toolbar'):
            self.frame_choice_toolbar.place_forget()
        self.confirmed_var.set(False)
        self._batch_bend_statuses = self._compute_bend_statuses_for_all()
        try:
            self._refresh_all_tree_bend_rows()
            for cand in targets:
                prof = int(cand['profile'])
                iid = self._iid_by_profile.get(prof)
                if iid:
                    vals = list(self.tree.item(iid, 'values'))
                    if vals:
                        vals[0] = '☑' if str(cand.get('label') or '') in self.checked_labels else '☐'
                        self.tree.item(iid, values=tuple(vals))
                self._refresh_tree_row_thickness(prof)
        except Exception:
            pass
        self._refresh_counts()
        self._sync_parts_toggle_label()
        self._refresh_inspector()
        self._draw_canvas()
        self.summary_var.set(f'已将 {promoted} 个含折弯/板厚特征的框恢复为实体零件（Ctrl+Z 可一键撤销）。')
        return promoted

    def set_part_text_frame(self, prof: int, is_frame: bool) -> None:
        """由操作员显式切换某个轮廓为「零件」或「文字框」，支持 Ctrl+Z 撤销。"""
        cand = self._by_profile.get(prof)
        if not cand:
            return
        target = bool(is_frame)
        if self._is_text_frame(cand) == target:
            self._frame_toolbar_open = False
            if hasattr(self, 'frame_choice_toolbar'):
                self.frame_choice_toolbar.place_forget()
            self._draw_canvas()
            return
        self._push_sheet_undo_snapshot()
        self.part_text_frame_overrides[prof] = target
        label = str(cand.get('label') or '')
        if target:
            self.checked_labels.discard(label)
            self.length_drafts.pop(prof, None)
            self.confirmed_lengths.discard(prof)
            self.last_confirmed_length.pop(prof, None)
            self.part_bend_overrides.pop(prof, None)
            self._toolbar_open = False
            self._frame_toolbar_open = False
        else:
            if not cand.get('line_role_pending'):
                self.checked_labels.add(label)
            self._frame_toolbar_open = False
            if hasattr(self, 'frame_choice_toolbar'):
                self.frame_choice_toolbar.place_forget()
        self.confirmed_var.set(False)
        self._batch_bend_statuses = self._compute_bend_statuses_for_all()
        try:
            self._refresh_all_tree_bend_rows()
            iid = self._iid_by_profile.get(prof)
            if iid:
                vals = list(self.tree.item(iid, 'values'))
                vals[0] = '☑' if label in self.checked_labels else '☐'
                vals[2] = cand.get('size_hint') or vals[2]
                self.tree.item(iid, values=vals)
            self._show_length(prof)
            self._refresh_counts()
            self._refresh_inspector()
            self._draw_canvas()
        finally:
            self._batch_bend_statuses = None
            self._batch_cov_memo = None
            self._batch_shop_snap = None

    def _toggle_bend_details(self) -> None:
        self._bend_details_open = not self._bend_details_open
        if self._bend_details_open:
            self._bend_details_toggle_btn.configure(text='▾ 收起本厂表与换算详情')
            self._bend_details_panel.pack(fill='x', pady=(4, 0))
        else:
            self._bend_details_toggle_btn.configure(text='▸ 查看本厂表与换算详情')
            self._bend_details_panel.pack_forget()

    def _toggle_evidence_drawer(self) -> None:
        self._evidence_drawer_open = not self._evidence_drawer_open
        if self._evidence_drawer_open:
            self._evidence_toggle_btn.configure(text='▾ 收起缩放规则与原图依据')
            self._evidence_drawer.grid(row=11, column=0, sticky='ew', pady=(2, 4))
        else:
            self._evidence_toggle_btn.configure(text='▸ 缩放规则与原图依据')
            self._evidence_drawer.grid_remove()

    def _set_adv_params_open(self, opened: bool, *, by_user: bool = False) -> None:
        if by_user:
            self._adv_params_user_toggled = True
        self._adv_params_open = bool(opened)
        if not hasattr(self, '_adv_params_row'):
            return
        if self._adv_params_open:
            self._adv_params_row.grid(row=3, column=0, sticky='ew', pady=(5, 0))
            if hasattr(self, 'adv_params_btn'):
                self.adv_params_btn.configure(text='收起参数 ▴')
        else:
            self._adv_params_row.grid_remove()
            if hasattr(self, 'adv_params_btn'):
                self.adv_params_btn.configure(text='更多参数 ▾')

    def _toggle_adv_params(self) -> None:
        self._set_adv_params_open(not self._adv_params_open, by_user=True)

    def _switch_global_bend_choice(self, choice: str) -> None:
        if choice == 'default':
            self.bend_mode_var.set(_BEND_MODE_CHOICES[0][0])
            self.bend_value_var.set('')
        else:
            if self._current_bend_mode_key() == 'factory_table':
                self.bend_mode_var.set(_BEND_MODE_CHOICES[1][0])
            try:
                if self.bend_value_entry.winfo_exists():
                    self.bend_value_entry.focus_set()
            except Exception:
                pass

    def _use_default_bend_for_selected(self) -> None:
        prof = self.selected_profile
        changed = False
        if prof is not None and prof in self.part_bend_overrides:
            self._push_sheet_undo_snapshot()
            self.part_bend_overrides.pop(prof, None)
            changed = True
        if self._current_bend_mode_key() != 'factory_table':
            self.bend_mode_var.set(_BEND_MODE_CHOICES[0][0])
            self.bend_value_var.set('')
            changed = True
        if changed:
            self.confirmed_var.set(False)
            self._schedule_bend_ui_refresh()

    def _use_custom_bend_for_selected(self) -> None:
        prof = self.selected_profile
        cand = self._by_profile.get(prof) if prof is not None else None
        if cand and not self._is_text_frame(cand) and cand.get('bend_indices'):
            if self._current_bend_mode_key() == 'factory_table':
                res = self.open_bend_confirm_for_selected(allow_ready=True)
                if res is None:
                    return
                return
        self._switch_global_bend_choice('custom')

    def _on_bend_status_clicked(self) -> None:
        if self._current_bend_mode_key() == 'factory_table' and self._candidates:
            if self._missing_bend_rule_candidates():
                self.open_bend_confirm_for_selected()

    def _sync_bend_seg_visuals(self) -> None:
        if not hasattr(self, 'bend_default_btn') or not hasattr(self, 'bend_custom_btn'):
            return
        is_default = self._current_bend_mode_key() == 'factory_table'
        if hasattr(self, 'set_button_variant'):
            self.set_button_variant(self.bend_default_btn, 'accent' if is_default else 'chip')
            self.set_button_variant(self.bend_custom_btn, 'chip' if is_default else 'accent')
        self.bend_default_btn.configure(font=(self.family, 8, 'bold' if is_default else 'normal'))
        self.bend_custom_btn.configure(font=(self.family, 8, 'normal' if is_default else 'bold'))

    def _invalidate_confirmation(self, *_args: Any) -> None:
        self.confirmed_var.set(False)

    @staticmethod
    def _has_warning(candidate: dict[str, Any]) -> bool:
        return bool(candidate.get('thickness_conflict') or candidate.get('has_local_special_note')
                    or candidate.get('line_role_pending') or candidate.get('thickness_mm') is None)

    def _current_bend_mode_key(self) -> str:
        raw = self.bend_mode_var.get().strip() if hasattr(self, 'bend_mode_var') else ''
        return _BEND_MODE_KEY_BY_LABEL.get(raw, 'factory_table')

    def _parsed_bend_geom(self) -> tuple[float | None, float | None]:
        try:
            r_val = float(self.radius_var.get().strip())
            a_val = float(self.angle_var.get().strip())
            if not (math.isfinite(r_val) and r_val > 0 and math.isfinite(a_val) and 0 < a_val < 180):
                return None, None
            return r_val, a_val
        except Exception:
            return None, None

    def _effective_thickness_and_origin(self, prof: int | None, cand: dict[str, Any]) -> tuple[float | None, str, str]:
        if prof is not None and prof in self.part_thickness_overrides:
            return float(self.part_thickness_overrides[prof]), '本件指定', 'explicit_part_override'
        if cand.get('thickness_mm') is not None and not cand.get('thickness_conflict'):
            try:
                tv = float(cand['thickness_mm'])
                if math.isfinite(tv) and tv > 0:
                    src = str(cand.get('thickness_source') or '图面标注')
                    return tv, f'图面识别 ({src})', src
            except (TypeError, ValueError):
                pass
        raw = self.thickness_var.get().strip() if hasattr(self, 'thickness_var') else ''
        if raw:
            try:
                tv = float(raw)
                if math.isfinite(tv) and tv > 0:
                    return tv, '底部默认', 'explicit_operator_default'
            except ValueError:
                pass
        return None, '未定', ''

    def _attach_tooltip(self, widget: Any, text: str, *, delay_ms: int = 380) -> None:
        """为紧凑胶囊按钮绑定轻量 Apple 风格悬停提示（随当前主题同步色值）。"""
        tk = self.tk
        state: dict[str, Any] = {'after_id': None, 'win': None}

        def hide(_e: Any = None) -> None:
            aid = state.get('after_id')
            if aid is not None:
                state['after_id'] = None
                try:
                    widget.after_cancel(aid)
                except Exception:
                    pass
            win = state.get('win')
            if win is not None:
                state['win'] = None
                try:
                    if win.winfo_exists():
                        win.destroy()
                except Exception:
                    pass

        def show() -> None:
            state['after_id'] = None
            try:
                if not widget.winfo_exists() or not widget.winfo_ismapped():
                    return
                x = widget.winfo_rootx() + 8
                y = widget.winfo_rooty() + widget.winfo_height() + 4
                tip = tk.Toplevel(widget)
                tip.wm_overrideredirect(True)
                tip.wm_geometry(f'+{int(x)}+{int(y)}')
                wrap = tk.Frame(
                    tip,
                    bg=self._c('SURFACE_ELEVATED'),
                    highlightbackground=self._c('LINE_STRONG'),
                    highlightthickness=1,
                    padx=9,
                    pady=5,
                )
                wrap.pack(fill='both', expand=True)
                tk.Label(
                    wrap,
                    text=text,
                    bg=self._c('SURFACE_ELEVATED'),
                    fg=self._c('INK'),
                    font=(self.family, 8),
                    justify='left',
                    wraplength=280,
                ).pack(anchor='w')
                state['win'] = tip
            except Exception:
                hide()

        def on_enter(_e: Any) -> None:
            hide()
            try:
                if widget.winfo_exists():
                    state['after_id'] = widget.after(delay_ms, show)
            except Exception:
                pass

        widget.bind('<Enter>', on_enter, add='+')
        widget.bind('<Leave>', hide, add='+')
        widget.bind('<ButtonPress>', hide, add='+')
        widget.bind('<Destroy>', hide, add='+')
        self._tooltip_cleanups.append(hide)

    def _on_insp_mousewheel(self, event: Any) -> str | None:
        try:
            if not hasattr(self, '_insp_canvas') or not self._insp_canvas.winfo_exists():
                return None
            if self._insp_body.winfo_reqheight() <= self._insp_canvas.winfo_height() + 2:
                return None
            delta = getattr(event, 'delta', 0)
            if delta:
                self._insp_canvas.yview_scroll(int(-1 * (delta / 120)) or (-1 if delta > 0 else 1), 'units')
                return 'break'
        except Exception:
            pass
        return None

    def _bind_insp_wheel(self, widget: Any) -> None:
        """为右侧检视器非下拉控件绑定滚轮滚动，避免误触 Combobox。"""
        from ui.pill_button import PillButton

        if isinstance(widget, self.ttk.Combobox):
            return
        try:
            widget.bind('<MouseWheel>', self._on_insp_mousewheel, add='+')
        except Exception:
            pass
        if isinstance(widget, PillButton):
            try:
                widget._sw_surface.bind('<MouseWheel>', self._on_insp_mousewheel, add='+')
            except Exception:
                pass
            return
        try:
            for child in widget.winfo_children():
                if getattr(child, '_sw_is_glass_canvas', False):
                    continue
                self._bind_insp_wheel(child)
        except Exception:
            pass

    def _on_page_destroy(self, _event: Any = None) -> None:
        for hide_fn in list(getattr(self, '_tooltip_cleanups', ())):
            try:
                hide_fn()
            except Exception:
                pass
        self._tooltip_cleanups.clear()
        for attr, widget in (
            ('_bend_refresh_after', getattr(self, 'frame', None)),
            ('_canvas_redraw_after', getattr(self, 'canvas', None)),
            ('_preview_after', getattr(self, 'canvas', None)),
            ('_inspect_poll_id', getattr(self, 'frame', None)),
        ):
            aid = getattr(self, attr, None)
            if aid is not None:
                setattr(self, attr, None)
                if widget is not None:
                    try:
                        widget.after_cancel(aid)
                    except Exception:
                        pass

    def _schedule_canvas_redraw(self) -> None:
        if getattr(self, '_canvas_redraw_after', None) is not None:
            return
        try:
            if not self.canvas.winfo_exists():
                return
            self._canvas_redraw_after = self.canvas.after_idle(self._flush_canvas_redraw)
        except Exception:
            self._draw_canvas()

    def _flush_canvas_redraw(self) -> None:
        self._canvas_redraw_after = None
        try:
            if self.canvas.winfo_exists():
                self._draw_canvas()
        except Exception:
            pass

    @staticmethod
    def _get_shop_table_snapshot() -> Any:
        try:
            import factory_bend_rules as _fbr

            getter = getattr(_fbr, 'get_active_shop_table_snapshot', None)
            if callable(getter):
                return getter()
            loader = getattr(_fbr, '_load_active_shop_table', None)
            if callable(loader):
                return loader()
        except Exception:
            pass
        return None

    def _compute_bend_statuses_for_all(self) -> dict[int, dict[str, Any]]:
        snap = self._get_shop_table_snapshot()
        cov_memo: dict[tuple[float, float, float], dict[str, Any]] = {}
        self._batch_cov_memo = cov_memo
        self._batch_shop_snap = snap
        statuses: dict[int, dict[str, Any]] = {}
        for cand in self._candidates:
            prof = int(cand.get('profile', 0))
            statuses[prof] = self._inspect_part_bend_status(
                cand,
                shop_table_snapshot=snap,
                cov_memo=cov_memo,
            )
        return statuses

    def _inspect_part_bend_status(
        self,
        cand: dict[str, Any],
        *,
        shop_table_snapshot: Any = None,
        cov_memo: dict[tuple[float, float, float], dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        prof = int(cand.get('profile', 0))
        if (
            shop_table_snapshot is None
            and cov_memo is None
            and self._batch_bend_statuses is not None
            and cand is self._by_profile.get(prof)
            and prof in self._batch_bend_statuses
        ):
            return self._batch_bend_statuses[prof]
        if shop_table_snapshot is None:
            shop_table_snapshot = getattr(self, '_batch_shop_snap', None)
        if cov_memo is None:
            cov_memo = getattr(self, '_batch_cov_memo', None)
        if self._is_text_frame(cand):
            return {'status': 'frame', 'short': '', 'detail': '已设为文字框'}
        bends = len(cand.get('bend_indices') or ()) or int(cand.get('candidate_bend_count', 0) or 0)
        if bends <= 0:
            return {'status': 'flat', 'short': '', 'detail': '平板件（无折弯线，无需折弯规则）'}

        eff_t, origin_lbl, raw_src = self._effective_thickness_and_origin(prof, cand)
        r_val, a_val = self._parsed_bend_geom()
        if eff_t is None:
            return {
                'status': 'no_thickness',
                'short': '',
                'detail': '板厚尚未确定，待填板厚后自动核对折弯规则。',
                'bend_count': bends,
            }
        if r_val is None or a_val is None:
            return {
                'status': 'invalid_geom',
                'short': '⚠ 内R/角度无效',
                'detail': '折弯内半径必须 > 0 且角度在 0°~180° 之间。',
                'thickness_mm': eff_t,
                'thickness_origin': origin_lbl,
                'thickness_source': raw_src,
                'bend_count': bends,
            }

        mode = self._current_bend_mode_key()
        if mode == 'factory_table' and prof in self.part_bend_overrides:
            ov = self.part_bend_overrides[prof]
            try:
                from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters

                ov_mode = str(ov.get('mode') or 'bend_deduction')
                kw: dict[str, Any] = {'thickness_mm': eff_t, 'radius_mm': r_val, 'angle_degrees': a_val}
                if ov_mode == 'k_factor':
                    kw['k_factor'] = float(ov['k_factor'])
                elif ov_mode == 'bend_allowance':
                    kw['bend_allowance_mm'] = float(ov['bend_allowance_mm'])
                else:
                    kw['bend_deduction_mm'] = float(ov['bend_deduction_mm'])
                conv = safe_convert_bend_parameters(**kw)
                warns = list(conv.get('physical_warnings') or ())
                return {
                    'status': 'explicit_warn' if warns else 'ready',
                    'short': f"✓ 本件BD={conv['bend_deduction_mm']:g} / K≈{conv['k_factor']:.2f}",
                    'detail': (
                        f"生效板厚 {eff_t:g}mm（{origin_lbl}）· R{r_val:g} / {a_val:g}°\n"
                        f"本次逐件覆写：BD={conv['bend_deduction_mm']:.2f}mm ({conv['deduction_factor']:.2f}×t) · "
                        f"BA={conv['bend_allowance_mm']:.2f}mm · 等效K={conv['k_factor']:.3f}"
                        + (f"\n⚠ {'；'.join(warns)}" if warns else '')
                    ),
                    'thickness_mm': eff_t,
                    'thickness_origin': origin_lbl,
                    'thickness_source': raw_src,
                    'radius_mm': r_val,
                    'angle_degrees': a_val,
                    'bend_count': bends,
                    'converted': conv,
                }
            except Exception as exc:
                return {
                    'status': 'explicit_invalid',
                    'short': '⚠ 逐件折弯覆写无效',
                    'detail': f'逐件折弯覆写无效：{exc}',
                    'thickness_mm': eff_t,
                    'thickness_origin': origin_lbl,
                    'thickness_source': raw_src,
                    'radius_mm': r_val,
                    'angle_degrees': a_val,
                    'bend_count': bends,
                }
        if mode != 'factory_table':
            raw_v = self.bend_value_var.get().strip()
            if not raw_v:
                return {
                    'status': 'explicit_empty',
                    'short': f'⚠ 待填{_BEND_MODE_LABEL_BY_KEY.get(mode, mode)}',
                    'detail': f'生效板厚 {eff_t:g}mm（{origin_lbl}）· R{r_val:g} / {a_val:g}°\n已选「{_BEND_MODE_LABEL_BY_KEY.get(mode, mode)}」，请在底部填入数值（严禁默认猜测）。',
                    'thickness_mm': eff_t,
                    'thickness_origin': origin_lbl,
                    'thickness_source': raw_src,
                    'radius_mm': r_val,
                    'angle_degrees': a_val,
                    'bend_count': bends,
                }
            try:
                from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters

                num = float(raw_v)
                kw: dict[str, Any] = {'thickness_mm': eff_t, 'radius_mm': r_val, 'angle_degrees': a_val}
                if mode == 'k_factor':
                    kw['k_factor'] = num
                elif mode == 'bend_allowance':
                    kw['bend_allowance_mm'] = num
                else:
                    kw['bend_deduction_mm'] = num
                conv = safe_convert_bend_parameters(**kw)
                warns = list(conv.get('physical_warnings') or ())
                return {
                    'status': 'explicit_warn' if warns else 'ready',
                    'short': f"显式 BD={conv['bend_deduction_mm']:g} / K≈{conv['k_factor']:.2f}",
                    'detail': (
                        f"生效板厚 {eff_t:g}mm（{origin_lbl}）· R{r_val:g} / {a_val:g}°\n"
                        f"显式模式：BD={conv['bend_deduction_mm']:.2f}mm ({conv['deduction_factor']:.2f}×t) · "
                        f"BA={conv['bend_allowance_mm']:.2f}mm · 等效K={conv['k_factor']:.3f}"
                        + (f"\n⚠ {'；'.join(warns)}" if warns else '')
                    ),
                    'thickness_mm': eff_t,
                    'thickness_origin': origin_lbl,
                    'thickness_source': raw_src,
                    'radius_mm': r_val,
                    'angle_degrees': a_val,
                    'bend_count': bends,
                    'converted': conv,
                }
            except Exception as exc:
                return {
                    'status': 'explicit_invalid',
                    'short': '⚠ 折弯系数无效',
                    'detail': f'显式折弯参数无效：{exc}',
                    'thickness_mm': eff_t,
                    'thickness_origin': origin_lbl,
                    'thickness_source': raw_src,
                    'radius_mm': r_val,
                    'angle_degrees': a_val,
                    'bend_count': bends,
                }

        # 本厂扣除表严格命中检查（批次内按 (t, R, a) 去重复用，零重复读盘）
        geom_key = (round(eff_t, 6), round(r_val, 6), round(a_val, 6))
        cov: dict[str, Any] | None = cov_memo.get(geom_key) if cov_memo is not None else None
        if cov is None:
            try:
                from factory_bend_rules import inspect_shop_bend_coverage

                if shop_table_snapshot is not None:
                    try:
                        cov = inspect_shop_bend_coverage(eff_t, r_val, a_val, reverse=False, active_table=shop_table_snapshot)
                    except TypeError:
                        cov = inspect_shop_bend_coverage(eff_t, r_val, a_val, reverse=False)
                else:
                    cov = inspect_shop_bend_coverage(eff_t, r_val, a_val, reverse=False)
            except Exception:
                cov = None

            if cov is None:
                try:
                    from factory_craft_settings import match_craft_bend_rule
                    from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters

                    hit = match_craft_bend_rule(eff_t, r_val, a_val)
                    if hit.get('matched') and hit.get('confirmed'):
                        bd = float(hit['deduction_mm'])
                        conv = safe_convert_bend_parameters(
                            thickness_mm=eff_t,
                            radius_mm=r_val,
                            angle_degrees=a_val,
                            bend_deduction_mm=bd,
                        )
                        cov = {
                            'status': 'ready',
                            'rule': hit.get('rule'),
                            'deduction_mm': bd,
                            'equivalent_k': conv['k_factor'],
                            'bend_allowance_mm': conv['bend_allowance_mm'],
                            'deduction_factor': conv['deduction_factor'],
                            'message': hit.get('label', ''),
                        }
                    elif hit.get('matched') and not hit.get('confirmed'):
                        cov = {
                            'status': 'unconfirmed_rule',
                            'rule': hit.get('rule'),
                            'message': f'本厂扣除表规则未工程确认 ({eff_t:g}mm / R{r_val:g} / {a_val:g}°)',
                        }
                    else:
                        cov = {
                            'status': hit.get('status') if hit.get('status') == 'ambiguous_rules' else 'missing_rule',
                            'message': f'本厂扣除表未覆盖 ({eff_t:g}mm / R{r_val:g} / {a_val:g}°)',
                        }
                except Exception as exc:
                    cov = {'status': 'missing_rule', 'message': str(exc)}
            if cov_memo is not None and cov is not None:
                cov_memo[geom_key] = cov

        st = str(cov.get('status') or 'missing_rule')
        if st == 'ready':
            bd = float(cov['deduction_mm'])
            eq_k = float(cov.get('equivalent_k') or 0.0)
            ba = float(cov.get('bend_allowance_mm') or 0.0)
            ratio = float(cov.get('deduction_factor') or (bd / eff_t))
            rid = str((cov.get('rule') or {}).get('id') or '')
            return {
                'status': 'ready',
                'short': f'✓ BD={bd:g} / K≈{eq_k:.2f}',
                'detail': (
                    f'生效板厚 {eff_t:g}mm（{origin_lbl}）· R{r_val:g} / {a_val:g}°\n'
                    f'命中 {rid or "本厂规则"}：BD={bd:g}mm ({ratio:.2f}×t) · BA={ba:.2f}mm · 等效K={eq_k:.3f}'
                ),
                'thickness_mm': eff_t,
                'thickness_origin': origin_lbl,
                'thickness_source': raw_src,
                'radius_mm': r_val,
                'angle_degrees': a_val,
                'bend_count': bends,
                'coverage': cov,
            }
        reason_short = '未确认规则' if st == 'unconfirmed_rule' else ('规则重复' if st == 'ambiguous_rules' else '缺规则')
        return {
            'status': st,
            'short': f'⚠ {reason_short}(t={eff_t:g}/R{r_val:g}/{a_val:g}°)',
            'detail': (
                f'生效板厚 {eff_t:g}mm（{origin_lbl}）· R{r_val:g} / {a_val:g}°\n'
                f'⚠ {cov.get("message") or "本厂扣除表未覆盖该规格，生成前将引导确认"}'
            ),
            'thickness_mm': eff_t,
            'thickness_origin': origin_lbl,
            'thickness_source': raw_src,
            'radius_mm': r_val,
            'angle_degrees': a_val,
            'bend_count': bends,
            'coverage': cov,
        }

    def _missing_bend_rule_candidates(self, pool: list[dict[str, Any]] | None = None) -> list[dict[str, Any]]:
        if pool is None:
            real = [c for c in self._candidates if not self._is_text_frame(c)]
            selected = [c for c in real if str(c['label']) in self.checked_labels]
            pool = selected or real
        missing: list[dict[str, Any]] = []
        for cand in pool:
            st = self._inspect_part_bend_status(cand)
            if st['status'] in {'missing_rule', 'unconfirmed_rule', 'ambiguous_rules', 'explicit_empty', 'explicit_invalid'}:
                missing.append({'cand': cand, 'bend_status': st})
        return missing

    def _effective_has_warning(self, candidate: dict[str, Any]) -> bool:
        prof = int(candidate.get('profile', 0))
        resolved_thk = (candidate.get('thickness_mm') is not None and not candidate.get('thickness_conflict')) or (
            prof in self.part_thickness_overrides
        )
        bend_missing = False
        bends = len(candidate.get('bend_indices') or ()) or int(candidate.get('candidate_bend_count', 0) or 0)
        if bends > 0 and not self._is_text_frame(candidate):
            st = self._inspect_part_bend_status(candidate)['status']
            bend_missing = st in {'missing_rule', 'unconfirmed_rule', 'ambiguous_rules', 'explicit_empty', 'explicit_invalid'}
        return bool(not resolved_thk or candidate.get('has_local_special_note') or candidate.get('line_role_pending') or bend_missing)

    def _source_changed(self, *_args: Any) -> None:
        self._inspect_token += 1
        self._busy_flag = False
        self.thickness_var.set('')
        self.bend_mode_var.set(_BEND_MODE_CHOICES[0][0])
        self.bend_value_var.set('')
        self.part_resize_modes.clear()
        self.part_thickness_overrides.clear()
        self.part_bend_overrides.clear()
        self.part_text_frame_overrides.clear()
        self._adv_params_user_toggled = False
        self._frame_toolbar_open = False
        if hasattr(self, 'frame_choice_toolbar'):
            self.frame_choice_toolbar.place_forget()
        self.hide_generation_result()
        self.drawing_menu.entryconfigure('重新识别', state='normal')
        if self.report:
            self._apply_report({})
        self.summary_var.set('请识别当前图纸。')

    def refresh_craft_reference(self, *, invalidate_confirm: bool = False) -> str:
        """从工艺参数配置刷新右侧只读折弯扣除提示，并同步更新零件规则命中状态。"""
        txt = '未配置已确认折弯扣除规则'
        try:
            from factory_craft_settings import load_craft_config
            rules = [
                r for r in (load_craft_config().get('bend_rules') or ())
                if isinstance(r, dict) and r.get('confirmed')
            ]
            if rules:
                txt = ' | '.join(
                    f"{float(r['thickness_mm']):g}→{float(r['deduction_mm']):g}"
                    for r in rules
                ) + ' mm'
        except Exception:
            pass
        try:
            if self.frame.winfo_exists():
                prev_confirmed = bool(self.confirmed_var.get())
                self.craft_ref_var.set(txt)
                if self._candidates:
                    self._batch_bend_statuses = self._compute_bend_statuses_for_all()
                    try:
                        self._refresh_all_tree_bend_rows()
                        self._refresh_counts()
                        self._refresh_inspector_bend_card()
                    finally:
                        self._batch_bend_statuses = None
                        self._batch_cov_memo = None
                        self._batch_shop_snap = None
                self._sync_bend_preview_bar()
                if invalidate_confirm:
                    self.confirmed_var.set(False)
                else:
                    self.confirmed_var.set(prev_confirmed)
        except Exception:
            pass
        return txt

    def _configure_page_ttk_styles(self, tokens: dict[str, str] | None = None) -> None:
        """为本页复选框配置深/浅色 Apple 风格样式，杜绝深色模式下出现纯白方框串色。"""
        t = tokens or self.tokens
        try:
            style = self.ttk.Style(self.frame)
            surface = t['SURFACE']
            surface2 = t['SURFACE2']
            surface3 = t['SURFACE3']
            ink = t['INK']
            ink3 = t['INK3']
            accent = t['ACCENT']
            btn_ink = t['BTN_INK']
            line_strong = t['LINE_STRONG']
            sname = 'SheetPage.TCheckbutton'
            style.configure(
                sname,
                background=surface,
                foreground=ink,
                font=(self.family, 9),
                padding=(2, 1),
            )
            try:
                style.configure(
                    sname,
                    indicatorbackground=surface2,
                    indicatorforeground=btn_ink,
                    indicatorcolor=surface2,
                    focuscolor=surface,
                    bordercolor=line_strong,
                )
                style.map(
                    sname,
                    background=[('active', surface), ('disabled', surface)],
                    foreground=[('disabled', ink3), ('active', ink)],
                    indicatorbackground=[('selected', accent), ('active', surface3)],
                    indicatorforeground=[('selected', btn_ink)],
                    indicatorcolor=[('selected', accent), ('active', surface3)],
                )
            except Exception:
                style.map(
                    sname,
                    background=[('active', surface), ('disabled', surface)],
                    foreground=[('disabled', ink3), ('active', ink)],
                )
        except Exception:
            pass

    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        self._configure_page_ttk_styles(tokens)
        self.tree.tag_configure('warn', foreground=tokens['WARN'])
        self.tree.tag_configure('frame', foreground=tokens['INK3'])
        self.apply_tree_stripes(self.tree)
        self._draw_canvas()

    def accept_handoff(self, payload: dict[str, Any] | None = None) -> None:
        if not isinstance(payload, dict):
            return
        src = payload.get('source')
        if src:
            self.load_file(src)

    def choose_file(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askopenfilename(
            parent=self.frame,
            title='选择钣金 DXF 工作副本',
            filetypes=[('DXF 图纸', '*.dxf'), ('所有文件', '*.*')],
        )
        if chosen:
            self.load_file(chosen)

    @staticmethod
    def _readable_out_name(stem: str) -> str:
        safe = re.sub(r'[<>:"/\\|?*\s]+', '_', str(stem or 'sheet').strip()).strip('._') or 'sheet'
        return f"{datetime.now().strftime('%Y%m%d')}_{safe[:32]}-{uuid.uuid4().hex[:4]}"

    def _choose_output(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(
            parent=self.frame,
            title='选择新输出父目录',
            initialdir=getattr(self.ctx, 'output_parent', '') or None,
        )
        if chosen:
            chosen_path = Path(chosen)
            if hasattr(self.ctx, 'output_parent'):
                self.ctx.output_parent = str(chosen_path)
            if hasattr(self.ctx, 'save_preferences'):
                self.ctx.save_preferences()
            stem = Path(self.source_var.get().strip() or 'sheet').stem
            self.output_var.set(str(chosen_path / self._readable_out_name(stem)))

    def load_file(self, path: str | Path) -> None:
        self._sheet_undo_stack.clear()
        self._sync_sheet_undo_button()
        src = str(Path(path))
        if src != self.source_var.get():
            self.source_var.set(src)
            stem = Path(src).stem
            out_base = self.ctx.resolve_output_dir('图纸转模型') if hasattr(self.ctx, 'resolve_output_dir') else Path(self.ctx.output_parent) / '图纸转模型'
            self.output_var.set(str(out_base / self._readable_out_name(stem)))
        if hasattr(self.ctx, 'record_recent_item'):
            self.ctx.record_recent_item('drawing', src)
        self.confirmed_var.set(False)
        self.inspect_current()

    def inspect_current(self) -> None:
        from tkinter import messagebox
        src = self.source_var.get().strip()
        if not src:
            messagebox.showinfo('请选择图纸', '请先选择一份 DXF 图纸。', parent=self.frame)
            return
        suffix = Path(src).suffix.casefold()
        if suffix == '.dwg':
            self.summary_var.set('当前为 DWG 文件，暂需先转换为 DXF 工作副本后再进行轮廓识别。')
            self.drawing_menu.entryconfigure('图纸概览', state='disabled')
            self.drawing_menu.entryconfigure('逐线核对', state='disabled')
            return
        self.confirmed_var.set(False)
        self._inspect_token += 1
        token = self._inspect_token
        self._busy_flag = True
        self.drawing_menu.entryconfigure('重新识别', state='disabled')
        self.generate_btn.configure(state='disabled')
        self.summary_var.set('正在只读分析 DXF 轮廓、折弯线与标注…')
        binding = self._invoke_callback('get_batch_line_binding')
        resolved_src = str(Path(src).resolve())
        entries = binding['entries'] if binding and binding.get('source') == resolved_src else []
        entries_sig = repr(entries)

        def worker() -> None:
            try:
                from sheet_batch_review import inspect_sheet_batch
                rep = inspect_sheet_batch(src, line_reviews=entries)
                self._queue.put(((token, rep), None))
            except Exception as exc:
                self._queue.put(((token, None), exc))

        Thread(target=worker, daemon=True, name='sheet-pipeline-inspect').start()
        if self._inspect_poll_id is None:
            self._inspect_poll_id = self.frame.after(80, self._poll)

    def _poll(self) -> None:
        self._inspect_poll_id = None
        if not self.frame.winfo_exists():
            return
        try:
            while True:
                (token, rep), error = self._queue.get_nowait()
                if token == self._inspect_token:
                    break
        except Empty:
            if self._busy_flag:
                self._inspect_poll_id = self.frame.after(90, self._poll)
            return
        self._busy_flag = False
        self.drawing_menu.entryconfigure('重新识别', state='normal')
        if error is not None:
            from tkinter import messagebox
            self._prepared_batch_cache = None
            self._apply_report({})
            self._journal_exc('sheet_batch_review_failed', error, source=self.source_var.get())
            self.summary_var.set(f'图纸识别失败：{error}')
            messagebox.showerror('无法识别图纸', str(error), parent=self.frame)
            return
        self._prepared_batch_cache = None
        self._apply_report(rep)
        self._journal('sheet_batch_review_finished', source=rep['source'], candidates=len(self._candidates))

    def _apply_report(self, report: dict[str, Any]) -> None:
        if not report.get('source_sha256') or (self.report or {}).get('source_sha256') != report['source_sha256']:
            if self.report:
                self.thickness_var.set('')
                self.bend_mode_var.set(_BEND_MODE_CHOICES[0][0])
                self.bend_value_var.set('')
            self.length_drafts.clear()
            self.confirmed_lengths.clear()
            self.last_confirmed_length.clear()
            self.part_resize_modes.clear()
            self.part_thickness_overrides.clear()
            self.part_bend_overrides.clear()
            self.part_text_frame_overrides.clear()
            self._adv_params_user_toggled = False
            self.hide_generation_result()
        self.report = report or None
        self._dfm_cache_key = None
        self._dfm_cache_val = None
        self._candidates = list(report.get('candidates') or ())
        self._by_profile = {int(c['profile']): c for c in self._candidates if 'profile' in c}
        self.tree.delete(*self._iid_by_profile.values())
        self._iid_by_profile.clear()
        self._profile_by_iid.clear()
        self.checked_labels.clear()
        self.confirmed_var.set(False)

        for c in self._candidates:
            if self._can_select(c):
                self.checked_labels.add(str(c['label']))

        self._batch_bend_statuses = self._compute_bend_statuses_for_all()
        try:
            all_pts: list[tuple[float, float]] = []
            for c in self._candidates:
                prof = int(c['profile'])
                thk_str = self._thickness_display_for(c)
                pending_txt = self._pending_display_for(c)
                tag = 'frame' if self._is_text_frame(c) else ('warn' if self._effective_has_warning(c) else '')
                iid = self.tree.insert(
                    '',
                    'end',
                    values=(
                        '☑' if str(c['label']) in self.checked_labels else '☐',
                        c.get('part_no') or f'#{prof}',
                        c.get('size_hint') or '',
                        thk_str,
                        str(c.get('candidate_bend_count', 0)),
                        str(c.get('quantity', 1)),
                        pending_txt,
                    ),
                    tags=(tag,) if tag else (),
                )
                self._iid_by_profile[prof] = iid
                self._profile_by_iid[iid] = prof
                for pt in c.get('contour_points') or ():
                    all_pts.append((float(pt[0]), float(pt[1])))
                b = c.get('bounds_mm')
                if b and len(b) == 4:
                    all_pts.extend([(float(b[0]), float(b[1])), (float(b[2]), float(b[3]))])

            self.tree.tag_configure('warn', foreground=self._c('WARN'))
            self.tree.tag_configure('frame', foreground=self._c('INK3'))
            self.apply_tree_stripes(self.tree)

            if all_pts:
                self._world_bounds = (
                    min(p[0] for p in all_pts),
                    min(p[1] for p in all_pts),
                    max(p[0] for p in all_pts),
                    max(p[1] for p in all_pts),
                )
            else:
                self._world_bounds = None
            self._zoom = 1.0
            self._pan_x = 0.0
            self._pan_y = 0.0

            first_real = next((int(c['profile']) for c in self._candidates if not self._is_text_frame(c)), None)
            if first_real is None and self._candidates:
                first_real = int(self._candidates[0]['profile'])
            self.selected_profile = first_real
            self._show_length(first_real)
            if first_real is not None and first_real in self._iid_by_profile:
                self.tree.selection_set(self._iid_by_profile[first_real])
            self._apply_tree_filter()

            for command in ('图纸概览', '逐线核对', '复制识别明细', '相似旧件…'):
                self.drawing_menu.entryconfigure(command, state='normal' if report else 'disabled')
            self.generate_btn.configure(state='normal' if report and not report.get('warnings') else 'disabled')
            self._toolbar_open = False
            self._frame_toolbar_open = False
            self._refresh_counts()
            self._refresh_inspector()
            self._draw_canvas()
        finally:
            self._batch_bend_statuses = None
            self._batch_cov_memo = None
            self._batch_shop_snap = None

    def _thickness_display_for(self, c: dict[str, Any]) -> str:
        prof = int(c['profile'])
        if prof in self.part_thickness_overrides:
            return f"{self.part_thickness_overrides[prof]:g} (本件指定)"
        if c.get('thickness_conflict'):
            return '板厚冲突'
        if c.get('thickness_mm') is not None:
            return f"{float(c['thickness_mm']):g} ({c.get('thickness_source') or '图面'})"
        return '未识别'

    def _pending_display_for(self, c: dict[str, Any]) -> str:
        prof = int(c['profile'])
        items = list(c.get('pending_items') or ())
        if prof in self.part_thickness_overrides:
            items = [it for it in items if '板厚未确认' not in it and '冲突板厚' not in it]
        bends = len(c.get('bend_indices') or ()) or int(c.get('candidate_bend_count', 0) or 0)
        if bends > 0 and not self._is_text_frame(c):
            st = self._inspect_part_bend_status(c)
            short = st.get('short') or ''
            if short:
                items = [it for it in items if '候选折弯线' not in it]
                items.insert(0, short)
        return '；'.join(items) or '待确认'

    def _refresh_tree_row_thickness(self, prof: int) -> None:
        cand = self._by_profile.get(prof)
        iid = self._iid_by_profile.get(prof)
        if not cand or not iid:
            return
        vals = list(self.tree.item(iid, 'values'))
        vals[3] = self._thickness_display_for(cand)
        vals[6] = self._pending_display_for(cand)
        tag = 'frame' if self._is_text_frame(cand) else ('warn' if self._effective_has_warning(cand) else '')
        self.tree.item(iid, values=vals, tags=(tag,) if tag else ())
        self.apply_tree_stripes(self.tree)

    def _refresh_all_tree_bend_rows(self) -> None:
        if not hasattr(self, 'tree'):
            return
        for prof, iid in self._iid_by_profile.items():
            cand = self._by_profile.get(prof)
            if not cand:
                continue
            vals = list(self.tree.item(iid, 'values'))
            vals[3] = self._thickness_display_for(cand)
            vals[6] = self._pending_display_for(cand)
            tag = 'frame' if self._is_text_frame(cand) else ('warn' if self._effective_has_warning(cand) else '')
            self.tree.item(iid, values=vals, tags=(tag,) if tag else ())
        self.apply_tree_stripes(self.tree)

    def _refresh_counts(self, *, sync_missing_style: bool = True) -> None:
        own_batch = self._batch_bend_statuses is None and bool(self._candidates)
        if own_batch:
            self._batch_bend_statuses = self._compute_bend_statuses_for_all()
        try:
            self._refresh_counts_impl(sync_missing_style=sync_missing_style)
        finally:
            if own_batch:
                self._batch_bend_statuses = None
                self._batch_cov_memo = None
                self._batch_shop_snap = None

    def _on_bottom_bar_configure(self, event: Any = None) -> None:
        """在窄视口（如 1000×700）自动将折弯实时预览折入紧凑次行，杜绝文字与输入框挤压截断。"""
        if not hasattr(self, '_bend_preview_inline_lbl') or not hasattr(self, '_bend_preview_subrow'):
            return
        try:
            w = int(getattr(event, 'width', 0) or self._param_row.winfo_width())
        except Exception:
            return
        if w < 100:
            return
        need_compact = w < 960
        if need_compact == self._bend_preview_compact:
            return
        self._bend_preview_compact = need_compact
        if need_compact:
            if self._bend_preview_inline_lbl.winfo_manager():
                self._bend_preview_inline_lbl.pack_forget()
            self._bend_preview_subrow.grid(row=1, column=0, sticky='ew', pady=(3, 0))
            self.bend_preview_label = self._bend_preview_sub_lbl
        else:
            self._bend_preview_subrow.grid_remove()
            if not self._bend_preview_inline_lbl.winfo_manager():
                self._bend_preview_inline_lbl.pack(side='left', fill='x', expand=True, padx=(6, 0))
            self.bend_preview_label = self._bend_preview_inline_lbl
        self._sync_bend_preview_fg()

    def _sync_bend_preview_fg(self, color_key: str | None = None) -> None:
        if color_key is not None:
            self._bend_preview_color_key = color_key
        ck = getattr(self, '_bend_preview_color_key', 'INK2')
        fg = self._c(ck)
        for lbl_attr in ('_bend_preview_inline_lbl', '_bend_preview_sub_lbl'):
            lbl = getattr(self, lbl_attr, None)
            if lbl is not None:
                try:
                    lbl.configure(fg=fg)
                except Exception:
                    pass

    def _set_hint_strip(self, text: str, color_key: str = 'WARN') -> None:
        """按需显隐底部紧凑提示条：无提示时完全释放高度，避免空行或重复告警。"""
        self.thickness_hint_var.set(text)
        if not hasattr(self, 'hint_row'):
            return
        if not text.strip():
            self.hint_row.grid_remove()
            return
        fg = self._c(color_key)
        self.thickness_hint_label.configure(fg=fg)
        if hasattr(self, '_hint_dot'):
            self._hint_dot.configure(fg=fg)
        self.hint_row.grid(row=2, column=0, sticky='ew', pady=(3, 0))

    def _refresh_counts_impl(self, *, sync_missing_style: bool = True) -> None:
        self._update_changed_count()
        real = [c for c in self._candidates if not self._is_text_frame(c)]
        selected = [c for c in real if str(c['label']) in self.checked_labels]
        warn_cnt = sum(self._effective_has_warning(c) for c in real)
        missing_thk = sum(
            1 for c in selected
            if (c.get('thickness_mm') is None or c.get('thickness_conflict'))
            and int(c['profile']) not in self.part_thickness_overrides
        )
        missing_bend = self._missing_bend_rule_candidates(selected)
        warnings = (self.report or {}).get('warnings', [])
        bend_note = f' · 缺折弯规则 {len(missing_bend)} 件' if missing_bend else ''
        self.summary_var.set(
            ' '.join(warnings)
            or f'识别 {len(real)} 件实体轮廓 · 已勾选 {len(selected)} 件 · 警示 {warn_cnt} 件{bend_note}'
        )
        raw_global = self.thickness_var.get().strip()
        global_t: float | None = None
        if raw_global:
            try:
                gv = float(raw_global)
                if math.isfinite(gv) and gv > 0:
                    global_t = gv
            except ValueError:
                global_t = None

        diff_drawing_parts = [
            c for c in selected
            if global_t is not None
            and int(c['profile']) not in self.part_thickness_overrides
            and c.get('thickness_mm') is not None
            and not c.get('thickness_conflict')
            and not math.isclose(float(c['thickness_mm']), global_t, rel_tol=0.0, abs_tol=1e-4)
        ]

        # 全员已知板厚时保持「更多参数」清爽收起；有缺板厚件时自动展开方便一键填写
        if not getattr(self, '_adv_params_user_toggled', False):
            need_auto_open = bool(missing_thk > 0 and global_t is None)
            if need_auto_open != getattr(self, '_adv_params_open', False):
                self._set_adv_params_open(need_auto_open, by_user=False)

        if not self._candidates:
            self._set_hint_strip('', 'INK2')
        elif not selected:
            self._set_hint_strip('请至少勾选 1 个零件', 'WARN')
        elif missing_thk and global_t is None:
            self._set_hint_strip(f'有 {missing_thk} 件未识别板厚，请点右侧「逐件标板厚…」分开填写，或在上方填入统一默认板厚', 'WARN')
        elif diff_drawing_parts:
            sample = diff_drawing_parts[0]
            self._set_hint_strip(
                f"底部 {global_t:g}mm 仅管未识别件；另有 {len(diff_drawing_parts)} 件沿用图面板厚"
                f"（如 {sample.get('label')}={float(sample['thickness_mm']):g}mm，可点「应用全部」覆写）",
                'WARN',
            )
        else:
            # 折弯规则缺失状态已在 Row 1 实时栏醒目提示，此处不再重复刷屏，全部就绪时亦释放高度
            self._set_hint_strip('', 'OK')

        if hasattr(self, 'per_part_thk_btn'):
            show_per_part = bool(self._candidates and selected and missing_thk > 0)
            if show_per_part:
                if not self.per_part_thk_btn.winfo_manager():
                    self.per_part_thk_btn.pack(side='right', padx=(8, 0))
            else:
                if self.per_part_thk_btn.winfo_manager():
                    self.per_part_thk_btn.pack_forget()

        if hasattr(self, 'apply_all_thk_btn'):
            can_apply_all = bool(selected and global_t is not None)
            self.apply_all_thk_btn.configure(state='normal' if can_apply_all else 'disabled')
            if hasattr(self, 'set_button_variant'):
                self.set_button_variant(self.apply_all_thk_btn, 'accent' if diff_drawing_parts else 'chip')
                self.apply_all_thk_btn.configure(font=(self.family, 8, 'bold' if diff_drawing_parts else 'normal'))

        self._sync_parts_toggle_label()
        if sync_missing_style:
            self._sync_thickness_missing_style()
        self._sync_bend_preview_bar()

    def _schedule_bend_ui_refresh(self) -> None:
        if not self._candidates:
            return
        if self._bend_refresh_after is not None:
            return
        try:
            if self.frame.winfo_exists():
                self._bend_refresh_after = self.frame.after_idle(self._flush_bend_ui_refresh)
                return
        except Exception:
            pass
        self._flush_bend_ui_refresh()

    def _flush_bend_ui_refresh(self) -> None:
        self._bend_refresh_after = None
        if not self._candidates:
            return
        try:
            if not self.frame.winfo_exists():
                return
        except Exception:
            return
        self._batch_bend_statuses = self._compute_bend_statuses_for_all()
        try:
            self._sync_bend_preview_bar()
            self._refresh_all_tree_bend_rows()
            self._refresh_counts(sync_missing_style=False)
            self._refresh_inspector_bend_card()
            if self.selected_profile is not None:
                self._refresh_inspector_diff()
                self._draw_canvas()
        finally:
            self._batch_bend_statuses = None
            self._batch_cov_memo = None
            self._batch_shop_snap = None

    def _sync_thickness_missing_style(self, *_args: Any) -> None:
        if not hasattr(self, 'thickness_entry'):
            return
        real = [c for c in self._candidates if not self._is_text_frame(c)]
        selected = [c for c in real if str(c['label']) in self.checked_labels]
        pool = selected or real
        missing_any = any(
            (c.get('thickness_mm') is None or c.get('thickness_conflict'))
            and int(c['profile']) not in self.part_thickness_overrides
            for c in pool
        )
        need_global = missing_any and not self.thickness_var.get().strip()
        self.set_entry_missing(self.thickness_entry, need_global, numeric=True)
        if _args:
            if self._candidates:
                self._schedule_bend_ui_refresh()
            else:
                self._sync_bend_preview_bar()

    def _on_bend_params_changed(self, *_args: Any) -> None:
        if not hasattr(self, 'bend_value_entry'):
            return
        mode = self._current_bend_mode_key()
        self._sync_bend_seg_visuals()
        if mode == 'factory_table':
            if hasattr(self, 'bend_mode_combo') and self.bend_mode_combo.winfo_manager():
                self.bend_mode_combo.pack_forget()
            if self.bend_value_entry.winfo_manager():
                self.bend_value_entry.pack_forget()
            self.bend_value_entry.configure(state='disabled')
            self.set_entry_missing(self.bend_value_entry, False, numeric=True)
        else:
            if hasattr(self, 'bend_mode_combo') and not self.bend_mode_combo.winfo_manager():
                pack_combo_kw: dict[str, Any] = {'side': 'left', 'padx': (8, 0)}
                if hasattr(self, '_bend_preview_inline_lbl') and self._bend_preview_inline_lbl.winfo_manager():
                    pack_combo_kw['before'] = self._bend_preview_inline_lbl
                self.bend_mode_combo.pack(**pack_combo_kw)
            if not self.bend_value_entry.winfo_manager():
                pack_kw: dict[str, Any] = {'side': 'left', 'padx': (4, 0)}
                if hasattr(self, '_bend_preview_inline_lbl') and self._bend_preview_inline_lbl.winfo_manager():
                    pack_kw['before'] = self._bend_preview_inline_lbl
                self.bend_value_entry.pack(**pack_kw)
            self.bend_value_entry.configure(state='normal')
            raw = self.bend_value_var.get().strip()
            self.set_entry_missing(self.bend_value_entry, not bool(raw), numeric=True)
        if self._candidates:
            self._schedule_bend_ui_refresh()
        else:
            self._sync_bend_preview_bar()

    def _sync_bend_preview_bar(self) -> None:
        if not hasattr(self, 'bend_preview_var') or not hasattr(self, 'bend_preview_label'):
            return
        self._sync_bend_seg_visuals()
        mode = self._current_bend_mode_key()
        r_val, a_val = self._parsed_bend_geom()
        # 参考板厚优先取当前选中折弯件生效板厚，其次底部板厚
        sel_cand = self._by_profile.get(self.selected_profile) if self.selected_profile is not None else None
        sel_is_non_bend = bool(
            sel_cand is not None
            and (
                self._is_text_frame(sel_cand)
                or (len(sel_cand.get('bend_indices') or ()) or int(sel_cand.get('candidate_bend_count', 0) or 0)) <= 0
            )
        )
        ref_t: float | None = None
        if sel_cand is not None and not sel_is_non_bend:
            ref_t, _, _ = self._effective_thickness_and_origin(self.selected_profile, sel_cand)
        elif not sel_is_non_bend and self.thickness_var.get().strip():
            try:
                tv = float(self.thickness_var.get().strip())
                if math.isfinite(tv) and tv > 0:
                    ref_t = tv
            except ValueError:
                ref_t = None

        if mode == 'factory_table':
            missing_bend = self._missing_bend_rule_candidates() if self._candidates else []
            if missing_bend:
                self.bend_preview_var.set(f'⚠ 有 {len(missing_bend)} 件暂无本厂规则 · 点此补充')
                self._sync_bend_preview_fg('WARN')
                return
            if ref_t is None or r_val is None or a_val is None:
                self.bend_preview_var.set('✓ 已按本厂默认扣除表')
                self._sync_bend_preview_fg('INK2')
                return
            dummy_cand = {'profile': self.selected_profile or 0, 'bend_indices': (0,), 'thickness_mm': ref_t}
            st = self._inspect_part_bend_status(dummy_cand)
            if st['status'] == 'ready':
                cov = st.get('coverage') or {}
                conv = st.get('converted') or {}
                bd = float(cov.get('deduction_mm', conv.get('bend_deduction_mm', 0)))
                self.bend_preview_var.set(f'✓ 已按本厂默认（当前 {ref_t:g}mm 每弯扣 {bd:g}mm）')
                self._sync_bend_preview_fg('OK')
            else:
                self.bend_preview_var.set(f'⚠ {ref_t:g}mm 暂无本厂规则 · 点此补充')
                self._sync_bend_preview_fg('WARN')
            return

        raw = self.bend_value_var.get().strip()
        if not raw:
            self.bend_preview_var.set(f'请填{_BEND_MODE_LABEL_BY_KEY.get(mode, mode)}')
            self._sync_bend_preview_fg('WARN')
            return
        if ref_t is None or r_val is None or a_val is None:
            self.bend_preview_var.set('填板厚/内R/角度预览')
            self._sync_bend_preview_fg('WARN')
            return
        try:
            from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters

            num = float(raw)
            kw: dict[str, Any] = {'thickness_mm': ref_t, 'radius_mm': r_val, 'angle_degrees': a_val}
            if mode == 'k_factor':
                kw['k_factor'] = num
            elif mode == 'bend_allowance':
                kw['bend_allowance_mm'] = num
            else:
                kw['bend_deduction_mm'] = num
            conv = safe_convert_bend_parameters(**kw)
            warns = list(conv.get('physical_warnings') or ())
            if warns:
                self.bend_preview_var.set(f"⚠ {warns[0]}")
                self._sync_bend_preview_fg('DANGER')
            else:
                self.bend_preview_var.set(
                    f"BD={conv['bend_deduction_mm']:.2f}mm · BA={conv['bend_allowance_mm']:.2f} · 等效K={conv['k_factor']:.3f}"
                )
                self._sync_bend_preview_fg('ACCENT')
        except Exception as exc:
            self.bend_preview_var.set(f'参数无效：{exc}')
            self._sync_bend_preview_fg('DANGER')

    def _snapshot_sheet_state(self) -> dict[str, Any]:
        return {
            'length_drafts': copy.deepcopy(self.length_drafts),
            'confirmed_lengths': set(self.confirmed_lengths),
            'last_confirmed_length': copy.deepcopy(self.last_confirmed_length),
            'part_thickness_overrides': dict(self.part_thickness_overrides),
            'part_bend_overrides': copy.deepcopy(self.part_bend_overrides),
            'part_text_frame_overrides': dict(self.part_text_frame_overrides),
            'part_resize_modes': dict(self.part_resize_modes),
            'checked_labels': set(self.checked_labels),
            'thickness_var': self.thickness_var.get(),
            'bend_mode_var': self.bend_mode_var.get(),
            'bend_value_var': self.bend_value_var.get(),
        }

    def _push_sheet_undo_snapshot(self) -> None:
        snap = self._snapshot_sheet_state()
        if self._sheet_undo_stack and self._sheet_undo_stack[-1] == snap:
            return
        self._sheet_undo_stack.append(snap)
        if len(self._sheet_undo_stack) > 30:
            self._sheet_undo_stack = self._sheet_undo_stack[-30:]
        self._sync_sheet_undo_button()

    def _sync_sheet_undo_button(self) -> None:
        if hasattr(self, 'undo_sheet_btn'):
            self.undo_sheet_btn.configure(
                state='normal' if getattr(self, '_sheet_undo_stack', None) else 'disabled'
            )

    def undo_sheet_edit(self) -> bool:
        """撤销最近一次钣金参数修改（Ctrl+Z），恢复长度/板厚/缩放模式快照。"""
        if not getattr(self, '_sheet_undo_stack', None):
            return False
        snap = self._sheet_undo_stack.pop()
        self.length_drafts = copy.deepcopy(snap['length_drafts'])
        self.confirmed_lengths = set(snap['confirmed_lengths'])
        self.last_confirmed_length = copy.deepcopy(snap['last_confirmed_length'])
        self.part_thickness_overrides = dict(snap['part_thickness_overrides'])
        self.part_bend_overrides = copy.deepcopy(snap.get('part_bend_overrides') or {})
        self.part_text_frame_overrides = dict(snap.get('part_text_frame_overrides') or {})
        self.part_resize_modes = dict(snap['part_resize_modes'])
        self.checked_labels = set(snap['checked_labels'])
        self.thickness_var.set(str(snap.get('thickness_var', '')))
        if 'bend_mode_var' in snap:
            self.bend_mode_var.set(str(snap.get('bend_mode_var') or _BEND_MODE_CHOICES[0][0]))
        if 'bend_value_var' in snap:
            self.bend_value_var.set(str(snap.get('bend_value_var', '')))
        self.confirmed_var.set(False)
        for prof, iid in self._iid_by_profile.items():
            cand = self._by_profile[prof]
            if prof in self.last_confirmed_length:
                sz = f"{float(self.last_confirmed_length[prof]):g} mm · 已确认"
            elif prof in self.length_drafts:
                sz = f"{self.length_drafts[prof]} mm · 草稿"
            else:
                sz = cand.get('size_hint', '')
            self._refresh_tree_row_thickness(prof)
            vals = list(self.tree.item(iid, 'values'))
            vals[0] = '☑' if str(cand['label']) in self.checked_labels else '☐'
            vals[2] = sz
            self.tree.item(iid, values=vals)
        self._toolbar_open = False
        self._show_length(self.selected_profile)
        self._refresh_counts()
        self._refresh_inspector()
        self._draw_canvas()
        self._sync_sheet_undo_button()
        self.length_status.set(f'已撤销修改（余 {len(self._sheet_undo_stack)} 步）')
        return True

    def set_explicit_thickness(self, value: str) -> None:
        """由操作员主动点击常用板厚按钮写入目标值（绝不未经操作员触发自动填值）。"""
        self._push_sheet_undo_snapshot()
        self.thickness_var.set(str(value))
        self.confirmed_var.set(False)

    def apply_thickness_to_all_selected(self, value: str | None = None) -> int:
        """将当前底部板厚显式写入全部已选零件的逐件覆盖（覆盖图面识别板厚，支持 Ctrl+Z 撤销）。"""
        from tkinter import messagebox

        raw = str(value if value is not None else self.thickness_var.get()).strip()
        try:
            thk = float(raw)
            if not math.isfinite(thk) or thk <= 0 or thk > 50:
                raise ValueError
        except ValueError:
            messagebox.showwarning('板厚无效', '请先在左侧「未识别件板厚」填写大于 0 的有效板厚（mm）。', parent=self.frame)
            return 0
        selected_cands = [
            c for c in self._candidates
            if not self._is_text_frame(c) and str(c['label']) in self.checked_labels
        ]
        if not selected_cands:
            messagebox.showinfo('未勾选零件', '请至少勾选 1 个零件后再统一应用板厚。', parent=self.frame)
            return 0
        self._push_sheet_undo_snapshot()
        for cand in selected_cands:
            prof = int(cand['profile'])
            self.part_thickness_overrides[prof] = thk
            self.part_bend_overrides.pop(prof, None)
        self.confirmed_var.set(False)
        self._batch_bend_statuses = self._compute_bend_statuses_for_all()
        try:
            self._refresh_all_tree_bend_rows()
            self._refresh_counts()
            self._refresh_inspector()
            self._draw_canvas()
        finally:
            self._batch_bend_statuses = None
            self._batch_cov_memo = None
            self._batch_shop_snap = None
        self._set_hint_strip(f'已将 {thk:g} mm 应用到全部 {len(selected_cands)} 件已选零件（可 Ctrl+Z 撤销）', 'OK')
        return len(selected_cands)

    def _toggle_profile_check(self, prof: int) -> None:
        cand = self._by_profile.get(prof)
        iid = self._iid_by_profile.get(prof)
        if not cand or not iid:
            return
        label = str(cand['label'])
        if label in self.checked_labels:
            self.checked_labels.remove(label)
        elif not self._can_select(cand):
            self.summary_var.set('已设为文字框，如需参与生成请点击该轮廓并选择「是零件」。' if self._is_text_frame(cand) else '请先在「更多工具 → 逐线核对」确认这一件的特殊线段。')
            if prof == self.selected_profile:
                self.insp_export_var.set(False)
            return
        else:
            self.checked_labels.add(label)
        vals = list(self.tree.item(iid, 'values'))
        vals[0] = '☑' if label in self.checked_labels else '☐'
        self.tree.item(iid, values=vals)
        if prof == self.selected_profile:
            self.insp_export_var.set(label in self.checked_labels)
        self.confirmed_var.set(False)
        self._refresh_counts()

    def _can_select(self, candidate: dict[str, Any]) -> bool:
        return not self._is_text_frame(candidate) and not candidate.get('line_role_pending')

    def select_all(self) -> None:
        self.checked_labels = {str(c['label']) for c in self._candidates if self._can_select(c)}
        self._sync_tree_checks()

    def select_none(self) -> None:
        self.checked_labels.clear()
        self._sync_tree_checks()

    def select_safe_only(self) -> None:
        self._batch_bend_statuses = self._compute_bend_statuses_for_all()
        try:
            self.checked_labels = {
                str(c['label'])
                for c in self._candidates
                if not self._is_text_frame(c) and not self._effective_has_warning(c)
            }
            self._sync_tree_checks()
        finally:
            self._batch_bend_statuses = None
            self._batch_cov_memo = None
            self._batch_shop_snap = None

    def _sync_tree_checks(self) -> None:
        for prof, iid in self._iid_by_profile.items():
            cand = self._by_profile[prof]
            vals = list(self.tree.item(iid, 'values'))
            vals[0] = '☑' if str(cand['label']) in self.checked_labels else '☐'
            self.tree.item(iid, values=vals)
        self.confirmed_var.set(False)
        self._refresh_counts()
        self._refresh_inspector()

    def _original_length(self, profile):
        candidate = self._by_profile.get(profile, {})
        bounds = candidate.get('bounds_mm')
        if not bounds or self._is_text_frame(candidate):
            return None
        return max(bounds[2] - bounds[0], bounds[3] - bounds[1])

    def _show_length(self, profile):
        original = self._original_length(profile)
        self.editor_profile = None
        self.length_var.set(self.length_drafts.get(profile, str(original)) if original is not None else '')
        self.length_entry.configure(state='normal' if original is not None else 'disabled')
        if hasattr(self, 'insp_length_entry'):
            self.insp_length_entry.configure(state='normal' if original is not None else 'disabled')
        self.editor_profile = profile if original is not None else None
        self.length_status.set('已确认' if profile in self.confirmed_lengths else
                               '待确认' if profile in self.length_drafts else '')
        self._refresh_inspector()

    def _edit_length(self, *_args):
        profile = self.editor_profile
        if profile is not None:
            self.length_drafts[profile] = self.length_var.get()
            self.confirmed_lengths.discard(profile)
            self.confirmed_var.set(False)
            self.length_status.set('待确认')
            self._update_changed_count()
            self.tree.set(self._iid_by_profile[profile], 'size', self.length_var.get() + ' mm · 草稿')
            self._refresh_inspector_diff()
            if self._preview_after is not None:
                self.canvas.after_cancel(self._preview_after)
                self._preview_after = None
            try:
                target = float(self.length_var.get())
            except ValueError:
                return
            if math.isfinite(target) and target > 0:
                def preview():
                    self._preview_after = None
                    if profile == self.selected_profile:
                        self._draw_canvas(animate=True)
                self._preview_after = self.canvas.after(160, preview)

    def _restore_length(self, _event=None):
        profile = self.editor_profile
        if profile is None:
            return 'break'
        if profile in self.last_confirmed_length:
            saved = self.last_confirmed_length[profile]
            self.length_drafts[profile] = saved
            self.confirmed_lengths.add(profile)
            size = f'{float(saved):g} mm · 已确认'
        else:
            self.length_drafts.pop(profile, None)
            size = self._by_profile[profile].get('size_hint', '')
        self._show_length(profile)
        self.tree.set(self._iid_by_profile[profile], 'size', size)
        self._update_changed_count()
        self._refresh_inspector()
        self._draw_canvas()
        self.length_entry.selection_range(0, 'end')
        return 'break'

    def _reset_single_length(self) -> None:
        profile = self.editor_profile
        if profile is None:
            return
        self._push_sheet_undo_snapshot()
        self.length_drafts.pop(profile, None)
        self.confirmed_lengths.discard(profile)
        self.last_confirmed_length.pop(profile, None)
        self._show_length(profile)
        if profile in self._iid_by_profile:
            self.tree.set(self._iid_by_profile[profile], 'size', self._by_profile[profile].get('size_hint', ''))
        self._toolbar_open = False
        self._update_changed_count()
        self._refresh_inspector()
        self._draw_canvas()

    def reset_all_lengths(self) -> None:
        self._push_sheet_undo_snapshot()
        self.length_drafts.clear()
        self.confirmed_lengths.clear()
        self.last_confirmed_length.clear()
        self._toolbar_open = False
        for prof, iid in self._iid_by_profile.items():
            self.tree.set(iid, 'size', self._by_profile[prof].get('size_hint', ''))
        self._show_length(self.selected_profile)
        self._update_changed_count()
        self._refresh_inspector()
        self._draw_canvas()

    def _length_changed(self, profile):
        saved = self.last_confirmed_length.get(profile)
        original = self._original_length(profile)
        return saved is not None and original is not None and not math.isclose(float(saved), original)

    def _update_changed_count(self):
        count = sum(self._length_changed(p) for p in self.last_confirmed_length)
        text = f'已改 {count} 件'
        has_pending = any(p not in self.confirmed_lengths for p in self.length_drafts)
        if has_pending:
            text += ' · 有待确认尺寸'
        elif count:
            text += ' · 将按逐件规则生成'
        self.changed_count.set(text)
        self.reset_lengths_btn.configure(state='normal' if self.length_drafts else 'disabled')

    def _focus_length(self, _event=None):
        self._on_tree_select()
        if self.editor_profile is not None:
            self._toolbar_open = True
            self._draw_canvas()
            self.length_toolbar.update_idletasks()
            self.length_entry.focus_set()
            self.length_entry.selection_range(0, 'end')
        return 'break'

    def _confirm_length(self, _event=None):
        profile = self.editor_profile
        if profile is None:
            return 'break'
        try:
            length = float(self.length_var.get())
            if not math.isfinite(length) or length <= 0:
                raise ValueError
        except ValueError:
            self.length_status.set('请输入正数')
            return 'break'
        self._push_sheet_undo_snapshot()
        self.confirmed_lengths.add(profile)
        self.last_confirmed_length[profile] = self.length_var.get()
        self.length_status.set('已确认')
        self.tree.set(self._iid_by_profile[profile], 'size', f'{length:g} mm · 已确认')

        self._toolbar_open = False
        self._update_changed_count()
        self._refresh_inspector()
        self._draw_canvas()
        for item in self.canvas.find_withtag(f'outline_{profile}'):
            width = self.canvas.itemcget(item, 'width')
            self.canvas.itemconfigure(item, width=4)
            def settle(i=item, w=width):
                if self.canvas.type(i):
                    self.canvas.itemconfigure(i, width=w)
            self.canvas.after(160, settle)
        iid = self._iid_by_profile[profile]
        if self.tree.winfo_ismapped() and iid in self.tree.get_children():
            self.tree.focus(iid)
            self.tree.focus_set()
        else:
            self.canvas.focus_set()
        return 'break'

    def _on_tree_select(self, _event: Any = None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        prof = self._profile_by_iid.get(sel[0])
        if prof != self.editor_profile:
            self._show_length(prof)
        if prof is not None and prof != self.selected_profile:
            self.selected_profile = prof
            self._refresh_inspector()
            self._draw_canvas()

    def _on_tree_right_click(self, event: Any) -> None:
        iid = self.tree.identify_row(event.y)
        if not iid or iid not in self._profile_by_iid:
            return
        prof = self._profile_by_iid[iid]
        cand = self._by_profile.get(prof)
        if not cand:
            return
        self._tree_ctx_profile = prof
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self.selected_profile = prof
        self._show_length(prof)
        is_frame = self._is_text_frame(cand)
        has_bends = bool(cand.get('bend_indices')) and not is_frame
        self.tree_context_menu.entryconfigure('设为零件（参与生成）', state='normal' if is_frame else 'disabled')
        self.tree_context_menu.entryconfigure('设为文字框（排除）', state='normal' if not is_frame else 'disabled')
        likely_frames = self._likely_sheet_text_frames()
        self.tree_context_menu.entryconfigure('将全部含折弯/板厚文字框设为零件', state='normal' if likely_frames else 'disabled')
        self.tree_context_menu.entryconfigure('填写本件折弯参数…', state='normal' if has_bends else 'disabled')
        try:
            self.tree_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.tree_context_menu.grab_release()

    def _ctx_tree_open_bend_confirm(self) -> None:
        prof = self._tree_ctx_profile
        if prof is None or prof not in self._by_profile:
            return
        self.selected_profile = prof
        self.open_bend_confirm_for_selected()

    def _on_tree_click(self, event: Any) -> None:
        region = self.tree.identify_region(event.x, event.y)
        col = self.tree.identify_column(event.x)
        iid = self.tree.identify_row(event.y)
        if region == 'cell' and col == '#1' and iid:
            prof = self._profile_by_iid.get(iid)
            if prof is not None:
                self._toggle_profile_check(prof)

    def _on_tree_double_click(self, event: Any) -> None:
        iid = self.tree.identify_row(event.y)
        if iid and iid in self._profile_by_iid:
            self._toggle_profile_check(self._profile_by_iid[iid])

    def _on_tree_space(self, _event: Any) -> str:
        sel = self.tree.selection()
        if sel and sel[0] in self._profile_by_iid:
            self._toggle_profile_check(self._profile_by_iid[sel[0]])
        return 'break'

    # ---- 交互画布缩放/平移/点选 ----
    def fit_canvas(self) -> None:
        self._zoom = 1.0
        self._pan_x = 0.0
        self._pan_y = 0.0
        self._draw_canvas()

    def zoom_by(self, factor: float, anchor: tuple[float, float] | None = None) -> None:
        new_zoom = max(0.3, min(12.0, self._zoom * factor))
        if self._last_transform is not None:
            _, _, _, height, left = self._last_transform
            x, y = anchor or (self.canvas.winfo_width() / 2, self.canvas.winfo_height() / 2)
            ratio = new_zoom / self._zoom
            self._pan_x += (x - left - self._pan_x) * (1 - ratio)
            self._pan_y += (y - (height - 20) - self._pan_y) * (1 - ratio)
        self._zoom = new_zoom
        self._draw_canvas()

    def _on_canvas_wheel(self, event: Any, delta: int | None = None) -> str:
        d = delta if delta is not None else getattr(event, 'delta', 0)
        if d:
            self.zoom_by(1.15 if d > 0 else 1 / 1.15, (event.x, event.y))
        return 'break'

    def _on_canvas_press(self, event: Any) -> None:
        self.canvas.focus_set()
        self._drag_start = (event.x, event.y)
        self._drag_origin_pan = (self._pan_x, self._pan_y)
        self._drag_moved = False

    def _on_canvas_drag(self, event: Any) -> None:
        if self._drag_start is None:
            return
        dx = event.x - self._drag_start[0]
        dy = event.y - self._drag_start[1]
        if abs(dx) >= 4 or abs(dy) >= 4:
            self._drag_moved = True
        if not self._drag_moved:
            return
        self._pan_x = self._drag_origin_pan[0] + dx
        self._pan_y = self._drag_origin_pan[1] + dy
        self._draw_canvas()

    def _on_canvas_release(self, event: Any) -> None:
        was_drag = self._drag_moved
        self._drag_start = None
        self._drag_moved = False
        if was_drag:
            self._draw_canvas()
        if not was_drag and getattr(event, 'num', 1) == 1:
            self._select_contour_at(event.x, event.y)

    def _profile_at(self, px: float, py: float) -> int | None:
        tr = self._last_transform
        if tr is None:
            return
        x0, y0, scale, ch, pad_x = tr
        wx = x0 + (px - pad_x - self._pan_x) / max(scale, 1e-9)
        wy = y0 + (ch - 20 - (py - self._pan_y)) / max(scale, 1e-9)
        best_prof: int | None = None
        best_area = float('inf')
        for c in self._candidates:
            b = c.get('bounds_mm')
            if b and len(b) == 4 and (b[0] - 4) <= wx <= (b[2] + 4) and (b[1] - 4) <= wy <= (b[3] + 4):
                area = max((b[2] - b[0]) * (b[3] - b[1]), 1.0)
                if area < best_area:
                    best_area = area
                    best_prof = int(c['profile'])
        return best_prof

    def _preview_selection(self, event):
        if self._drag_start is not None:
            return
        profile = self._profile_at(event.x, event.y)
        self.canvas.delete('canvas_hud')
        tr = self._last_transform
        if tr is not None:
            x0, y0, scale, ch, pad_x = tr
            wx = x0 + (event.x - pad_x - self._pan_x) / max(scale, 1e-9)
            wy = y0 + (ch - 20 - (event.y - self._pan_y)) / max(scale, 1e-9)
            hud_txt = f'X {wx:.1f}  Y {wy:.1f} mm'
            if profile is not None and profile in self._by_profile:
                cand = self._by_profile[profile]
                pno = str(cand.get('part_no') or f'#{profile}')
                sz = str(cand.get('size_hint') or '')
                st_txt = '文字框' if self._is_text_frame(cand) else ('已勾选' if str(cand.get('label') or '') in self.checked_labels else '未勾选')
                hud_txt += f'  |  {pno}' + (f' · {sz} mm' if sz else '') + f' · {st_txt}'
            t = self.tokens
            ch_live = max(int(self.canvas.winfo_height()), 120)
            est_w = sum(11 if ord(ch_s) > 127 else 6.4 for ch_s in hud_txt) + 14
            self.canvas.create_rectangle(
                6, ch_live - 24, 6 + est_w, ch_live - 5,
                fill=t['SURFACE_ELEVATED'], outline=t['LINE'], width=1, tags=('canvas_hud',),
            )
            self.canvas.create_text(
                13, ch_live - 14.5, text=hud_txt, anchor='w',
                fill=t['INK2'], font=(self.family, 7), tags=('canvas_hud',),
            )
        tag = f'hover_{profile}'
        if self.canvas.find_withtag(tag):
            return
        self.canvas.delete('preselect')
        if profile is None or profile == self.selected_profile:
            return
        for item in self.canvas.find_withtag(f'outline_{profile}'):
            self.canvas.create_line(*self.canvas.coords(item), fill=self._c('ACCENT'),
                                    width=2, dash=(5, 2), tags=('preselect', tag))

    def _clear_canvas_selection(self, _event=None):
        self._toolbar_open = False
        self._frame_toolbar_open = False
        if hasattr(self, 'frame_choice_toolbar'):
            self.frame_choice_toolbar.place_forget()
        self.tree.selection_remove(*self.tree.selection())
        self.selected_profile = None
        self._show_length(None)
        self._refresh_inspector()
        self._draw_canvas()
        return 'break'

    def _select_contour_at(self, px: float, py: float) -> None:
        best_prof = self._profile_at(px, py)
        if best_prof is None:
            self._clear_canvas_selection()
            return
        cand = self._by_profile.get(best_prof)
        if best_prof in self._iid_by_profile:
            iid = self._iid_by_profile[best_prof]
            self.tree.selection_remove(*self.tree.selection())
            if iid in self.tree.get_children():
                self.tree.selection_set(iid)
                self.tree.focus(iid)
                self.tree.see(iid)
            self.selected_profile = best_prof
            if cand and (self._is_text_frame(cand) or bool(cand.get('text_frame')) and best_prof not in self.part_text_frame_overrides):
                self._toolbar_open = False
                self._frame_toolbar_open = True
                self._show_length(best_prof)
                self._draw_canvas()
                return
            self._frame_toolbar_open = False
            if hasattr(self, 'frame_choice_toolbar'):
                self.frame_choice_toolbar.place_forget()
            self._show_length(best_prof)
            self._focus_length()

    def _toggle_selected_export(self) -> None:
        prof = self.selected_profile
        if prof is not None:
            self._toggle_profile_check(prof)

    def _on_resize_mode_selected(self, _event=None) -> None:
        prof = self.selected_profile
        if prof is None:
            return
        mode_pair = _RESIZE_KEY_BY_LABEL.get(self.resize_mode_var.get())
        if mode_pair is None:
            return
        if self.part_resize_modes.get(prof) != mode_pair:
            self._push_sheet_undo_snapshot()
        self.part_resize_modes[prof] = mode_pair
        self.confirmed_var.set(False)
        self._refresh_inspector_diff()
        self._draw_canvas()

    def apply_selected_thickness(self, value: str | None = None) -> None:
        from tkinter import messagebox
        prof = self.selected_profile
        if prof is None or prof not in self._by_profile:
            return
        cand = self._by_profile[prof]
        if self._is_text_frame(cand):
            return
        raw = str(value if value is not None else self.part_thickness_var.get()).strip()
        try:
            thk = float(raw)
            if not math.isfinite(thk) or thk <= 0 or thk > 50:
                raise ValueError
        except ValueError:
            messagebox.showerror('板厚无效', '请输入大于 0 的有效板厚（mm）。', parent=self.frame)
            return
        self._push_sheet_undo_snapshot()
        self.part_thickness_overrides[prof] = thk
        self.part_bend_overrides.pop(prof, None)
        self._part_thk_syncing = True
        try:
            self.part_thickness_var.set(f'{thk:g}')
        finally:
            self._part_thk_syncing = False
        if hasattr(self, 'set_button_variant'):
            self.set_button_variant(self.insp_apply_thk_btn, 'chip')
            self.insp_apply_thk_btn.configure(font=(self.family, 8))
        self.confirmed_var.set(False)
        self._refresh_tree_row_thickness(prof)
        self._refresh_counts()
        self._refresh_inspector()

    def clear_selected_thickness(self) -> None:
        prof = self.selected_profile
        if prof is None:
            return
        if prof in self.part_thickness_overrides or prof in self.part_bend_overrides:
            self._push_sheet_undo_snapshot()
        self.part_thickness_overrides.pop(prof, None)
        self.part_bend_overrides.pop(prof, None)
        self._part_thk_syncing = True
        try:
            self.part_thickness_var.set('')
        finally:
            self._part_thk_syncing = False
        if hasattr(self, 'set_button_variant'):
            self.set_button_variant(self.insp_apply_thk_btn, 'chip')
            self.insp_apply_thk_btn.configure(font=(self.family, 8))
        self.confirmed_var.set(False)
        self._refresh_tree_row_thickness(prof)
        self._refresh_counts()
        self._refresh_inspector()

    def _on_part_thickness_text_edited(self, *_args: Any) -> None:
        if getattr(self, '_part_thk_syncing', False) or not hasattr(self, 'insp_apply_thk_btn'):
            return
        prof = self.selected_profile
        cand = self._by_profile.get(prof) if prof is not None else None
        if not cand or self._is_text_frame(cand):
            return
        typed = self.part_thickness_var.get().strip()
        active_val = self.part_thickness_overrides.get(prof, cand.get('thickness_mm'))
        active_str = f'{float(active_val):g}' if active_val is not None else ''
        dirty = bool(typed) and typed != active_str
        if hasattr(self, 'set_button_variant'):
            self.set_button_variant(self.insp_apply_thk_btn, 'accent' if dirty else 'chip')
            self.insp_apply_thk_btn.configure(font=(self.family, 8, 'bold' if dirty else 'normal'))

    def _sync_insp_bend_seg(self, is_custom: bool, *, visible: bool) -> None:
        if not hasattr(self, '_insp_bend_choice_row'):
            return
        if not visible:
            if self._insp_bend_choice_row.winfo_manager():
                self._insp_bend_choice_row.pack_forget()
            return
        if hasattr(self, 'set_button_variant'):
            self.set_button_variant(self.insp_bend_default_btn, 'chip' if is_custom else 'accent')
            self.set_button_variant(self.insp_bend_custom_btn, 'accent' if is_custom else 'chip')
        self.insp_bend_default_btn.configure(font=(self.family, 8, 'normal' if is_custom else 'bold'))
        self.insp_bend_custom_btn.configure(font=(self.family, 8, 'bold' if is_custom else 'normal'))

    def _refresh_inspector_bend_card(self) -> None:
        if not hasattr(self, 'insp_bend_badge'):
            return
        for widget in (
            self._bend_origin_lbl,
            self._bend_detail_lbl,
            self._insp_bend_choice_row,
            self.insp_config_bend_btn,
        ):
            if widget.winfo_manager():
                widget.pack_forget()

        prof = self.selected_profile
        cand = self._by_profile.get(prof) if prof is not None else None
        if not cand:
            self.set_badge_tone(self.insp_bend_badge, '未选中', 'neutral')
            self.insp_bend_spec_var.set('')
            self.insp_bend_origin_var.set('')
            self.insp_bend_headline_var.set('点选零件查看折弯扣除')
            self._bend_headline_lbl.configure(fg=self._c('INK2'))
            self.insp_bend_detail_var.set('点选折弯零件后显示每弯扣除量。')
            self._sync_bend_preview_bar()
            return

        st = self._inspect_part_bend_status(cand)
        code = st['status']
        self.insp_bend_detail_var.set(st.get('detail') or '')

        eff_t = st.get('thickness_mm')
        r_val = st.get('radius_mm')
        a_val = st.get('angle_degrees')
        bends = int(st.get('bend_count') or 0)
        spec_txt = ''
        if eff_t is not None and r_val is not None and a_val is not None:
            spec_txt = f'{float(eff_t):g}mm · R{float(r_val):g} · {float(a_val):g}°'
        elif eff_t is not None:
            spec_txt = f'{float(eff_t):g}mm'
        self.insp_bend_spec_var.set(spec_txt)

        origin = str(st.get('thickness_origin') or '').strip()
        if origin:
            short_origin = origin.split('(', 1)[0].strip() or origin
            if len(short_origin) > 16:
                short_origin = short_origin[:14] + '…'
            origin_line = f'板厚来源：{short_origin} · {bends} 道折弯' if bends > 0 else f'板厚来源：{short_origin}'
            self.insp_bend_origin_var.set(origin_line)
            self._bend_origin_lbl.pack(anchor='w', before=self._bend_ref_sep, pady=(1, 3))
        else:
            self.insp_bend_origin_var.set('')

        if code == 'flat':
            self.set_badge_tone(self.insp_bend_badge, '平板件', 'neutral')
            self.insp_bend_headline_var.set('平板件，无需折弯')
            self._bend_headline_lbl.configure(fg=self._c('INK2'))
        elif code == 'frame':
            self.set_badge_tone(self.insp_bend_badge, '文字框', 'neutral')
            self.insp_bend_headline_var.set('已设为文字框，不参与生成')
            self._bend_headline_lbl.configure(fg=self._c('INK3'))
            self._bend_card_msg_var.set('如果这是实体零件，点上方「零件」即可纳入生成。')
            self._bend_detail_lbl.configure(fg=self._c('INK3'))
            self._bend_detail_lbl.pack(anchor='w', before=self._bend_ref_sep, pady=(2, 0))
        elif code in {'ready', 'explicit_warn'}:
            is_warn = code == 'explicit_warn'
            cov = st.get('coverage') or {}
            conv = st.get('converted') or {}
            bd = float(cov.get('deduction_mm', conv.get('bend_deduction_mm', 0.0)))
            ba = float(cov.get('bend_allowance_mm', conv.get('bend_allowance_mm', 0.0)))
            eq_k = float(cov.get('equivalent_k', conv.get('k_factor', 0.0)))
            ratio = float(cov.get('deduction_factor', conv.get('deduction_factor', 0.0)))
            is_custom = not bool(cov)
            self.set_badge_tone(self.insp_bend_badge, '需复核' if is_warn else '规则就绪', 'warn' if is_warn else 'ok')
            if is_custom:
                self.insp_bend_headline_var.set(f'已改用其他：每弯扣 {bd:g} mm')
                self._bend_headline_lbl.configure(fg=self._c('WARN') if is_warn else self._c('ACCENT'))
            else:
                self.insp_bend_headline_var.set(f'按本厂默认：每弯扣 {bd:g} mm')
                self._bend_headline_lbl.configure(fg=self._c('OK'))
            self.insp_bd_val_var.set(f'{bd:.2f} mm' if abs(bd - round(bd, 1)) > 1e-3 else f'{bd:g} mm')
            self.insp_ba_val_var.set(f'{ba:.2f} mm')
            self.insp_k_val_var.set(f'{eq_k:.3f}')
            if cov:
                rid = str((cov.get('rule') or {}).get('id') or '本厂规则')
                meta = f'命中 {rid} ({ratio:.2f}×t)'
                self._bend_meta_lbl.configure(fg=self._c('OK'))
            else:
                warns = list(conv.get('physical_warnings') or ())
                if warns:
                    meta = f'⚠ {warns[0]}'
                    self._bend_meta_lbl.configure(fg=self._c('WARN'))
                else:
                    prefix = '逐件覆写' if (prof in self.part_bend_overrides and self._current_bend_mode_key() == 'factory_table') else '显式参数'
                    meta = f'{prefix} ({ratio:.2f}×t)'
                    self._bend_meta_lbl.configure(fg=self._c('ACCENT'))
            self.insp_bend_meta_var.set(meta)
            self._sync_insp_bend_seg(is_custom, visible=True)
            self._insp_bend_choice_row.pack(fill='x', before=self._bend_ref_sep, pady=(5, 0))
        elif code == 'no_thickness':
            self.set_badge_tone(self.insp_bend_badge, '待定板厚', 'warn')
            self.insp_bend_headline_var.set('请先填入本件板厚')
            self._bend_headline_lbl.configure(fg=self._c('WARN'))
            self._bend_card_msg_var.set('填完板厚后会自动匹配本厂默认扣除值。')
            self._bend_detail_lbl.configure(fg=self._c('INK2'))
            self._bend_detail_lbl.pack(anchor='w', before=self._bend_ref_sep, pady=(2, 0))
        else:
            lbl = '待确认' if code in {'missing_rule', 'unconfirmed_rule', 'ambiguous_rules'} else '需填写'
            self.set_badge_tone(self.insp_bend_badge, lbl, 'warn')
            t_tag = f'{float(eff_t):g}mm ' if eff_t is not None else ''
            if code == 'missing_rule':
                self.insp_bend_headline_var.set(f'本厂默认表暂无 {t_tag}规则')
                msg = '点下面按钮填写扣除值，或切到「改用其他」。'
                btn_lbl = f'填写 {t_tag}扣除值…'
            elif code == 'unconfirmed_rule':
                self.insp_bend_headline_var.set(f'{t_tag}规则尚未确认')
                msg = '请点下面按钮核对并确认后继续。'
                btn_lbl = '确认扣除值…'
            elif code == 'ambiguous_rules':
                self.insp_bend_headline_var.set(f'{t_tag}存在重复规则')
                msg = '请点下面按钮指定本次使用的扣除值。'
                btn_lbl = '指定扣除值…'
            elif code == 'explicit_empty':
                self.insp_bend_headline_var.set('请填写自定义折弯数值')
                msg = '已在底部切到「改用其他」，请填入数值。'
                btn_lbl = '填写扣除值…'
            else:
                self.insp_bend_headline_var.set('折弯数值无效')
                msg = str(st.get('short') or '请检查并重新填写折弯扣除值。')
                btn_lbl = '重新填写…'
            self._bend_headline_lbl.configure(fg=self._c('WARN'))
            self._bend_card_msg_var.set(msg)
            self._bend_detail_lbl.configure(fg=self._c('INK2'))
            self._bend_detail_lbl.pack(anchor='w', before=self._bend_ref_sep, pady=(1, 4))
            self.insp_config_bend_btn.configure(text=btn_lbl)
            self.insp_config_bend_btn.pack(fill='x', before=self._bend_ref_sep, pady=(2, 0))
        self._sync_bend_preview_bar()

    def open_bend_confirm_for_selected(self, *, allow_ready: bool = False) -> dict[str, Any] | None:
        """从右侧检视器主动打开「折弯工艺参数待确认」引导弹窗。"""
        from ui.dialogs.sheet_bend_confirm_dialog import open_sheet_bend_confirm_dialog

        missing = self._missing_bend_rule_candidates()
        if not missing and self.selected_profile is not None and self.selected_profile in self._by_profile:
            cand = self._by_profile[self.selected_profile]
            st = self._inspect_part_bend_status(cand)
            if st['status'] in {'missing_rule', 'unconfirmed_rule', 'ambiguous_rules'} or (
                allow_ready and st['status'] in {'ready', 'explicit_warn'}
            ):
                missing = [{'cand': cand, 'bend_status': st}]
        if not missing:
            return None

        r_val, a_val = self._parsed_bend_geom()
        pending_rows = []
        for item in missing:
            c = item['cand']
            bs = item['bend_status']
            if bs.get('thickness_mm') is None:
                continue
            pending_rows.append({
                'label': str(c['label']),
                'profile': int(c['profile']),
                'part_no': str(c.get('part_no') or c['label']),
                'thickness_mm': float(bs['thickness_mm']),
                'thickness_source': str(bs.get('thickness_source') or ''),
                'thickness_origin': str(bs.get('thickness_origin') or ''),
                'radius_mm': float(bs.get('radius_mm') or r_val or 1.0),
                'angle_degrees': float(bs.get('angle_degrees') or a_val or 90.0),
                'direction': 'normal',
                'bend_count': int(bs.get('bend_count') or len(c.get('bend_indices') or ())),
                'rule_status': str(bs.get('status') or 'missing_rule'),
                'error': str((bs.get('coverage') or {}).get('message') or bs.get('short') or '本厂扣除表未覆盖该规格'),
            })
        if not pending_rows:
            return None

        default_t: float | None = None
        try:
            raw_t = self.thickness_var.get().strip()
            if raw_t:
                default_t = float(raw_t)
        except ValueError:
            default_t = None

        res = open_sheet_bend_confirm_dialog(
            self.frame,
            pending_rows=pending_rows,
            tokens=self.tokens,
            ctx=self.ctx,
            family=self.family,
            mono_family=self.mono_family,
            default_thickness_hint=default_t,
            delivery_enabled=bool(self.delivery_var.get()),
        )
        if not res:
            return None
        self._apply_bend_dialog_result_to_ui(res)
        return res

    def _apply_bend_dialog_result_to_ui(self, res: dict[str, Any], *, apply_explicit_to_page: bool = True) -> None:
        ov_map = res.get('thickness_overrides') or {}
        by_label = {str(c['label']): int(c['profile']) for c in self._candidates if 'label' in c and 'profile' in c}
        bend_ov_map = res.get('part_bend_overrides') or {}
        action = res.get('action')
        if ov_map or (action == 'explicit_once' and apply_explicit_to_page and bend_ov_map):
            self._push_sheet_undo_snapshot()
        if ov_map:
            for lbl, thk_v in ov_map.items():
                if lbl in by_label:
                    prof_i = by_label[lbl]
                    self.part_thickness_overrides[prof_i] = float(thk_v)
                    self.part_bend_overrides.pop(prof_i, None)
        if action == 'saved_to_shop_table':
            self.part_bend_overrides.clear()
            self.refresh_craft_reference(invalidate_confirm=False)
        elif action == 'explicit_once' and apply_explicit_to_page:
            if bend_ov_map:
                for lbl, spec_dict in bend_ov_map.items():
                    if lbl in by_label:
                        self.part_bend_overrides[by_label[lbl]] = dict(spec_dict)
            elif res.get('value') is not None:
                mode_key = str(res.get('bend_mode') or 'bend_deduction')
                self.bend_mode_var.set(_BEND_MODE_LABEL_BY_KEY.get(mode_key, _BEND_MODE_CHOICES[0][0]))
                self.bend_value_var.set(f"{float(res['value']):g}")
        self._refresh_all_tree_bend_rows()
        self._refresh_counts()
        self._refresh_inspector()
        self._draw_canvas()

    def _rebuild_thickness_chips(self, cand: dict[str, Any] | None) -> None:
        if not hasattr(self, 'part_thk_chip_frame'):
            return
        prof = int(cand.get('profile', 0)) if cand else None
        cand_values: list[str] = []
        if cand:
            for src in cand.get('thickness_sources') or ():
                val = src.get('value')
                if isinstance(val, (int, float)) and val > 0:
                    s = f'{float(val):g}'
                    if s not in cand_values:
                        cand_values.append(s)
            for txt in cand.get('inside_texts') or cand.get('text_inside') or ():
                for m in re.finditer(r'(?:^|[\s(,;|])t\s*=\s*(\d+(?:\.\d+)?)\s*(?:mm)?', str(txt), re.IGNORECASE):
                    try:
                        tv = float(m.group(1))
                        if math.isfinite(tv) and 0 < tv <= 50:
                            s = f'{tv:g}'
                            if s not in cand_values:
                                cand_values.append(s)
                    except ValueError:
                        pass
        has_clear_single_thk = bool(
            cand is not None
            and not self._is_text_frame(cand)
            and not cand.get('thickness_conflict')
            and (cand.get('thickness_mm') is not None or (prof is not None and prof in self.part_thickness_overrides))
            and len(cand_values) <= 1
        )
        if cand is None or self._is_text_frame(cand) or has_clear_single_thk:
            if self._last_chip_values != ():
                self._last_chip_values = ()
                for child in list(self.part_thk_chip_frame.winfo_children()):
                    child.destroy()
            if self.part_thk_chip_frame.winfo_manager():
                self.part_thk_chip_frame.grid_remove()
            return
        values = list(cand_values)
        for dflt in ('2', '3', '4'):
            if dflt not in values:
                values.append(dflt)
        chip_sig = tuple(values[:5])
        if not self.part_thk_chip_frame.winfo_manager():
            self.part_thk_chip_frame.grid(row=5, column=0, sticky='ew', pady=(0, 8))
        if chip_sig == self._last_chip_values:
            return
        self._last_chip_values = chip_sig
        for child in list(self.part_thk_chip_frame.winfo_children()):
            child.destroy()
        for s in chip_sig:
            btn = self.button(
                self.part_thk_chip_frame,
                f'{s}mm',
                lambda v=s: self.apply_selected_thickness(v),
                variant='chip',
                padx=7,
                pady=1,
                size=8,
            )
            btn.pack(side='left', padx=(0, 4))
            self._bind_insp_wheel(btn)

    def _get_cached_part_dfm(
        self,
        prof: int,
        cand: dict[str, Any],
        preview_geom: dict[str, Any] | None,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        eff_t = self._effective_thickness_for_dfm(prof, cand)
        r_val = 1.0
        try:
            rv = float(self.radius_var.get().strip())
            if math.isfinite(rv) and rv >= 0:
                r_val = rv
        except Exception:
            r_val = 1.0
        mode, preserve = self.part_resize_modes.get(prof, ('length_proportional_holes', True))
        raw_len = self.length_drafts.get(prof, '') if preview_geom is not None else ''
        rep_sha = (self.report or {}).get('source_sha256')
        key = (rep_sha, prof, raw_len, mode, preserve, eff_t, r_val, preview_geom is not None)
        if key == self._dfm_cache_key and self._dfm_cache_val is not None:
            return self._dfm_cache_val
        from sheet_part_resize import evaluate_sheet_bend_flanges, evaluate_sheet_hole_clearances

        active_contour = (preview_geom or cand).get('contour_points') or ()
        active_holes = (preview_geom if preview_geom is not None else cand).get('holes') or ()
        active_bends = (preview_geom if preview_geom is not None else cand).get('bend_segments') or ()
        dfm = evaluate_sheet_hole_clearances(
            active_contour,
            active_holes,
            active_bends,
            thickness_mm=eff_t,
            radius_mm=r_val,
        )
        bdfm = evaluate_sheet_bend_flanges(active_contour, active_bends, thickness_mm=eff_t)
        self._dfm_cache_key = key
        self._dfm_cache_val = (dfm, bdfm)
        return dfm, bdfm

    def _refresh_inspector_diff(self) -> None:
        if not hasattr(self, 'insp_diff_var'):
            return
        prof = self.selected_profile
        cand = self._by_profile.get(prof) if prof is not None else None
        if not cand or self._is_text_frame(cand):
            self.insp_diff_var.set('未选中可生成零件（请在画布点选实线轮廓，或将文字框切回「零件」）。')
            return
        orig_len = self._original_length(prof)
        bounds = cand.get('bounds_mm') or (0, 0, 0, 0)
        ow = float(bounds[2]) - float(bounds[0])
        oh = float(bounds[3]) - float(bounds[1])
        mode, preserve = self.part_resize_modes.get(prof, ('length_proportional_holes', True))
        raw_len = self.length_drafts.get(prof, self.length_var.get()).strip()
        try:
            target = float(raw_len)
            if not math.isfinite(target) or target <= 0:
                raise ValueError
        except ValueError:
            self.insp_diff_var.set(f'原外形：{ow:g}×{oh:g} mm | 请输入有效目标长度（mm）')
            return
        from sheet_part_resize import preview_part_resize_geometry
        prev = preview_part_resize_geometry(cand, {
            'label': str(cand['label']),
            'profile': prof,
            'mode': mode,
            'target_length_mm': target,
            'preserve_hole_size': preserve,
        })
        tw, th = prev['target_size_mm']
        dl = prev['delta_length_mm']
        size_line = (
            f'外形：{ow:g}×{oh:g} → {tw:g}×{th:g} mm (Δ{dl:+g})'
            if abs(dl) > 1e-6
            else f'外形：{ow:g}×{oh:g} mm（原长 · 改长不改板厚）'
        )
        hole_cnt = len(cand.get('holes') or ())
        pat_hints = cand.get('hole_pattern_hints') or ()
        if pat_hints:
            p0 = pat_hints[0]
            pat_str = f'可编辑阵列 {len(pat_hints)} 组 ({p0["count"]}×Ø{p0["diameter_mm"]:g})'
        else:
            pat_str = f'{hole_cnt} 孔' if hole_cnt else '无孔'
        dfm, bdfm = self._get_cached_part_dfm(prof, cand, prev if abs(dl) > 1e-6 else None)
        self._last_hole_dfm = dfm
        self._last_bend_dfm = bdfm
        dfm_parts: list[str] = []
        if dfm['hole_count'] > 0:
            edge_s = f"{dfm['tightest_edge_mm']:g}" if dfm['tightest_edge_mm'] is not None else '—'
            bend_s = f"{dfm['tightest_bend_mm']:g}" if dfm['tightest_bend_mm'] is not None else '—'
            if dfm['limits_pending_thickness']:
                dfm_parts.append(f'孔距 边{edge_s}/弯{bend_s}mm(待板厚)')
            elif dfm['violation_count'] > 0:
                dfm_parts.append(f"⚠ {dfm['violation_count']}孔距不足(边{edge_s}/弯{bend_s})")
            else:
                dfm_parts.append(f'孔距正常(边{edge_s}/弯{bend_s}mm)')
        if bdfm['bend_count'] > 0:
            fl_s = f"{bdfm['tightest_flange_mm']:g}" if bdfm['tightest_flange_mm'] is not None else '—'
            if bdfm['limits_pending_thickness']:
                dfm_parts.append(f'最小折边 {fl_s}mm')
            elif bdfm['violation_count'] > 0:
                dfm_parts.append(f"⚠ 折边警示({len(bdfm['short_flange_bends'])}短边/{len(bdfm['narrow_channel_pairs'])}窄槽)")
            else:
                dfm_parts.append(f"折边 {fl_s}mm (V{bdfm['v_die_width_mm']:g})")
        dfm_line = ('\nDFM：' + ' · '.join(dfm_parts)) if dfm_parts else ''
        self.insp_diff_var.set(
            f'{size_line}\n'
            f'孔槽：{pat_str} · {"保原孔径" if preserve or mode != "uniform_scale" else "随外形缩放"}{dfm_line}'
        )

    def _effective_thickness_for_dfm(self, prof: int | None, cand: dict[str, Any]) -> float | None:
        if prof is not None and prof in self.part_thickness_overrides:
            return float(self.part_thickness_overrides[prof])
        if cand.get('thickness_mm') is not None and not cand.get('thickness_conflict'):
            try:
                tv = float(cand['thickness_mm'])
                if math.isfinite(tv) and tv > 0:
                    return tv
            except (TypeError, ValueError):
                pass
        raw = self.thickness_var.get().strip() if hasattr(self, 'thickness_var') else ''
        if raw:
            try:
                tv = float(raw)
                if math.isfinite(tv) and tv > 0:
                    return tv
            except ValueError:
                pass
        return None

    def _refresh_inspector(self) -> None:
        if not hasattr(self, 'insp_title_var'):
            return
        prof = self.selected_profile
        cand = self._by_profile.get(prof) if prof is not None else None
        if not cand:
            self.insp_title_var.set('未选中零件')
            self.insp_export_var.set(False)
            self.insp_export_chk.configure(state='disabled')
            self.resize_mode_combo.configure(state='disabled')
            self.insp_confirm_btn.configure(state='disabled')
            self.insp_reset_btn.configure(state='disabled')
            self.insp_apply_thk_btn.configure(state='disabled')
            self.insp_clear_thk_btn.configure(state='disabled')
            self.insp_line_review_btn and self.insp_line_review_btn.configure(state='disabled')
            if hasattr(self, 'insp_type_part_btn'):
                self.insp_type_part_btn.configure(state='disabled')
                self.insp_type_frame_btn.configure(state='disabled')
            self.insp_inside_text_var.set('')
            if self._insp_inside_text_lbl.winfo_manager():
                self._insp_inside_text_lbl.grid_remove()
            if hasattr(self, 'insp_similar_btn') and self.insp_similar_btn is not None:
                self.insp_similar_btn.configure(state='disabled')
            self._part_thk_syncing = True
            try:
                self.part_thickness_var.set('')
            finally:
                self._part_thk_syncing = False
            if hasattr(self, 'set_button_variant'):
                self.set_button_variant(self.insp_apply_thk_btn, 'chip')
            self.insp_diff_var.set('请在左侧或画布点选一个零件以预览与编辑尺寸规则。')
            self.insp_evidence_var.set('')
            self._rebuild_thickness_chips(None)
            self._refresh_inspector_bend_card()
            return

        is_frame = self._is_text_frame(cand)
        if is_frame:
            ptype = '文字框'
        else:
            ptype = '折弯件' if cand.get('bend_indices') else '平板件'
        self.insp_title_var.set(f"{cand.get('part_no') or '#' + str(prof)} · {ptype}")
        self.insp_export_var.set(str(cand['label']) in self.checked_labels)
        self.insp_export_chk.configure(state='normal' if self._can_select(cand) else 'disabled')
        if hasattr(self, 'insp_type_part_btn'):
            self.insp_type_part_btn.configure(state='normal')
            self.insp_type_frame_btn.configure(state='normal')
            if hasattr(self, 'set_button_variant'):
                self.set_button_variant(self.insp_type_part_btn, 'chip' if is_frame else 'accent')
                self.set_button_variant(self.insp_type_frame_btn, 'accent' if is_frame else 'chip')
            self.insp_type_part_btn.configure(font=(self.family, 8, 'normal' if is_frame else 'bold'))
            self.insp_type_frame_btn.configure(font=(self.family, 8, 'bold' if is_frame else 'normal'))
        if list_list := list(cand.get('inside_texts') or cand.get('text_inside') or ()):
            preview_txt = '；'.join(str(x).strip() for x in list_list[:2] if str(x).strip())
            if len(preview_txt) > 58:
                preview_txt = preview_txt[:56] + '…'
            self.insp_inside_text_var.set(f'内含文字：{preview_txt}')
            self._insp_inside_text_lbl.grid(row=4, column=0, sticky='ew', pady=(2, 2))
        else:
            self.insp_inside_text_var.set('')
            if self._insp_inside_text_lbl.winfo_manager():
                self._insp_inside_text_lbl.grid_remove()
        self.resize_mode_combo.configure(state='readonly' if not is_frame else 'disabled')
        mode_pair = self.part_resize_modes.get(prof, ('length_proportional_holes', True))
        self.resize_mode_var.set(_RESIZE_LABEL_BY_KEY.get(mode_pair, _RESIZE_MODE_CHOICES[0][0]))
        self.insp_confirm_btn.configure(state='normal' if not is_frame else 'disabled')
        if hasattr(self, 'insp_similar_btn') and self.insp_similar_btn is not None:
            self.insp_similar_btn.configure(state='normal' if not is_frame else 'disabled')
        self.insp_reset_btn.configure(state='normal' if not is_frame else 'disabled')
        self.insp_apply_thk_btn.configure(state='normal' if not is_frame else 'disabled')
        self.insp_clear_thk_btn.configure(state='normal' if prof in self.part_thickness_overrides else 'disabled')
        self._part_thk_syncing = True
        try:
            if prof in self.part_thickness_overrides:
                self.part_thickness_var.set(f"{self.part_thickness_overrides[prof]:g}")
            elif cand.get('thickness_mm') is not None:
                self.part_thickness_var.set(f"{float(cand['thickness_mm']):g}")
            else:
                self.part_thickness_var.set('')
        finally:
            self._part_thk_syncing = False
        if hasattr(self, 'set_button_variant'):
            self.set_button_variant(self.insp_apply_thk_btn, 'chip')
            self.insp_apply_thk_btn.configure(font=(self.family, 8))

        if self.insp_line_review_btn is not None:
            self.insp_line_review_btn.configure(state='normal' if self.source_var.get().strip() else 'disabled')
            if hasattr(self, 'set_button_variant'):
                accent_lr = bool(cand.get('line_role_pending') or cand.get('has_local_special_note'))
                self.set_button_variant(self.insp_line_review_btn, 'accent' if accent_lr else 'chip')
                self.insp_line_review_btn.configure(font=(self.family, 8, 'bold' if accent_lr else 'normal'))

        ev = cand.get('evidence') or {}
        thk_ev = ev.get('thickness') or {}
        ev_lines: list[str] = []
        bend_cnt = len(cand.get('bend_indices') or ())
        qty_val = cand.get('quantity', 1)
        qty_src = str(cand.get('quantity_source') or '')
        if len(qty_src) > 22:
            qty_src = qty_src[:20] + '…'
        qty_desc = f'{qty_val}件 ({qty_src})' if qty_src else f'{qty_val}件'
        ev_lines.append(f'折弯线：{bend_cnt} 条 · 数量：{qty_desc}')
        if prof in self.part_thickness_overrides:
            ev_lines.append(f'板厚：{self.part_thickness_overrides[prof]:g} mm（已就地指定）')
        elif thk_ev.get('conflict'):
            cands_txt = '、'.join(str(x.get('source_text') or x.get('value')) for x in thk_ev.get('candidates') or ())
            ev_lines.append(f'⚠ 板厚冲突（{cands_txt or "多值"}）→ 请上方指定')
        elif cand.get('thickness_mm') is not None:
            thk_src = str(cand.get('thickness_source') or '图面')
            if len(thk_src) > 26:
                thk_src = thk_src[:24] + '…'
            ev_lines.append(f"板厚依据：{cand['thickness_mm']:g} mm ({thk_src})")
        else:
            ev_lines.append('板厚依据：未识别（上方或底部指定）')

        notes = ev.get('special_notes') or cand.get('local_special_notes') or ()
        if notes:
            n_desc = '；'.join(f"{n.get('text', '')[:16]}({n.get('instruction_hint', '')})" for n in notes[:2])
            ev_lines.append(f'局部说明：{n_desc}')
        if cand.get('line_role_pending'):
            ev_lines.append('⚠ 待逐线核对（折弯/反刀/打码焊接）')

        self.insp_evidence_var.set('\n'.join(ev_lines))
        self._rebuild_thickness_chips(cand)
        self._refresh_inspector_bend_card()
        self._refresh_inspector_diff()
        self._invoke_callback('on_selection_changed')

    def _animate_length_cursors(self, center, half_span, horizontal, color):
        canvas = self.canvas
        cx, cy = center
        cursors = [canvas.create_polygon(0, 0, 0, 0, 0, 0, fill=color,
                                         outline=self._c('SURFACE'), tags=('length_cursor',))
                   for _ in range(2)]

        def frame(step):
            if not canvas.type(cursors[0]):
                return
            progress = step / 18
            distance = half_span * progress * (2 - progress)
            for cursor, sign in zip(cursors, (-1, 1)):
                dx, dy = (sign, 0) if horizontal else (0, sign)
                x, y = cx + dx * distance, cy + dy * distance
                canvas.coords(cursor, x, y, x-9*dx-4*dy, y-9*dy+4*dx,
                              x-9*dx+4*dy, y-9*dy-4*dx)
                canvas.tag_raise(cursor)
            if step < 18:
                canvas.after(18, frame, step+1)
            else:
                canvas.after(90, lambda: canvas.delete(*cursors))
        frame(0)

    def _draw_canvas(self, *, animate=False) -> None:
        c = self.canvas
        t = self.tokens
        c.delete('all')
        self.zoom_label.set(f'{self._zoom:.0%}')
        placed_toolbar = False
        placed_frame_toolbar = False
        if not self._candidates or not self._world_bounds:
            w = max(c.winfo_width(), 240)
            h = max(c.winfo_height(), 180)
            c.create_text(w / 2, h / 2, text='选择 DXF 图纸后在此交互预览轮廓与折弯警示', fill=t['INK3'], font=(self.family, 9))
            self._last_transform = None
            self.length_toolbar.place_forget()
            if hasattr(self, 'frame_choice_toolbar'):
                self.frame_choice_toolbar.place_forget()
            return

        x0, y0, x1, y1 = self._world_bounds
        cw = max(c.winfo_width(), 320)
        ch = max(c.winfo_height(), 220)
        # 顶部与右侧保留充足留白（56px），既避免 125% High-DPI 下顶部零件号贴边裁切，又严格维持 to_px 的 ch-20 契约
        base_scale = min(max(cw - 56, 1) / max(x1 - x0, 1e-6), max(ch - 56, 1) / max(y1 - y0, 1e-6))
        scale = base_scale * self._zoom
        pad_x = 20.0
        self._last_transform = (x0, y0, scale, ch, pad_x)

        def to_px(wx: float, wy: float) -> tuple[float, float]:
            return (pad_x + (wx - x0) * scale + self._pan_x, ch - 20 - (wy - y0) * scale + self._pan_y)

        placed_boxes: list[tuple[float, float, float, float]] = []

        def _est_box(x: float, y: float, text: str, anchor: str, font_sz: int = 8) -> tuple[float, float, float, float]:
            cjk = sum(1 for ch_s in text if ord(ch_s) > 127)
            ascii_n = len(text) - cjk
            scale_f = max(font_sz, 7) / 8.0
            tw = (cjk * 11.5 + ascii_n * 6.8 + 4.0) * scale_f
            th = 15.0 * scale_f
            if 'e' in anchor:
                bx1, bx2 = x - tw, x
            elif 'w' in anchor:
                bx1, bx2 = x, x + tw
            else:
                bx1, bx2 = x - tw / 2.0, x + tw / 2.0
            if 's' in anchor:
                by1, by2 = y - th, y
            elif 'n' in anchor:
                by1, by2 = y, y + th
            else:
                by1, by2 = y - th / 2.0, y + th / 2.0
            return (bx1, by1, bx2, by2)

        def _collides(box: tuple[float, float, float, float]) -> bool:
            ax1, ay1, ax2, ay2 = box
            for bx1, by1, bx2, by2 in placed_boxes:
                if ax1 < bx2 + 3 and ax2 + 3 > bx1 and ay1 < by2 + 2 and ay2 + 2 > by1:
                    return True
            return False

        def _place_text(
            x: float,
            y: float,
            text: str,
            *,
            anchor: str = 'w',
            fill: str,
            font_sz: int = 8,
            bold: bool = False,
            tags: tuple[str, ...] = (),
            alt_positions: tuple[tuple[float, float, str], ...] = (),
            bg_pill: bool = False,
            skip_if_crowded: bool = False,
        ) -> tuple[float, float, str] | None:
            candidates: list[tuple[float, float, str]] = [(x, y, anchor), *alt_positions]
            # 补充多档上下错行避让候选，防止同件多标注互相压字
            for dy in (18.0, -18.0, 36.0, -36.0, 54.0, -54.0):
                candidates.append((x, y + dy, anchor))
            chosen: tuple[float, float, str] | None = None
            chosen_box: tuple[float, float, float, float] | None = None
            for cx_t, cy_t, anc in candidates:
                # 边界夹紧（上下左右不贴边裁切）
                box0 = _est_box(cx_t, cy_t, text, anc, font_sz)
                tw = box0[2] - box0[0]
                th = box0[3] - box0[1]
                adj_x, adj_y, adj_anc = cx_t, cy_t, anc
                if box0[2] > cw - 8:
                    if 'w' in adj_anc:
                        adj_x = max(8.0 + tw, cw - 8.0)
                        adj_anc = adj_anc.replace('w', 'e')
                    elif 'e' not in adj_anc:
                        adj_x = min(adj_x, cw - 8.0 - tw / 2.0)
                if box0[0] < 6:
                    if 'e' in adj_anc:
                        adj_x = 6.0
                        adj_anc = adj_anc.replace('e', 'w')
                    elif 'w' not in adj_anc:
                        adj_x = max(adj_x, 6.0 + tw / 2.0)
                if 's' in adj_anc:
                    adj_y = max(th + 6.0, min(ch - 6.0, adj_y))
                elif 'n' in adj_anc:
                    adj_y = max(6.0, min(ch - th - 6.0, adj_y))
                else:
                    adj_y = max(th / 2.0 + 6.0, min(ch - th / 2.0 - 6.0, adj_y))
                box = _est_box(adj_x, adj_y, text, adj_anc, font_sz)
                if not _collides(box):
                    chosen = (adj_x, adj_y, adj_anc)
                    chosen_box = box
                    break
            if chosen is None:
                if skip_if_crowded:
                    return None
                # 全部候选仍碰撞时取首个已夹紧位置并纵向错开
                cx_t, cy_t, anc = candidates[0]
                box0 = _est_box(cx_t, cy_t, text, anc, font_sz)
                tw, th = box0[2] - box0[0], box0[3] - box0[1]
                if box0[2] > cw - 8 and 'w' in anc:
                    cx_t = cw - 8.0
                    anc = anc.replace('w', 'e')
                cy_t = max(th + 6.0 if 's' in anc else th / 2.0 + 6.0, min(ch - 8.0, cy_t))
                chosen = (cx_t, cy_t, anc)
                chosen_box = _est_box(cx_t, cy_t, text, anc, font_sz)
            placed_boxes.append(chosen_box)
            if bg_pill and chosen_box is not None:
                c.create_rectangle(
                    chosen_box[0] - 2,
                    chosen_box[1] - 1,
                    chosen_box[2] + 2,
                    chosen_box[3] + 1,
                    fill=t['CANVAS_BG'],
                    outline='',
                    tags=tags,
                )
            c.create_text(
                chosen[0],
                chosen[1],
                anchor=chosen[2],
                text=text,
                fill=fill,
                font=(self.family, font_sz, 'bold' if bold else 'normal'),
                tags=tags,
            )
            return chosen

        def draw_hole(hole: dict[str, Any], *, fill_color: str, line_width: int = 1, dash: tuple[int, ...] = ()) -> None:
            kind = str(hole.get('kind') or '').lower()
            if kind == 'circle' and 'cx' in hole and 'cy' in hole and 'r' in hole:
                x_a, y_a = to_px(float(hole['cx']) - float(hole['r']), float(hole['cy']) + float(hole['r']))
                x_b, y_b = to_px(float(hole['cx']) + float(hole['r']), float(hole['cy']) - float(hole['r']))
                c.create_oval(x_a, y_a, x_b, y_b, outline=fill_color, width=line_width, dash=dash)
            elif hole.get('points') and len(hole['points']) >= 2:
                hflat = [coord for wx, wy in hole['points'] for coord in to_px(float(wx), float(wy))]
                c.create_line(*hflat, fill=fill_color, width=line_width, dash=dash)

        for cand in self._candidates:
            prof = int(cand['profile'])
            is_sel = prof == self.selected_profile
            is_frame = self._is_text_frame(cand)
            pts = cand.get('contour_points') or ()
            bounds = cand.get('bounds_mm')
            preview_geom = None
            if bounds and prof in self.length_drafts and (is_sel or prof in self.confirmed_lengths):
                original = self._original_length(prof)
                try:
                    target_val = float(self.length_drafts[prof])
                except ValueError:
                    target_val = 0.0
                if (
                    original
                    and math.isfinite(target_val)
                    and 0 < target_val <= original * 10000
                    and not math.isclose(target_val, original, rel_tol=0.0, abs_tol=1e-6)
                ):
                    mode, preserve = self.part_resize_modes.get(prof, ('length_proportional_holes', True))
                    from sheet_part_resize import preview_part_resize_geometry
                    preview_geom = preview_part_resize_geometry(cand, {
                        'label': str(cand['label']),
                        'profile': prof,
                        'mode': mode,
                        'target_length_mm': target_val,
                        'preserve_hole_size': preserve,
                    })

            if len(pts) >= 2:
                flat = [coord for wx, wy in pts for coord in to_px(wx, wy)]
                has_outline = preview_geom is not None and len(preview_geom.get('contour_points') or ()) >= 2
                c.create_line(
                    *flat, tags=() if has_outline else (f'outline_{prof}',),
                    fill=t['INK3'] if has_outline else t['ACCENT'] if is_sel else (t['INK3'] if is_frame else t['CANVAS_LINE']),
                    width=3 if is_sel and not has_outline else 1,
                    dash=(3, 3) if has_outline or (is_frame and not is_sel) else (),
                )
                if has_outline and preview_geom is not None:
                    pflat = [coord for pt in preview_geom['contour_points'] for coord in to_px(pt[0], pt[1])]
                    c.create_line(*pflat, fill=t['ACCENT'], width=2, tags=(f'outline_{prof}',))
                    if animate and is_sel and bounds:
                        cx = (bounds[0] + bounds[2]) / 2.0
                        cy = (bounds[1] + bounds[3]) / 2.0
                        self._animate_length_cursors(
                            to_px(cx, cy),
                            preview_geom['target_length_mm'] * scale / 2.0,
                            preview_geom['length_axis'] == 'x',
                            t['ACCENT'],
                        )

            hole_color = t['ACCENT'] if is_sel else (t['INK3'] if is_frame else t['CANVAS_LINE'])
            if preview_geom is not None:
                for orig_hole in cand.get('holes') or ():
                    draw_hole(orig_hole, fill_color=t['INK3'], line_width=1, dash=(3, 3))
                for prev_hole in preview_geom.get('holes') or ():
                    draw_hole(prev_hole, fill_color=t['ACCENT'], line_width=2 if is_sel else 1)
                for seg in cand.get('bend_segments') or ():
                    sx1, sy1 = to_px(*seg[0])
                    sx2, sy2 = to_px(*seg[1])
                    c.create_line(sx1, sy1, sx2, sy2, fill=t['INK3'], width=1, dash=(3, 3))
                for seg in preview_geom.get('bend_segments') or ():
                    sx1, sy1 = to_px(*seg[0])
                    sx2, sy2 = to_px(*seg[1])
                    c.create_line(sx1, sy1, sx2, sy2, fill=t['WARN'] if is_sel else t['ACCENT'], width=2 if is_sel else 1, dash=(5, 3))
            else:
                for hole in cand.get('holes') or ():
                    draw_hole(hole, fill_color=hole_color, line_width=1)
                for seg in cand.get('bend_segments') or ():
                    sx1, sy1 = to_px(*seg[0])
                    sx2, sy2 = to_px(*seg[1])
                    c.create_line(
                        sx1, sy1, sx2, sy2,
                        fill=t['WARN'] if is_sel else t['ACCENT'],
                        width=2 if is_sel else 1,
                        dash=(5, 3),
                    )

            b = cand.get('bounds_mm')
            part_px_bounds: tuple[float, float, float, float] | None = None
            if b and len(b) == 4:
                lx, ly = to_px(b[0], b[3])
                rx, by = to_px(b[2], b[1])
                part_px_bounds = (lx, ly, rx, by)
                if is_sel and self._frame_toolbar_open and not self._drag_moved:
                    right, bottom = rx, by
                    w, h = c.winfo_width(), c.winfo_height()
                    if right >= 0 and bottom >= 0 and lx < w and ly < h and hasattr(self, 'frame_choice_toolbar'):
                        fbar = self.frame_choice_toolbar
                        bw, bh = fbar.winfo_reqwidth(), fbar.winfo_reqheight()
                        x = max(6, min((lx + right - bw) / 2, w - bw - 6))
                        y = ly - bh - 24 if ly >= bh + 30 else min(bottom + 10, max(6, h - bh - 6))
                        placed_frame_toolbar = True
                        if is_frame:
                            self._frame_choice_msg_lbl.configure(text='疑似文字框，是否作为零件？')
                        else:
                            self._frame_choice_msg_lbl.configure(text='已设为零件，是否改回文字框？')
                        if hasattr(self, 'frame_promote_all_btn'):
                            likely_cnt = len(self._likely_sheet_text_frames())
                            if is_frame and likely_cnt >= 2:
                                self.frame_promote_all_btn.configure(text=f'全部 {likely_cnt} 个含折弯/板厚框设为零件')
                                if not self.frame_promote_all_btn.winfo_manager():
                                    self.frame_promote_all_btn.pack(side='left', padx=(5, 0))
                            elif self.frame_promote_all_btn.winfo_manager():
                                self.frame_promote_all_btn.pack_forget()
                        fbar.place(x=x, y=max(6, min(y, h - bh - 6)), width=min(w - 12, max(bw, fbar.winfo_reqwidth())))
                elif is_sel and self._toolbar_open and not self._drag_moved and self.editor_profile == prof:
                    right, bottom = rx, by
                    w, h = c.winfo_width(), c.winfo_height()
                    if right >= 0 and bottom >= 0 and lx < w and ly < h:
                        bar = self.length_toolbar
                        bw, bh = bar.winfo_reqwidth(), bar.winfo_reqheight()
                        x = max(6, min((lx + right - bw) / 2, w - bw - 6))
                        y = ly - bh - 24 if ly >= bh + 30 else bottom + 10
                        placed_toolbar = True
                        bar.place(x=x, y=max(6, min(y, h - bh - 6)), width=min(w - 12, bw))
                base_no = str(cand.get('part_no') or f'#{prof}')
                title_color = t['ACCENT'] if is_sel else t['INK2']
                if is_frame:
                    part_title = f'{base_no} · 文字框'
                else:
                    eff_t, _, _ = self._effective_thickness_and_origin(prof, cand)
                    if eff_t is None or cand.get('thickness_conflict') and prof not in self.part_thickness_overrides:
                        part_title = f'{base_no} · 待标厚'
                        if not is_sel:
                            title_color = t['WARN']
                    else:
                        part_title = f'{base_no} · {eff_t:g}mm'
                    if self._length_changed(prof):
                        part_title += ' · 已改'
                    if prof in getattr(self, '_live_completed_profiles', ()):
                        part_title = f'✓ {part_title}'
                        if not is_sel:
                            title_color = t['OK']
                    elif prof == getattr(self, '_live_active_profile', None):
                        part_title = f'⏳ {part_title}'
                        title_color = t['ACCENT']
                # 若选中件上方紧邻原图标注圆点（如窄倒 T 件 P03 顶部 45.0），提前为圆点留白并优先把零件号错至左上外侧
                title_x, title_y, title_anc = lx + 2, max(22.0, ly - 8), 'sw'
                title_alts: tuple[tuple[float, float, str], ...] = (
                    (lx - 8, max(22.0, ly - 4), 'se'),
                    (lx + 2, max(22.0, ly - 22), 'sw'),
                )
                if is_sel:
                    near_top_dot = False
                    for n_txt in cand.get('nearby_texts') or ():
                        ntx, nty = to_px(n_txt['x'], n_txt['y'])
                        if abs(nty - (ly - 8)) < 24.0 and (lx - 10.0) <= ntx <= (rx + 10.0):
                            near_top_dot = True
                    if near_top_dot and lx > 44.0:
                        title_x, title_y, title_anc = lx - 8, max(22.0, ly + 2), 'ne'
                        title_alts = ((lx - 8, max(22.0, ly - 6), 'se'), (lx + 2, max(22.0, ly - 8), 'sw'))
                _place_text(
                    title_x,
                    title_y,
                    part_title,
                    anchor=title_anc,
                    fill=title_color,
                    font_sz=8,
                    bold=is_sel,
                    alt_positions=title_alts,
                )

            if is_sel and not is_frame:
                dfm, bdfm = self._get_cached_part_dfm(prof, cand, preview_geom)
                self._last_hole_dfm = dfm
                self._last_bend_dfm = bdfm
                part_cx = (part_px_bounds[0] + part_px_bounds[2]) / 2.0 if part_px_bounds else cw / 2.0
                for br in bdfm.get('short_flange_bends') or ():
                    bp0, bp1 = br['segment']
                    sx1, sy1 = to_px(*bp0)
                    sx2, sy2 = to_px(*bp1)
                    c.create_line(sx1, sy1, sx2, sy2, fill=t['DANGER'], width=3, tags=('hole_dfm_overlay', 'bend_dfm_violation'))
                    mx, my = to_px(*br['midpoint_xy'])
                    _place_text(
                        mx,
                        my - 10,
                        f"短折边:{br['min_flange_mm']:g}!",
                        anchor='s',
                        fill=t['DANGER'],
                        font_sz=8,
                        bold=True,
                        tags=('hole_dfm_overlay', 'bend_dfm_violation'),
                    )
                violating = [hr for hr in dfm['holes'] if hr['any_violation']]
                grouped_dfm_labels: dict[tuple[bool, str], list[tuple[float, float, float, str]]] = {}
                for hr in violating:
                    cx_w, cy_w = hr['center_xy']
                    rad = max(float(hr['radius_mm']), 2.0)
                    rx1, ry1 = to_px(cx_w - rad - 1.5, cy_w + rad + 1.5)
                    rx2, ry2 = to_px(cx_w + rad + 1.5, cy_w - rad - 1.5)
                    c.create_oval(rx1, ry1, rx2, ry2, outline=t['DANGER'], width=2, tags=('hole_dfm_overlay', 'hole_dfm_violation'))
                    hcx_px, hcy_px = to_px(cx_w, cy_w)
                    is_left_side = hcx_px <= part_cx
                    if hr['edge_violation'] and hr['edge_anchor_xy'] and hr['edge_foot_xy']:
                        p1 = to_px(*hr['edge_anchor_xy'])
                        p2 = to_px(*hr['edge_foot_xy'])
                        c.create_line(*p1, *p2, fill=t['DANGER'], width=1, dash=(2, 2), tags=('hole_dfm_overlay', 'hole_dfm_violation'))
                        mx_e, my_e = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
                        if part_px_bounds is not None:
                            out_x = (part_px_bounds[0] - 10.0) if is_left_side else (part_px_bounds[2] + 10.0)
                            out_anc = 'e' if is_left_side else 'w'
                        else:
                            out_x, out_anc = mx_e, 'center'
                        lbl_e = f"边:{hr['edge_dist_mm']:g}!"
                        grouped_dfm_labels.setdefault((is_left_side, lbl_e), []).append((mx_e, my_e, out_x, out_anc))
                    if hr['bend_violation'] and hr['bend_anchor_xy'] and hr['bend_foot_xy']:
                        p1 = to_px(*hr['bend_anchor_xy'])
                        p2 = to_px(*hr['bend_foot_xy'])
                        c.create_line(*p1, *p2, fill=t['DANGER'], width=1, dash=(2, 2), tags=('hole_dfm_overlay', 'hole_dfm_violation'))
                        mx_b, my_b = (p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0
                        if part_px_bounds is not None:
                            out_x = (part_px_bounds[0] - 12.0) if is_left_side else (part_px_bounds[2] + 12.0)
                            out_anc = 'e' if is_left_side else 'w'
                        else:
                            out_x, out_anc = mx_b, 'center'
                        lbl_b = f"弯:{hr['bend_dist_mm']:g}!"
                        grouped_dfm_labels.setdefault((is_left_side, lbl_b), []).append((mx_b, my_b, out_x, out_anc))
                # 同侧同类违规标注合并为 ×N，消除多孔重叠红字堆叠
                for (_is_left, raw_lbl), hits in grouped_dfm_labels.items():
                    avg_mx = sum(h[0] for h in hits) / len(hits)
                    avg_my = sum(h[1] for h in hits) / len(hits)
                    out_x, out_anc = hits[0][2], hits[0][3]
                    disp_lbl = f'{raw_lbl} ×{len(hits)}' if len(hits) > 1 else raw_lbl
                    placed_res = _place_text(
                        out_x,
                        avg_my,
                        disp_lbl,
                        anchor=out_anc,
                        fill=t['DANGER'],
                        font_sz=8,
                        bold=True,
                        tags=('hole_dfm_overlay', 'hole_dfm_violation'),
                        alt_positions=((out_x, avg_my - 18, out_anc), (out_x, avg_my + 18, out_anc), (avg_mx, avg_my - 14, 's')),
                        bg_pill=True,
                    )
                    if placed_res is not None and abs(placed_res[0] - avg_mx) > 12:
                        c.create_line(avg_mx, avg_my, placed_res[0], placed_res[1], fill=t['DANGER'], width=1, dash=(2, 2), tags=('hole_dfm_overlay', 'hole_dfm_violation'))
                if not violating and dfm['holes']:
                    # 对最紧的一个孔画轻微实测标注，方便核对孔边距/孔折弯距
                    best_hr = min(
                        dfm['holes'],
                        key=lambda h: min(
                            h['edge_dist_mm'] if h['edge_dist_mm'] is not None else 1e9,
                            h['bend_dist_mm'] if h['bend_dist_mm'] is not None else 1e9,
                        ),
                    )
                    if best_hr['edge_anchor_xy'] and best_hr['edge_foot_xy'] and best_hr['edge_dist_mm'] is not None:
                        p1 = to_px(*best_hr['edge_anchor_xy'])
                        p2 = to_px(*best_hr['edge_foot_xy'])
                        col = t['INK3'] if dfm['limits_pending_thickness'] else t['OK']
                        c.create_line(*p1, *p2, fill=col, width=1, dash=(2, 3), tags=('hole_dfm_overlay',))
                        _place_text(
                            (p1[0] + p2[0]) / 2.0,
                            (p1[1] + p2[1]) / 2.0 - 7,
                            f"边:{best_hr['edge_dist_mm']:g}",
                            anchor='s',
                            fill=col,
                            font_sz=7,
                            tags=('hole_dfm_overlay',),
                        )

            if is_sel:
                seen_xy: set[tuple[float, float]] = set()
                ev = cand.get('evidence') or {}
                if b and len(b) == 4:
                    anchor_x, anchor_y = to_px((b[0] + b[2]) / 2.0, b[3])
                    thk_node = ev.get('thickness') or {}
                    qty_node = ev.get('quantity') or {}
                    thk_xy = thk_node.get('source_xy')
                    qty_xy = qty_node.get('source_xy')
                    same_source = False
                    if thk_xy and len(thk_xy) == 2 and qty_xy and len(qty_xy) == 2:
                        tp1 = to_px(float(thk_xy[0]), float(thk_xy[1]))
                        tp2 = to_px(float(qty_xy[0]), float(qty_xy[1]))
                        same_source = math.hypot(tp1[0] - tp2[0], tp1[1] - tp2[1]) < 28.0
                    if same_source and thk_xy:
                        seen_xy.add((round(float(thk_xy[0]), 1), round(float(thk_xy[1]), 1)))
                        seen_xy.add((round(float(qty_xy[0]), 1), round(float(qty_xy[1]), 1)))
                        tx, ty = to_px(float(thk_xy[0]), float(thk_xy[1]))
                        c.create_line(anchor_x, anchor_y, tx, ty, fill=t['ACCENT'], width=1, dash=(3, 3))
                        c.create_oval(tx - 4, ty - 4, tx + 4, ty + 4, outline=t['ACCENT'], width=2)
                        raw_src_txt = str(thk_node.get('source_text', '') or '').strip()
                        m_part = re.search(r'(?:PART\s*\d+|P\d+)', raw_src_txt, re.IGNORECASE)
                        tag_part = f' ({m_part.group(0).upper()})' if m_part else ''
                        t_part = f"板厚:{float(thk_node['value_mm']):g}mm" if thk_node.get('value_mm') is not None else '板厚:见原文'
                        q_val = qty_node.get('value') or cand.get('quantity') or 1
                        callout_txt = f'{t_part} · 件数:{q_val}{tag_part}'
                        _place_text(
                            tx + 7,
                            ty,
                            callout_txt,
                            anchor='w',
                            fill=t['ACCENT'],
                            font_sz=8,
                            bold=True,
                            alt_positions=((tx - 7, ty, 'e'), (tx, ty + 18, 'n'), (tx, ty - 18, 's')),
                            bg_pill=True,
                        )
                    else:
                        for prefix, node, col in (
                            ('板厚', thk_node, t['ACCENT']),
                            ('件数', qty_node, t['ACCENT']),
                        ):
                            xy = node.get('source_xy')
                            if xy and len(xy) == 2:
                                seen_xy.add((round(float(xy[0]), 1), round(float(xy[1]), 1)))
                                tx, ty = to_px(float(xy[0]), float(xy[1]))
                                c.create_line(anchor_x, anchor_y, tx, ty, fill=col, width=1, dash=(3, 3))
                                c.create_oval(tx - 4, ty - 4, tx + 4, ty + 4, outline=col, width=2)
                                raw_src_txt = str(node.get('source_text', '') or '').strip()
                                if prefix == '板厚' and node.get('value_mm') is not None:
                                    m_part = re.search(r'(?:PART\s*\d+|P\d+)', raw_src_txt, re.IGNORECASE)
                                    tag_part = f' ({m_part.group(0).upper()})' if m_part else ''
                                    callout_txt = f"板厚:{float(node['value_mm']):g}mm{tag_part}"
                                else:
                                    callout_txt = f"{prefix}:{raw_src_txt[:14]}"
                                _place_text(
                                    tx + 7,
                                    ty,
                                    callout_txt,
                                    anchor='w',
                                    fill=col,
                                    font_sz=8,
                                    bold=True,
                                    alt_positions=((tx - 7, ty, 'e'), (tx, ty + 18, 'n')),
                                    bg_pill=True,
                                )
                for txt in cand.get('nearby_texts') or ():
                    key_xy = (round(float(txt['x']), 1), round(float(txt['y']), 1))
                    if key_xy in seen_xy:
                        continue
                    tx, ty = to_px(txt['x'], txt['y'])
                    c.create_oval(tx - 4, ty - 4, tx + 4, ty + 4, outline=t['WARN'], width=2)
                    _place_text(
                        tx + 7,
                        ty,
                        str(txt.get('text', ''))[:18],
                        anchor='w',
                        fill=t['WARN'],
                        font_sz=8,
                        bold=True,
                        alt_positions=((tx - 7, ty, 'e'), (tx, ty + 18, 'n'), (tx, ty - 18, 's')),
                        bg_pill=True,
                        skip_if_crowded=True,
                    )

        if not placed_toolbar:
            self.length_toolbar.place_forget()
        if not placed_frame_toolbar and hasattr(self, 'frame_choice_toolbar'):
            self.frame_choice_toolbar.place_forget()

    def open_overview(self) -> None:
        src = self.source_var.get().strip()
        if src:
            self._invoke_callback('open_dxf_overview', src)

    def copy_review(self) -> None:
        from sheet_batch_review import format_batch_review
        if self.report:
            self.frame.clipboard_clear()
            self.frame.clipboard_append(format_batch_review(self.report))

    def open_line_review(self) -> None:
        src = self.source_var.get().strip()
        if src:
            self._invoke_callback('open_batch_line_review', src, self.frame, on_applied=self.inspect_current)

    def find_similar_selected(self) -> None:
        prof = self.selected_profile
        cand = self._by_profile.get(prof) if prof is not None else None
        if not cand or self._is_text_frame(cand):
            return
        query = dict(cand)
        if self.source_var.get().strip():
            query['source_path'] = self.source_var.get().strip()
        self.open_similar_parts_dialog(query, default_library=getattr(self.ctx, 'standard_library', '') or '')

    def on_generation_started(self, total_parts: int = 0) -> None:
        self._live_generating = True
        self._live_completed_profiles.clear()
        self._live_active_profile = None
        if hasattr(self, 'generate_btn'):
            self.generate_btn.configure(
                state='disabled',
                text=f'正在生成 0/{total_parts}…' if total_parts > 0 else '正在生成…',
            )
        self._draw_canvas()

    def on_live_generation_progress(self, ev: dict[str, Any]) -> None:
        total = int(ev.get('total_parts') or 0)
        done_cnt = int(ev.get('completed_count') or 0)
        cur_idx = int(ev.get('current_index') or 0)
        cur_prof = ev.get('current_profile')
        done_profs = {int(p) for p in (ev.get('completed_profiles') or ()) if isinstance(p, int)}
        self._live_completed_profiles.update(done_profs)
        self._live_active_profile = int(cur_prof) if isinstance(cur_prof, int) and int(cur_prof) not in self._live_completed_profiles else None
        if hasattr(self, 'generate_btn'):
            label_idx = cur_idx if cur_idx > done_cnt else done_cnt
            self.generate_btn.configure(
                state='disabled',
                text=f'正在生成 {label_idx}/{total}…' if total > 0 else '正在生成…',
            )
        headline = str(ev.get('headline') or '')
        if headline:
            self.summary_var.set(headline)
        if self._live_active_profile in self._iid_by_profile:
            stage = str(ev.get('stage') or '建模中')
            self.tree.set(self._iid_by_profile[self._live_active_profile], 'pending', f'⏳ {stage}…')
        last_elapsed = ev.get('last_completed_elapsed_s')
        for p in done_profs:
            if p in self._iid_by_profile:
                txt = f'✓ 已导出 ({float(last_elapsed):.1f}s)' if isinstance(last_elapsed, (int, float)) and p == cur_prof else '✓ 已导出'
                self.tree.set(self._iid_by_profile[p], 'pending', txt)
        self._draw_canvas()

    def show_generation_result(
        self,
        status_label: str,
        summary_text: str,
        *,
        entries: dict[str, Any] | None = None,
        output_dir: str | None = None,
        retry_callback: Callable[[], Any] | None = None,
        open_file_cb: Callable[[str], Any] | None = None,
        open_folder_cb: Callable[[str], Any] | None = None,
    ) -> None:
        self._live_generating = False
        self._live_active_profile = None
        if hasattr(self, 'generate_btn'):
            self.generate_btn.configure(
                text='生成 3D 钣金模型',
                state='normal' if self.report and not self.report.get('warnings') else 'disabled',
            )
        self.result_summary_var.set(f"{status_label} · {summary_text}")
        if hasattr(self, 'result_label'):
            st_txt = str(status_label or '')
            if any(k in st_txt for k in ('失败', '超时', '错误')):
                res_fg = self._c('DANGER')
            elif any(k in st_txt for k in ('通过', '完成', '已重开', '成功')):
                res_fg = self._c('OK')
            elif any(k in st_txt for k in ('待', '部分', '停止')):
                res_fg = self._c('WARN')
            else:
                res_fg = self._c('INK')
            self.result_label.configure(fg=res_fg, wraplength=680, justify='left', anchor='w')
        for w in self._result_actions_widgets:
            w.destroy()
        self._result_actions_widgets.clear()
        if output_dir and callable(open_folder_cb):
            btn = self.button(self.result_btn_frame, '打开结果文件夹', lambda p=output_dir: open_folder_cb(p), variant='accent', padx=9, pady=2, size=8)
            btn.pack(side='left', padx=(0, 4))
            self._result_actions_widgets.append(btn)
        all_models: list[str] = []
        if isinstance(entries, dict):
            raw_all = entries.get('all_models')
            if isinstance(raw_all, (list, tuple)):
                all_models = [str(p) for p in raw_all if p]
            if not all_models and entries.get('model'):
                all_models = [str(entries['model'])]
        if callable(open_file_cb):
            if len(all_models) > 1:
                m_menu = self.tk.Menu(self.result_btn_frame, tearoff=False)
                for mp in all_models:
                    m_menu.add_command(label=Path(mp).name, command=lambda p=mp: open_file_cb(p))

                def _popup_models() -> None:
                    try:
                        m_menu.tk_popup(m_btn.winfo_rootx(), m_btn.winfo_rooty() + m_btn.winfo_height())
                    finally:
                        m_menu.grab_release()

                m_btn = self.button(self.result_btn_frame, f'打开模型 ({len(all_models)}件) ▾', _popup_models, variant='chip', padx=9, pady=2, size=8)
                m_btn._models_menu = m_menu
                m_btn.pack(side='left', padx=(0, 4))
                self._result_actions_widgets.append(m_btn)
            elif len(all_models) == 1:
                btn = self.button(self.result_btn_frame, '打开模型', lambda p=all_models[0]: open_file_cb(p), variant='chip', padx=9, pady=2, size=8)
                btn.pack(side='left', padx=(0, 4))
                self._result_actions_widgets.append(btn)
            if isinstance(entries, dict):
                for key_id, lbl in (('flat_dxf', '下料 DXF'), ('spec_note', '尺寸说明')):
                    target_file = entries.get(key_id)
                    if not target_file:
                        continue
                    btn = self.button(self.result_btn_frame, lbl, lambda p=target_file: open_file_cb(p), variant='chip', padx=9, pady=2, size=8)
                    btn.pack(side='left', padx=(0, 4))
                    self._result_actions_widgets.append(btn)
        if all_models:
            draw_lbl = f'送去一键出图 ({len(all_models)}件) →' if len(all_models) > 1 else '送去一键出图 →'
            b_draw = self.button(
                self.result_btn_frame,
                draw_lbl,
                lambda ms=list(all_models): self.ctx.navigate('delivery', {'models': ms}),
                variant='accent',
                padx=9,
                pady=2,
                size=8,
            )
            b_draw.pack(side='left', padx=(0, 4))
            self._result_actions_widgets.append(b_draw)
            if len(all_models) > 1:
                b_res = self.button(
                    self.result_btn_frame,
                    f'送去模型改型 ({len(all_models)}件) →',
                    lambda ms=list(all_models): self.ctx.navigate('resize', {'models': ms, 'submode': 'batch_part'}),
                    variant='chip',
                    padx=9,
                    pady=2,
                    size=8,
                )
            else:
                b_res = self.button(
                    self.result_btn_frame,
                    '送去模型改型 →',
                    lambda p=all_models[0]: self.ctx.navigate('resize', {'source': p, 'mode': 'part'}),
                    variant='chip',
                    padx=9,
                    pady=2,
                    size=8,
                )
            b_res.pack(side='left', padx=(0, 4))
            self._result_actions_widgets.append(b_res)
        if callable(retry_callback):
            btn = self.button(self.result_btn_frame, '仅重试失败件', retry_callback, variant='chip', padx=9, pady=2, size=8)
            btn.pack(side='left', padx=(0, 4))
            self._result_actions_widgets.append(btn)
        self.result_bar.grid(row=6, column=0, sticky='ew', pady=(6, 0))

    def hide_generation_result(self) -> None:
        if hasattr(self, 'result_bar'):
            self.result_bar.grid_remove()

    def get_ai_context(self) -> dict[str, Any]:
        prof = self.selected_profile
        cand = self._by_profile.get(prof) if prof is not None else None
        if not cand:
            return {'source': self.source_var.get().strip(), 'selected_part': None}
        mode, preserve = self.part_resize_modes.get(prof, ('length_proportional_holes', True))
        return {
            'source': self.source_var.get().strip(),
            'selected_part': {
                'part_no': cand.get('part_no'),
                'label': cand.get('label'),
                'profile': prof,
                'part_type': cand.get('part_type'),
                'bounds_mm': cand.get('bounds_mm'),
                'original_length_mm': self._original_length(prof),
                'draft_length_mm': self.length_drafts.get(prof),
                'resize_mode': mode,
                'preserve_hole_size': preserve,
                'thickness_mm': self.part_thickness_overrides.get(prof, cand.get('thickness_mm')),
                'thickness_source': 'explicit_part_override' if prof in self.part_thickness_overrides else cand.get('thickness_source'),
                'hole_count': len(cand.get('holes') or ()),
                'hole_pattern_hints': cand.get('hole_pattern_hints') or (),
                'evidence': cand.get('evidence') or {},
                'pending_items': cand.get('pending_items') or (),
            },
        }

    def apply_ai_resize_draft(
        self,
        *,
        delta_mm: float | None = None,
        target_length_mm: float | None = None,
        mode: str | None = None,
        preserve_hole_size: bool | None = None,
    ) -> dict[str, Any]:
        prof = self.selected_profile
        if prof is None or prof not in self._by_profile:
            raise ValueError('请先在图纸画布中点选一个有效钣金零件。')
        cand = self._by_profile[prof]
        if self._is_text_frame(cand):
            raise ValueError('当前选中的是文字框，请先切换为「零件」后再改尺寸。')
        orig_len = self._original_length(prof)
        if orig_len is None:
            raise ValueError('当前选中轮廓缺少有效包围盒长度。')
        current_base = orig_len
        if prof in self.last_confirmed_length:
            try:
                current_base = float(self.last_confirmed_length[prof])
            except ValueError:
                current_base = orig_len
        elif prof in self.length_drafts:
            try:
                current_base = float(self.length_drafts[prof])
            except ValueError:
                current_base = orig_len
        if target_length_mm is not None:
            new_len = float(target_length_mm)
        elif delta_mm is not None:
            new_len = current_base + float(delta_mm)
        else:
            raise ValueError('请指明目标长度或长度增量（mm）。')
        if not math.isfinite(new_len) or new_len <= 0:
            raise ValueError(f'计算得到的目标长度 {new_len:g} mm 无效，必须大于 0。')

        if mode is not None:
            cur_mode, cur_preserve = self.part_resize_modes.get(prof, ('length_proportional_holes', True))
            new_preserve = cur_preserve if preserve_hole_size is None else bool(preserve_hole_size)
            if mode in {'length_proportional_holes', 'length_keep_holes'}:
                new_preserve = True
            self.part_resize_modes[prof] = (mode, new_preserve)
        mode_pair = self.part_resize_modes.get(prof, ('length_proportional_holes', True))
        self.resize_mode_var.set(_RESIZE_LABEL_BY_KEY.get(mode_pair, _RESIZE_MODE_CHOICES[0][0]))

        self.editor_profile = prof
        self.length_var.set(f'{new_len:g}')
        self.confirmed_lengths.discard(prof)
        self.confirmed_var.set(False)
        self._refresh_inspector()
        self._draw_canvas(animate=True)
        return {
            'part_no': cand.get('part_no') or f'#{prof}',
            'label': cand.get('label'),
            'profile': prof,
            'original_length_mm': orig_len,
            'target_length_mm': new_len,
            'mode': mode_pair[0],
            'mode_label': _RESIZE_LABEL_BY_KEY.get(mode_pair, mode_pair[0]),
            'preserve_hole_size': mode_pair[1],
            'confirmed': False,
        }

    def open_per_part_thickness_dialog(self, missing_cands: list[dict[str, Any]] | None = None) -> bool:
        """弹出轻量 Apple Sheet，让操作员把缺失或冲突板厚的零件全部分开逐件标注。"""
        import tkinter as tk
        from tkinter import messagebox, ttk
        from ui.apple_ui import is_dark_hex, present_modal_dialog, resolve_toplevel, run_modal_wait

        if missing_cands is None:
            selected_real = [
                c for c in self._candidates
                if not self._is_text_frame(c) and str(c['label']) in self.checked_labels
            ]
            missing_cands = [
                c for c in selected_real
                if (c.get('thickness_mm') is None or c.get('thickness_conflict'))
                and int(c['profile']) not in self.part_thickness_overrides
            ]
        if not missing_cands:
            return False

        dark_mode = is_dark_hex(self._c('BG'))
        dlg = tk.Toplevel(self.frame)
        dlg.title('逐件标注板厚')
        dlg.configure(bg=self._c('BG'))
        top = resolve_toplevel(self.frame)
        if top is not None:
            try:
                dlg.transient(top)
            except Exception:
                pass

        wrap = tk.Frame(dlg, bg=self._c('SURFACE'), highlightbackground=self._c('LINE'), highlightthickness=1, padx=18, pady=14)
        wrap.pack(fill='both', expand=True, padx=16, pady=14)
        wrap.columnconfigure(0, weight=1)

        tk.Label(
            wrap,
            text='逐件分开标注板厚',
            bg=self._c('SURFACE'),
            fg=self._c('INK'),
            font=(self.family, 13, 'bold'),
            anchor='w',
        ).grid(row=0, column=0, sticky='w')
        tk.Label(
            wrap,
            text=f'以下 {len(missing_cands)} 个零件未识别到唯一板厚，请分别输入各自板厚（mm，绝不自动猜测）：',
            bg=self._c('SURFACE'),
            fg=self._c('INK2'),
            font=(self.family, 9),
            anchor='w',
            wraplength=540,
            justify='left',
        ).grid(row=1, column=0, sticky='w', pady=(2, 10))

        rows_box = tk.Frame(wrap, bg=self._c('SURFACE'))
        rows_box.grid(row=2, column=0, sticky='ew')
        rows_box.columnconfigure(0, weight=1)

        row_vars: list[tuple[int, str, Any]] = []
        first_entry = None
        for idx, cand in enumerate(missing_cands):
            prof = int(cand['profile'])
            pno = str(cand.get('part_no') or f'#{prof}')
            lbl = str(cand.get('label') or pno)
            sz = str(cand.get('size_hint') or '')
            bends = len(cand.get('bend_indices') or ()) or int(cand.get('candidate_bend_count', 0) or 0)
            row = tk.Frame(
                rows_box,
                bg=self._c('SURFACE2'),
                highlightbackground=self._c('LINE'),
                highlightthickness=1,
                padx=10,
                pady=7,
            )
            row.grid(row=idx, column=0, sticky='ew', pady=(0, 6))
            row.columnconfigure(0, weight=1)
            meta = f'{pno}（{lbl}' + (f' · {sz}' if sz else '') + (f' · {bends} 道折弯' if bends > 0 else ' · 平板') + '）'
            tk.Label(
                row,
                text=meta,
                bg=self._c('SURFACE2'),
                fg=self._c('INK'),
                font=(self.family, 9, 'bold'),
                anchor='w',
            ).grid(row=0, column=0, sticky='w')

            hint_parts: list[str] = []
            for src in cand.get('thickness_sources') or ():
                if src.get('value') is not None:
                    txt_s = f"{float(src['value']):g}mm"
                    if txt_s not in hint_parts:
                        hint_parts.append(txt_s)
            if cand.get('thickness_conflict') and hint_parts:
                tk.Label(
                    row,
                    text='图面存在冲突值：' + ' / '.join(hint_parts),
                    bg=self._c('SURFACE2'),
                    fg=self._c('WARN'),
                    font=(self.family, 8),
                    anchor='w',
                ).grid(row=1, column=0, sticky='w', pady=(2, 0))
            elif cand.get('inside_texts'):
                preview = str(cand['inside_texts'][0]).strip()
                if len(preview) > 42:
                    preview = preview[:40] + '…'
                tk.Label(
                    row,
                    text=f'参考文字：{preview}',
                    bg=self._c('SURFACE2'),
                    fg=self._c('INK3'),
                    font=(self.family, 8),
                    anchor='w',
                ).grid(row=1, column=0, sticky='w', pady=(2, 0))

            var = tk.StringVar(value='')
            ent_box = tk.Frame(row, bg=self._c('SURFACE2'))
            ent_box.grid(row=0, column=1, rowspan=2, sticky='e', padx=(12, 0))
            ent = ttk.Entry(ent_box, textvariable=var, width=8, justify='right')
            ent.pack(side='left')
            tk.Label(ent_box, text=' mm', bg=self._c('SURFACE2'), fg=self._c('INK2'), font=(self.family, 9)).pack(side='left')
            if first_entry is None:
                first_entry = ent
            row_vars.append((prof, pno, var))

        err_var = tk.StringVar(value='')
        tk.Label(
            wrap,
            textvariable=err_var,
            bg=self._c('SURFACE'),
            fg=self._c('DANGER'),
            font=(self.family, 8, 'bold'),
            anchor='w',
        ).grid(row=3, column=0, sticky='w', pady=(4, 4))

        state = {'ok': False}

        def _confirm() -> None:
            parsed: dict[int, float] = {}
            for prof, pno, var in row_vars:
                raw = var.get().strip()
                try:
                    val = float(raw)
                    if not (math.isfinite(val) and 0 < val <= 50):
                        raise ValueError
                except ValueError:
                    err_var.set(f'请为 {pno} 填写 0~50 mm 之间的有效板厚')
                    return
                parsed[prof] = val
            self._push_sheet_undo_snapshot()
            for prof, val in parsed.items():
                self.part_thickness_overrides[prof] = val
                self.part_bend_overrides.pop(prof, None)
            state['ok'] = True
            self.confirmed_var.set(False)
            self._batch_bend_statuses = self._compute_bend_statuses_for_all()
            try:
                self._refresh_all_tree_bend_rows()
                self._refresh_counts()
                self._refresh_inspector()
                self._draw_canvas()
            finally:
                self._batch_bend_statuses = None
                self._batch_cov_memo = None
                self._batch_shop_snap = None
            dlg.destroy()

        def _cancel() -> None:
            dlg.destroy()

        btn_row = tk.Frame(wrap, bg=self._c('SURFACE'))
        btn_row.grid(row=4, column=0, sticky='ew', pady=(8, 0))
        self.button(btn_row, '取消', _cancel, variant='chip', padx=14, pady=4, size=9).pack(side='left')
        self.button(btn_row, '确定并应用', _confirm, variant='primary', padx=16, pady=4, size=9).pack(side='right')

        dlg.protocol('WM_DELETE_WINDOW', _cancel)
        dlg.bind('<Escape>', lambda _e: _cancel())
        dlg.bind('<Return>', lambda _e: _confirm())

        dlg.update_idletasks()
        dw = max(560, min(720, int(dlg.winfo_reqwidth()) + 40))
        dh = max(240, min(620, int(dlg.winfo_reqheight()) + 40))
        dlg.geometry(f'{dw}x{dh}')
        dlg.minsize(520, 220)
        present_modal_dialog(
            dlg,
            self.frame,
            focus_widget=first_entry,
            modal=True,
            theme_name='dark' if dark_mode else 'light',
            palette=self.tokens,
        )
        run_modal_wait(dlg, self.frame)
        return bool(state['ok'])

    def generate_selected(self) -> None:
        from tkinter import filedialog, messagebox

        src = self.source_var.get().strip()
        if not src or not Path(src).is_file():
            messagebox.showerror('请选择图纸', '请先选择有效的 DXF 文件。', parent=self.frame)
            return
        if self.is_busy() or not self.report or self.report.get('warnings'):
            messagebox.showwarning('请先核对图纸', '请先完成当前图纸的识别并处理图纸警示。', parent=self.frame)
            return
        selected_cands = [c for c in self._candidates if not self._is_text_frame(c) and str(c['label']) in self.checked_labels]
        if not selected_cands:
            messagebox.showwarning('未勾选零件', '请至少勾选一个要生成 3D 模型的零件。', parent=self.frame)
            return
        interactive_pre_confirm = (not bool(os.environ.get('PYTEST_CURRENT_TEST'))) or bool(
            getattr(self, '_allow_pre_confirm_dialog_in_test', False)
        )
        has_unconfirmed_len = any(
            int(c['profile']) in self.length_drafts and int(c['profile']) not in self.confirmed_lengths
            for c in selected_cands
        )
        if not self.confirmed_var.get() or (interactive_pre_confirm and has_unconfirmed_len):
            if interactive_pre_confirm:
                from ui.dialogs.sheet_dialogs import open_sheet_pre_generate_dialog
                choice = open_sheet_pre_generate_dialog(self, selected_cands=selected_cands)
                if choice == 'review_frames':
                    self.cycle_excluded_text_frames()
                    return
                if choice != 'confirm':
                    return
            else:
                messagebox.showwarning('请先人工核对', '请先勾选「我已核对勾选零件、板厚、折弯方向与警示项」。', parent=self.frame)
                return
        include_text_frame_labels = [
            str(c['label']) for c in selected_cands if bool(c.get('text_frame'))
        ]

        part_resizes: list[dict[str, Any]] = []
        part_thickness_overrides: dict[str, float] = {}
        for cand in selected_cands:
            prof = int(cand['profile'])
            if cand.get('thickness_conflict') and prof not in self.part_thickness_overrides:
                messagebox.showwarning(
                    '板厚冲突待裁定',
                    f"{cand.get('part_no') or cand['label']} 存在冲突板厚标注，请先在右侧「原图依据与冲突处理」指定本件板厚。",
                    parent=self.frame,
                )
                return
            if prof in self.part_thickness_overrides:
                part_thickness_overrides[str(cand['label'])] = float(self.part_thickness_overrides[prof])
            if prof in self.length_drafts:
                if prof not in self.confirmed_lengths:
                    messagebox.showwarning('尺寸待确认', '请先确认该件的目标长度。', parent=self.frame)
                    return
                orig_len = self._original_length(prof)
                target_len = float(self.length_drafts[prof])
                if orig_len is not None and not math.isclose(target_len, orig_len, rel_tol=0.0, abs_tol=1e-6):
                    mode, preserve = self.part_resize_modes.get(prof, ('length_proportional_holes', True))
                    part_resizes.append({
                        'label': str(cand['label']),
                        'profile': prof,
                        'mode': mode,
                        'target_length_mm': target_len,
                        'preserve_hole_size': preserve,
                    })

        sw_exe = self.ctx.sw_exe
        if not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='首次使用，选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()

        # 仅当选中件全都有自身图纸板厚（含本件就地指定）时才允许未填通用板厚；
        # 若未填统一板厚且存在缺板厚件，弹出逐件分开标注弹窗，让用户分别填写。
        raw_t = self.thickness_var.get().strip()
        missing_thk_cands = [
            c for c in selected_cands
            if (c.get('thickness_mm') is None or c.get('thickness_conflict'))
            and int(c['profile']) not in self.part_thickness_overrides
        ]
        if not raw_t and missing_thk_cands:
            if not self.open_per_part_thickness_dialog(missing_thk_cands):
                return
            for c in selected_cands:
                prof = int(c['profile'])
                if prof in self.part_thickness_overrides:
                    part_thickness_overrides[str(c['label'])] = float(self.part_thickness_overrides[prof])
        if not raw_t and all(
            (c.get('thickness_mm') is not None or int(c['profile']) in self.part_thickness_overrides)
            for c in selected_cands
        ):
            first_prof = int(selected_cands[0]['profile'])
            raw_t = str(self.part_thickness_overrides.get(first_prof, selected_cands[0]['thickness_mm']))

        try:
            t_mm = float(raw_t)
            r_mm = float(self.radius_var.get().strip())
            a_deg = float(self.angle_var.get().strip())
            if not (math.isfinite(t_mm) and t_mm > 0 and math.isfinite(r_mm) and r_mm > 0 and math.isfinite(a_deg) and 0 < a_deg < 180):
                raise ValueError()
        except ValueError:
            messagebox.showerror('参数不完整', '请填写有效板厚（>0）、折弯内半径（>0）和折弯角度（0°~180°）。', parent=self.frame)
            return

        out_dir = self.output_var.get().strip()
        if not out_dir:
            messagebox.showerror('缺少输出目录', '请指定一个新的结果输出目录。', parent=self.frame)
            return

        submit_bend_mode = self._current_bend_mode_key()
        submit_bend_kwargs: dict[str, Any] = {}
        if submit_bend_mode != 'factory_table':
            raw_bv = self.bend_value_var.get().strip()
            try:
                bv = float(raw_bv)
                if not math.isfinite(bv):
                    raise ValueError('必须为有限数值')
                if submit_bend_mode == 'k_factor' and not (0.0 <= bv <= 1.0):
                    raise ValueError('K 因子必须在 0~1 之间')
                if submit_bend_mode == 'bend_deduction' and bv < 0:
                    raise ValueError('每弯扣除 BD 不能小于 0')
                if submit_bend_mode == 'bend_allowance' and bv <= 0:
                    raise ValueError('折弯补偿 BA 必须大于 0')
            except ValueError as exc:
                messagebox.showerror(
                    '折弯参数无效',
                    f'已选择「{_BEND_MODE_LABEL_BY_KEY.get(submit_bend_mode, submit_bend_mode)}」，请填写有效数值（{exc}）。',
                    parent=self.frame,
                )
                return
            submit_bend_kwargs['bend_mode'] = submit_bend_mode
            if submit_bend_mode == 'k_factor':
                submit_bend_kwargs['k_factor'] = bv
            elif submit_bend_mode == 'bend_deduction':
                submit_bend_kwargs['bend_deduction_mm'] = bv
            elif submit_bend_mode == 'bend_allowance':
                submit_bend_kwargs['bend_allowance_mm'] = bv

        try:
            from batch_export import batch_process_plan, selected_sheet_jobs
            from desktop_jobs import read_sheet_batch, confirm_sheet_batch
            from ui.dialogs.sheet_bend_confirm_dialog import (
                extract_bend_pending_rows,
                format_sheet_bend_error,
                is_bend_rule_pending_row,
                open_sheet_bend_confirm_dialog,
            )

            import hashlib
            source_path = Path(src).resolve(strict=True)
            binding = self._invoke_callback('get_batch_line_binding')
            prepared = None
            try:
                from sheet_batch_review import get_cached_prepared_sheet_batch

                prepared = get_cached_prepared_sheet_batch(source_path, binding)
            except Exception:
                prepared = None
            if prepared is None:
                resolved_src = str(source_path)
                cur_entries = binding['entries'] if binding and binding.get('source') == resolved_src else []
                cur_entries_sig = repr(cur_entries)
                cur_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
                cached = self._prepared_batch_cache
                if (
                    cached is not None
                    and cached[0] == resolved_src
                    and cached[1] == cur_sha
                    and cached[2] == cur_entries_sig
                ):
                    prepared = cached[3]
                else:
                    prepared = read_sheet_batch(source_path, binding)
                    self._prepared_batch_cache = (resolved_src, str(prepared[0]), cur_entries_sig, prepared)
            if source_path != Path(self.report['source']) or prepared[0] != self.report['source_sha256']:
                raise ValueError('图纸在预检之后已变化，请重新识别。')
            labels = [c['label'] for c in selected_cands]
            cand_by_label = {str(c['label']): c for c in selected_cands}
            submit_part_bend_overrides: dict[str, dict[str, Any]] = {}
            if submit_bend_mode == 'factory_table':
                for cand in selected_cands:
                    prof = int(cand['profile'])
                    if prof in self.part_bend_overrides:
                        submit_part_bend_overrides[str(cand['label'])] = dict(self.part_bend_overrides[prof])

            # 若采用本厂扣除表，先做只读预检；遇到折弯规则未覆盖/未确认时弹出引导确认窗而非死胡同红叉
            while submit_bend_mode == 'factory_table':
                sel_jobs = selected_sheet_jobs(
                    prepared[2],
                    labels,
                    allow_text_frame_labels=include_text_frame_labels or None,
                )
                plan_preview = batch_process_plan(
                    sel_jobs,
                    t_mm,
                    r_mm,
                    a_deg,
                    thickness_overrides=part_thickness_overrides or None,
                    part_bend_overrides=submit_part_bend_overrides or None,
                )
                not_ready = [row for row in plan_preview if row.get('status') != 'ready']
                if not not_ready:
                    break
                if not all(is_bend_rule_pending_row(row) for row in not_ready):
                    break
                pending_rows = extract_bend_pending_rows(
                    not_ready,
                    candidates_by_label=cand_by_label,
                    thickness_overrides=part_thickness_overrides,
                    fallback_thickness_mm=t_mm,
                    fallback_radius_mm=r_mm,
                    fallback_angle_degrees=a_deg,
                )
                if not pending_rows:
                    break
                dlg_res = open_sheet_bend_confirm_dialog(
                    self.frame,
                    pending_rows=pending_rows,
                    tokens=self.tokens,
                    ctx=self.ctx,
                    family=self.family,
                    mono_family=self.mono_family,
                    default_thickness_hint=t_mm,
                    delivery_enabled=bool(self.delivery_var.get()),
                )
                if dlg_res is None:
                    return
                self._apply_bend_dialog_result_to_ui(dlg_res, apply_explicit_to_page=False)
                for lbl, ov_t in (dlg_res.get('thickness_overrides') or {}).items():
                    part_thickness_overrides[str(lbl)] = float(ov_t)
                    submit_part_bend_overrides.pop(str(lbl), None)
                action = dlg_res.get('action')
                if action == 'explicit_once':
                    dlg_overrides = dlg_res.get('part_bend_overrides') or {}
                    if dlg_overrides:
                        for lbl, spec_dict in dlg_overrides.items():
                            submit_part_bend_overrides[str(lbl)] = dict(spec_dict)
                        # 保持 bend_mode='factory_table'：已命中本厂表的零件（如 3mm）继续走本厂表，
                        # 仅对本次确认的缺失件应用逐件显式折弯覆写。
                        if not dlg_res.get('thickness_overrides'):
                            break
                        continue
                    submit_bend_mode = str(dlg_res['bend_mode'])
                    submit_bend_kwargs = {'bend_mode': submit_bend_mode}
                    if submit_bend_mode == 'k_factor':
                        submit_bend_kwargs['k_factor'] = float(dlg_res['k_factor'])
                    elif submit_bend_mode == 'bend_deduction':
                        submit_bend_kwargs['bend_deduction_mm'] = float(dlg_res['bend_deduction_mm'])
                    elif submit_bend_mode == 'bend_allowance':
                        submit_bend_kwargs['bend_allowance_mm'] = float(dlg_res['bend_allowance_mm'])
                    break
                # 'saved_to_shop_table' 或 'thickness_overrides_updated' 继续循环重检直至全通过

            job, _ = confirm_sheet_batch(
                source_path,
                prepared,
                labels,
                sw_exe=sw_exe,
                output_dir=out_dir,
                thickness=t_mm,
                radius=r_mm,
                angle=a_deg,
                delivery=self.delivery_var.get(),
                part_resizes=part_resizes or None,
                part_thickness_overrides=part_thickness_overrides or None,
                part_bend_overrides=submit_part_bend_overrides or None,
                include_text_frame_labels=include_text_frame_labels or None,
                **submit_bend_kwargs,
            )
            interactive_sw_ready = (not bool(os.environ.get('PYTEST_CURRENT_TEST'))) or bool(
                getattr(self, '_allow_sw_ready_dialog_in_test', False)
            )
            if interactive_sw_ready:
                from ui.dialogs.sw_session_ready_dialog import ensure_sw_ready_for_exclusive_job
                if not ensure_sw_ready_for_exclusive_job(
                    self.frame,
                    tokens=self.tokens,
                    family=self.family,
                    task_label=f'批量生成 {len(labels)} 件 3D 钣金模型',
                ):
                    return
            self._journal('sheet_pipeline_job_submitted', source=str(source_path), count=len(labels), resized=len(part_resizes))
            self._invoke_callback('start_jobs', [job])
        except Exception as exc:
            self._journal_exc('sheet_pipeline_confirm_failed', exc, source=src)
            from ui.dialogs.sheet_bend_confirm_dialog import format_sheet_bend_error

            messagebox.showerror('无法生成', format_sheet_bend_error(exc), parent=self.frame)

    def open_laser_dxf_cleaner_dialog(self) -> dict[str, Any]:
        """对当前图纸执行激光切割闭合/重线/非切割层体检（委派至 `ui.dialogs.sheet_dialogs`）。"""
        from ui.dialogs.sheet_dialogs import open_laser_dxf_cleaner_dialog

        return open_laser_dxf_cleaner_dialog(self)

    def open_pem_fastener_audit_dialog(
        self,
        *,
        dxf_path: str | Path | None = None,
        expected_specs: list[str] | None = None,
    ) -> dict[str, Any]:
        """打开钣金压铆螺母 / 压铆螺柱 / 拉铆螺母底孔防错核查弹窗（委派至 `ui.dialogs.sheet_dialogs`）。"""
        from ui.dialogs.sheet_dialogs import open_pem_fastener_audit_dialog

        return open_pem_fastener_audit_dialog(
            self,
            dxf_path=dxf_path,
            expected_specs=expected_specs,
        )

    def open_accessory_finder_dialog(
        self,
        *,
        dxf_path: str | Path | None = None,
        modal: bool = False,
    ) -> Any:
        """打开选型配件与 3D 模型查找窗口，自动带入当前钣金 DXF 图纸。"""
        from ui.dialogs.accessory_finder_dialog import open_accessory_finder_dialog

        raw_src = str(dxf_path if dxf_path is not None else (self.source_var.get() or '')).strip()
        initial_dxf = raw_src if (raw_src and raw_src.lower().endswith('.dxf') and Path(raw_src).is_file()) else None
        return open_accessory_finder_dialog(
            self.frame,
            ctx=self.ctx,
            tokens=self.tokens,
            family=self.family,
            mono_family=self.mono_family,
            initial_dxf=initial_dxf,
            modal=modal,
        )
