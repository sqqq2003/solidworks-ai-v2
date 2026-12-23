# -*- coding: utf-8 -*-
"""④ 一键出图与车间交付工作页（批量出图实时表 + 自动扫描清单与零 SHA256 手填打包）。

顶层不导入 tkinter 或 COM。所有产物保留 production_approved=False 与完整文件哈希溯源。
"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
import subprocess
import sys
from threading import Thread
import time
from typing import Any, Callable
import uuid

from ui.pages._common import StyledPageBase
from workshop_manifest import scan_workshop_source


class DrawingDeliveryPage(StyledPageBase):
    """模型一键三视图/BOM 出图与车间交付一键打包工作页。"""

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

        self.target_models: list[Path] = []
        self.models_summary_var = tk.StringVar(value='未选择模型（五张套图选总装 .SLDASM；原生工程图支持零件/总装）')
        self.draw_mode_var = tk.StringVar(value='five_sheets')
        self.five_machine_var = tk.StringVar(value='1.0米无动力滚筒线')
        self.five_thickness_var = tk.StringVar(value='4')
        self.five_read_mode_var = tk.StringVar(value='SolidWorks 实机读取')
        default_tpl_dir = ''
        try:
            from five_sheet_drawing import detect_default_template_dir
            found_tpl = detect_default_template_dir()
            if found_tpl is not None:
                default_tpl_dir = str(found_tpl)
        except Exception:
            pass
        self.five_template_dir_var = tk.StringVar(value=default_tpl_dir)
        self.sheet_var = tk.StringVar(value='A2')
        self.scale_var = tk.StringVar(value='1:10')
        self.preset_var = tk.StringVar(value=getattr(ctx, 'drawing_preset', '') or '')
        self.draw_out_var = tk.StringVar(value=self._suggest_drawing_output())
        self.draw_status_var = tk.StringVar(value='默认一键生成与桌面 Chutu 一致的五张 DXF 套图（钣金/方管/明细/总图/三视图）。')

        # 出图后台进程与状态
        self._draw_process: Any = None
        self._draw_out_dir: Path | None = None
        self._draw_models_root: Path | None = None
        self._draw_log_path: Path | None = None
        self._draw_manifest: dict[str, Any] | None = None
        self._draw_kind: str = 'five_sheets'
        self._draw_done = True
        self._manifest_parse_failures: int = 0
        self._last_manifest_error: str = ''
        self._holds_cad_lock: bool = False
        self._active_cad_task_id: str | None = None
        self._cancel_requested: bool = False
        self.last_layout_recommendation: dict[str, Any] | None = None
        self.last_layout_audit: dict[str, Any] | None = None
        self.last_layout_reflow: dict[str, Any] | None = None
        self.last_dfm_report: dict[str, Any] | None = None
        self.last_visual_report: dict[str, Any] | None = None
        self._bom_undo_stack: list[list[dict[str, Any]]] = []
        self._bom_inline_editor: Any = None

        # 车间交付状态
        default_order = Path(ctx.active_order_dir).name if getattr(ctx, 'active_order_dir', '') else ''
        self.shop_order_var = tk.StringVar(value=default_order)
        self.shop_rev_var = tk.StringVar(value='R01')
        self.shop_source_var = tk.StringVar(value=getattr(ctx, 'last_drawing_output_dir', '') or '')
        self.shop_status_var = tk.StringVar(value='无需手动粘贴 SHA256：自动扫描出图/展开清单，一键校验并生成带溯源车间交付包。')
        self._scanned_workshop: dict[str, Any] | None = None
        self._last_package_dir: str = ''
        self._pkg_queue: Queue[tuple[Any, Exception | None]] = Queue()
        self._preview_photo: Any = None
        self._preview_modal_photo: Any = None
        self._active_preview_path: Path | None = None
        self._five_manifest_dir: Path | None = None
        self._editable_bom: list[dict[str, Any]] = []
        self._pending_bom_additions: list[dict[str, Any]] = []
        self._bom_dirty: bool = False
        self.bom_dirty_var = tk.StringVar(value='')
        self._reexport_queue: Queue[tuple[Any, Exception | None]] = Queue()
        self.sets_qty_var = tk.StringVar(value='1')
        self._laser_manifest: dict[str, Any] | None = None
        self.five_live_banjin_var = tk.BooleanVar(value=False)
        self.reuse_sw_var = tk.BooleanVar(value=False)
        self.include_cost_sheet_var = tk.BooleanVar(value=False)
        self.include_bar_cutting_var = tk.BooleanVar(value=False)

        self._mode_buttons: dict[str, Any] = {}
        self._five_read_buttons: dict[str, Any] = {}
        self._sheet_buttons: dict[str, Any] = {}
        self._scale_buttons: dict[str, Any] = {}
        self._delivery_tab_buttons: dict[str, Any] = {}
        self._delivery_tab_frames: dict[str, Any] = {}
        self.active_delivery_tab: str = 'generate'
        self._stepper_nodes: dict[str, tuple[Any, Any, Any]] = {}
        self._draw_started_ts: float | None = None
        self._draw_row_details: dict[str, str] = {}

        # 读取 user_settings 里的上次 drawing 偏好（只读 sheet/scale/preset）
        self._load_drawing_prefs()

        self.frame.configure(padx=12, pady=8)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(0, weight=1)

        # ---- 可垂直滚动视口（保障 1000x700 与更小尺寸永不裁切按钮） ----
        self.v_canvas = tk.Canvas(self.frame, bg=self._c('BG'), highlightthickness=0, bd=0)
        self.v_canvas.grid(row=0, column=0, sticky='nsew')
        v_scroll = ttk.Scrollbar(self.frame, orient='vertical', command=self.v_canvas.yview)
        v_scroll.grid(row=0, column=1, sticky='ns')
        self.v_canvas.configure(yscrollcommand=v_scroll.set)

        self.inner = tk.Frame(self.v_canvas, bg=self._c('BG'), padx=4, pady=2)
        self._win_id = self.v_canvas.create_window((0, 0), window=self.inner, anchor='nw')
        self.inner.columnconfigure(0, weight=1)
        self.v_canvas.bind('<Configure>', lambda e: self.v_canvas.itemconfigure(self._win_id, width=e.width))
        self.inner.bind('<Configure>', lambda _e: self.v_canvas.configure(scrollregion=self.v_canvas.bbox('all')))
        for ev in ('<MouseWheel>', '<Button-4>', '<Button-5>'):
            self.v_canvas.bind(ev, self._on_scroll, add='+')
            self.inner.bind(ev, self._on_scroll, add='+')

        # 顶部预览防呆警示条
        self.preview_banner, self.preview_banner_lbl = self.banner(
            self.inner,
            '● 预览与出图均写入新建目录，客户原件与模板全程只读；所有产出保持未批准投产（待人工放行）',
            tone='warn',
            pady=3,
        )
        self.preview_banner.grid(row=0, column=0, sticky='ew', pady=(0, 6))

        # 顶部三段子标签栏（把长页面拆成：配置出图 / 五图与BOM核验 / 车间打包放行）
        self.subtab_bar = self.subcard(self.inner, padx=8, pady=4)
        self.subtab_bar.grid(row=1, column=0, sticky='ew', pady=(0, 6))
        for t_key, t_lbl in (
            ('generate', '① 出图配置与执行'),
            ('inspect', '② 五图核验与 BOM 编辑'),
            ('workshop', '③ 车间打包与交付放行'),
        ):
            tb = self.button(
                self.subtab_bar,
                t_lbl,
                lambda k=t_key: self.switch_delivery_tab(k),
                variant='accent' if t_key == 'generate' else 'chip',
                padx=12,
                pady=4,
                size=9,
            )
            tb.pack(side='left', padx=(0, 6))
            self._delivery_tab_buttons[t_key] = tb
        self.label(
            self.subtab_bar,
            '全流程草稿隔离 · 支持点击五图胶囊直达大图核验',
            size=8,
            color_key='INK3',
            bg_key='SURFACE2',
        ).pack(side='right', padx=(8, 0))

        tab_generate = tk.Frame(self.inner, bg=self._c('BG'))
        tab_inspect = tk.Frame(self.inner, bg=self._c('BG'))
        tab_workshop = tk.Frame(self.inner, bg=self._c('BG'))
        tab_generate.columnconfigure(0, weight=1)
        tab_inspect.columnconfigure(0, weight=1)
        tab_workshop.columnconfigure(0, weight=1)
        self._delivery_tab_frames = {
            'generate': tab_generate,
            'inspect': tab_inspect,
            'workshop': tab_workshop,
        }
        tab_generate.grid(row=2, column=0, sticky='ew')

        # ==== 子标签 ①：配置与批量执行 ====
        draw_card = self.card(tab_generate, padx=12, pady=8)
        draw_card.grid(row=0, column=0, sticky='ew')
        draw_card.columnconfigure(1, weight=1)

        h1 = tk.Frame(draw_card, bg=self._c('SURFACE'))
        h1.grid(row=0, column=0, columnspan=4, sticky='ew', pady=(0, 6))
        self.draw_state_badge = self.badge(h1, '待执行', tone='neutral')
        self.draw_state_badge.pack(side='right', padx=(8, 0))
        self.label(h1, '① 模型一键出图与公司五张套图', size=11, bold=True, color_key='INK').pack(side='left')
        self.label(h1, '默认对齐桌面 Chutu 五张 DXF 套图 · 支持切回 SW 原生三视图 PDF/BOM', size=8, color_key='INK3').pack(side='left', padx=(10, 0))

        mode_row = tk.Frame(draw_card, bg=self._c('SURFACE'))
        mode_row.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(0, 6))
        self.label(mode_row, '出图体系：', size=9, color_key='INK2').pack(side='left')
        for m_key, m_lbl in (
            ('five_sheets', '公司五张套图 DXF（同桌面 Chutu）'),
            ('sw_native', 'SolidWorks 原生工程图（SLDDRW + PDF + BOM）'),
        ):
            mb = self.button(mode_row, m_lbl, lambda k=m_key: self.switch_draw_mode(k), variant='accent' if m_key == 'five_sheets' else 'chip', padx=10, pady=3)
            mb.pack(side='left', padx=(0, 6))
            self._mode_buttons[m_key] = mb

        # 模型选择行
        self.label(draw_card, '出图模型', size=9, color_key='INK2').grid(row=2, column=0, sticky='w', pady=3)
        self.label(draw_card, '', textvariable=self.models_summary_var, size=9, color_key='INK', anchor='w').grid(
            row=2, column=1, sticky='ew', padx=8, pady=3
        )
        m_btns = tk.Frame(draw_card, bg=self._c('SURFACE'))
        m_btns.grid(row=2, column=2, columnspan=2, sticky='e', pady=3)
        self.button(m_btns, '选择模型…', self.choose_models).pack(side='left', padx=(0, 6))
        self.props_audit_btn = self.button(m_btns, '批量属性核查…', self.open_delivery_custom_properties, variant='chip', padx=8, pady=4, size=8)
        self.props_audit_btn.pack(side='left', padx=(0, 6))
        self.button(m_btns, '清空', self.clear_models, variant='chip', padx=8, pady=4).pack(side='left')

        # 两种出图体系各自的选项区容器（圆角浅底分层分组卡）
        self.opts_card = self.subcard(draw_card, padx=10, pady=6)
        self.opts_card.grid(row=3, column=0, columnspan=4, sticky='ew', pady=3)
        self.opts_card.columnconfigure(0, weight=1)
        self._opts_host = tk.Frame(self.opts_card, bg=self._c('SURFACE2'))
        self._opts_host.grid(row=0, column=0, sticky='ew')
        self._opts_host.columnconfigure(0, weight=1)

        # -- 子区 A：公司五张套图选项 --
        self.five_sheets_opts_frame = tk.Frame(self._opts_host, bg=self._c('SURFACE2'))
        self.five_sheets_opts_frame.columnconfigure(1, weight=1)

        five_r1 = tk.Frame(self.five_sheets_opts_frame, bg=self._c('SURFACE2'))
        five_r1.grid(row=0, column=0, columnspan=3, sticky='ew', pady=(0, 4))
        self.label(five_r1, '机器名称：', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        ttk.Entry(five_r1, textvariable=self.five_machine_var, width=16).pack(side='left', padx=(2, 8))
        self.label(five_r1, '钣金板厚(mm)：', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.numeric_entry(five_r1, self.five_thickness_var, width=5).pack(side='left', padx=(2, 8))
        self.label(five_r1, '读取方式：', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        for r_lbl in ('SolidWorks 实机读取', '离线按模板配置'):
            rb = self.button(five_r1, r_lbl, lambda x=r_lbl: self.select_five_read_mode(x), variant='accent' if r_lbl == self.five_read_mode_var.get() else 'chip', padx=7, pady=2, size=8)
            rb.pack(side='left', padx=(0, 3))
            self._five_read_buttons[r_lbl] = rb

        self.label(self.five_sheets_opts_frame, 'Chutu 模板目录', size=9, color_key='INK2', bg_key='SURFACE2').grid(row=1, column=0, sticky='w', pady=2)
        ttk.Entry(self.five_sheets_opts_frame, textvariable=self.five_template_dir_var).grid(row=1, column=1, sticky='ew', padx=8, pady=2)
        self.button(self.five_sheets_opts_frame, '选择模板目录…', self.choose_five_template_dir, variant='chip', padx=8, pady=3, size=8).grid(row=1, column=2, sticky='e')
        ttk.Checkbutton(
            self.five_sheets_opts_frame,
            text='钣金图改用实机展开几何（含红色折弯线，不从模板复制）',
            variable=self.five_live_banjin_var,
            style='Sub.TCheckbutton',
        ).grid(row=2, column=0, columnspan=3, sticky='w', pady=(2, 0))

        pack_row = tk.Frame(self.five_sheets_opts_frame, bg=self._c('SURFACE2'))
        pack_row.grid(row=3, column=0, columnspan=3, sticky='ew', pady=(4, 0))
        self.label(pack_row, '机型模板包：', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.machine_pack_var = tk.StringVar(value='自动/默认')
        pack_choices = self._machine_pack_choices()
        self.machine_pack_combo = ttk.Combobox(
            pack_row,
            textvariable=self.machine_pack_var,
            values=pack_choices,
            width=30,
            state='readonly',
        )
        self.machine_pack_combo.pack(side='left', padx=(2, 6))
        self.detect_machine_pack_btn = self.button(
            pack_row,
            '自动识别机型',
            self.detect_machine_pack_action,
            variant='chip',
            padx=8,
            pady=2,
            size=8,
        )
        self.detect_machine_pack_btn.pack(side='left')

        # -- 子区 B：SW 原生工程图选项 --
        self.sw_native_opts_frame = tk.Frame(self._opts_host, bg=self._c('SURFACE2'))
        self.sw_native_opts_frame.columnconfigure(1, weight=1)

        spec_row = tk.Frame(self.sw_native_opts_frame, bg=self._c('SURFACE2'))
        spec_row.grid(row=0, column=0, columnspan=3, sticky='ew', pady=(0, 4))
        self.label(spec_row, '图幅：', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        for sh in ('A2', 'A3'):
            b = self.button(spec_row, sh, lambda s=sh: self.select_sheet(s), variant='accent' if self.sheet_var.get() == sh else 'chip', padx=10, pady=3)
            b.pack(side='left', padx=(0, 5))
            self._sheet_buttons[sh] = b

        self.label(spec_row, '  比例：', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left', padx=(8, 0))
        for sc in ('1:2', '1:5', '1:10', '1:20'):
            b = self.button(spec_row, sc, lambda s=sc: self.select_scale(s), variant='accent' if self.scale_var.get() == sc else 'chip', padx=9, pady=3)
            b.pack(side='left', padx=(0, 4))
            self._scale_buttons[sc] = b

        self.button(spec_row, '保存当前图框与 BOM 为模板…', self.save_preset_dialog, variant='chip', padx=9, pady=3, size=8).pack(side='right')
        self.button(spec_row, '选择工厂模板…', self.choose_preset, variant='chip', padx=9, pady=3, size=8).pack(side='right', padx=(0, 6))
        self.smart_scale_btn = self.button(spec_row, '智能推荐图幅/比例', self.suggest_smart_sheet_scale_action, variant='outline_accent', padx=8, pady=3, size=8)
        self.smart_scale_btn.pack(side='right', padx=(0, 6))

        self.label(self.sw_native_opts_frame, '工厂出图模板', size=9, color_key='INK2', bg_key='SURFACE2').grid(row=1, column=0, sticky='w', pady=2)
        ttk.Entry(self.sw_native_opts_frame, textvariable=self.preset_var).grid(row=1, column=1, sticky='ew', padx=8, pady=2)
        self.button(self.sw_native_opts_frame, '清除模板', lambda: self._set_preset(''), variant='chip', padx=8, pady=3, size=8).grid(row=1, column=2, sticky='e')

        self.label(draw_card, '出图输出目录', size=9, color_key='INK2').grid(row=4, column=0, sticky='w', pady=3)
        ttk.Entry(draw_card, textvariable=self.draw_out_var).grid(row=4, column=1, sticky='ew', padx=8, pady=3)
        self.button(draw_card, '选择…', self.choose_draw_output).grid(row=4, column=2, padx=(0, 6))
        self.start_draw_btn = self.button(draw_card, '一键出五张图（钣金/方管/明细/总图/三视图）', self.start_current_drawing, variant='primary', padx=14, pady=5)
        self.start_draw_btn.grid(row=4, column=3, sticky='e')

        self.label(draw_card, '', textvariable=self.draw_status_var, size=9, color_key='INK2', wraplength=820, justify='left').grid(
            row=5, column=0, columnspan=4, sticky='w', pady=(6, 4)
        )

        # 5 阶段可视化步进进度条（激光下料 -> 五张套图 -> Excel汇总 -> 视觉自检 -> 车间交付）
        self.stepper_frame = self.subcard(draw_card, padx=10, pady=5)
        self.stepper_frame.grid(row=6, column=0, columnspan=4, sticky='ew', pady=(1, 5))
        step_top = tk.Frame(self.stepper_frame, bg=self._c('SURFACE2'))
        step_top.pack(fill='x')
        self.stepper_meta_var = tk.StringVar(value='5 阶段交付管线 · 待启动')
        self.label(step_top, textvariable=self.stepper_meta_var, size=8, bold=True, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.cancel_draw_btn = self.button(step_top, '中止后台任务', self.cancel_current_drawing, variant='chip', padx=8, pady=1, size=8)
        self.cancel_draw_btn.configure(state='disabled')
        self.cancel_draw_btn.pack(side='right')
        step_row = tk.Frame(self.stepper_frame, bg=self._c('SURFACE2'))
        step_row.pack(fill='x', pady=(5, 0))
        for st_idx, (st_key, st_title) in enumerate((
            ('laser_export', '1.激光分厚'),
            ('five_sheets', '2.五图+PDF'),
            ('excel_summary', '3.Excel汇总'),
            ('visual_review', '4.视觉自检'),
            ('workshop_package', '5.车间交付'),
        )):
            step_row.columnconfigure(st_idx, weight=1)
            box = tk.Frame(
                step_row,
                bg=self._c('SURFACE'),
                highlightbackground=self._c('LINE'),
                highlightthickness=1,
                padx=6,
                pady=4,
            )
            box.grid(row=0, column=st_idx, sticky='ew', padx=(0 if st_idx == 0 else 4, 0))
            title_lbl = tk.Label(box, text=st_title, bg=self._c('SURFACE'), fg=self._c('INK2'), font=(self.family, 8, 'bold'), anchor='w')
            title_lbl.pack(fill='x')
            state_lbl = tk.Label(box, text='待执行', bg=self._c('SURFACE'), fg=self._c('INK3'), font=(self.family, 8), anchor='w')
            state_lbl.pack(fill='x')
            self._stepper_nodes[st_key] = (box, title_lbl, state_lbl)

        # 内嵌进度与逐件清单表（统一状态色 + 自适应列宽 + 水平滚动 + 悬浮详情提示）
        cols = ('id', 'spec', 'status', 'detail', 'advice')
        tree_wrap = tk.Frame(draw_card, bg=self._c('SURFACE'))
        tree_wrap.grid(row=7, column=0, columnspan=4, sticky='ew')
        tree_wrap.columnconfigure(0, weight=1)
        self.draw_tree = ttk.Treeview(tree_wrap, columns=cols, show='headings', height=6, selectmode='extended')
        for k, h, w in (
            ('id', '条目编号', 100),
            ('spec', '图幅 / 比例', 160),
            ('status', '状态', 120),
            ('detail', '实际出图文件 / 失败原因', 270),
            ('advice', '处理建议', 250),
        ):
            self.draw_tree.heading(k, text=h, anchor='w')
            self.draw_tree.column(k, width=w, minwidth=70, anchor='w', stretch=True)
        self.draw_tree.grid(row=0, column=0, sticky='ew')
        ds = ttk.Scrollbar(tree_wrap, orient='vertical', command=self.draw_tree.yview)
        ds.grid(row=0, column=1, sticky='ns')
        hs = ttk.Scrollbar(tree_wrap, orient='horizontal', command=self.draw_tree.xview)
        hs.grid(row=1, column=0, sticky='ew')
        self.draw_tree.configure(yscrollcommand=ds.set, xscrollcommand=hs.set)
        self.draw_tree.bind('<Configure>', self._resize_draw_tree_columns)
        self.attach_tree_tooltip(self.draw_tree, row_detail_getter=lambda rid: self._draw_row_details.get(rid, ''))

        draw_bar = tk.Frame(draw_card, bg=self._c('SURFACE'))
        draw_bar.grid(row=8, column=0, columnspan=4, sticky='ew', pady=(6, 0))
        self.open_draw_btn = self.button(draw_bar, '打开出图目录', self.open_draw_output)
        self.open_draw_btn.configure(state='disabled')
        self.open_draw_btn.pack(side='left', padx=(0, 6))
        self.load_existing_pack_btn = self.button(draw_bar, '加载已有出图目录…', self.choose_and_load_existing_pack, variant='chip', padx=9, pady=3, size=8)
        self.load_existing_pack_btn.pack(side='left', padx=(0, 6))
        self.resume_pack_btn = self.button(draw_bar, '断点续跑目录…', self.resume_existing_job_dir, variant='chip', padx=9, pady=3, size=8)
        self.resume_pack_btn.pack(side='left', padx=(0, 6))
        self.retry_selected_btn = self.button(draw_bar, '补跑选中未完成项…', self.retry_selected)
        self.retry_selected_btn.configure(state='disabled')
        self.retry_selected_btn.pack(side='left')
        self.retry_oversized_btn = self.button(draw_bar, '放不下条目自动调比例重试…', self.retry_oversized, variant='accent')
        self.retry_oversized_btn.configure(state='disabled')
        self.retry_oversized_btn.pack(side='right')
        self.draw_tree.bind('<<TreeviewSelect>>', self._on_draw_tree_select)
        self.draw_tree.bind('<Double-Button-1>', lambda _e: (self._on_draw_tree_select(), self.switch_delivery_tab('inspect')))

        batch2_card = self.subcard(draw_card, padx=10, pady=7)
        batch2_card.grid(row=9, column=0, columnspan=4, sticky='ew', pady=(8, 0))
        batch2_top = tk.Frame(batch2_card, bg=self._c('SURFACE2'))
        batch2_top.pack(fill='x')
        self.label(batch2_top, '整机配套工具：生产套数', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.sets_qty_entry = self.numeric_entry(batch2_top, self.sets_qty_var, width=5)
        self.sets_qty_entry.pack(side='left', padx=(4, 10))
        self.export_excel_btn = self.button(batch2_top, '导出 Excel 汇总…', self.export_excel_summary_action, variant='chip', padx=10, pady=3)
        self.export_excel_btn.pack(side='left', padx=(0, 6))
        ttk.Checkbutton(batch2_top, text='含板材排样成本估算页', variable=self.include_cost_sheet_var, style='Sub.TCheckbutton').pack(side='left', padx=(0, 6))
        ttk.Checkbutton(batch2_top, text='含6米型材锯切排料单', variable=self.include_bar_cutting_var, style='Sub.TCheckbutton').pack(side='left', padx=(0, 6))
        self.batch_props_btn = self.button(batch2_top, '批量写属性(副本)…', self.open_batch_props_dialog, variant='chip', padx=10, pady=3)
        self.batch_props_btn.pack(side='left', padx=(0, 8))
        ttk.Checkbutton(batch2_top, text='复用空白 SW 窗口（提速）', variable=self.reuse_sw_var, style='Sub.TCheckbutton').pack(side='left', padx=(0, 6))

        batch2_actions = tk.Frame(batch2_card, bg=self._c('SURFACE2'))
        batch2_actions.pack(fill='x', pady=(6, 0))
        self.export_laser_btn = self.button(batch2_actions, '整机激光 DXF 批量导出（按板厚）', self.start_assembly_laser_export, variant='outline_accent', padx=10, pady=3)
        self.export_laser_btn.pack(side='left')
        self.full_delivery_btn = self.button(batch2_actions, '一键全套交付（激光+五图+Excel+车间包）', self.start_full_delivery, variant='primary', padx=12, pady=4)
        self.full_delivery_btn.pack(side='right')

        # ==== 子标签 ②：五图大图核验与 BOM 现场编辑 ====
        inspect_card = self.card(tab_inspect, padx=14, pady=10)
        inspect_card.grid(row=0, column=0, sticky='ew')
        inspect_card.columnconfigure(0, weight=1)

        # Chutu 五图快捷状态切换条（点击直接切到对应大图预览）
        self.sheet_pills_frame = self.subcard(inspect_card, padx=8, pady=6)
        self.sheet_pills_frame.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        self.pdf_booklet_pill = self.badge(self.sheet_pills_frame, '合订本PDF：未生成', tone='neutral', padx=7, pady=2, size=8)
        self.pdf_booklet_pill.pack(side='right', padx=(6, 0))
        self.label(self.sheet_pills_frame, '五图核验：', size=8, bold=True, color_key='INK2', bg_key='SURFACE2').pack(side='left', padx=(0, 4))
        self._sheet_pill_buttons: dict[str, Any] = {}
        for s_name in ('钣金图', '方管图', '明细图', '总图', '三视图'):
            pb = self.button(self.sheet_pills_frame, f'{s_name} · 待出图', lambda sn=s_name: self._select_sheet_pill(sn), variant='chip', padx=7, pady=2, size=8)
            pb.pack(side='left', padx=(0, 4))
            self._sheet_pill_buttons[s_name] = pb

        self.inspect_frame = tk.Frame(inspect_card, bg=self._c('SURFACE'))
        self.inspect_frame.grid(row=1, column=0, sticky='ew')
        self.inspect_frame.columnconfigure(0, weight=3)
        self.inspect_frame.columnconfigure(1, weight=2)

        self.preview_box = tk.Frame(
            self.inspect_frame,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=8,
            pady=6,
        )
        self.preview_box.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
        prev_hdr = tk.Frame(self.preview_box, bg=self._c('SURFACE2'))
        prev_hdr.pack(fill='x', pady=(0, 4))
        self.preview_title_var = tk.StringVar(value='图纸预览：完成出图或点选列表条目后显示')
        self.label(prev_hdr, textvariable=self.preview_title_var, size=9, bold=True, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.zoom_preview_btn = self.button(prev_hdr, '放大查看', self.open_preview_modal, variant='chip', padx=8, pady=2, size=8)
        self.zoom_preview_btn.configure(state='disabled')
        self.zoom_preview_btn.pack(side='right')
        self.visual_review_btn = self.button(prev_hdr, '自动视觉复核', self.run_visual_review_action, variant='outline_accent', padx=8, pady=2, size=8)
        self.visual_review_btn.pack(side='right', padx=(0, 6))
        self.revision_diff_btn = self.button(prev_hdr, '改版对比…', self.run_revision_diff_action, variant='chip', padx=8, pady=2, size=8)
        self.revision_diff_btn.pack(side='right', padx=(0, 6))
        self.delta_rework_btn = self.button(prev_hdr, '仅变更补下料包…', self.build_delta_rework_action, variant='chip', padx=8, pady=2, size=8)
        self.delta_rework_btn.pack(side='right', padx=(0, 6))
        self.dfm_preflight_btn = self.button(prev_hdr, '工艺 DFM 预检', self.run_dfm_preflight_action, variant='chip', padx=8, pady=2, size=8)
        self.dfm_preflight_btn.pack(side='right', padx=(0, 6))
        self.layout_audit_btn = self.button(prev_hdr, '标注碰撞审计', self.run_dxf_layout_audit_action, variant='chip', padx=8, pady=2, size=8)
        self.layout_audit_btn.pack(side='right', padx=(0, 6))

        self.preview_stage = tk.Frame(self.preview_box, bg=self._c('SURFACE2'), height=400)
        self.preview_stage.pack(fill='both', expand=True)
        self.preview_stage.pack_propagate(False)
        self.preview_label = tk.Label(
            self.preview_stage,
            text='暂无预览图（完成出图或点击五图胶囊自动展示）',
            bg=self._c('SURFACE2'),
            fg=self._c('INK2'),
            font=(self.family, 9),
            anchor='center',
            cursor='hand2',
        )
        self.preview_label.pack(fill='both', expand=True)
        self.preview_label.bind('<Double-Button-1>', lambda _e: self.open_preview_modal())

        self.bom_box = tk.Frame(
            self.inspect_frame,
            bg=self._c('SURFACE2'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            padx=8,
            pady=6,
        )
        self.bom_box.grid(row=0, column=1, sticky='nsew')
        bom_hdr = tk.Frame(self.bom_box, bg=self._c('SURFACE2'))
        bom_hdr.pack(fill='x', pady=(0, 4))
        self.label(bom_hdr, 'BOM 现场编辑（改完 3 秒重出）', size=9, bold=True, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.quick_reexport_btn = self.button(
            bom_hdr,
            '应用 BOM 修改并重出五图',
            self.quick_reexport_five_sheets,
            variant='accent',
            padx=8,
            pady=2,
            size=8,
        )
        self.quick_reexport_btn.configure(state='disabled')
        self.quick_reexport_btn.pack(side='right')
        self.undo_bom_btn = self.button(
            bom_hdr,
            '撤销 (Ctrl+Z)',
            self.undo_bom_edit,
            variant='chip',
            padx=7,
            pady=2,
            size=8,
        )
        self.undo_bom_btn.configure(state='disabled')
        self.undo_bom_btn.pack(side='right', padx=(0, 6))

        self.bom_dirty_lbl = self.label(
            self.bom_box,
            '',
            textvariable=self.bom_dirty_var,
            size=8,
            bold=True,
            color_key='WARN',
            bg_key='SURFACE2',
        )
        self.bom_dirty_lbl.pack(fill='x', pady=(0, 3))

        bom_tree_wrap = tk.Frame(self.bom_box, bg=self._c('SURFACE2'))
        bom_tree_wrap.pack(fill='both', expand=True)
        bom_tree_wrap.columnconfigure(0, weight=1)
        bom_tree_wrap.rowconfigure(0, weight=1)
        bom_cols = ('no', 'name', 'spec', 'qty', 'remark')
        self.bom_tree = ttk.Treeview(bom_tree_wrap, columns=bom_cols, show='headings', height=12, selectmode='browse')
        for bk, bh, bw in (
            ('no', '序号', 36),
            ('name', '名称', 96),
            ('spec', '规格', 142),
            ('qty', '数量', 44),
            ('remark', '备注', 62),
        ):
            self.bom_tree.heading(bk, text=bh, anchor='w')
            self.bom_tree.column(bk, width=bw, anchor='w', stretch=(bk == 'spec'))
        self.bom_tree.grid(row=0, column=0, sticky='nsew')
        bs = ttk.Scrollbar(bom_tree_wrap, orient='vertical', command=self.bom_tree.yview)
        bs.grid(row=0, column=1, sticky='ns')
        self.bom_tree.configure(yscrollcommand=bs.set)
        self.bom_tree.bind('<<TreeviewSelect>>', self._on_bom_tree_select)
        self.bom_tree.bind('<Double-Button-1>', self._on_bom_tree_double_click)
        self.bom_tree.bind('<Control-z>', lambda _e: (self.undo_bom_edit(), 'break')[1])
        self.bom_tree.bind('<Control-Z>', lambda _e: (self.undo_bom_edit(), 'break')[1])

        ed_bar = tk.Frame(self.bom_box, bg=self._c('SURFACE2'))
        ed_bar.pack(fill='x', pady=(6, 0))
        self.bom_name_var = tk.StringVar()
        self.bom_spec_var = tk.StringVar()
        self.bom_qty_var = tk.StringVar()
        self.bom_remark_var = tk.StringVar(value='外购件')
        self.label(ed_bar, '名称', size=8, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        ttk.Entry(ed_bar, textvariable=self.bom_name_var, width=10).pack(side='left', padx=(2, 4))
        self.label(ed_bar, '规格', size=8, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        ttk.Entry(ed_bar, textvariable=self.bom_spec_var, width=14).pack(side='left', padx=(2, 4))
        self.label(ed_bar, '数量', size=8, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.numeric_entry(ed_bar, self.bom_qty_var, width=5).pack(side='left', padx=(2, 4))
        ttk.Combobox(
            ed_bar,
            textvariable=self.bom_remark_var,
            values=('外购件', '加工件'),
            width=6,
            state='readonly',
        ).pack(side='left', padx=(0, 4))
        self.apply_bom_row_btn = self.button(ed_bar, '保存本行', self.apply_bom_row_edit, variant='chip', padx=7, pady=2, size=8)
        self.apply_bom_row_btn.configure(state='disabled')
        self.apply_bom_row_btn.pack(side='right')
        self.del_bom_row_btn = self.button(ed_bar, '删除', self.delete_selected_bom_row, variant='chip', padx=7, pady=2, size=8)
        self.del_bom_row_btn.configure(state='disabled')
        self.del_bom_row_btn.pack(side='right', padx=(0, 4))
        self.add_bom_row_btn = self.button(ed_bar, '＋新增', self.add_bom_row_from_ui, variant='accent', padx=7, pady=2, size=8)
        self.add_bom_row_btn.pack(side='right', padx=(0, 4))

        inspect_nav = tk.Frame(inspect_card, bg=self._c('SURFACE'))
        inspect_nav.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        self.button(inspect_nav, '← 返回出图配置', lambda: self.switch_delivery_tab('generate'), variant='chip', padx=10, pady=3, size=8).pack(side='left')
        self.button(inspect_nav, '加载已有目录…', self.choose_and_load_existing_pack, variant='chip', padx=10, pady=3, size=8).pack(side='left', padx=(6, 0))
        self.button(inspect_nav, '下一步：车间打包与交付放行 →', lambda: self.switch_delivery_tab('workshop'), variant='primary', padx=12, pady=4, size=8).pack(side='right')

        # ==== 子标签 ③：车间打包与交付放行 ====
        shop_card = self.card(tab_workshop, padx=14, pady=10)
        shop_card.grid(row=0, column=0, sticky='ew')
        shop_card.columnconfigure(1, weight=1)

        h2 = tk.Frame(shop_card, bg=self._c('SURFACE'))
        h2.grid(row=0, column=0, columnspan=4, sticky='ew', pady=(0, 8))
        self.label(h2, '② 一键打包发车间（自动校验与溯源）', size=11, bold=True, color_key='INK').pack(side='left')
        self.button(h2, '高级审核 / 验收回传工具…', lambda: self._invoke_callback('open_legacy_delivery'), variant='chip', padx=9, pady=3, size=8).pack(
            side='right'
        )

        shop_meta_card = self.subcard(shop_card, padx=10, pady=7)
        shop_meta_card.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(0, 6))
        top_shop = tk.Frame(shop_meta_card, bg=self._c('SURFACE2'))
        top_shop.pack(fill='x')
        self.label(top_shop, '订单编号', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.shop_order_entry = ttk.Entry(top_shop, textvariable=self.shop_order_var, width=20)
        self.shop_order_entry.pack(side='left', padx=(6, 16))
        self.label(top_shop, '交付版次', size=9, color_key='INK2', bg_key='SURFACE2').pack(side='left')
        self.shop_rev_entry = ttk.Entry(top_shop, textvariable=self.shop_rev_var, width=10)
        self.shop_rev_entry.pack(side='left', padx=(6, 16))
        self.label(top_shop, '缺省项将以琥珀色标出 · 自动收集 PDF / BOM CSV / 下料 DXF 与独立下料表', size=8, color_key='INK3', bg_key='SURFACE2').pack(side='left')
        self.shop_order_var.trace_add('write', self._sync_shop_missing_style)
        self.shop_rev_var.trace_add('write', self._sync_shop_missing_style)
        self._sync_shop_missing_style()

        self.label(shop_card, '结果来源目录', size=9, color_key='INK2').grid(row=2, column=0, sticky='w', pady=3)
        ttk.Entry(shop_card, textvariable=self.shop_source_var).grid(row=2, column=1, sticky='ew', padx=8, pady=3)
        self.button(shop_card, '选择目录…', self.choose_shop_source).grid(row=2, column=2, padx=(0, 6))
        self.scan_shop_btn = self.button(shop_card, '扫描可打包资料', self.scan_shop_inputs)
        self.scan_shop_btn.grid(row=2, column=3)

        self.shop_listbox = tk.Listbox(
            shop_card,
            height=10,
            bg=self._c('SURFACE2'),
            fg=self._c('INK'),
            bd=0,
            highlightthickness=1,
            highlightbackground=self._c('LINE'),
            font=(self.family, 9),
        )
        self.shop_listbox.grid(row=3, column=0, columnspan=4, sticky='ew', pady=(6, 6))

        self.release_guard_card = self.subcard(shop_card, padx=10, pady=7)
        self.release_guard_card.grid(row=4, column=0, columnspan=4, sticky='ew', pady=(0, 6))
        self.release_guard_var = tk.StringVar(
            value='放行门禁（production_approved = False）：尚未扫描来源目录；所有输出仅作工程待审草稿，不可绕过人工签字直接投产。'
        )
        self.label(
            self.release_guard_card,
            textvariable=self.release_guard_var,
            size=8,
            color_key='WARN',
            bg_key='SURFACE2',
            wraplength=920,
            justify='left',
        ).pack(anchor='w', fill='x')

        shop_bottom = tk.Frame(shop_card, bg=self._c('SURFACE'))
        shop_bottom.grid(row=5, column=0, columnspan=4, sticky='ew')
        self.label(shop_bottom, '', textvariable=self.shop_status_var, size=9, color_key='INK2', wraplength=540, justify='left').pack(
            side='left', fill='x', expand=True
        )
        self.build_pkg_btn = self.button(shop_bottom, '一键生成车间交付包', self.build_workshop_pkg, variant='primary', padx=14, pady=5)
        self.build_pkg_btn.pack(side='right')
        self.open_pkg_btn = self.button(shop_bottom, '打开交付包目录', self.open_package_folder)
        self.open_pkg_btn.configure(state='disabled')
        self.open_pkg_btn.pack(side='right', padx=(0, 6))

        shop_extra = tk.Frame(shop_card, bg=self._c('SURFACE'))
        shop_extra.grid(row=6, column=0, columnspan=4, sticky='ew', pady=(6, 0))
        self.release_gate_btn = self.button(shop_extra, '放行总检红绿灯…', self.open_pre_release_gate_dialog, variant='outline_accent', padx=10, pady=3)
        self.release_gate_btn.pack(side='left', padx=(0, 8))
        self.machine_quote_btn = self.button(shop_extra, '整机总报价汇总…', self.open_machine_quote_dialog, variant='outline_accent', padx=10, pady=3)
        self.machine_quote_btn.pack(side='left', padx=(0, 8))
        self.signoff_btn = self.button(shop_extra, '工程师复核签认留痕…', self.open_release_signoff_dialog, variant='accent', padx=10, pady=3)
        self.signoff_btn.pack(side='left')
        self.delivery_toolbox_btn = self.build_page_toolbox_menu_button(
            shop_extra,
            page_key='delivery',
            label='🧰 报价·外协·质检工具箱 ▾',
        )
        self.delivery_toolbox_btn.pack(side='right')

        if self.shop_source_var.get().strip() and Path(self.shop_source_var.get().strip()).is_dir():
            self.scan_shop_inputs(silent=True)
        self.switch_draw_mode('five_sheets')

    def switch_draw_mode(self, mode: str) -> None:
        if mode not in {'five_sheets', 'sw_native'}:
            return
        self.draw_mode_var.set(mode)
        for k, btn in self._mode_buttons.items():
            self.set_button_variant(btn, 'accent' if k == mode else 'chip')
        if mode == 'five_sheets':
            self.sw_native_opts_frame.grid_forget()
            self.five_sheets_opts_frame.grid(row=0, column=0, sticky='ew')
            self.start_draw_btn.configure(text='一键出五张图（钣金/方管/明细/总图/三视图）')
            if not self.is_busy():
                self.draw_status_var.set('默认输出与桌面 Chutu 一致的 5 张 AC1021 DXF（钣金/方管/明细/总图/三视图）及预览图。')
        else:
            self.five_sheets_opts_frame.grid_forget()
            self.sw_native_opts_frame.grid(row=0, column=0, sticky='ew')
            self.start_draw_btn.configure(text='一键批量出图（PDF + BOM）')
            if not self.is_busy():
                self.draw_status_var.set('选择模型并确认图幅与比例后，一键后台生成三视图、球标、PDF 与 BOM CSV。')

    def select_five_read_mode(self, label: str) -> None:
        self.five_read_mode_var.set(label)
        for k, btn in self._five_read_buttons.items():
            self.set_button_variant(btn, 'accent' if k == label else 'chip')

    def choose_five_template_dir(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.frame, title='选择含 reference_写全.dxf 与 banjin_template.dxf 的模板目录')
        if chosen:
            self.five_template_dir_var.set(chosen)

    def start_current_drawing(self) -> None:
        if self.draw_mode_var.get() == 'five_sheets':
            self.start_five_sheet_drawing()
        else:
            self.start_batch_drawing()

    def _on_scroll(self, event: Any) -> str:
        widget = getattr(event, 'widget', None)
        if widget is self.draw_tree or widget is self.shop_listbox:
            return ''
        delta = getattr(event, 'delta', 0)
        direction = -1 if getattr(event, 'num', None) == 4 or delta > 0 else 1
        self.v_canvas.yview_scroll(direction * 3, 'units')
        return 'break'

    def _suggest_drawing_output(self) -> str:
        base = self.ctx.resolve_output_dir('出图测试') if hasattr(self.ctx, 'resolve_output_dir') else Path(self.ctx.output_parent) / '出图测试'
        ord_var = getattr(self, 'shop_order_var', None)
        rev_var = getattr(self, 'shop_rev_var', None)
        models = getattr(self, 'target_models', ()) or ()
        raw_tag = (ord_var.get().strip() if ord_var is not None else '') or (Path(models[0]).stem if models else '') or '出图'
        rev_tag = (rev_var.get().strip() if rev_var is not None else '') or 'R01'
        safe_tag = re.sub(r'[<>:"/\\|?*\s]+', '_', raw_tag).strip('._')[:24] or '出图'
        safe_rev = re.sub(r'[<>:"/\\|?*\s]+', '_', rev_tag).strip('._')[:10] or 'R01'
        return str(base / f"{datetime.now().strftime('%Y%m%d')}_{safe_tag}_{safe_rev}-{uuid.uuid4().hex[:4]}")

    def _load_drawing_prefs(self) -> None:
        try:
            from user_settings import load_settings
            drw = load_settings().get('drawing')
            if isinstance(drw, dict):
                if drw.get('sheet') in ('A2', 'A3'):
                    self.sheet_var.set(drw['sheet'])
                if drw.get('scale') in ('1:2', '1:5', '1:10', '1:20'):
                    self.scale_var.set(drw['scale'])
                if not self.preset_var.get() and drw.get('preset') and Path(str(drw['preset'])).is_file():
                    self.preset_var.set(str(drw['preset']))
        except Exception:
            pass

    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        self.draw_tree.tag_configure('passed', foreground=tokens['OK'])
        self.draw_tree.tag_configure('failed', foreground=tokens['DANGER'])
        self.draw_tree.tag_configure('review', foreground=tokens['WARN'])
        if hasattr(self, 'preview_stage'):
            self.preview_stage.configure(bg=tokens['SURFACE2'])
        if hasattr(self, 'preview_label'):
            self.preview_label.configure(bg=tokens['SURFACE2'], fg=tokens['INK2'])
        self.apply_tree_stripes(self.draw_tree)
        self.apply_tree_stripes(self.bom_tree)
        self.switch_delivery_tab(self.active_delivery_tab)

    def switch_delivery_tab(self, key: str) -> None:
        target_key = key if key in self._delivery_tab_frames else 'generate'
        self.active_delivery_tab = target_key
        for k, frm in self._delivery_tab_frames.items():
            if k == target_key:
                frm.grid(row=2, column=0, sticky='ew')
            else:
                frm.grid_remove()
        for k, btn in self._delivery_tab_buttons.items():
            self.set_button_variant(btn, 'accent' if k == target_key else 'chip')
        if hasattr(self, 'v_canvas'):
            self.v_canvas.yview_moveto(0.0)

    def _resize_draw_tree_columns(self, event: Any = None) -> None:
        w = int(getattr(event, 'width', 0) or 0)
        if w <= 320 and hasattr(self, 'draw_tree'):
            w = int(self.draw_tree.winfo_width() or 0)
        if w <= 320:
            return
        avail = max(480, w - 8)
        ratios = (('id', 0.11), ('spec', 0.19), ('status', 0.15), ('detail', 0.31), ('advice', 0.24))
        for col_k, frac in ratios:
            self.draw_tree.column(col_k, width=max(72, int(avail * frac)))

    def update_stepper(self, stage_states: dict[str, dict[str, Any] | str], meta_text: str = '') -> None:
        t = self.tokens
        label_map = {
            'pending': ('待执行', t['SURFACE'], t['INK3'], t['LINE']),
            'running': ('进行中…', t['ACCENT_SOFT'], t['ACCENT'], t['ACCENT']),
            'done': ('● 已完成', t['OK_SOFT'], t['OK'], t['ACCENT']),
            'skipped': ('已跳过（离线）', t['SURFACE2'], t['INK2'], t['LINE_STRONG']),
            'failed': ('● 存在异常', t['DANGER_SOFT'], t['DANGER'], t['DANGER']),
        }
        for st_key, (box, title_lbl, state_lbl) in self._stepper_nodes.items():
            raw = stage_states.get(st_key, 'pending')
            if isinstance(raw, dict):
                st = str(raw.get('state') or 'pending')
                detail = str(raw.get('detail') or '').strip()
            else:
                st = str(raw or 'pending')
                detail = ''
            text_base, bg_c, fg_c, border_c = label_map.get(st, label_map['pending'])
            show_txt = detail if (detail and len(detail) <= 18) else text_base
            box.configure(bg=bg_c, highlightbackground=border_c)
            title_lbl.configure(bg=bg_c, fg=t['INK'])
            state_lbl.configure(bg=bg_c, fg=fg_c, text=show_txt)
        if meta_text and hasattr(self, 'stepper_meta_var'):
            self.stepper_meta_var.set(meta_text)

    def _sync_stepper_from_manifest(self, manifest: dict[str, Any] | None) -> None:
        if not isinstance(manifest, dict):
            self.update_stepper({}, '5 阶段交付管线 · 待启动')
            return
        kind = manifest.get('kind')
        if kind == 'full_delivery_pipeline' and isinstance(manifest.get('stages'), dict):
            st = manifest['stages']
            laser = st.get('laser_export') or {}
            five = st.get('five_sheets') or {}
            excel = st.get('excel_summary') or {}
            vis = st.get('visual_review') or {}
            pkg = st.get('workshop_package') or {}
            states = {
                'laser_export': (
                    {'state': 'done' if int(laser.get('failed_parts_count') or 0) == 0 else 'failed',
                     'detail': f"{laser.get('sheet_parts_count', 0)} 种钣金"}
                    if laser.get('executed')
                    else {'state': 'skipped', 'detail': '离线模板'}
                ),
                'five_sheets': {'state': 'done' if five.get('validation_passed') else 'failed', 'detail': '5张套图+PDF'},
                'excel_summary': {'state': 'done' if excel.get('path') else 'pending', 'detail': '4-Sheet汇总'},
                'visual_review': {'state': 'done' if vis.get('passed_deterministic') else 'failed', 'detail': '确定性自检'},
                'workshop_package': {'state': 'done' if pkg.get('report_directory') else 'pending', 'detail': f"{pkg.get('files_count', 0)}份文件"},
            }
            self.update_stepper(states, f"全套交付就绪 · 订单 {manifest.get('order', '')} {manifest.get('revision', '')}")
            return
        if kind == 'company_five_sheets' or 'sheets' in manifest:
            ok = bool((manifest.get('validation') or {}).get('passed'))
            self.update_stepper(
                {
                    'laser_export': {'state': 'skipped', 'detail': '未含整机激光'},
                    'five_sheets': {'state': 'done' if ok else 'failed', 'detail': '5张套图已就绪'},
                    'excel_summary': 'pending',
                    'visual_review': 'pending',
                    'workshop_package': 'pending',
                },
                f"五张套图已加载 · {manifest.get('machine_name', '')}",
            )
            return
        if kind == 'assembly_laser_export' or 'sheet_parts' in manifest:
            fp = len(manifest.get('failed_parts') or ())
            sp = len(manifest.get('sheet_parts') or ())
            self.update_stepper(
                {
                    'laser_export': {'state': 'done' if fp == 0 else 'failed', 'detail': f'{sp}种钣金'},
                    'five_sheets': 'pending',
                    'excel_summary': 'pending',
                    'visual_review': 'pending',
                    'workshop_package': 'pending',
                },
                f'整机激光下料已加载 · {sp} 种钣金',
            )

    def _try_acquire_cad_lock(self, desc: str) -> bool:
        if not hasattr(self.ctx, 'acquire_cad_lock'):
            return True
        ok, reason = self.ctx.acquire_cad_lock(
            'delivery',
            desc,
            is_alive=lambda: bool(self._busy_flag),
        )
        if not ok:
            self.draw_status_var.set(reason)
            return False
        self._holds_cad_lock = True
        self._busy_flag = True
        if hasattr(self.ctx, 'active_cad_job'):
            job = self.ctx.active_cad_job()
            self._active_cad_task_id = str(job['task_id']) if isinstance(job, dict) and job.get('task_id') else None
        return True

    def _release_cad_lock(self) -> None:
        if getattr(self, '_holds_cad_lock', False):
            self._holds_cad_lock = False
            if getattr(self, '_draw_done', True):
                self._busy_flag = False
            if hasattr(self.ctx, 'release_cad_lock'):
                self.ctx.release_cad_lock('delivery')

    def _spawn_worker_process(self, cmd: list[str], log_path: Path) -> Any:
        from runtime_env_selector import resolve_cli_python, subprocess_hidden_kwargs

        run_cmd = list(cmd)
        if run_cmd and run_cmd[0] == sys.executable:
            run_cmd[0] = resolve_cli_python(sys.executable)
        with log_path.open('x', encoding='utf-8') as stream:
            return subprocess.Popen(
                run_cmd,
                cwd=self.ctx.root,
                stdout=stream,
                stderr=subprocess.STDOUT,
                **subprocess_hidden_kwargs(),
            )

    def cancel_current_drawing(self) -> None:
        from job_checkpoint import request_job_cancel

        if not self.is_busy() or self._draw_out_dir is None:
            return
        try:
            request_job_cancel(self._draw_out_dir, reason='ui_cancel_button')
        except Exception:
            pass
        self._cancel_requested = True
        if hasattr(self, 'cancel_draw_btn'):
            self.cancel_draw_btn.configure(text='正在安全停止…', state='disabled')
        self.draw_status_var.set('已发送安全停止信号：等待当前零件/阶段结束并正常关闭 SolidWorks 后退出（绝不强杀 CAD 进程）…')
        if hasattr(self, 'stepper_meta_var'):
            self.stepper_meta_var.set('5 阶段交付管线 · 正在安全停止…')

    def accept_handoff(self, payload: dict[str, Any] | None = None) -> None:
        if not isinstance(payload, dict) or self.is_busy():
            return
        if payload.get('order') and str(payload['order']).strip():
            self.shop_order_var.set(str(payload['order']).strip())
        if payload.get('revision') and str(payload['revision']).strip():
            self.shop_rev_var.set(str(payload['revision']).strip())
        models = payload.get('models')
        if models:
            self.target_models = [Path(m).expanduser().resolve() for m in models if str(m).strip()]
            self._refresh_models_label()
            self.draw_out_var.set(self._suggest_drawing_output())
            asm = next((p for p in self.target_models if p.suffix.casefold() == '.sldasm'), None)
            if asm is not None:
                try:
                    from five_sheet_drawing import infer_machine_name
                    self.five_machine_var.set(infer_machine_name(asm, fallback=self.five_machine_var.get() or '1.0米无动力滚筒线'))
                except Exception:
                    pass
        if payload.get('source_dir'):
            self.shop_source_var.set(str(payload['source_dir']))
            self.scan_shop_inputs(silent=True)
        append_rows = payload.get('append_bom_rows')
        if isinstance(append_rows, (list, tuple)) and append_rows:
            self.append_bom_rows(list(append_rows))
            self.switch_delivery_tab('inspect')

    def _mark_bom_dirty(self, dirty: bool, note: str = '') -> None:
        self._bom_dirty = bool(dirty)
        if hasattr(self, 'bom_dirty_var'):
            self.bom_dirty_var.set(str(note or '') if self._bom_dirty else '')

    def append_bom_rows(self, rows: list[dict[str, Any]]) -> int:
        """向当前现场 BOM 编辑表追加标准外购/配套清单行（保留 Ctrl+Z 撤销快照与重出合并池）。"""
        import copy as _copy

        valid = [r for r in (rows or ()) if isinstance(r, dict) and str(r.get('name') or '').strip()]
        if not valid:
            return 0
        self._bom_undo_stack.append(_copy.deepcopy(self._editable_bom))
        if len(self._bom_undo_stack) > 30:
            self._bom_undo_stack = self._bom_undo_stack[-30:]
        next_no = max([int(r.get('no') or 0) for r in self._editable_bom] + [len(self._editable_bom)]) + 1
        for offset, raw in enumerate(valid):
            clean_row = {
                'name': str(raw.get('name') or '').strip(),
                'spec': str(raw.get('spec') or '').strip(),
                'qty': max(1, int(raw.get('qty') or 1)),
                'remark': str(raw.get('remark') or '外购件').strip() or '外购件',
            }
            self._editable_bom.append({'no': next_no + offset, **clean_row})
            self._pending_bom_additions.append(dict(clean_row))
        self._render_bom_rows()
        self._mark_bom_dirty(True, '● BOM 含新增选型外购件（尚未重出五图 · 导出 Excel 已自动包含）')
        self.draw_status_var.set(f'已将 {len(valid)} 行配套选型件追加写入当前 BOM 明细（支持 Ctrl+Z 撤销，未批准投产）。')
        return len(valid)

    # ---- 上段：模型与出图操作 ----
    def _refresh_models_label(self) -> None:
        if not self.target_models:
            self.models_summary_var.set('未选择模型（支持单件 .SLDPRT / 总装 .SLDASM 或多件批量出图）')
        elif len(self.target_models) == 1:
            self.models_summary_var.set(f'1 件：{self.target_models[0].name}（{self.target_models[0].parent}）')
        else:
            self.models_summary_var.set(f'已选 {len(self.target_models)} 件：{self.target_models[0].name} 等')

    def choose_models(self) -> None:
        from tkinter import filedialog
        if self.is_busy():
            return
        chosen = filedialog.askopenfilenames(parent=self.frame, title='选择零件或总装工作副本（可多选）', filetypes=[('SolidWorks 模型', '*.sldasm *.sldprt')])
        if chosen:
            self.accept_handoff({'models': chosen})

    def clear_models(self) -> None:
        if self.is_busy():
            return
        self.target_models = []
        self._refresh_models_label()

    def open_delivery_custom_properties(self, *, offline_fixture: dict[str, Any] | str | Path | None = None) -> dict[str, Any]:
        return self.open_batch_custom_properties_dialog(
            list(self.target_models),
            order_hint=self.shop_order_var.get().strip(),
            offline_fixture=offline_fixture,
        )

    def select_sheet(self, sheet: str) -> None:
        self.sheet_var.set(sheet)
        for k, btn in self._sheet_buttons.items():
            self.set_button_variant(btn, 'accent' if k == sheet else 'chip')

    def select_scale(self, scale: str) -> None:
        self.scale_var.set(scale)
        for k, btn in self._scale_buttons.items():
            self.set_button_variant(btn, 'accent' if k == scale else 'chip')

    def recommend_and_apply_layout(
        self,
        model_extents_mm: tuple[float, float, float] | list[float],
        *,
        preferred_sheet: str | None = None,
        apply_to_ui: bool = True,
    ) -> dict[str, Any]:
        """根据模型包围盒 (L, W, H mm) 推荐标准图幅与比例，避让标题栏和 BOM 区域。"""
        from drawing_smart_layout import recommend_sheet_and_scale

        pref = preferred_sheet or self.sheet_var.get() or 'A3'
        rec = recommend_sheet_and_scale(model_extents_mm, preferred_sheet=pref)
        self.last_layout_recommendation = rec
        if apply_to_ui:
            self.select_sheet(rec['sheet'])
            self.select_scale(rec['scale'])
            self.draw_status_var.set(
                f"智能版面推荐：{rec['sheet']} / {rec['scale']}（备选 {len(rec.get('alternatives') or ())} 组 · 未写入 CAD，待人工确认）"
            )
        return rec

    def suggest_smart_sheet_scale_action(self) -> None:
        from tkinter import messagebox, simpledialog

        default_dims = '1000,600,750'
        manifest = self._draw_manifest if isinstance(self._draw_manifest, dict) else {}
        ov = manifest.get('overall_dims') or {}
        if isinstance(ov, dict) and all(ov.get(k) for k in ('length', 'width', 'height')):
            default_dims = f"{ov['length']},{ov['width']},{ov['height']}"
        raw = simpledialog.askstring(
            '智能推荐图幅与比例',
            '请输入模型外包尺寸 长,宽,高 (mm)，以逗号分隔（如 1000,600,750）：',
            initialvalue=default_dims,
            parent=self.frame,
        )
        if not raw:
            return
        try:
            parts = [float(x.strip()) for x in raw.replace('，', ',').replace('x', ',').replace('X', ',').split(',') if x.strip()]
            if len(parts) != 3:
                raise ValueError('请按「长,宽,高」输入 3 个正数 (mm)')
            rec = self.recommend_and_apply_layout(parts)
            alts = ', '.join(f"{a['sheet']} {a['scale']}" for a in (rec.get('alternatives') or ())[:4])
            messagebox.showinfo(
                '智能图幅 / 比例推荐',
                f"推荐图幅：{rec['sheet']}    推荐比例：{rec['scale']}\n"
                f"满足首选图幅：{'是' if rec.get('fits_preferred_sheet') else '否（已自动升级图幅）'}\n"
                f"可行方案：{alts or '无'}\n\n"
                "已同步填入出图配置（仅推荐，未启动 CAD）。",
                parent=self.frame,
            )
        except Exception as exc:
            messagebox.showerror('智能推荐失败', str(exc), parent=self.frame)

    def _set_preset(self, path: str) -> None:
        self.preset_var.set(path)
        self.ctx.drawing_preset = path
        self.ctx.save_preferences()

    def choose_preset(self) -> None:
        from tkinter import filedialog, messagebox
        from drawing_setup import read_drawing_preset
        chosen = filedialog.askopenfilename(parent=self.frame, title='选择工厂出图模板记录 (.json)', filetypes=[('出图模板记录', '*.json')])
        if not chosen:
            return
        try:
            preset = read_drawing_preset(chosen)
        except (OSError, ValueError) as exc:
            messagebox.showerror('模板无法使用', str(exc), parent=self.frame)
            return
        self._set_preset(chosen)
        self.select_sheet(preset['sheet'])
        self.select_scale(f"1:{preset['denominator']}")

    def save_preset_dialog(self) -> None:
        from tkinter import filedialog, messagebox, simpledialog
        from drawing_setup import save_drawing_preset
        template = filedialog.askopenfilename(parent=self.frame, title='选择当前图幅的工厂图框', filetypes=[('SolidWorks 图框', '*.drwdot')])
        if not template:
            return
        bom = filedialog.askopenfilename(parent=self.frame, title='选择工厂 BOM 模板', filetypes=[('SolidWorks BOM', '*.sldbomtbt')])
        if not bom:
            return
        name = simpledialog.askstring('工厂出图模板', '模板名称', parent=self.frame)
        if not name:
            return
        rev = simpledialog.askstring('工厂出图模板', '版次', parent=self.frame, initialvalue='01')
        if not rev:
            return
        target = filedialog.asksaveasfilename(parent=self.frame, defaultextension='.json', filetypes=[('模板记录', '*.json')])
        if not target:
            return
        try:
            save_drawing_preset(
                target,
                name=name,
                revision=rev,
                sheet=self.sheet_var.get(),
                denominator=int(self.scale_var.get().split(':')[1]),
                template=template,
                bom=bom,
            )
            self._set_preset(target)
            self.draw_status_var.set(f'已保存并绑定工厂出图模板：{Path(target).name}')
        except (OSError, ValueError) as exc:
            messagebox.showerror('无法保存模板', str(exc), parent=self.frame)

    def choose_draw_output(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.frame, title='选择出图输出父目录')
        if chosen:
            self.draw_out_var.set(str(Path(chosen) / f'drawing-{uuid.uuid4().hex[:8]}'))

    def start_batch_drawing(self) -> None:
        from tkinter import filedialog, messagebox
        from drawing_setup import detect_drawing_resources

        if self.is_busy():
            messagebox.showinfo('正在处理', '请等待本次出图或打包结束。', parent=self.frame)
            return
        if not self.target_models:
            messagebox.showwarning('请选择模型', '请先选择至少一个 SolidWorks 零件或总装文件。', parent=self.frame)
            return
        sw_exe = self.ctx.sw_exe
        if not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='首次使用，选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()

        out_str = self.draw_out_var.get().strip()
        if not out_str:
            out_str = self._suggest_drawing_output()
            self.draw_out_var.set(out_str)
        out_dir = Path(out_str).expanduser().resolve()
        if out_dir.exists():
            messagebox.showerror('输出目录已存在', '请选择或使用一个新的出图输出目录，避免覆盖既有图纸。', parent=self.frame)
            return

        try:
            common = os.path.commonpath([str(p) for p in self.target_models])
        except ValueError:
            messagebox.showerror('模型路径跨盘符', '批量出图的模型必须位于同一磁盘目录下。', parent=self.frame)
            return
        models_root = Path(common if Path(common).is_dir() else self.target_models[0].parent).resolve()
        for m in self.target_models:
            if not m.is_file() or not m.is_relative_to(models_root):
                messagebox.showerror('模型无效', f'找不到模型文件：{m}', parent=self.frame)
                return

        preset = self.preset_var.get().strip()
        try:
            detect_drawing_resources(sw_exe, sheets=(self.sheet_var.get(),), preset=preset or None)
        except Exception as exc:
            messagebox.showerror('请检查出图环境或模板', str(exc), parent=self.frame)
            return

        launch_dir = self.ctx.root / 'runtime/drawing-launches'
        launch_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        log_path = launch_dir / f'{token}.batch.log'
        cmd = [
            sys.executable, '-X', 'utf8', str(self.ctx.root / 'work/project.py'), 'batch-drawings',
            '--models-root', str(models_root), '--out', str(out_dir),
            '--sw-exe', sw_exe, '--sheet', self.sheet_var.get(), '--scale', self.scale_var.get(),
        ]
        for m in self.target_models:
            cmd.extend(['--model', str(m)])
        if preset:
            cmd.extend(['--drawing-preset', str(Path(preset).resolve())])
        if self.reuse_sw_var.get():
            cmd.append('--reuse-existing')

        if not self._try_acquire_cad_lock(f'原生工程图出图 ({len(self.target_models)} 项)'):
            return
        try:
            proc = self._spawn_worker_process(cmd, log_path)
        except OSError as exc:
            self._release_cad_lock()
            messagebox.showerror('无法启动批量出图', str(exc), parent=self.frame)
            return

        self._launch_drawing_monitor(out_dir, log_path, models_root, proc, kind='sw_native')

    def start_five_sheet_drawing(self) -> None:
        from tkinter import filedialog, messagebox
        from five_sheet_drawing import resolve_template_bundle

        if self.is_busy():
            messagebox.showinfo('正在处理', '请等待本次出图或打包结束。', parent=self.frame)
            return
        offline = self.five_read_mode_var.get() == '离线按模板配置'
        asm = next((m for m in self.target_models if m.suffix.casefold() == '.sldasm'), None)
        if not offline and asm is None:
            messagebox.showwarning('请选择总装模型', 'SolidWorks 实机读取模式需先选择一个总装 .SLDASM 文件（或切换为“离线按模板配置”）。', parent=self.frame)
            return
        if asm is not None and not asm.is_file():
            messagebox.showerror('模型无效', f'找不到总装文件：{asm}', parent=self.frame)
            return

        tpl_dir = self.five_template_dir_var.get().strip() or None
        try:
            resolve_template_bundle(tpl_dir)
        except Exception as exc:
            messagebox.showerror('请检查 Chutu 模板目录', str(exc), parent=self.frame)
            return

        thick_text = self.five_thickness_var.get().strip()
        thickness: float | None = None
        if thick_text:
            try:
                thickness = float(thick_text)
                if thickness <= 0:
                    raise ValueError()
            except ValueError:
                messagebox.showerror('板厚无效', '请填写大于 0 的钣金板厚（mm），例如 2、3 或 4。', parent=self.frame)
                return

        sw_exe = self.ctx.sw_exe
        if not offline:
            if not sw_exe:
                sw_exe = filedialog.askopenfilename(parent=self.frame, title='首次使用，选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
                if not sw_exe:
                    return
                self.ctx.sw_exe = sw_exe
                self.ctx.save_preferences()

        out_str = self.draw_out_var.get().strip() or self._suggest_drawing_output()
        self.draw_out_var.set(out_str)
        out_dir = Path(out_str).expanduser().resolve()
        if out_dir.exists():
            messagebox.showerror('输出目录已存在', '请选择或使用一个新的出图输出目录，避免覆盖既有图纸。', parent=self.frame)
            return

        launch_dir = self.ctx.root / 'runtime/drawing-launches'
        launch_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        log_path = launch_dir / f'{token}.five-sheets.log'
        cmd = [
            sys.executable, '-X', 'utf8', str(self.ctx.root / 'work/project.py'), 'five-sheets',
            '--out', str(out_dir),
        ]
        if self.five_live_banjin_var.get():
            cmd.append('--live-banjin')
        if self.reuse_sw_var.get():
            cmd.append('--reuse-existing')
        if asm is not None:
            cmd.extend(['--asm', str(asm)])
        if offline or asm is None:
            cmd.append('--offline')
        else:
            cmd.extend(['--sw-exe', str(sw_exe)])
        if tpl_dir:
            cmd.extend(['--template-dir', str(Path(tpl_dir).resolve())])
        machine = self.five_machine_var.get().strip()
        if machine:
            cmd.extend(['--machine-name', machine])
        mp_id = self.resolve_selected_machine_pack_id()
        if mp_id:
            cmd.extend(['--machine-pack', mp_id])
        if thickness is not None:
            cmd.extend(['--thickness', f'{thickness:g}'])
        order = self.shop_order_var.get().strip()
        rev = self.shop_rev_var.get().strip()
        if order:
            cmd.extend(['--order', order])
        if rev:
            cmd.extend(['--revision', rev])

        need_cad = not (offline or asm is None)
        if need_cad and not self._try_acquire_cad_lock('公司五张套图（实机 SolidWorks 读取）'):
            return
        try:
            proc = self._spawn_worker_process(cmd, log_path)
        except OSError as exc:
            self._release_cad_lock()
            messagebox.showerror('无法启动五张套图生成', str(exc), parent=self.frame)
            return

        models_root = asm.parent.resolve() if asm is not None else out_dir.parent
        self._launch_drawing_monitor(out_dir, log_path, models_root, proc, kind='five_sheets')

    def _launch_drawing_monitor(self, out_dir: Path, log_path: Path, models_root: Path, proc: Any, *, kind: str = 'sw_native') -> None:
        self._draw_out_dir = out_dir
        self._draw_log_path = log_path
        self._draw_models_root = models_root
        self._draw_process = proc
        self._draw_manifest = None
        self._draw_kind = kind
        self._draw_done = False
        self._manifest_parse_failures = 0
        self._last_manifest_error = ''
        self._busy_flag = True
        self._draw_started_ts = time.monotonic()
        self.start_draw_btn.configure(state='disabled')
        self.full_delivery_btn.configure(state='disabled')
        if hasattr(self, 'cancel_draw_btn'):
            self.cancel_draw_btn.configure(text='中止后台任务', state='normal')
        self.open_draw_btn.configure(state='normal')
        self.retry_selected_btn.configure(state='disabled')
        self.retry_oversized_btn.configure(state='disabled')
        self.draw_tree.delete(*self.draw_tree.get_children())
        self._draw_row_details.clear()
        if kind == 'full_delivery':
            self.update_stepper({'laser_export': 'running'}, '5 阶段全套交付执行中… 已耗时 0s')
        elif kind == 'five_sheets':
            self.update_stepper({'five_sheets': 'running'}, '正在生成五张套图 DXF 与合订本…')
        elif kind == 'laser_export':
            self.update_stepper({'laser_export': 'running'}, '正在按板厚导出整机激光下料…')
        msg_map = {
            'five_sheets': f'正在按 Chutu 规范生成五张套图 DXF、合订本 PDF 与预览图… 输出目录：{out_dir}',
            'full_delivery': f'正在执行全链路一键交付（激光分厚 -> 五图+PDF -> Excel -> 自检 -> 车间包）… 输出目录：{out_dir}',
        }
        msg = msg_map.get(kind, f'已在独立受控 SolidWorks 会话启动出图… 输出目录：{out_dir}')
        self.draw_status_var.set(msg)
        self.frame.after(250, self._poll_drawing)

    def _render_five_sheet_rows(self, manifest: dict[str, Any]) -> None:
        self.draw_tree.delete(*self.draw_tree.get_children())
        self._draw_row_details.clear()
        validation = manifest.get('validation') or {}
        val_passed = bool(validation.get('passed'))
        live_bj = manifest.get('banjin_geometry_from_template') is False
        has_pdf = isinstance(manifest.get('pdf_booklet'), dict) and bool(manifest['pdf_booklet'].get('path'))
        advice_ok_short = 'AC1021 + 实机展开核验通过' if live_bj else 'AC1021 + CAXA字体核验通过'
        advice_ok_full = (
            'AC1021 + 实机展开排样核验通过（三视图底图来自模板）'
            if live_bj
            else 'AC1021 + CAXA字体核验通过（三视图底图来自模板）'
        )
        for row in manifest.get('sheets') or ():
            name = row.get('name', '')
            spec = f"{manifest.get('machine_name', '')} · AC1021"
            detail = Path(str(row.get('path') or '')).name
            if row.get('preview_png'):
                detail += ' + 预览PNG'
            if name == '总图' and has_pdf:
                detail += ' + 合订本PDF'
            row_issues = [it for it in (validation.get('issues') or ()) if it.get('sheet') == name]
            row_clr = [it for it in (validation.get('bom_clearance_issues') or ()) if it.get('sheet') == name]
            if row_issues or row_clr:
                st_lbl, tag = '存在异常', 'failed'
                advice_short = '；'.join(str(it.get('code') or it.get('status') or '核验异常') for it in (row_issues + row_clr))
                advice_full = advice_short
            elif val_passed:
                st_lbl, tag = '自检通过·待放行', 'passed'
                advice_short = advice_ok_short
                advice_full = advice_ok_full
            else:
                st_lbl, tag = '待复核', 'review'
                advice_short = '请查看清单校验详情'
                advice_full = advice_short
            cid = self.draw_tree.insert('', 'end', values=(name, spec, st_lbl, detail, advice_short), tags=(tag,))
            self._draw_row_details[cid] = f'{name} | {spec}\n状态：{st_lbl}\n文件：{detail}\n核验说明：{advice_full}'
        self.draw_tree.tag_configure('passed', foreground=self._c('OK'))
        self.draw_tree.tag_configure('failed', foreground=self._c('DANGER'))
        self.draw_tree.tag_configure('review', foreground=self._c('WARN'))
        self.apply_tree_stripes(self.draw_tree)
        self.retry_oversized_btn.configure(state='disabled')
        self.retry_selected_btn.configure(state='disabled')
        self._update_sheet_pills(manifest)

    def _sync_shop_missing_style(self, *_args: Any) -> None:
        if hasattr(self, 'shop_order_entry'):
            self.set_entry_missing(self.shop_order_entry, not self.shop_order_var.get().strip())
        if hasattr(self, 'shop_rev_entry'):
            self.set_entry_missing(self.shop_rev_entry, not self.shop_rev_var.get().strip())

    def _update_sheet_pills(self, manifest: dict[str, Any] | None) -> None:
        if not hasattr(self, '_sheet_pill_buttons'):
            return
        if not isinstance(manifest, dict) or not (manifest.get('sheets') or ()):
            for s_name, btn in self._sheet_pill_buttons.items():
                btn.configure(text=f'{s_name} · 待出图')
                self.set_button_variant(btn, 'chip')
            if hasattr(self, 'pdf_booklet_pill'):
                self.set_badge_tone(self.pdf_booklet_pill, '合订本PDF：未生成', 'neutral')
            return
        val = manifest.get('validation') or {}
        val_passed = bool(val.get('passed'))
        all_iss = list(val.get('issues') or ()) + list(val.get('bom_clearance_issues') or ())
        for s_name, btn in self._sheet_pill_buttons.items():
            s_iss = [it for it in all_iss if it.get('sheet') == s_name]
            if s_iss:
                btn.configure(text=f'{s_name} · 异常')
                self.set_button_variant(btn, 'ghost')
                bg_c = self._c('DANGER_SOFT')
                btn._idle_bg = bg_c
                btn.configure(bg=bg_c, fg=self._c('DANGER'), highlightbackground=self._c('DANGER'))
            elif val_passed:
                btn.configure(text=f'{s_name} · 已校验')
                self.set_button_variant(btn, 'chip')
                bg_c = self._c('OK_SOFT')
                btn._idle_bg = bg_c
                btn.configure(bg=bg_c, fg=self._c('OK'), highlightbackground=self._c('ACCENT'))
            else:
                btn.configure(text=f'{s_name} · 待复核')
                self.set_button_variant(btn, 'chip')
                bg_c = self._c('WARN_SOFT')
                btn._idle_bg = bg_c
                btn.configure(bg=bg_c, fg=self._c('WARN'), highlightbackground=self._c('WARN'))
        if hasattr(self, 'pdf_booklet_pill'):
            bk = manifest.get('pdf_booklet')
            if isinstance(bk, dict) and bk.get('path'):
                pages = bk.get('page_count') or 5
                self.set_badge_tone(self.pdf_booklet_pill, f'合订本PDF · {pages}页就绪', 'pass')
            else:
                self.set_badge_tone(self.pdf_booklet_pill, '合订本PDF：未生成', 'neutral')
        if hasattr(self, 'draw_state_badge'):
            if val_passed:
                self.set_badge_tone(self.draw_state_badge, '自动核验通过 · 待放行', 'pass')
            else:
                self.set_badge_tone(self.draw_state_badge, '存在待修项 · 待确认', 'fail')

    def _select_sheet_pill(self, sheet_name: str) -> None:
        self.switch_delivery_tab('inspect')
        for cid in self.draw_tree.get_children():
            vals = self.draw_tree.item(cid, 'values') or ()
            if vals and str(vals[0]) == sheet_name:
                self.draw_tree.selection_set(cid)
                self.draw_tree.focus(cid)
                self._on_draw_tree_select()
                return
        png_path, title = self._resolve_preview_for_row_name(sheet_name)
        self._show_preview_image(png_path, title)

    def _show_preview_image(self, png_path: str | Path | None, label_title: str = '') -> bool:
        p = Path(png_path) if png_path else None
        if p is None or not p.is_file():
            self._active_preview_path = None
            self._preview_photo = None
            self.preview_label.configure(image='', text='暂无可用预览图')
            self.zoom_preview_btn.configure(state='disabled')
            self.preview_title_var.set(label_title or '图纸预览：暂无预览图')
            return False
        self._active_preview_path = p
        self.preview_title_var.set(label_title or f'图纸预览：{p.name}')
        self.zoom_preview_btn.configure(state='normal')
        try:
            from PIL import Image, ImageTk
            resample = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.BICUBIC)
            with Image.open(p) as img:
                rgb = img.convert('RGB')
                rgb.thumbnail((640, 380), resample)
                photo = ImageTk.PhotoImage(rgb, master=self.frame)
            self._preview_photo = photo
            self.preview_label.configure(image=photo, text='')
            return True
        except Exception:
            self._preview_photo = None
            self.preview_label.configure(image='', text=f'预览文件就绪：{p.name}（点击「放大查看」）')
            return False

    def _resolve_preview_for_row_name(self, row_key: str) -> tuple[Path | None, str]:
        manifest = self._draw_manifest
        if not isinstance(manifest, dict):
            return None, '图纸预览：暂无清单'
        if manifest.get('kind') == 'company_five_sheets' or 'sheets' in manifest:
            sheets = manifest.get('sheets') or ()
            hit = next((s for s in sheets if str(s.get('name') or '') == row_key), None)
            if hit is None and sheets:
                hit = next((s for s in sheets if s.get('preview_png')), sheets[0])
            if isinstance(hit, dict) and hit.get('preview_png'):
                dxf_name = Path(str(hit.get('path') or '')).name
                return Path(str(hit['preview_png'])), f"图纸预览：{hit.get('name', '')} ({dxf_name})"
            return None, f'图纸预览：{row_key}（未生成 PNG）'
        if manifest.get('kind') == 'assembly_laser_export' or 'sheet_parts' in manifest:
            sheets = manifest.get('sheet_parts') or ()
            hit = next((s for s in sheets if str(s.get('name') or '') == row_key), None)
            if isinstance(hit, dict) and hit.get('preview_relpath') and self._draw_out_dir is not None:
                prev_p = self._draw_out_dir / str(hit['preview_relpath'])
                return prev_p, f"激光下料预览：{hit.get('name', '')} ({hit.get('thickness_tag', '')})"
            return None, f'激光下料预览：{row_key}（暂无 PNG 预览）'
        items = manifest.get('items') or ()
        hit = next((it for it in items if str(it.get('id') or '') == row_key), None)
        if isinstance(hit, dict):
            reopen = hit.get('pdf_reopen') or {}
            cand = reopen.get('rendered_png') or hit.get('rendered_png')
            if cand:
                return Path(str(cand)), f"图纸预览：{hit.get('id', '')}"
        return None, f'图纸预览：{row_key}（暂无 PNG 预览）'

    def _on_draw_tree_select(self, _event: Any = None) -> None:
        sel = self.draw_tree.selection()
        if not sel:
            return
        vals = self.draw_tree.item(sel[0], 'values') or ()
        if not vals:
            return
        png_path, title = self._resolve_preview_for_row_name(str(vals[0]))
        self._show_preview_image(png_path, title)

    def _select_first_draw_row_for_preview(self) -> None:
        children = self.draw_tree.get_children()
        if not children:
            self._show_preview_image(None, '图纸预览：暂无结果')
            return
        target = children[0]
        manifest = self._draw_manifest if isinstance(self._draw_manifest, dict) else {}
        if manifest.get('kind') == 'company_five_sheets' or 'sheets' in manifest:
            for cid in children:
                vals = self.draw_tree.item(cid, 'values') or ()
                if vals:
                    png_p, _ = self._resolve_preview_for_row_name(str(vals[0]))
                    if png_p and png_p.is_file():
                        target = cid
                        break
        self.draw_tree.selection_set(target)
        self.draw_tree.focus(target)
        self._on_draw_tree_select()

    def open_preview_modal(self) -> None:
        from tkinter import messagebox
        p = self._active_preview_path
        if p is None or not p.is_file():
            messagebox.showinfo('暂无预览图', '请先生成或选中包含预览图的图纸项。', parent=self.frame)
            return
        try:
            from PIL import Image, ImageTk
            resample = getattr(getattr(Image, 'Resampling', Image), 'LANCZOS', Image.BICUBIC)
            stage_bg = self._c('SURFACE2')
            top = self.tk.Toplevel(self.frame)
            top.title(f'放大预览 - {p.name}')
            top.configure(bg=stage_bg)
            with Image.open(p) as img:
                rgb = img.convert('RGB')
                rgb.thumbnail((1280, 760), resample)
                photo = ImageTk.PhotoImage(rgb, master=top)
            self._preview_modal_photo = photo
            lbl = self.tk.Label(top, image=photo, bg=stage_bg)
            lbl._photo_ref = photo
            lbl.pack(fill='both', expand=True, padx=10, pady=10)
        except Exception as exc:
            messagebox.showerror('无法打开预览窗口', str(exc), parent=self.frame)

    def run_visual_review_sync(self, pack_dir: str | Path | None = None) -> dict[str, Any]:
        """Pure sync deterministic PNG + DXF self-review on the active or given output directory."""
        from drawing_visual_review import audit_pack_visual_auto

        target = Path(pack_dir) if pack_dir is not None else (self._five_manifest_dir or self._draw_out_dir)
        if target is None or not target.is_dir():
            raise ValueError('当前无可复核的出图输出目录')
        res = audit_pack_visual_auto(target, kind='auto', write_report=True)
        self.last_visual_report = res
        return res

    def run_visual_review_action(self) -> None:
        from tkinter import messagebox
        try:
            res = self.run_visual_review_sync()
            ok = bool(res.get('passed_deterministic'))
            if hasattr(self, 'draw_state_badge'):
                self.set_badge_tone(
                    self.draw_state_badge,
                    '视觉自检通过 · 待放行' if ok else '视觉自检待处理',
                    'pass' if ok else 'fail',
                )
            self.draw_status_var.set(
                f"确定性视觉与 DXF 自检：{'全部通过（待人工放行）' if ok else '发现异常，请查看 visual_review_report.json'}"
            )
            if not ok:
                messagebox.showwarning('视觉自检发现待处理项', json.dumps(res.get('sheets') or res.get('parts') or res, ensure_ascii=False, indent=2)[:800], parent=self.frame)
        except Exception as exc:
            messagebox.showerror('无法执行视觉自检', str(exc), parent=self.frame)

    @staticmethod
    def _machine_pack_choices() -> list[str]:
        from machine_template_packs import list_machine_template_packs

        choices = ['自动/默认']
        for pk in list_machine_template_packs():
            choices.append(f"{pk['pack_id']} · {pk['display_name']}")
        return choices

    def resolve_selected_machine_pack_id(self) -> str | None:
        raw = str(self.machine_pack_var.get() if hasattr(self, 'machine_pack_var') else '').strip()
        if not raw or raw.startswith('自动'):
            return None
        return raw.split('·', 1)[0].strip() or None

    @staticmethod
    def detect_machine_pack_for_text(asm_name: str, part_names: tuple[str, ...] | list[str] = ()) -> dict[str, Any]:
        from machine_template_packs import detect_machine_template_pack

        return detect_machine_template_pack(asm_name=asm_name, part_names=list(part_names))

    def detect_machine_pack_action(self) -> None:
        from tkinter import messagebox

        asm = next((p.name for p in self.target_models if p.suffix.casefold() == '.sldasm'), '')
        part_names = [p.stem for p in self.target_models]
        probe_name = asm or self.five_machine_var.get().strip()
        res = self.detect_machine_pack_for_text(probe_name, part_names)
        pid = res.get('selected_pack_id')
        if pid and hasattr(self, 'machine_pack_combo'):
            target_label = next(
                (v for v in (self.machine_pack_combo['values'] or ()) if str(v).startswith(f'{pid} ·')),
                f'{pid} · {res.get("display_name", pid)}',
            )
            self.machine_pack_var.set(target_label)
            self.draw_status_var.set(f'已匹配机型模板包：{target_label}')
        elif res.get('status') == 'ambiguous':
            self.draw_status_var.set(res.get('note', '多个机型并列命中，请手动确认'))
            messagebox.showwarning('存在多个候选机型', res.get('note', '请从下拉列表手动选择机型模板包'), parent=self.frame)
        else:
            self.draw_status_var.set(res.get('note', '未匹配专用机型，保留默认配置'))

    @staticmethod
    def build_dfm_summary_text(dfm_report: dict[str, Any]) -> str:
        """Build a concise Chinese DFM preflight summary string for UI & logs."""
        parts = int(dfm_report.get('parts_checked') or 0)
        errs = int(dfm_report.get('error_count') or 0)
        warns = int(dfm_report.get('warning_count') or 0)
        head = (
            f"DFM 工艺预检通过：已检 {parts} 件，告警 {warns} 条（待人工放行）"
            if dfm_report.get('passed_preflight')
            else f"DFM 工艺预检拦截：已检 {parts} 件，阻断 {errs} 项 / 告警 {warns} 条"
        )
        items: list[str] = []
        for p in dfm_report.get('parts') or ():
            for f in p.get('findings') or ():
                if len(items) < 6:
                    items.append(f"[{p.get('part_name', '')}] {f.get('message', f.get('code', ''))}")
        return head + ('\n' + '\n'.join(items) if items else '')

    def run_dfm_preflight_on_dir(self, pack_dir: str | Path | None = None) -> dict[str, Any]:
        """Run deterministic sheetmetal DFM preflight on the active or selected laser/delivery directory."""
        from sheetmetal_dfm_preflight import run_laser_pack_dfm_preflight

        target = Path(pack_dir) if pack_dir is not None else (self._draw_out_dir or self._five_manifest_dir)
        if target is None or not target.is_dir():
            raise ValueError('当前无可预检的激光下料或全套交付目录')
        rep = run_laser_pack_dfm_preflight(target, write_report=True)
        self.last_dfm_report = rep
        return rep

    def run_dfm_preflight_action(self) -> None:
        from tkinter import messagebox
        try:
            rep = self.run_dfm_preflight_on_dir()
            summary = self.build_dfm_summary_text(rep)
            ok = bool(rep.get('passed_preflight'))
            if hasattr(self, 'draw_state_badge'):
                self.set_badge_tone(
                    self.draw_state_badge,
                    'DFM 预检通过 · 待放行' if ok else f"DFM 阻断 {rep.get('error_count', 0)} 项",
                    'pass' if ok else 'fail',
                )
            self.draw_status_var.set(summary.splitlines()[0])
            if ok:
                messagebox.showinfo('钣金 DFM 工艺预检', summary, parent=self.frame)
            else:
                messagebox.showwarning('钣金 DFM 工艺预检发现问题', summary, parent=self.frame)
        except Exception as exc:
            messagebox.showerror('无法执行 DFM 预检', str(exc), parent=self.frame)

    def run_revision_diff_on_dirs(
        self,
        old_dir: str | Path,
        new_dir: str | Path | None = None,
        *,
        write_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """Compare old revision delivery snapshot against active or specified new snapshot."""
        from delivery_revision_diff import compare_delivery_revisions

        cur = Path(new_dir) if new_dir is not None else (self._draw_out_dir or self._five_manifest_dir)
        if cur is None:
            raise ValueError('当前无新版交付目录，请先出图或加载交付目录')
        return compare_delivery_revisions(old_dir, cur, write_dir=write_dir)

    def run_revision_diff_action(self) -> None:
        from tkinter import filedialog, messagebox
        cur = self._draw_out_dir or self._five_manifest_dir
        if cur is None or not cur.is_dir():
            messagebox.showwarning('无对比基准', '请先完成出图或加载新版交付目录，再选择旧版目录进行对比。', parent=self.frame)
            return
        old_chosen = filedialog.askdirectory(parent=self.frame, title='选择旧版交付或激光导出目录')
        if not old_chosen:
            return
        try:
            diff_rep = self.run_revision_diff_on_dirs(old_chosen, cur, write_dir=cur)
            impacts = diff_rep.get('impact_summary') or ['两个版次之间未检测到清单或展开尺寸变化。']
            cnt = diff_rep.get('counts') or {}
            msg = (
                f"共检测到 {cnt.get('total_changes', 0)} 处变更（已导出 改版变更清单.md）：\n"
                + '\n'.join(f'• {line}' for line in impacts[:8])
            )
            self.draw_status_var.set(f"改版对比完成：共 {cnt.get('total_changes', 0)} 项差异（待人工放行）")
            if cnt.get('total_changes', 0) > 0:
                self._last_diff_pair = (str(old_chosen), str(cur))
            messagebox.showinfo('改版工程对比结果', msg, parent=self.frame)
        except Exception as exc:
            messagebox.showerror('改版对比失败', str(exc), parent=self.frame)

    def build_delta_rework_action(self) -> None:
        from tkinter import filedialog, messagebox
        from delivery_revision_diff import build_delta_rework_package

        cur = self._draw_out_dir or self._five_manifest_dir
        if cur is None or not cur.is_dir():
            messagebox.showwarning('缺少新版目录', '请先完成出图或加载新版交付目录。', parent=self.frame)
            return
        last_pair = getattr(self, '_last_diff_pair', None)
        old_dir = last_pair[0] if last_pair and last_pair[1] == str(cur) else filedialog.askdirectory(parent=self.frame, title='选择旧版交付/激光目录')
        if not old_dir:
            return
        dest_parent = filedialog.askdirectory(
            parent=self.frame,
            title='选择「仅变更件补下料包」存放父目录',
            initialdir=self.ctx.output_parent or str(cur.parent),
        )
        if not dest_parent:
            return
        ord_txt = self.shop_order_var.get().strip() or cur.name
        rev_txt = self.shop_rev_var.get().strip() or 'R02'
        dest = Path(dest_parent) / f"{ord_txt}-{rev_txt}-仅变更补下料包-{uuid.uuid4().hex[:6]}"
        try:
            rep = build_delta_rework_package(old_dir, cur, dest, order=ord_txt, new_revision=rev_txt)
        except Exception as exc:
            messagebox.showerror('生成补下料包失败', str(exc), parent=self.frame)
            return
        self.draw_status_var.set(
            f"补下料包已生成：新增/重切 DXF {rep['copied_dxf_count']} 份 · 五图 {rep['copied_five_sheet_count']} 份 · 废止件 {rep['obsolete_part_count']} 项"
        )
        if messagebox.askyesno(
            '补下料包已生成',
            f"目录：{rep['destination_dir']}\n新增/重切激光 DXF：{rep['copied_dxf_count']} 份\n更新五张套图：{rep['copied_five_sheet_count']} 份\n废止停切件：{rep['obsolete_part_count']} 项\n\n是否立即打开目录？",
            parent=self.frame,
        ):
            self.ctx.open_in_explorer(rep['destination_dir'])

    def export_outsourcing_dispatch_action(self) -> None:
        from tkinter import filedialog, messagebox
        from outsourcing_dispatch_sheet import generate_outsourcing_dispatch_html

        src = self.shop_source_var.get().strip() or (str(self._draw_out_dir) if self._draw_out_dir else '')
        if not src or not Path(src).is_dir():
            messagebox.showwarning('请选择来源目录', '请先扫描或指定包含出图/激光清单的目录。', parent=self.frame)
            return
        sets_val = 1
        try:
            sets_val = max(1, int(self.sets_qty_var.get().strip() or '1'))
        except ValueError:
            sets_val = 1
        ord_txt = self.shop_order_var.get().strip() or Path(src).name
        rev_txt = self.shop_rev_var.get().strip() or 'R01'
        chosen = filedialog.asksaveasfilename(
            parent=self.frame,
            title='保存外协图文发包单 (HTML)',
            initialdir=src,
            initialfile=f'{ord_txt}-{rev_txt}-外协发包单.html',
            defaultextension='.html',
            filetypes=[('HTML 打印单', '*.html')],
        )
        if not chosen:
            return
        try:
            res = generate_outsourcing_dispatch_html(
                src,
                chosen,
                order=ord_txt,
                revision=rev_txt,
                sets_qty=sets_val,
            )
            self.shop_status_var.set(f"外协发包单已生成（内含 {res['embedded_preview_count']} 张预览图，可直接浏览器打印）：{res['html_path']}")
            if messagebox.askyesno('外协发包单已生成', f"文件：{res['html_path']}\n是否立即在浏览器/资源管理器中打开？", parent=self.frame):
                self.ctx.open_in_explorer(res['html_path'])
        except Exception as exc:
            messagebox.showerror('生成发包单失败', str(exc), parent=self.frame)

    def open_release_signoff_dialog(self) -> None:
        """打开工程师人工复核签认与 SHA-256 文件封存弹窗（委派至 `ui.dialogs.delivery_quality_dialogs`）。"""
        from ui.dialogs.delivery_quality_dialogs import open_release_signoff_dialog

        open_release_signoff_dialog(self)

    def collect_pre_release_gate_status(self) -> dict[str, Any]:
        """汇总当前订单与交付目录的 6 项放行门禁状态（只读，绝不跳过人工放行）。"""
        from outsourcing_dispatch_sheet import verify_release_signoff
        from release_gate_dashboard import evaluate_pre_release_gate

        pkg_dir = self._last_package_dir or self.shop_source_var.get().strip() or (str(self._draw_out_dir) if self._draw_out_dir else '')
        signoff_ver: dict[str, Any] | None = None
        if pkg_dir and Path(pkg_dir).is_dir() and (Path(pkg_dir) / 'release_signoff.json').is_file():
            try:
                signoff_ver = verify_release_signoff(pkg_dir)
            except Exception as exc:
                signoff_ver = {'intact': False, 'error': str(exc)}

        return evaluate_pre_release_gate(
            order_report=getattr(self.ctx, 'last_order_report', None),
            dfm_report=self.last_dfm_report,
            visual_review=self.last_visual_report,
            delivery_manifest=self._draw_manifest if isinstance(self._draw_manifest, dict) else None,
            bom_dirty=bool(getattr(self, '_bom_dirty', False)),
            signoff_verification=signoff_ver,
            machine_pack=self.machine_pack_var.get().strip() if hasattr(self, 'machine_pack_var') else None,
        )

    def open_pre_release_gate_dialog(self, *, settings_file: str | Path | None = None) -> Any:
        """展示一页式红绿灯放行总检面板 + 机型联动历史踩坑防呆清单（委派至 `ui.dialogs.delivery_quality_dialogs`）。"""
        from ui.dialogs.delivery_quality_dialogs import open_pre_release_gate_dialog

        return open_pre_release_gate_dialog(self, settings_file=settings_file)

    def _resolve_active_dxf_for_audit(self) -> Path | None:
        manifest = self._draw_manifest if isinstance(self._draw_manifest, dict) else {}
        if self._active_preview_path is not None:
            cand_dxf = self._active_preview_path.with_suffix('.dxf')
            if cand_dxf.is_file():
                return cand_dxf
        for row in manifest.get('sheets') or ():
            if isinstance(row, dict):
                p_raw = row.get('path') or row.get('latest')
                if p_raw and Path(str(p_raw)).is_file():
                    return Path(str(p_raw))
        base = self._five_manifest_dir or self._draw_out_dir
        if base is not None and base.is_dir():
            found = sorted(base.rglob('*.dxf'))
            if found:
                return found[0]
        return None

    def run_dxf_layout_audit_on_file(
        self,
        dxf_path: str | Path | None = None,
        *,
        write_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """对指定或当前激活的 DXF 图纸执行只读标注/文字碰撞审计与重排试算。"""
        from drawing_smart_layout import audit_dxf_annotation_collisions

        target = Path(dxf_path).expanduser().resolve() if dxf_path is not None else self._resolve_active_dxf_for_audit()
        if target is None or not target.is_file():
            raise ValueError('当前无可用 DXF 图纸，请先出图或手动选择一个 .dxf 文件')
        rep = audit_dxf_annotation_collisions(target, write_dir=write_dir)
        self.last_layout_audit = rep
        self.draw_status_var.set(
            f"DXF 标注碰撞审计（{target.name}）：文字/尺寸 {rep.get('annotation_count', 0)} 个，"
            f"重叠 {rep.get('before_overlaps', 0)} → {rep.get('after_overlaps', 0)}，建议微调 {rep.get('moved_count', 0)} 项（只读，未修改原图）。"
        )
        return rep

    def apply_dxf_layout_reflow_to_copy(
        self,
        dxf_path: str | Path | None = None,
        output_dxf: str | Path | None = None,
    ) -> dict[str, Any]:
        """将无碰撞标注重排偏移写入隔离副本 DXF（原图只读不覆盖），并重开核验碰撞结果。"""
        from datetime import datetime
        from drawing_smart_layout import apply_dxf_annotation_reflow_to_copy

        target = Path(dxf_path).expanduser().resolve() if dxf_path is not None else self._resolve_active_dxf_for_audit()
        if target is None or not target.is_file():
            raise ValueError('当前无可用 DXF 图纸，请先出图或手动选择一个 .dxf 文件')
        if output_dxf is None:
            ts = datetime.now().strftime('%H%M%S')
            dst = target.with_name(f'{target.stem}-reflow-{ts}-{uuid.uuid4().hex[:4]}{target.suffix}')
        else:
            dst = Path(output_dxf).expanduser().resolve()
        write_dir = self._draw_out_dir or self._five_manifest_dir or dst.parent
        rep = apply_dxf_annotation_reflow_to_copy(target, dst, write_report_dir=write_dir)
        preview_note = ''
        preview_png = dst.with_name(f'{dst.stem}_preview.png')
        try:
            from dxf_preview_fast import render_dxf_preview_fast

            render_res = render_dxf_preview_fast(dst, preview_png, use_cache=False)
            if isinstance(render_res, dict) and render_res.get('ok') and preview_png.is_file():
                rep['preview_png'] = str(preview_png)
                if self._show_preview_image(
                    preview_png,
                    f"图纸预览（标注重排副本）：{dst.name} · 重叠 {rep['before_overlaps']} → {rep['reopened_overlaps']}",
                ):
                    preview_note = '，预览画布已刷新为重排副本'
        except Exception:
            preview_note = ''
        self.last_layout_reflow = rep
        self.draw_status_var.set(
            f"已生成标注重排副本 {dst.name}：重开复验重叠 {rep['before_overlaps']} → {rep['reopened_overlaps']}（原图未修改，待人工放行{preview_note}）。"
        )
        return rep

    def run_dxf_layout_audit_action(self) -> None:
        from tkinter import filedialog, messagebox

        target = self._resolve_active_dxf_for_audit()
        if target is None:
            chosen = filedialog.askopenfilename(parent=self.frame, title='选择待审计的 DXF 图纸', filetypes=[('DXF 图纸', '*.dxf')])
            if not chosen:
                return
            target = Path(chosen)
        try:
            write_dir = self._draw_out_dir or self._five_manifest_dir or target.parent
            rep = self.run_dxf_layout_audit_on_file(target, write_dir=write_dir)
            msg = (
                f"文件：{target.name}\n"
                f"检测到文字/尺寸标注：{rep.get('annotation_count', 0)} 项\n"
                f"标注重叠：{rep.get('before_overlaps', 0)} → 重排后 {rep.get('after_overlaps', 0)}\n"
                f"禁区碰撞：{rep.get('before_keepout_hits', 0)} → 重排后 {rep.get('after_keepout_hits', 0)}\n"
                f"建议移动标注数：{rep.get('moved_count', 0)} 项\n"
                f"结果状态：{'通过版面审计' if rep.get('passed_layout') else '存在待人工调整重叠'}（只读审计，原图未改，未批准投产）"
            )
            if rep.get('passed_layout'):
                messagebox.showinfo('DXF 标注碰撞审计结果', msg, parent=self.frame)
            else:
                messagebox.showwarning('DXF 标注碰撞审计提醒', msg, parent=self.frame)
            if rep.get('moved_count', 0) > 0 and rep.get('before_overlaps', 0) > rep.get('after_overlaps', 0):
                if messagebox.askyesno(
                    '生成无碰撞重排副本 DXF',
                    f"检测到可通过重排将重叠从 {rep['before_overlaps']} 降至 {rep['after_overlaps']}。\n是否生成隔离重排副本 DXF（原图严格只读不变）？",
                    parent=self.frame,
                ):
                    reflow_rep = self.apply_dxf_layout_reflow_to_copy(target)
                    messagebox.showinfo(
                        '重排副本已生成（只读隔离）',
                        f"副本文件：{reflow_rep['output_dxf']}\n"
                        f"实际平移标注：{reflow_rep['applied_count']} 项\n"
                        f"重开复验重叠：{reflow_rep['before_overlaps']} → {reflow_rep['reopened_overlaps']}",
                        parent=self.frame,
                    )
        except Exception as exc:
            messagebox.showerror('标注碰撞审计失败', str(exc), parent=self.frame)

    def _close_bom_inline_editor(self) -> None:
        ed = getattr(self, '_bom_inline_editor', None)
        self._bom_inline_editor = None
        if ed is not None:
            try:
                if ed.winfo_exists():
                    ed.destroy()
            except Exception:
                pass

    def _sync_bom_undo_button(self) -> None:
        if hasattr(self, 'undo_bom_btn'):
            self.undo_bom_btn.configure(state='normal' if getattr(self, '_bom_undo_stack', None) else 'disabled')

    def _render_bom_rows(self) -> None:
        self._close_bom_inline_editor()
        self.bom_tree.delete(*self.bom_tree.get_children())
        for idx, row in enumerate(self._editable_bom):
            self.bom_tree.insert(
                '',
                'end',
                iid=str(idx),
                values=(
                    row.get('no', idx + 1),
                    row.get('name', ''),
                    row.get('spec', ''),
                    row.get('qty', 1),
                    row.get('remark', '加工件'),
                ),
            )
        self.apply_tree_stripes(self.bom_tree)
        has_rows = len(self._editable_bom) > 0
        self.quick_reexport_btn.configure(state='normal' if has_rows else 'disabled')
        self._sync_bom_undo_button()
        if not has_rows:
            self.apply_bom_row_btn.configure(state='disabled')
            if hasattr(self, 'del_bom_row_btn'):
                self.del_bom_row_btn.configure(state='disabled')
            self.bom_name_var.set('')
            self.bom_spec_var.set('')
            self.bom_qty_var.set('')
            self.bom_remark_var.set('外购件')

    def _on_bom_tree_double_click(self, event: Any) -> None:
        iid = self.bom_tree.identify_row(event.y)
        col_id = self.bom_tree.identify_column(event.x)
        col_map = {'#2': 'name', '#3': 'spec', '#4': 'qty', '#5': 'remark'}
        col_key = col_map.get(str(col_id))
        if not iid or not col_key:
            return
        try:
            self.begin_inline_bom_edit(int(iid), col_key)
        except ValueError:
            pass

    def begin_inline_bom_edit(self, row_index: int, col_key: str) -> Any:
        """在 BOM 表格单元格内直接弹出可编辑控件（支持 Enter 提交 / Tab 跳格 / Esc 取消）。"""
        from tkinter import messagebox
        editable_cols = ('name', 'spec', 'qty', 'remark')
        if col_key not in editable_cols:
            return None
        if not (0 <= row_index < len(self._editable_bom)):
            return None
        self._close_bom_inline_editor()
        iid = str(row_index)
        bbox = self.bom_tree.bbox(iid, col_key)
        if not bbox:
            self.bom_tree.see(iid)
            self.bom_tree.update_idletasks()
            bbox = self.bom_tree.bbox(iid, col_key)
        if not bbox:
            return None
        x, y, w, h = bbox
        tk, ttk = self.tk, self.ttk
        cur_val = str(self._editable_bom[row_index].get(col_key, '') or '')
        var = tk.StringVar(value=cur_val)
        if col_key == 'remark':
            editor = ttk.Combobox(self.bom_tree, textvariable=var, values=('外购件', '加工件'), state='readonly')
        else:
            editor = ttk.Entry(self.bom_tree, textvariable=var)
        editor.place(x=x, y=y, width=max(w, 42), height=max(h, 22))
        editor._inline_var = var
        editor._inline_row = row_index
        editor._inline_col = col_key
        self._bom_inline_editor = editor
        done_flag = {'done': False}

        def _commit_value() -> bool:
            if done_flag['done']:
                return False
            done_flag['done'] = True
            new_val = var.get()
            self._close_bom_inline_editor()
            try:
                self.apply_bom_row_edit_by_index(row_index, **{col_key: new_val})
                self.draw_status_var.set(f'已在表格内更新 BOM 第 {row_index + 1} 行，支持 Ctrl+Z 撤销。')
                return True
            except Exception as exc:
                messagebox.showwarning('BOM 修改无效', str(exc), parent=self.frame)
                return False

        def commit(_evt: Any = None) -> str:
            _commit_value()
            return 'break'

        def commit_and_tab(_evt: Any = None) -> Any:
            if not _commit_value():
                return 'break'
            col_pos = editable_cols.index(col_key)
            if col_pos + 1 < len(editable_cols):
                next_row, next_col = row_index, editable_cols[col_pos + 1]
            elif row_index + 1 < len(self._editable_bom):
                next_row, next_col = row_index + 1, editable_cols[0]
            else:
                return 'break'
            self.begin_inline_bom_edit(next_row, next_col)
            return 'break'

        def cancel(_evt: Any = None) -> str:
            if not done_flag['done']:
                done_flag['done'] = True
                self._close_bom_inline_editor()
            return 'break'

        editor.bind('<Return>', commit)
        editor.bind('<KP_Enter>', commit)
        editor.bind('<Tab>', commit_and_tab)
        editor.bind('<Escape>', cancel)
        editor.bind('<FocusOut>', commit)
        if col_key == 'remark':
            editor.bind('<<ComboboxSelected>>', commit)
        editor._commit_inline = commit
        editor._tab_inline = commit_and_tab
        editor._cancel_inline = cancel
        editor.focus_set()
        if hasattr(editor, 'selection_range') and col_key != 'remark':
            editor.selection_range(0, 'end')
        return editor

    def undo_bom_edit(self) -> bool:
        """撤销最近一次 BOM 编辑快照（Ctrl+Z）。"""
        import copy
        if not getattr(self, '_bom_undo_stack', None):
            return False
        self._close_bom_inline_editor()
        prev = self._bom_undo_stack.pop()
        self._editable_bom = copy.deepcopy(prev)
        self._render_bom_rows()
        still_dirty = bool(self._bom_undo_stack or getattr(self, '_pending_bom_additions', ()))
        self._mark_bom_dirty(still_dirty, '● BOM 仍含未写入图纸修改' if still_dirty else '')
        if self._editable_bom and self.bom_tree.get_children():
            first_b = self.bom_tree.get_children()[0]
            self.bom_tree.selection_set(first_b)
            self.bom_tree.focus(first_b)
            self._on_bom_tree_select()
        self.draw_status_var.set(f'已撤销最近一次 BOM 修改（剩余可撤销 {len(self._bom_undo_stack)} 步）。')
        return True

    def _on_bom_tree_select(self, _event: Any = None) -> None:
        sel = self.bom_tree.selection()
        if not sel:
            self.apply_bom_row_btn.configure(state='disabled')
            if hasattr(self, 'del_bom_row_btn'):
                self.del_bom_row_btn.configure(state='disabled')
            return
        try:
            idx = int(sel[0])
        except ValueError:
            self.apply_bom_row_btn.configure(state='disabled')
            if hasattr(self, 'del_bom_row_btn'):
                self.del_bom_row_btn.configure(state='disabled')
            return
        if not (0 <= idx < len(self._editable_bom)):
            self.apply_bom_row_btn.configure(state='disabled')
            if hasattr(self, 'del_bom_row_btn'):
                self.del_bom_row_btn.configure(state='disabled')
            return
        row = self._editable_bom[idx]
        self.bom_name_var.set(str(row.get('name', '')))
        self.bom_spec_var.set(str(row.get('spec', '')))
        self.bom_qty_var.set(str(row.get('qty', 1)))
        self.bom_remark_var.set(str(row.get('remark', '加工件')))
        self.apply_bom_row_btn.configure(state='normal')
        if hasattr(self, 'del_bom_row_btn'):
            self.del_bom_row_btn.configure(state='normal')

    def load_five_sheets_manifest(
        self,
        manifest: dict[str, Any],
        out_dir: str | Path | None = None,
        *,
        preserve_pending_additions: bool = True,
    ) -> None:
        import copy
        self._draw_manifest = manifest
        self._draw_kind = 'five_sheets'
        if out_dir is not None:
            resolved = Path(out_dir).expanduser().resolve()
            self._draw_out_dir = resolved
            self._five_manifest_dir = resolved
            if hasattr(self.ctx, 'record_recent_item'):
                self.ctx.record_recent_item('delivery_pack', resolved)
        elif manifest.get('sheets'):
            first_path = str(manifest['sheets'][0].get('path') or '')
            if first_path:
                resolved = Path(first_path).expanduser().resolve().parent
                self._draw_out_dir = resolved
                self._five_manifest_dir = resolved
        self.open_draw_btn.configure(state='normal' if self._draw_out_dir else 'disabled')
        self._render_five_sheet_rows(manifest)
        sheets_cnt = len(manifest.get('sheets') or ())
        if 'inspect' in self._delivery_tab_buttons:
            self._delivery_tab_buttons['inspect'].configure(
                text=f'② 五图核验与 BOM 编辑 ({sheets_cnt})' if sheets_cnt else '② 五图核验与 BOM 编辑'
            )
        if self._draw_kind == 'five_sheets':
            self._sync_stepper_from_manifest(manifest)
        self._bom_undo_stack.clear()
        self._editable_bom = [dict(r) for r in copy.deepcopy(manifest.get('bom') or []) if isinstance(r, dict)]
        pending = list(getattr(self, '_pending_bom_additions', ()) or ())
        merged_count = 0
        if preserve_pending_additions and pending:
            seen = {
                (str(r.get('name') or '').strip(), str(r.get('spec') or '').strip(), str(r.get('remark') or '').strip())
                for r in self._editable_bom
            }
            for p_row in pending:
                key = (str(p_row.get('name') or '').strip(), str(p_row.get('spec') or '').strip(), str(p_row.get('remark') or '').strip())
                if key in seen:
                    continue
                seen.add(key)
                self._editable_bom.append(dict(p_row))
                merged_count += 1
        for seq_no, r in enumerate(self._editable_bom, start=1):
            r['no'] = seq_no
        self._render_bom_rows()
        if merged_count > 0:
            self._mark_bom_dirty(True, f'● 已保留 {merged_count} 行选型外购件（建议重出五图写入图纸）')
        else:
            self._mark_bom_dirty(False)
        if self._editable_bom and self.bom_tree.get_children():
            first_b = self.bom_tree.get_children()[0]
            self.bom_tree.selection_set(first_b)
            self.bom_tree.focus(first_b)
            self._on_bom_tree_select()
        self._select_first_draw_row_for_preview()

    def apply_bom_row_edit_by_index(
        self,
        index: int,
        *,
        name: str | None = None,
        spec: str | None = None,
        qty: int | str | None = None,
        remark: str | None = None,
    ) -> dict[str, Any]:
        import copy
        if not (0 <= index < len(self._editable_bom)):
            raise IndexError(f'BOM 行号越界：{index}')
        row = dict(self._editable_bom[index])
        if name is not None:
            clean_name = name.strip()
            if not clean_name:
                raise ValueError('零件名称不能为空')
            row['name'] = clean_name
        if spec is not None:
            clean_spec = spec.strip()
            if not clean_spec:
                raise ValueError('规格不能为空')
            row['spec'] = clean_spec
        if qty is not None:
            q_val = int(str(qty).strip())
            if q_val < 1:
                raise ValueError('数量必须为正整数')
            row['qty'] = q_val
        if remark is not None:
            clean_rem = remark.strip()
            if '现货' in clean_rem or clean_rem not in {'外购件', '加工件'}:
                raise ValueError('备注仅允许「外购件」或「加工件」')
            row['remark'] = clean_rem
        if row != self._editable_bom[index]:
            self._bom_undo_stack.append(copy.deepcopy(self._editable_bom))
            if len(self._bom_undo_stack) > 30:
                self._bom_undo_stack = self._bom_undo_stack[-30:]
        self._editable_bom[index] = row
        self._render_bom_rows()
        self._mark_bom_dirty(True, '● BOM 已修改（尚未重出五图 · 导出 Excel 已自动生效）')
        iid = str(index)
        if iid in self.bom_tree.get_children():
            self.bom_tree.selection_set(iid)
            self.bom_tree.focus(iid)
            self._on_bom_tree_select()
        return row

    def add_bom_row_data(
        self,
        *,
        name: str,
        spec: str,
        qty: int | str = 1,
        remark: str = '外购件',
    ) -> dict[str, Any]:
        import copy
        clean_name = str(name or '').strip()
        clean_spec = str(spec or '').strip()
        if not clean_name:
            raise ValueError('零件名称不能为空')
        if not clean_spec:
            raise ValueError('规格不能为空')
        q_val = int(str(qty or '1').strip())
        if q_val < 1:
            raise ValueError('数量必须为正整数')
        clean_rem = str(remark or '外购件').strip() or '外购件'
        if '现货' in clean_rem or clean_rem not in {'外购件', '加工件'}:
            raise ValueError('备注仅允许「外购件」或「加工件」')
        self._bom_undo_stack.append(copy.deepcopy(self._editable_bom))
        if len(self._bom_undo_stack) > 30:
            self._bom_undo_stack = self._bom_undo_stack[-30:]
        new_row = {
            'no': len(self._editable_bom) + 1,
            'name': clean_name,
            'spec': clean_spec,
            'qty': q_val,
            'remark': clean_rem,
        }
        self._editable_bom.append(new_row)
        self._pending_bom_additions.append({
            'name': clean_name,
            'spec': clean_spec,
            'qty': q_val,
            'remark': clean_rem,
        })
        self._render_bom_rows()
        self._mark_bom_dirty(True, '● BOM 已新增明细行（尚未重出五图 · 导出 Excel 已自动包含）')
        iid = str(len(self._editable_bom) - 1)
        if iid in self.bom_tree.get_children():
            self.bom_tree.selection_set(iid)
            self.bom_tree.focus(iid)
            self._on_bom_tree_select()
        return new_row

    def delete_bom_row_by_index(self, index: int) -> dict[str, Any]:
        import copy
        if not (0 <= index < len(self._editable_bom)):
            raise IndexError(f'BOM 行号越界：{index}')
        self._bom_undo_stack.append(copy.deepcopy(self._editable_bom))
        if len(self._bom_undo_stack) > 30:
            self._bom_undo_stack = self._bom_undo_stack[-30:]
        removed = self._editable_bom.pop(index)
        rem_key = (str(removed.get('name') or '').strip(), str(removed.get('spec') or '').strip(), str(removed.get('remark') or '').strip())
        self._pending_bom_additions = [
            p for p in self._pending_bom_additions
            if (str(p.get('name') or '').strip(), str(p.get('spec') or '').strip(), str(p.get('remark') or '').strip()) != rem_key
        ]
        for seq_no, r in enumerate(self._editable_bom, start=1):
            r['no'] = seq_no
        self._render_bom_rows()
        self._mark_bom_dirty(True, '● BOM 已删除行（尚未重出五图 · 支持 Ctrl+Z 撤销）')
        if self._editable_bom and self.bom_tree.get_children():
            nxt = str(min(index, len(self._editable_bom) - 1))
            self.bom_tree.selection_set(nxt)
            self.bom_tree.focus(nxt)
            self._on_bom_tree_select()
        return removed

    def add_bom_row_from_ui(self) -> None:
        from tkinter import messagebox
        try:
            row = self.add_bom_row_data(
                name=self.bom_name_var.get(),
                spec=self.bom_spec_var.get(),
                qty=self.bom_qty_var.get() or '1',
                remark=self.bom_remark_var.get(),
            )
            self.draw_status_var.set(f"已新增 BOM 行「{row['name']}」({row['spec']})，点击「应用 BOM 修改并重出五图」即可更新图纸。")
        except Exception as exc:
            messagebox.showwarning('无法新增 BOM 行', str(exc), parent=self.frame)

    def delete_selected_bom_row(self) -> None:
        from tkinter import messagebox
        sel = self.bom_tree.selection()
        if not sel:
            messagebox.showinfo('请选择 BOM 行', '请先在 BOM 表中选中要删除的一行。', parent=self.frame)
            return
        try:
            idx = int(sel[0])
            removed = self.delete_bom_row_by_index(idx)
            self.draw_status_var.set(f"已删除 BOM 第 {idx + 1} 行「{removed.get('name', '')}」，支持 Ctrl+Z 撤销。")
        except Exception as exc:
            messagebox.showwarning('无法删除 BOM 行', str(exc), parent=self.frame)

    def apply_bom_row_edit(self) -> None:
        from tkinter import messagebox
        sel = self.bom_tree.selection()
        if not sel:
            messagebox.showinfo('请选择 BOM 行', '请先在右侧 BOM 表中选中一行再修改。', parent=self.frame)
            return
        try:
            idx = int(sel[0])
            self.apply_bom_row_edit_by_index(
                idx,
                name=self.bom_name_var.get(),
                spec=self.bom_spec_var.get(),
                qty=self.bom_qty_var.get(),
                remark=self.bom_remark_var.get(),
            )
            self.draw_status_var.set(f'已暂存 BOM 第 {idx + 1} 行修改，点击「应用 BOM 修改并重出五图」即可生成新版 DXF。')
        except Exception as exc:
            messagebox.showwarning('BOM 修改无效', str(exc), parent=self.frame)

    def reexport_five_sheets_sync(
        self,
        out_dir: str | Path | None = None,
        *,
        render_preview: bool = True,
    ) -> dict[str, Any]:
        """Pure sync offline re-export from current edited BOM without calling SolidWorks."""
        import copy
        from datetime import datetime
        from five_sheet_drawing import generate_five_sheets

        manifest = self._draw_manifest
        if not isinstance(manifest, dict) or (manifest.get('kind') != 'company_five_sheets' and 'sheets' not in manifest):
            raise ValueError('当前未加载五张套图清单，请先生成五张套图。')
        if not self._editable_bom:
            raise ValueError('当前 BOM 为空，无法重出五张套图。')

        if out_dir is not None:
            target = Path(out_dir).expanduser().resolve()
        else:
            base_dir = self._five_manifest_dir or self._draw_out_dir or Path(self._suggest_drawing_output()).resolve()
            ts = datetime.now().strftime('%H%M%S')
            target = base_dir.parent / f'{base_dir.name}-reexport-{ts}-{uuid.uuid4().hex[:4]}'

        src_info = manifest.get('source') or {}
        src_asm = Path(str(src_info.get('path') or '')) if src_info.get('path') else None
        tpl_info = manifest.get('template_sources') or {}
        tpl_dir = Path(str(tpl_info.get('template_dir') or '')) if tpl_info.get('template_dir') else None

        override: dict[str, Any] = {'bom': copy.deepcopy(self._editable_bom)}
        for key in ('overall_dims', 'redbox', 'xialiao'):
            if isinstance(manifest.get(key), dict):
                override[key] = copy.deepcopy(manifest[key])

        bj_info = manifest.get('banjin') or {}
        thickness = bj_info.get('thickness_mm')
        order = self.shop_order_var.get().strip() or str(manifest.get('order') or '')
        rev = self.shop_rev_var.get().strip() or str(manifest.get('revision') or '')

        base_src_dir = self._five_manifest_dir or self._draw_out_dir
        laser_src: Any = None
        bj_live = manifest.get('banjin_live_info')
        if isinstance(bj_live, dict) and bj_live.get('laser_manifest_path') and Path(str(bj_live['laser_manifest_path'])).is_file():
            laser_src = Path(str(bj_live['laser_manifest_path']))
        elif base_src_dir is not None and (base_src_dir / '_live_laser' / 'laser_export_manifest.json').is_file():
            laser_src = base_src_dir / '_live_laser' / 'laser_export_manifest.json'
        elif isinstance(self._laser_manifest, dict) and self._laser_manifest.get('sheet_parts'):
            laser_src = self._laser_manifest

        res = generate_five_sheets(
            target,
            asm_path=src_asm if (src_asm is not None and src_asm.is_file()) else None,
            template_dir=tpl_dir if (tpl_dir is not None and tpl_dir.is_dir()) else None,
            machine_name=manifest.get('machine_name'),
            product_title=manifest.get('product_title'),
            title_block_name=manifest.get('title_block_name'),
            thickness_mm=thickness,
            order=order,
            revision=rev,
            config_override=override,
            offline=True,
            render_preview=render_preview,
            laser_manifest=laser_src,
        )
        self._pending_bom_additions.clear()
        self._mark_bom_dirty(False)
        return res

    def load_existing_pack_dir(self, pack_dir: str | Path) -> dict[str, Any]:
        """加载已有出图或全套交付目录到当前工作台（预览、BOM 编辑器与车间打包清单）。"""
        p = Path(pack_dir).expanduser().resolve(strict=True)
        if not p.is_dir():
            raise ValueError(f'目录不存在：{pack_dir}')

        full_m = p / 'full_delivery_manifest.json'
        if full_m.is_file():
            if hasattr(self.ctx, 'record_recent_item'):
                self.ctx.record_recent_item('delivery_pack', p)
            full_data = json.loads(full_m.read_text(encoding='utf-8-sig'))
            stages = full_data.get('stages') or {}
            lm_str = str(((stages.get('laser_export') or {}).get('manifest_path')) or '')
            if lm_str and Path(lm_str).is_file():
                try:
                    self._laser_manifest = json.loads(Path(lm_str).read_text(encoding='utf-8-sig'))
                except Exception:
                    self._laser_manifest = None
            fm_str = str(((stages.get('five_sheets') or {}).get('manifest_path')) or '')
            fm_path = Path(fm_str) if fm_str else (p / '02_公司五张套图' / 'five_sheets_manifest.json')
            if fm_path.is_file():
                fm_data = json.loads(fm_path.read_text(encoding='utf-8-sig'))
                bk = (stages.get('five_sheets') or {}).get('pdf_booklet')
                if isinstance(fm_data, dict) and not fm_data.get('pdf_booklet') and isinstance(bk, dict):
                    fm_data['pdf_booklet'] = bk
                self.load_five_sheets_manifest(fm_data, fm_path.parent)
            self._draw_out_dir = p
            self.open_draw_btn.configure(state='normal')
            pkg_dir = str(((stages.get('workshop_package') or {}).get('report_directory')) or '')
            if pkg_dir and Path(pkg_dir).is_dir():
                self._last_package_dir = pkg_dir
                self.open_pkg_btn.configure(state='normal')
            if full_data.get('order'):
                self.shop_order_var.set(str(full_data['order']))
            if full_data.get('revision'):
                self.shop_rev_var.set(str(full_data['revision']))
            self.shop_source_var.set(str(p))
            self.scan_shop_inputs(silent=True)
            self._sync_stepper_from_manifest(full_data)
            vis_ok = bool(full_data.get('passed_deterministic'))
            self.draw_status_var.set(
                f"已加载全套交付目录（{'自检通过' if vis_ok else '待复核'} · 订单 {full_data.get('order', '')} {full_data.get('revision', '')}）：{p}"
            )
            return full_data

        five_m = p / 'five_sheets_manifest.json'
        if five_m.is_file():
            data = json.loads(five_m.read_text(encoding='utf-8-sig'))
            bj_live = data.get('banjin_live_info')
            if isinstance(bj_live, dict) and bj_live.get('laser_manifest_path'):
                lm_p = Path(str(bj_live['laser_manifest_path']))
                if lm_p.is_file():
                    try:
                        self._laser_manifest = json.loads(lm_p.read_text(encoding='utf-8-sig'))
                    except Exception:
                        pass
            self.load_five_sheets_manifest(data, p)
            if data.get('order'):
                self.shop_order_var.set(str(data['order']))
            if data.get('revision'):
                self.shop_rev_var.set(str(data['revision']))
            self.shop_source_var.set(str(p))
            self.scan_shop_inputs(silent=True)
            self.draw_status_var.set(f"已加载五张套图目录（{data.get('machine_name', '')}）：{p}")
            return data

        laser_m = p / 'laser_export_manifest.json'
        if laser_m.is_file():
            data = json.loads(laser_m.read_text(encoding='utf-8-sig'))
            self._draw_manifest = data
            self._laser_manifest = data
            self._draw_out_dir = p
            self._draw_kind = 'laser_export'
            self.open_draw_btn.configure(state='normal')
            self._bom_undo_stack.clear()
            self._editable_bom = [
                {'no': i, **dict(r)}
                for i, r in enumerate(getattr(self, '_pending_bom_additions', ()) or (), start=1)
            ]
            self._render_bom_rows()
            self._mark_bom_dirty(bool(self._editable_bom), '● BOM 含选型新增行' if self._editable_bom else '')
            self._render_laser_export_rows(data)
            self._select_first_draw_row_for_preview()
            self.shop_source_var.set(str(p))
            self.scan_shop_inputs(silent=True)
            self._sync_stepper_from_manifest(data)
            self.draw_status_var.set(f"已加载整机激光导出目录（{len(data.get('sheet_parts') or ())} 种钣金）：{p}")
            return data

        batch_m = p / 'batch_drawing_manifest.json'
        if batch_m.is_file():
            data = json.loads(batch_m.read_text(encoding='utf-8-sig'))
            self._draw_manifest = data
            self._draw_out_dir = p
            self._draw_kind = 'sw_native'
            self.open_draw_btn.configure(state='normal')
            self._bom_undo_stack.clear()
            self._editable_bom = [
                {'no': i, **dict(r)}
                for i, r in enumerate(getattr(self, '_pending_bom_additions', ()) or (), start=1)
            ]
            self._render_bom_rows()
            self._mark_bom_dirty(bool(self._editable_bom), '● BOM 含选型新增行' if self._editable_bom else '')
            self._render_draw_rows(data.get('items') or [], finished=True)
            self._select_first_draw_row_for_preview()
            self.shop_source_var.set(str(p))
            self.scan_shop_inputs(silent=True)
            self.draw_status_var.set(f"已加载批量工程图目录：{p}")
            return data

        raise ValueError(f'目录内未找到可识别的出图或交付清单：{p}')

    def choose_and_load_existing_pack(self) -> None:
        from tkinter import filedialog, messagebox
        if self.is_busy():
            return
        init_dir = str(self._draw_out_dir or self.ctx.last_drawing_output_dir or self.ctx.output_parent or Path.home())
        chosen = filedialog.askdirectory(parent=self.frame, title='选择已有出图或全套交付输出目录', initialdir=init_dir)
        if not chosen:
            return
        try:
            self.load_existing_pack_dir(chosen)
        except Exception as exc:
            messagebox.showerror('无法加载输出目录', str(exc), parent=self.frame)

    def build_resume_command(self, pack_dir: str | Path) -> tuple[str, list[str], dict[str, Any]]:
        """解析断点目录并构建安全的 CLI 续跑命令（仅续跑未完成/失败部分，保留已校验输出）。"""
        p = Path(pack_dir).expanduser().resolve(strict=True)
        if not p.is_dir():
            raise ValueError(f'续跑目录不存在：{pack_dir}')
        ckpt_path = p / 'job_checkpoint.json'
        if not ckpt_path.is_file() and (p / '01_整机激光下料' / 'job_checkpoint.json').is_file() and (p / 'full_delivery_progress.json').is_file():
            ckpt_path = p / 'job_checkpoint.json'
        if not ckpt_path.is_file():
            raise ValueError(f'目录下未找到可续跑的断点清单 job_checkpoint.json：{p}')
        ckpt = json.loads(ckpt_path.read_text(encoding='utf-8-sig'))
        kind = str(ckpt.get('kind') or '')
        meta = ckpt.get('metadata') if isinstance(ckpt.get('metadata'), dict) else {}
        sets_val = str(meta.get('sets_qty') or self.sets_qty_var.get().strip() or '1')
        order_val = str(meta.get('order') or self.shop_order_var.get().strip() or 'ORD-AUTO')
        rev_val = str(meta.get('revision') or self.shop_rev_var.get().strip() or 'R01')
        asm_str = str(meta.get('asm_path') or '').strip()
        if not asm_str:
            asm_cand = next((m for m in self.target_models if m.suffix.casefold() == '.sldasm'), None)
            asm_str = str(asm_cand) if asm_cand else ''

        if kind == 'full_delivery_pipeline':
            cmd = [
                sys.executable, '-X', 'utf8', str(self.ctx.root / 'work/project.py'), 'full-delivery',
                '--out', str(p), '--resume', '--sets', sets_val, '--order', order_val, '--revision', rev_val,
            ]
            if asm_str and Path(asm_str).is_file():
                cmd.extend(['--asm', asm_str])
            if bool(meta.get('offline', not asm_str)) or not asm_str or not Path(asm_str).is_file():
                cmd.append('--offline')
            elif self.ctx.sw_exe:
                cmd.extend(['--sw-exe', str(self.ctx.sw_exe)])
            tpl = str(meta.get('template_dir') or self.five_template_dir_var.get().strip() or '').strip()
            if tpl and Path(tpl).is_dir():
                cmd.extend(['--template-dir', tpl])
            m_name = str(meta.get('machine_name') or self.five_machine_var.get().strip() or '').strip()
            if m_name:
                cmd.extend(['--machine-name', m_name])
            thk = meta.get('thickness_mm')
            if thk is not None and str(thk).strip():
                cmd.extend(['--thickness', str(thk)])
            if self.reuse_sw_var.get():
                cmd.append('--reuse-existing')
            if self.include_cost_sheet_var.get():
                cmd.append('--include-cost-sheet')
            return 'full_delivery', cmd, ckpt

        if kind == 'assembly_laser_export':
            cmd = [
                sys.executable, '-X', 'utf8', str(self.ctx.root / 'work/project.py'), 'export-laser-dxf',
                '--out', str(p), '--resume', '--retry-failed-only', '--sets', sets_val,
            ]
            if order_val:
                cmd.extend(['--order', order_val])
            if rev_val:
                cmd.extend(['--revision', rev_val])
            if asm_str and Path(asm_str).is_file():
                cmd.extend(['--asm', asm_str])
            if self.ctx.sw_exe:
                cmd.extend(['--sw-exe', str(self.ctx.sw_exe)])
            if self.reuse_sw_var.get():
                cmd.append('--reuse-existing')
            return 'laser_export', cmd, ckpt

        raise ValueError(f'暂不支持该断点任务类型续跑：{kind}')

    def resume_existing_job_dir(self) -> None:
        from tkinter import filedialog, messagebox
        if self.is_busy():
            messagebox.showinfo('正在处理', '请等待当前任务完成。', parent=self.frame)
            return
        init_dir = str(self._draw_out_dir or self.ctx.last_drawing_output_dir or self.ctx.output_parent or Path.home())
        chosen = filedialog.askdirectory(parent=self.frame, title='选择要断点续跑的输出目录（含 job_checkpoint.json）', initialdir=init_dir)
        if not chosen:
            return
        try:
            kind, cmd, ckpt = self.build_resume_command(chosen)
        except Exception as exc:
            messagebox.showerror('无法断点续跑', str(exc), parent=self.frame)
            return
        if '--offline' not in cmd and '--sw-exe' not in cmd:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()
            cmd.extend(['--sw-exe', str(sw_exe)])

        target = Path(chosen).expanduser().resolve()
        meta = ckpt.get('metadata') if isinstance(ckpt.get('metadata'), dict) else {}
        asm_str = str(meta.get('asm_path') or '').strip()
        models_root = Path(asm_str).parent.resolve() if asm_str and Path(asm_str).is_file() else target.parent
        launch_dir = self.ctx.root / 'runtime/drawing-launches'
        launch_dir.mkdir(parents=True, exist_ok=True)
        log_path = launch_dir / f'{uuid.uuid4().hex}.resume.log'
        need_cad = '--offline' not in cmd
        if need_cad and not self._try_acquire_cad_lock(f'断点续跑（{kind}）'):
            return
        try:
            proc = self._spawn_worker_process(cmd, log_path)
        except OSError as exc:
            self._release_cad_lock()
            messagebox.showerror('无法启动断点续跑', str(exc), parent=self.frame)
            return
        self._launch_drawing_monitor(target, log_path, models_root, proc, kind=kind)
        self.draw_status_var.set(f'正在从断点续跑（跳过已校验完成项）… 目录：{target}')

    def run_full_delivery_sync(
        self,
        out_dir: str | Path,
        *,
        offline: bool = False,
        offline_laser_fixture: Any = None,
    ) -> dict[str, Any]:
        """Pure sync full-delivery orchestration matching current UI state."""
        from full_delivery_pipeline import run_full_delivery_pipeline

        asm = next((p for p in self.target_models if p.suffix.casefold() == '.sldasm'), None)
        thick_raw = self.five_thickness_var.get().strip()
        thick_val = float(thick_raw) if thick_raw else None
        sets_val = int(self.sets_qty_var.get().strip() or '1')
        res = run_full_delivery_pipeline(
            out_dir,
            asm_path=asm,
            sw_exe=self.ctx.sw_exe or None,
            template_dir=self.five_template_dir_var.get().strip() or None,
            machine_name=self.five_machine_var.get().strip() or None,
            thickness_mm=thick_val,
            order=self.shop_order_var.get().strip() or 'ORD-AUTO',
            revision=self.shop_rev_var.get().strip() or 'R01',
            sets_qty=sets_val,
            offline=offline or (asm is None),
            offline_laser_fixture=offline_laser_fixture,
            reuse_existing=bool(self.reuse_sw_var.get()),
            render_preview=True,
            machine_pack=self.resolve_selected_machine_pack_id(),
            include_cost_sheet=bool(self.include_cost_sheet_var.get()),
            include_bar_cutting_sheet=bool(self.include_bar_cutting_var.get()),
        )
        self.load_existing_pack_dir(res['out_dir'])
        return res

    def start_full_delivery(self) -> None:
        from tkinter import filedialog, messagebox
        from five_sheet_drawing import resolve_template_bundle

        if self.is_busy():
            messagebox.showinfo('正在处理', '请等待当前任务完成。', parent=self.frame)
            return
        offline = self.five_read_mode_var.get() == '离线按模板配置'
        asm = next((m for m in self.target_models if m.suffix.casefold() == '.sldasm'), None)
        if not offline and asm is None:
            messagebox.showwarning('请选择总装模型', 'SolidWorks 实机全套交付需先选择一个总装 .SLDASM 文件（或切换为“离线按模板配置”）。', parent=self.frame)
            return
        tpl_dir = self.five_template_dir_var.get().strip() or None
        try:
            resolve_template_bundle(tpl_dir)
        except Exception as exc:
            messagebox.showerror('请检查 Chutu 模板目录', str(exc), parent=self.frame)
            return
        sw_exe = self.ctx.sw_exe
        if not offline and not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()
        try:
            sets_val = int(self.sets_qty_var.get().strip() or '1')
            if sets_val < 1:
                raise ValueError()
        except ValueError:
            messagebox.showwarning('套数无效', '生产套数必须是 >= 1 的整数。', parent=self.frame)
            return

        out_dir = Path(self._suggest_drawing_output() + '-full').expanduser().resolve()
        if out_dir.exists():
            out_dir = out_dir.parent / f'{out_dir.name}-{uuid.uuid4().hex[:6]}'
        launch_dir = self.ctx.root / 'runtime/drawing-launches'
        launch_dir.mkdir(parents=True, exist_ok=True)
        log_path = launch_dir / f'{uuid.uuid4().hex}.full-delivery.log'
        cmd = [
            sys.executable, '-X', 'utf8', str(self.ctx.root / 'work/project.py'), 'full-delivery',
            '--out', str(out_dir), '--sets', str(sets_val),
        ]
        if asm is not None:
            cmd.extend(['--asm', str(asm)])
        if offline or asm is None:
            cmd.append('--offline')
        else:
            cmd.extend(['--sw-exe', str(sw_exe)])
        if tpl_dir:
            cmd.extend(['--template-dir', str(Path(tpl_dir).resolve())])
        machine = self.five_machine_var.get().strip()
        if machine:
            cmd.extend(['--machine-name', machine])
        mp_id = self.resolve_selected_machine_pack_id()
        if mp_id:
            cmd.extend(['--machine-pack', mp_id])
        thick_raw = self.five_thickness_var.get().strip()
        if thick_raw:
            cmd.extend(['--thickness', thick_raw])
        order = self.shop_order_var.get().strip() or 'ORD-AUTO'
        rev = self.shop_rev_var.get().strip() or 'R01'
        cmd.extend(['--order', order, '--revision', rev])
        if self.reuse_sw_var.get():
            cmd.append('--reuse-existing')
        if self.include_cost_sheet_var.get():
            cmd.append('--include-cost-sheet')
        if self.include_bar_cutting_var.get():
            cmd.append('--include-bar-cutting-sheet')
        need_cad = not (offline or asm is None)
        if need_cad and not self._try_acquire_cad_lock('5 阶段全套交付（SolidWorks 实机）'):
            return
        try:
            proc = self._spawn_worker_process(cmd, log_path)
        except OSError as exc:
            self._release_cad_lock()
            messagebox.showerror('无法启动全套交付', str(exc), parent=self.frame)
            return
        models_root = asm.parent.resolve() if asm is not None else out_dir.parent
        self._launch_drawing_monitor(out_dir, log_path, models_root, proc, kind='full_delivery')

    def quick_reexport_five_sheets(self) -> None:
        from tkinter import messagebox
        if self.is_busy():
            messagebox.showinfo('正在处理', '请等待当前出图或打包任务完成。', parent=self.frame)
            return
        if not isinstance(self._draw_manifest, dict) or not self._editable_bom:
            messagebox.showinfo('尚无可重出清单', '请先完成五张套图出图。', parent=self.frame)
            return
        base_dir = self._five_manifest_dir or self._draw_out_dir or Path(self._suggest_drawing_output()).resolve()
        from datetime import datetime
        target = base_dir.parent / f"{base_dir.name}-reexport-{datetime.now().strftime('%H%M%S')}-{uuid.uuid4().hex[:4]}"

        self._busy_flag = True
        self.quick_reexport_btn.configure(state='disabled')
        self.start_draw_btn.configure(state='disabled')
        self.draw_status_var.set(f'正在按最新 BOM 离线重出五张套图（不调 SolidWorks）… 目标：{target}')

        def worker() -> None:
            try:
                res = self.reexport_five_sheets_sync(out_dir=target, render_preview=True)
                self._reexport_queue.put(((res, target), None))
            except Exception as exc:
                self._reexport_queue.put((None, exc))

        Thread(target=worker, daemon=True, name='five-sheets-reexport').start()
        self.frame.after(90, self._poll_reexport)

    def _poll_reexport(self) -> None:
        if not self.frame.winfo_exists():
            return
        try:
            payload, error = self._reexport_queue.get_nowait()
        except Empty:
            if self._busy_flag:
                self.frame.after(100, self._poll_reexport)
            return
        self._busy_flag = False
        self.start_draw_btn.configure(state='normal')
        self.full_delivery_btn.configure(state='normal')
        self.quick_reexport_btn.configure(state='normal' if self._editable_bom else 'disabled')
        from tkinter import messagebox
        if error is not None:
            self._journal_exc('five_sheets_reexport_failed', error)
            self.draw_status_var.set(f'离线重出五张套图失败：{error}')
            messagebox.showerror('重出失败', str(error), parent=self.frame)
            return
        manifest, target = payload
        self.load_five_sheets_manifest(manifest, target, preserve_pending_additions=False)
        self.ctx.last_drawing_output_dir = str(target)
        self.ctx.save_preferences()
        self.shop_source_var.set(str(target))
        self.scan_shop_inputs(silent=True)
        self.draw_out_var.set(self._suggest_drawing_output())
        val = manifest.get('validation') or {}
        self.draw_status_var.set(
            f"BOM 快速重出完成：{len(manifest.get('sheets') or ())} 张 DXF，"
            f"{'核验通过（待目视复核）' if val.get('passed') else '核验发现异常，请查看表格'} -> {target}"
        )
        self._journal('five_sheets_reexported', directory=str(target), passed=bool(val.get('passed')))

    def _render_laser_export_rows(self, manifest: dict[str, Any]) -> None:
        self.draw_tree.delete(*self.draw_tree.get_children())
        self._draw_row_details.clear()
        for srow in manifest.get('sheet_parts') or ():
            name = str(srow.get('name') or '')
            fl, fw = srow.get('flat_length_mm'), srow.get('flat_width_mm')
            spec = f"{srow.get('thickness_tag', '')} · {fl}×{fw}" if (fl and fw) else str(srow.get('thickness_tag', ''))
            audit = srow.get('audit') or {}
            issues = audit.get('issues') or ()
            st_lbl, tag = ('自检通过·待放行', 'passed') if not issues else ('存在异常', 'failed')
            detail = str(srow.get('dxf_relpath') or '')
            rule_lbl = str(((srow.get('bend_rule') or {}).get('label')) or '')
            advice = rule_lbl if not issues else '；'.join(str(x) for x in issues)
            cid = self.draw_tree.insert('', 'end', values=(name, spec, st_lbl, detail, advice), tags=(tag,))
            self._draw_row_details[cid] = f'{name} | {spec}\n状态：{st_lbl}\n文件：{detail}\n工艺规则：{advice}'
        for frow in manifest.get('failed_parts') or ():
            err_s = str(frow.get('error') or '')
            cid = self.draw_tree.insert(
                '',
                'end',
                values=(frow.get('name', ''), '导出失败', '存在异常', '', err_s[:120]),
                tags=('failed',),
            )
            self._draw_row_details[cid] = f"{frow.get('name', '')} | 导出失败\n错误：{err_s}"
        self.draw_tree.tag_configure('passed', foreground=self._c('OK'))
        self.draw_tree.tag_configure('failed', foreground=self._c('DANGER'))
        self.draw_tree.tag_configure('review', foreground=self._c('WARN'))
        self.apply_tree_stripes(self.draw_tree)
        self.retry_oversized_btn.configure(state='disabled')
        self.retry_selected_btn.configure(state='disabled')
        self._update_sheet_pills(manifest)

    def export_excel_summary_sync(
        self,
        out_path: str | Path,
        *,
        sets_qty: int = 1,
        order: str = '',
        revision: str = '',
        include_cost_sheet: bool | None = None,
        include_bar_cutting_sheet: bool | None = None,
    ) -> dict[str, Any]:
        """Pure sync Excel/CSV export combining currently loaded five-sheets and/or laser manifests."""
        import copy as _copy
        from excel_summary_export import export_excel_summary

        five_m = (
            self._draw_manifest
            if isinstance(self._draw_manifest, dict) and (self._draw_manifest.get('kind') == 'company_five_sheets' or 'sheets' in self._draw_manifest)
            else None
        )
        if five_m is not None and self._editable_bom:
            five_m = {**five_m, 'bom': _copy.deepcopy(self._editable_bom)}
        laser_m = self._laser_manifest
        if laser_m is None and isinstance(self._draw_manifest, dict) and self._draw_manifest.get('kind') == 'assembly_laser_export':
            laser_m = self._draw_manifest
        if five_m is None and laser_m is None:
            if self._editable_bom:
                five_m = {
                    'kind': 'company_five_sheets',
                    'bom': _copy.deepcopy(self._editable_bom),
                    'sheets': [],
                    'order': order or self.shop_order_var.get().strip(),
                    'revision': revision or self.shop_rev_var.get().strip(),
                }
            else:
                raise ValueError('请先生成五张套图或整机激光 DXF 导出结果')
        inc_cost = bool(self.include_cost_sheet_var.get()) if include_cost_sheet is None else bool(include_cost_sheet)
        inc_bar = bool(self.include_bar_cutting_var.get()) if include_bar_cutting_sheet is None else bool(include_bar_cutting_sheet)
        return export_excel_summary(
            out_path,
            five_sheets_manifest=five_m,
            laser_manifest=laser_m,
            sets_qty=sets_qty,
            order=order,
            revision=revision,
            include_cost_sheet=inc_cost,
            include_bar_cutting_sheet=inc_bar,
        )

    def export_excel_summary_action(self) -> None:
        from tkinter import filedialog, messagebox
        try:
            sets_val = int(self.sets_qty_var.get().strip() or '1')
            if sets_val < 1:
                raise ValueError()
        except ValueError:
            messagebox.showwarning('套数无效', '生产套数必须是 >= 1 的整数。', parent=self.frame)
            return

        init_dir = str(self._draw_out_dir or self.ctx.output_parent or Path.home())
        chosen = filedialog.asksaveasfilename(
            parent=self.frame,
            title='保存采购与下料汇总 Excel',
            initialdir=init_dir,
            initialfile='采购与下料汇总.xlsx',
            defaultextension='.xlsx',
            filetypes=[('Excel 工作簿', '*.xlsx')],
        )
        if not chosen:
            return
        try:
            res = self.export_excel_summary_sync(
                chosen,
                sets_qty=sets_val,
                order=self.shop_order_var.get().strip(),
                revision=self.shop_rev_var.get().strip(),
                include_cost_sheet=bool(self.include_cost_sheet_var.get()),
                include_bar_cutting_sheet=bool(self.include_bar_cutting_var.get()),
            )
            if res.get('format') == 'csv_fallback':
                cnt = len(res.get('csv_files') or ())
                self.draw_status_var.set(
                    f"汇总表已导出为 {cnt} 张 UTF-8 CSV（Excel 可直接打开）：{res.get('path')}"
                )
                messagebox.showinfo(
                    '已导出 CSV 汇总表',
                    f"当前 Python 未安装 openpyxl，已自动导出 {cnt} 张 UTF-8 CSV 文件（带 BOM 头，Excel 可直接打开）：\n{res.get('path')}",
                    parent=self.frame,
                )
            else:
                self.draw_status_var.set(f"汇总表已导出（{res.get('format')}）：{res.get('path')}")
            out_path_obj = Path(str(res['path']))
            out_parent = out_path_obj if out_path_obj.is_dir() else out_path_obj.parent
            if self._draw_out_dir and (out_parent == self._draw_out_dir or out_parent.parent == self._draw_out_dir):
                self.shop_source_var.set(str(self._draw_out_dir))
                self.scan_shop_inputs(silent=True)
        except Exception as exc:
            messagebox.showerror('导出汇总失败', str(exc), parent=self.frame)

    def start_assembly_laser_export(self) -> None:
        from tkinter import filedialog, messagebox
        if self.is_busy():
            messagebox.showinfo('正在处理', '请等待当前出图或打包结束。', parent=self.frame)
            return
        asm = next((p for p in self.target_models if p.suffix.casefold() == '.sldasm'), None)
        if asm is None:
            picked = filedialog.askopenfilename(
                parent=self.frame,
                title='选择要按板厚导出激光 DXF 的总装 (.SLDASM)',
                filetypes=[('SolidWorks 装配体', '*.sldasm;*.SLDASM')],
            )
            if not picked:
                return
            asm = Path(picked).expanduser().resolve()
            self.target_models = [asm]
            self._refresh_models_label()

        sw_exe = self.ctx.sw_exe
        if not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()

        try:
            sets_val = int(self.sets_qty_var.get().strip() or '1')
            if sets_val < 1:
                raise ValueError()
        except ValueError:
            messagebox.showwarning('套数无效', '生产套数必须是 >= 1 的整数。', parent=self.frame)
            return

        out_dir = Path(self._suggest_drawing_output() + '-laser').expanduser().resolve()
        if out_dir.exists():
            out_dir = out_dir.parent / f'{out_dir.name}-{uuid.uuid4().hex[:6]}'
        launch_dir = self.ctx.root / 'runtime/drawing-launches'
        launch_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        log_path = launch_dir / f'{token}.laser-export.log'
        cmd = [
            sys.executable, '-X', 'utf8', str(self.ctx.root / 'work/project.py'), 'export-laser-dxf',
            '--asm', str(asm), '--sw-exe', str(sw_exe), '--out', str(out_dir), '--sets', str(sets_val),
        ]
        if self.reuse_sw_var.get():
            cmd.append('--reuse-existing')
        order = self.shop_order_var.get().strip()
        rev = self.shop_rev_var.get().strip()
        if order:
            cmd.extend(['--order', order])
        if rev:
            cmd.extend(['--revision', rev])
        if not self._try_acquire_cad_lock(f'整机激光 DXF 导出 ({asm.name})'):
            return
        try:
            proc = self._spawn_worker_process(cmd, log_path)
        except OSError as exc:
            self._release_cad_lock()
            messagebox.showerror('无法启动整机激光导出', str(exc), parent=self.frame)
            return
        self._launch_drawing_monitor(out_dir, log_path, asm.parent.resolve(), proc, kind='laser_export')
        self.draw_status_var.set(f'正在按板厚遍历整机导出激光 DXF 与汇总表… 输出目录：{out_dir}')

    def build_batch_props_command(
        self,
        sources: list[Path],
        out_dir: Path,
        *,
        sw_exe: str | Path,
        properties: dict[str, str],
        drawing_prefix: str = '',
        reuse_existing: bool = False,
    ) -> list[str]:
        cmd = [
            sys.executable, '-X', 'utf8', str(self.ctx.root / 'work/project.py'), 'batch-props',
            '--write', '--out', str(out_dir), '--sw-exe', str(sw_exe),
        ]
        for s in sources:
            cmd.extend(['--source', str(s)])
        for k, v in properties.items():
            if str(k).strip():
                cmd.extend(['--prop', f'{str(k).strip()}={v}'])
        if drawing_prefix.strip():
            cmd.extend(['--drawing-prefix', drawing_prefix.strip()])
        if reuse_existing:
            cmd.append('--reuse-existing')
        return cmd

    def open_batch_props_dialog(self) -> None:
        from tkinter import filedialog, messagebox, simpledialog
        if self.is_busy():
            messagebox.showinfo('正在处理', '请等待当前任务完成。', parent=self.frame)
            return
        sources = list(self.target_models)
        if not sources:
            picked = filedialog.askopenfilenames(
                parent=self.frame,
                title='选择要复制并写入自定义属性的模型 (.SLDPRT/.SLDASM)',
                filetypes=[('SolidWorks 模型', '*.sldprt;*.sldasm;*.SLDPRT;*.SLDASM')],
            )
            if not picked:
                return
            sources = [Path(p).expanduser().resolve() for p in picked]
        sw_exe = self.ctx.sw_exe
        if not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()
        order = self.shop_order_var.get().strip() or (simpledialog.askstring('订单号', '写入属性「订单号」：', parent=self.frame) or '')
        rev = self.shop_rev_var.get().strip() or 'R01'
        prefix = simpledialog.askstring('图号前缀（可选）', '自动顺序图号前缀（留空仅写订单/版次与重量）：', parent=self.frame, initialvalue=f'{order}-' if order else '') or ''
        props: dict[str, str] = {}
        if order:
            props['订单号'] = order
        if rev:
            props['版次'] = rev
        out_dir = Path(self._suggest_drawing_output() + '-props').expanduser().resolve()
        if out_dir.exists():
            out_dir = out_dir.parent / f'{out_dir.name}-{uuid.uuid4().hex[:6]}'
        launch_dir = self.ctx.root / 'runtime/drawing-launches'
        launch_dir.mkdir(parents=True, exist_ok=True)
        log_path = launch_dir / f'{uuid.uuid4().hex}.batch-props.log'
        cmd = self.build_batch_props_command(
            sources, out_dir, sw_exe=sw_exe, properties=props,
            drawing_prefix=prefix, reuse_existing=bool(self.reuse_sw_var.get()),
        )
        if not self._try_acquire_cad_lock(f'批量写入模型属性 ({len(sources)} 项)'):
            return
        try:
            proc = self._spawn_worker_process(cmd, log_path)
        except OSError as exc:
            self._release_cad_lock()
            messagebox.showerror('无法启动批量写属性', str(exc), parent=self.frame)
            return
        self._launch_drawing_monitor(out_dir, log_path, sources[0].parent.resolve(), proc, kind='batch_props')
        self.draw_status_var.set(f'正在复制模型并批量写入属性… 副本输出：{out_dir}')

    def _render_draw_rows(self, items: list[dict[str, Any]], *, finished: bool) -> None:
        self.draw_tree.delete(*self.draw_tree.get_children())
        for row in items:
            sc = row.get('scale') or [1, '?']
            spec = f"{row.get('sheet', '?')} · 1:{sc[1]}"
            st = row.get('status', 'running')
            st_lbl = {'passed': '已完成', 'failed': '未完成', 'needs_review': '待复核', 'running': '出图中'}.get(st, st)
            if st in {'passed', 'needs_review'}:
                detail = Path(str(row.get('pdf') or row.get('slddrw') or '')).name
                if (row.get('bom') or {}).get('bom_csv'):
                    detail += ' + ' + Path(row['bom']['bom_csv']).name
                advice = '；'.join(row.get('review_issues') or ()) if st == 'needs_review' else '待工程目视复核'
                tag = 'review' if st == 'needs_review' else 'passed'
            else:
                cat = row.get('failure_category') or ''
                detail = str(row.get('error') or '')[:120]
                if cat == 'layout_does_not_fit':
                    alts = row.get('fit_alternatives') or ()
                    advice = f"建议改 {alts[0]['sheet']} {alts[0]['scale']}" if alts else '请调大图幅或缩小比例'
                elif cat == 'missing_reference':
                    advice = '缺少引用件，请先重链副本'
                else:
                    advice = '请核对错误原因' if st == 'failed' else '执行中…'
                tag = 'failed' if st == 'failed' else ''
            self.draw_tree.insert('', 'end', values=(row.get('id', ''), spec, st_lbl, detail, advice), tags=(tag,) if tag else ())
        self.draw_tree.tag_configure('passed', foreground=self._c('OK'))
        self.draw_tree.tag_configure('failed', foreground=self._c('DANGER'))
        self.draw_tree.tag_configure('review', foreground=self._c('WARN'))
        self.apply_tree_stripes(self.draw_tree)

        if finished:
            has_oversized = any(r.get('failure_category') == 'layout_does_not_fit' and r.get('fit_alternatives') for r in items)
            has_retryable = any(
                r.get('request') and r.get('status') in {'failed', 'needs_review'} and r.get('failure_category') != 'layout_does_not_fit'
                for r in items
            )
            self.retry_oversized_btn.configure(state='normal' if has_oversized else 'disabled')
            self.retry_selected_btn.configure(state='normal' if has_retryable else 'disabled')

    def _end_draw_monitor(self, *, status: str = '', detail: str = '') -> None:
        self._draw_done = True
        self._busy_flag = False
        was_cancel = bool(self._cancel_requested)
        self._cancel_requested = False
        task_id = getattr(self, '_active_cad_task_id', None)
        self._active_cad_task_id = None
        out_dir = str(self._draw_out_dir or '')
        self._release_cad_lock()
        if hasattr(self.ctx, 'record_task_event') and (task_id or status or out_dir):
            final_status = status or ('cancelled' if was_cancel else 'finished')
            self.ctx.record_task_event(
                'delivery',
                f'出图与交付 ({self._draw_kind})',
                final_status,
                output_dir=out_dir,
                detail=detail,
                task_id=task_id,
            )
        self.start_draw_btn.configure(state='normal')
        self.full_delivery_btn.configure(state='normal')
        if hasattr(self, 'cancel_draw_btn'):
            self.cancel_draw_btn.configure(text='中止后台任务', state='disabled')

    _DRAW_POLL_SPECS: dict[str, dict[str, Any]] = {
        'five_sheets': {
            'manifest': 'five_sheets_manifest.json',
            'label': '五张套图',
            'has_stepper': True,
            'progress': '',
            'apply': '_apply_five_sheets_manifest',
        },
        'full_delivery': {
            'manifest': 'full_delivery_manifest.json',
            'label': '全套交付',
            'has_stepper': True,
            'progress': 'full_delivery_progress.json',
            'apply': '_apply_full_delivery_manifest',
        },
        'laser_export': {
            'manifest': 'laser_export_manifest.json',
            'label': '整机激光导出',
            'has_stepper': True,
            'progress': '',
            'apply': '_apply_laser_export_manifest',
        },
        'batch_props': {
            'manifest': 'batch_props_manifest.json',
            'label': '批量写属性',
            'has_stepper': False,
            'progress': '',
            'apply': '_apply_batch_props_manifest',
        },
        'sw_native': {
            'manifest': 'batch_drawing_manifest.json',
            'label': '批量出图',
            'has_stepper': True,
            'progress': 'batch_drawing_progress.json',
            'apply': '_apply_batch_drawing_manifest',
        },
    }

    def _finish_draw_process_exit(
        self,
        label: str,
        *,
        has_stepper: bool,
        detail: str = '',
        error_detail: str = '',
    ) -> None:
        was_cancelled = bool(getattr(self, '_cancel_requested', False))
        self._end_draw_monitor(
            status='cancelled' if was_cancelled else 'failed',
            detail=error_detail or detail,
        )
        if was_cancelled:
            self.draw_status_var.set('已安全中止后台任务，SolidWorks 会话已正常回收，可随时继续或重试。')
            if has_stepper and hasattr(self, 'stepper_meta_var'):
                self.stepper_meta_var.set('5 阶段交付管线 · 已安全中止')
        elif error_detail:
            self.draw_status_var.set(f'{label}结束但清单异常：{error_detail}')
        else:
            rc = getattr(self._draw_process, 'returncode', '?')
            self.draw_status_var.set(f'{label}进程提前结束（退出码 {rc}），未生成清单，请查看日志。')

    def _update_draw_progress(self, out_dir: Path, spec: dict[str, Any]) -> None:
        prog_name = str(spec.get('progress') or '')
        if self._draw_kind == 'full_delivery':
            prog_file = out_dir / prog_name
            if prog_file.is_file():
                try:
                    prog = json.loads(prog_file.read_text(encoding='utf-8'))
                    elapsed_s = float(prog.get('elapsed_s') or 0.0)
                    self.update_stepper(
                        prog.get('stages') or {},
                        f'5 阶段全套交付执行中… 已耗时 {elapsed_s:.0f}s',
                    )
                    return
                except Exception:
                    return
            if self._draw_started_ts is not None and hasattr(self, 'stepper_meta_var'):
                elapsed_s = max(0.0, time.monotonic() - self._draw_started_ts)
                self.stepper_meta_var.set(f'5 阶段全套交付执行中… 已耗时 {elapsed_s:.0f}s')
            return
        if prog_name:
            progress_file = out_dir / prog_name
            if progress_file.is_file():
                try:
                    prog = json.loads(progress_file.read_text(encoding='utf-8'))
                    cur = prog.get('current_id') or ''
                    self.draw_status_var.set(
                        f"出图进行中：已完成 {prog.get('completed', 0)}/{prog.get('total', 0)} 件" + (f' · 当前：{cur}' if cur else '')
                    )
                    self._render_draw_rows(prog.get('items') or [], finished=False)
                except Exception:
                    pass

    def _apply_five_sheets_manifest(self, manifest: dict[str, Any], out_dir: Path, is_cancelled: bool) -> None:
        ov = manifest.get('overall_dims') or {}
        val = manifest.get('validation') or {}
        self.draw_status_var.set(
            f"五张套图完成（{'核验通过' if val.get('passed') else '有待修项'}）："
            f"长 {ov.get('length', '?')} × 宽 {ov.get('width', '?')} × 高 {ov.get('height', '?')} · 滚筒 {ov.get('roller_len', '?')} mm。"
        )
        self.load_five_sheets_manifest(manifest, out_dir)
        self._sync_stepper_from_manifest(manifest)
        if is_cancelled:
            self.draw_status_var.set('已安全中止后台任务，SolidWorks 会话已正常回收，可随时继续或重试。')
            if hasattr(self, 'stepper_meta_var'):
                self.stepper_meta_var.set('5 阶段交付管线 · 已安全中止')
        self.ctx.last_drawing_output_dir = str(out_dir)
        self.ctx.save_preferences()
        self.shop_source_var.set(str(out_dir))
        self.scan_shop_inputs(silent=True)
        self.draw_out_var.set(self._suggest_drawing_output())

    def _apply_full_delivery_manifest(self, _manifest: dict[str, Any], out_dir: Path, is_cancelled: bool) -> None:
        self.load_existing_pack_dir(out_dir)
        if is_cancelled:
            self.draw_status_var.set('已安全中止后台任务，SolidWorks 会话已正常回收，可随时继续或重试。')
            if hasattr(self, 'stepper_meta_var'):
                self.stepper_meta_var.set('5 阶段交付管线 · 已安全中止')
        self.ctx.last_drawing_output_dir = str(out_dir)
        self.ctx.save_preferences()
        self.draw_out_var.set(self._suggest_drawing_output())

    def _apply_laser_export_manifest(self, manifest: dict[str, Any], out_dir: Path, is_cancelled: bool) -> None:
        self._laser_manifest = manifest
        self._bom_undo_stack.clear()
        self._editable_bom = []
        self._render_bom_rows()
        self._render_laser_export_rows(manifest)
        self._sync_stepper_from_manifest(manifest)
        self._select_first_draw_row_for_preview()
        if is_cancelled:
            self.draw_status_var.set('已安全中止后台任务，SolidWorks 会话已正常回收，可随时继续或重试。')
            if hasattr(self, 'stepper_meta_var'):
                self.stepper_meta_var.set('5 阶段交付管线 · 已安全中止')
        else:
            self.draw_status_var.set(
                f"整机激光导出完成：共 {len(manifest.get('sheet_parts') or ())} 种钣金，"
                f"失败 {len(manifest.get('failed_parts') or ())} 件；目录：{out_dir}"
            )
        self.ctx.last_drawing_output_dir = str(out_dir)
        self.ctx.save_preferences()
        self.shop_source_var.set(str(out_dir))
        self.scan_shop_inputs(silent=True)

    def _apply_batch_props_manifest(self, manifest: dict[str, Any], _out_dir: Path, is_cancelled: bool) -> None:
        self.draw_tree.delete(*self.draw_tree.get_children())
        for item in manifest.get('items') or ():
            ver = bool(item.get('verified'))
            self.draw_tree.insert(
                '',
                'end',
                values=(
                    item.get('name', ''),
                    '副本属性写入',
                    '已重开核验' if ver else ('未执行' if item.get('status') == 'not_run' else '未通过'),
                    Path(str(item.get('copy_path') or '')).name,
                    str(item.get('error') or '已写回重开确认'),
                ),
                tags=('passed' if ver else 'failed',),
            )
        self.apply_tree_stripes(self.draw_tree)
        if is_cancelled:
            self.draw_status_var.set('已安全中止后台任务，SolidWorks 会话已正常回收，可随时继续或重试。')
        else:
            self.draw_status_var.set(
                f"批量写属性结束：成功 {manifest.get('passed_count', 0)}/{len(manifest.get('items') or ())} 件，"
                f"失败 {manifest.get('failed_count', 0)} 件（原件未改动）。"
            )

    def _apply_batch_drawing_manifest(self, manifest: dict[str, Any], out_dir: Path, is_cancelled: bool) -> None:
        if is_cancelled:
            self.draw_status_var.set('已安全中止后台任务，SolidWorks 会话已正常回收，可随时继续或重试。')
            if hasattr(self, 'stepper_meta_var'):
                self.stepper_meta_var.set('5 阶段交付管线 · 已安全中止')
        else:
            self.draw_status_var.set(
                f"批量出图结束：成功 {manifest.get('passed_count', 0)}/{manifest.get('total', 0)} 件，"
                f"失败 {manifest.get('failed_count', 0)} 件，待复核 {manifest.get('review_count', 0)} 件。"
            )
        self._render_draw_rows(manifest.get('items') or [], finished=True)
        self._bom_undo_stack.clear()
        self._editable_bom = []
        self._render_bom_rows()
        self._select_first_draw_row_for_preview()
        self.ctx.last_drawing_output_dir = str(out_dir)
        self.ctx.save_preferences()
        self.shop_source_var.set(str(out_dir))
        self.scan_shop_inputs(silent=True)
        self.draw_out_var.set(self._suggest_drawing_output())

    def _poll_drawing(self) -> None:
        if not self.frame.winfo_exists() or self._draw_done:
            return
        out_dir = self._draw_out_dir
        if out_dir is None:
            return
        spec = self._DRAW_POLL_SPECS.get(self._draw_kind, self._DRAW_POLL_SPECS['sw_native'])
        manifest_path = out_dir / str(spec['manifest'])
        proc_exited = self._draw_process is not None and self._draw_process.poll() is not None

        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
                if not isinstance(manifest, dict):
                    raise ValueError('清单根节点必须是 JSON 对象')
            except (OSError, ValueError, json.JSONDecodeError) as exc:
                self._manifest_parse_failures += 1
                self._last_manifest_error = str(exc)
                if proc_exited and self._manifest_parse_failures >= 2:
                    self._finish_draw_process_exit(
                        str(spec['label']),
                        has_stepper=bool(spec['has_stepper']),
                        error_detail=f'清单解析失败：{exc}',
                    )
                    return
                self.frame.after(350, self._poll_drawing)
                return

            was_cancelled = bool(getattr(self, '_cancel_requested', False))
            is_c = bool(was_cancelled or manifest.get('cancelled') or manifest.get('status') == 'cancelled')
            self._draw_manifest = manifest
            mon_status = (
                'cancelled'
                if is_c
                else ('finished' if self._draw_kind == 'five_sheets' else ('failed' if manifest.get('status') == 'failed' else 'finished'))
            )
            self._end_draw_monitor(status=mon_status)
            try:
                getattr(self, str(spec['apply']))(manifest, out_dir, is_c)
            except Exception as exc:
                self.draw_status_var.set(f"{spec['label']}结果展示异常：{exc}")
            return

        self._update_draw_progress(out_dir, spec)
        if proc_exited:
            self._finish_draw_process_exit(
                str(spec['label']),
                has_stepper=bool(spec['has_stepper']),
                detail=f'exit={self._draw_process.returncode}',
            )
            return
        self.frame.after(350, self._poll_drawing)

    def open_draw_output(self) -> None:
        from tkinter import messagebox
        target = self._draw_out_dir
        if target:
            folder = target if target.is_dir() else target.parent
            if folder.is_dir():
                try:
                    self.ctx.open_in_explorer(folder)
                except Exception as exc:
                    messagebox.showerror('无法打开目录', str(exc), parent=self.frame)

    def _retry_launch(self, items: list[dict[str, Any]]) -> None:
        from tkinter import messagebox
        from drawing_setup import detect_drawing_resources

        if self.is_busy() or not self._draw_out_dir or not self._draw_models_root:
            return
        sw_exe = self.ctx.sw_exe
        preset = self.preset_var.get().strip() or None
        try:
            needed_sheets = tuple(sorted({item['sheet'] for item in items}))
            detect_drawing_resources(sw_exe, sheets=needed_sheets, preset=preset)
            retry_out = self._draw_out_dir.parent / (self._draw_out_dir.name + '-retry-' + uuid.uuid4().hex[:6])
            launch_dir = self.ctx.root / 'runtime/drawing-launches'
            launch_dir.mkdir(parents=True, exist_ok=True)
            token = uuid.uuid4().hex
            request = launch_dir / f'{token}.retry-items.json'
            request.write_text(json.dumps({'items': items, 'retry_of': str(self._draw_out_dir)}, ensure_ascii=False, indent=2), encoding='utf-8')
            retry_log = launch_dir / f'{token}.retry.batch.log'
            cmd = [
                sys.executable, '-X', 'utf8', str(self.ctx.root / 'work/project.py'), 'batch-drawings',
                '--manifest', str(request), '--models-root', str(self._draw_models_root),
                '--out', str(retry_out), '--sw-exe', sw_exe,
            ]
            if preset:
                cmd.extend(['--drawing-preset', str(Path(preset).resolve())])
            if not self._try_acquire_cad_lock(f'工程图补跑 ({len(items)} 项)'):
                return
            proc = self._spawn_worker_process(cmd, retry_log)
            self._launch_drawing_monitor(retry_out, retry_log, self._draw_models_root, proc)
        except Exception as exc:
            self._release_cad_lock()
            messagebox.showerror('无法启动补跑', str(exc), parent=self.frame)

    def retry_oversized(self) -> None:
        from tkinter import messagebox
        from drawing_setup import read_drawing_preset
        from batch_drawing_export import build_retry_items_for_oversized

        manifest = self._draw_manifest
        if not isinstance(manifest, dict):
            return
        oversized = [
            r for r in (manifest.get('items') or ())
            if isinstance(r, dict) and r.get('failure_category') == 'layout_does_not_fit' and r.get('fit_alternatives')
        ]
        if not oversized:
            messagebox.showinfo('无可调比例项', '没有因图幅放不下而待调整的条目。', parent=self.frame)
            return
        preset = self.preset_var.get().strip() or None
        try:
            preset_sheet = read_drawing_preset(preset)['sheet'] if preset else None
        except (OSError, ValueError) as exc:
            messagebox.showerror('模板无法使用', str(exc), parent=self.frame)
            return

        plan_lines, confirmed_map = [], {}
        for item in oversized:
            alt = next((c for c in item['fit_alternatives'] if preset_sheet is None or c['sheet'] == preset_sheet), None)
            if alt is None:
                continue
            old_sc = f"1:{item['scale'][1]}" if isinstance(item.get('scale'), list) and len(item['scale']) == 2 else '?'
            plan_lines.append(f"• {item['id']}：{item.get('sheet')} {old_sc}  →  {alt['sheet']} {alt['scale']}")
            confirmed_map[item['id']] = {'sheet': alt['sheet'], 'denominator': int(alt['denominator']), 'user_confirmed': True}
        if not confirmed_map:
            messagebox.showinfo('需切换图框模板', '当前模板图幅无法适配建议图幅，请调整图幅模板后再试。', parent=self.frame)
            return
        if messagebox.askyesno('确认调整图幅/比例并补跑', '将新建输出目录仅重试以下条目：\n\n' + '\n'.join(plan_lines), parent=self.frame):
            self._retry_launch(build_retry_items_for_oversized(manifest, confirmed_map))

    def retry_selected(self) -> None:
        from tkinter import messagebox
        from batch_drawing_export import build_retry_drawing_items
        selected = [str(self.draw_tree.item(item, 'values')[0]) for item in self.draw_tree.selection()]
        try:
            items = build_retry_drawing_items(self._draw_manifest, selected)
            if messagebox.askyesno('补跑选中项', f'确认选中的 {len(items)} 项已修正并在新目录补跑？', parent=self.frame):
                self._retry_launch(items)
        except Exception as exc:
            messagebox.showerror('无法补跑', str(exc), parent=self.frame)

    # ---- 下段：车间交付自动扫描与打包 ----
    def choose_shop_source(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.frame, title='选择含出图或下料结果的来源目录')
        if chosen:
            self.shop_source_var.set(chosen)
            self.scan_shop_inputs()

    def scan_shop_inputs(self, *, silent: bool = False) -> dict[str, Any] | None:
        from tkinter import messagebox
        src = self.shop_source_var.get().strip()
        if not src:
            if not silent:
                messagebox.showwarning('请选择来源目录', '请先选择包含出图清单或下料资料的目录。', parent=self.frame)
            return None
        try:
            scanned = scan_workshop_source(src)
        except Exception as exc:
            self._scanned_workshop = None
            self.shop_status_var.set(f'扫描失败：{exc}')
            if not silent:
                messagebox.showerror('扫描失败', str(exc), parent=self.frame)
            return None

        self._scanned_workshop = scanned
        self.shop_listbox.delete(0, 'end')
        lines = scanned['summary_lines']
        if not lines:
            self.shop_listbox.insert('end', '未在该目录下扫描到可识别的 batch_drawing_manifest.json / manifest.json / 下料表')
            self.shop_status_var.set('未找到可打包的出图或下料清单；请确认路径正确或先完成上方出图。')
            if hasattr(self, 'release_guard_var'):
                self.release_guard_var.set(
                    '放行门禁（production_approved = False）：当前目录未发现可打包清单；请先完成出图或在上方选择正确的全套交付目录。'
                )
        else:
            for line in lines:
                self.shop_listbox.insert('end', line)
            self.shop_status_var.set(
                f"已自动识别 {len(scanned['reports'])} 份出图/下料清单、{len(scanned['cut_lists'])} 份独立下料表；可直接点击「一键生成车间交付包」。"
            )
            if hasattr(self, 'release_guard_var'):
                ord_txt = self.shop_order_var.get().strip() or '未填订单'
                rev_txt = self.shop_rev_var.get().strip() or '未填版次'
                self.release_guard_var.set(
                    f"放行门禁（production_approved = False）：已识别 {len(scanned['reports'])} 份主清单、{len(scanned['cut_lists'])} 份独立下料表 · "
                    f"当前订单 {ord_txt} / 版次 {rev_txt}（打包自动写入 SHA256 清单，仅工程签字后方可投产）。"
                )
        return scanned

    def create_workshop_package_sync(
        self,
        *,
        order: str,
        revision: str,
        source_root: str | Path,
        destination: str | Path,
    ) -> dict[str, Any]:
        """纯业务逻辑：基于自动扫描结果收集清单并构建防篡改车间交付包。"""
        from workshop_manifest import collect_workshop_manifest
        from workshop_delivery import build_workshop_package

        scanned = scan_workshop_source(source_root)
        manifest = collect_workshop_manifest(
            scanned['source_root'],
            order=order,
            revision=revision,
            reports=scanned['reports'],
            cut_lists=scanned['cut_lists'],
        )
        return build_workshop_package(manifest, scanned['source_root'], destination)

    def build_workshop_pkg(self) -> None:
        from tkinter import filedialog, messagebox
        if self.is_busy():
            messagebox.showinfo('正在处理', '请等待本次出图或打包结束。', parent=self.frame)
            return
        order = self.shop_order_var.get().strip()
        rev = self.shop_rev_var.get().strip()
        src = self.shop_source_var.get().strip()
        if not order or not rev:
            messagebox.showwarning('请完善交付信息', '请填写「订单编号」和「交付版次」（例如 R01）。', parent=self.frame)
            return
        if not src or not Path(src).is_dir():
            messagebox.showwarning('缺少来源目录', '请选择包含出图或下料结果的来源目录。', parent=self.frame)
            return
        scanned = self.scan_shop_inputs(silent=True)
        if not scanned or (not scanned['reports'] and not scanned['cut_lists']):
            messagebox.showwarning('无可打包资料', '来源目录下未发现出图清单或下料表，无法生成车间交付包。', parent=self.frame)
            return

        dest_parent = filedialog.askdirectory(
            parent=self.frame,
            title='选择车间交付包存放目录',
            initialdir=self.ctx.output_parent or None,
        )
        if not dest_parent:
            return
        dest = Path(dest_parent) / f'{order}-{rev}-车间交付包'
        if dest.exists():
            dest = Path(dest_parent) / f'{order}-{rev}-车间交付包-{uuid.uuid4().hex[:6]}'

        self._busy_flag = True
        self.build_pkg_btn.configure(state='disabled')
        self.shop_status_var.set('正在自动计算文件哈希、分类归档并生成车间交付包…')

        def worker() -> None:
            try:
                res = self.create_workshop_package_sync(order=order, revision=rev, source_root=src, destination=dest)
                self._pkg_queue.put((res, None))
            except Exception as exc:
                self._pkg_queue.put((None, exc))

        Thread(target=worker, daemon=True, name='workshop-pkg-build').start()
        self.frame.after(90, self._poll_pkg)

    def _poll_pkg(self) -> None:
        if not self.frame.winfo_exists():
            return
        try:
            res, error = self._pkg_queue.get_nowait()
        except Empty:
            if self._busy_flag:
                self.frame.after(100, self._poll_pkg)
            return
        self._busy_flag = False
        self.build_pkg_btn.configure(state='normal')
        from tkinter import messagebox
        if error is not None:
            self._journal_exc('workshop_package_failed', error)
            self.shop_status_var.set(f'打包失败：{error}')
            messagebox.showerror('车间打包失败', str(error), parent=self.frame)
            return
        self._last_package_dir = str(res.get('report_directory', ''))
        self.open_pkg_btn.configure(state='normal' if self._last_package_dir else 'disabled')
        counts = res.get('counts') or {}
        files_n = counts.get('files', len(res.get('items') or ()))
        issues_n = counts.get('issues', len(res.get('issues') or ()))
        self.shop_status_var.set(
            f"交付包已生成（{files_n} 份文件，SHA256 校验通过；待工程补充/复核 {issues_n} 项，尚未批准投产）：{self._last_package_dir}"
        )
        self._journal('workshop_package_built', directory=self._last_package_dir, files=files_n, issues=issues_n)

    def open_package_folder(self) -> None:
        from tkinter import messagebox
        if self._last_package_dir:
            try:
                self.ctx.open_in_explorer(self._last_package_dir)
            except Exception as exc:
                messagebox.showerror('无法打开交付包目录', str(exc), parent=self.frame)

    def collect_weldment_frame_rows(self) -> list[dict[str, Any]]:
        """提取当前交付清单、激光焊件清单或现场 BOM 中的方管/圆管/角钢结构件行，供焊接与喷塑估算使用。"""
        lm = self._laser_manifest if isinstance(getattr(self, '_laser_manifest', None), dict) else {}
        w_cuts = list(lm.get('weldment_cut_lists') or ())
        if w_cuts:
            return [dict(r) for r in w_cuts if isinstance(r, dict)]
        dm = self._draw_manifest if isinstance(self._draw_manifest, dict) else {}
        tubes = list(dm.get('tubes') or dm.get('tube_cut_list') or ())
        if tubes:
            return [dict(r) for r in tubes if isinstance(r, dict)]
        bom_rows = list(self._editable_bom or ())
        return [dict(r) for r in bom_rows if isinstance(r, dict)]

    def open_weldment_estimator_dialog(self) -> dict[str, Any]:
        """打开焊接机架理论重量、喷塑外表面积与焊缝焊材工时估算弹窗（委派至 `ui.dialogs.quote_logistics_dialogs`）。"""
        from ui.dialogs.quote_logistics_dialogs import open_weldment_estimator_dialog

        return open_weldment_estimator_dialog(self)

    def open_batch_laser_clean_dialog(self, *, source_dir: str | Path | None = None, out_dir: str | Path | None = None) -> dict[str, Any]:
        """批量清理目录下激光 DXF 的重复线/碎线/非切割标注并输出全新净化目录（委派至 `ui.dialogs.delivery_quality_dialogs`）。"""
        from ui.dialogs.delivery_quality_dialogs import open_batch_laser_clean_dialog

        return open_batch_laser_clean_dialog(self, source_dir=source_dir, out_dir=out_dir)

    def open_machine_quote_dialog(
        self,
        *,
        purchased_unit_prices: dict[str, float] | None = None,
        catalog_file: str | Path | None = None,
    ) -> dict[str, Any]:
        """打开整机总报价汇总弹窗（委派至 `ui.dialogs.quote_logistics_dialogs`）。"""
        from ui.dialogs.quote_logistics_dialogs import open_machine_quote_dialog

        return open_machine_quote_dialog(
            self,
            purchased_unit_prices=purchased_unit_prices,
            catalog_file=catalog_file,
        )

    def open_batch_step_export_dialog(
        self,
        *,
        offline_fixture: dict[str, Any] | str | Path | None = None,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """打开外协机加件 3D 数模 (.STEP) 只读批量导出弹窗（委派至 `ui.dialogs.delivery_quality_dialogs`）。"""
        from ui.dialogs.delivery_quality_dialogs import open_batch_step_export_dialog

        return open_batch_step_export_dialog(
            self,
            offline_fixture=offline_fixture,
            out_dir=out_dir,
        )

    def open_shipping_crate_dialog(self) -> dict[str, Any]:
        """打开设备分段发货拆解与货车/集装箱超宽超高预警弹窗（委派至 `ui.dialogs.quote_logistics_dialogs`）。"""
        from ui.dialogs.quote_logistics_dialogs import open_shipping_crate_dialog

        return open_shipping_crate_dialog(self)

    def open_price_catalog_dialog(
        self,
        *,
        catalog_file: str | Path | None = None,
        on_updated: Any = None,
    ) -> dict[str, Any]:
        """打开本厂外购件历史采购价与供应商物料库管理弹窗（委派至 `ui.dialogs.quote_logistics_dialogs`）。"""
        from ui.dialogs.quote_logistics_dialogs import open_price_catalog_dialog

        return open_price_catalog_dialog(
            self,
            catalog_file=catalog_file,
            on_updated=on_updated,
        )

    def open_fai_balloon_dialog(
        self,
        *,
        dxf_path: str | Path | None = None,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """打开工程图关键尺寸自动打气泡号 & FAI 首件检验表生成弹窗（委派至 `ui.dialogs.delivery_quality_dialogs`）。"""
        from ui.dialogs.delivery_quality_dialogs import open_fai_balloon_dialog

        return open_fai_balloon_dialog(
            self,
            dxf_path=dxf_path,
            out_dir=out_dir,
        )

    def open_bom_pdf_bundle_dialog(
        self,
        *,
        drawing_dir: str | Path | None = None,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """打开零散工程图 PDF 按 BOM 顺序合订与分包弹窗（委派至 `ui.dialogs.delivery_quality_dialogs`）。"""
        from ui.dialogs.delivery_quality_dialogs import open_bom_pdf_bundle_dialog

        return open_bom_pdf_bundle_dialog(
            self,
            drawing_dir=drawing_dir,
            out_dir=out_dir,
        )

    def open_customer_envelope_dialog(
        self,
        *,
        source_path: str | Path | None = None,
        out_dir: str | Path | None = None,
        offline_fixture: dict[str, Any] | str | Path | None = None,
    ) -> dict[str, Any]:
        """导出客户方案布局确认用「脱敏简化外廓 STEP」（委派至 `ui.dialogs.delivery_quality_dialogs`）。"""
        from ui.dialogs.delivery_quality_dialogs import open_customer_envelope_dialog

        return open_customer_envelope_dialog(
            self,
            source_path=source_path,
            out_dir=out_dir,
            offline_fixture=offline_fixture,
        )
