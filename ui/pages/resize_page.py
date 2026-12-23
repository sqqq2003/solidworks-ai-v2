# -*- coding: utf-8 -*-
"""③ 模型改型与核验工作页（单件原模型改长 + 整机改宽预检与影响，零默认 JSON 表单）。

顶层不导入 tkinter 或 COM。所有单件实机修改均经隔离副本与保存重开 7 项几何复验。
"""

from __future__ import annotations

from datetime import datetime
import json
import math
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Any, Callable

from ui.pages._common import StyledPageBase


_CHECK_ITEMS = (
    ('length', '总长一致'),
    ('section', '截面不变'),
    ('topology', '实体拓扑'),
    ('cylindrical_interfaces', '轴端 / 孔位'),
    ('configuration', '配置匹配'),
    ('dimension', '驱动尺寸'),
    ('source_hash', '原件未改'),
)


class ModelResizePage(StyledPageBase):
    """集「单件原模型改长」与「整机改宽预检与影响」为一体的嵌入式工程改型页。"""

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

        self.active_mode = 'part'
        self._part_queue: Queue[tuple[str, Any, Exception | None]] = Queue()
        self._holds_cad_lock: bool = False

        # ---- 单件改长状态 ----
        self.part_source_var = tk.StringVar(value='')
        self.part_target_var = tk.StringVar(value='')
        self.part_dim_var = tk.StringVar(value='')
        self.part_policy_var = tk.StringVar(value='保持两端局部位置')
        self.part_info_var = tk.StringVar(value='选择滚筒或打孔方管的 .SLDPRT 原件，读取当前实测总长与候选驱动尺寸。')
        self.part_sw_var = tk.StringVar(value='')
        self._sync_sw_badge()
        if hasattr(ctx, 'add_sw_listener'):
            ctx.add_sw_listener(lambda _p: self._sync_sw_badge())

        self.part_state: dict[str, Any] = {
            'preview': None,
            'output': None,
            'template': None,
            'comparison': None,
            'copy': None,
            'delta': None,
        }
        self._check_badges: dict[str, Any] = {}

        # ---- 整机改宽状态 ----
        self.assembly_source_var = tk.StringVar(value='')
        self.before_w_var = tk.StringVar(value='500')
        self.after_w_var = tk.StringVar(value='600')
        self.conveyor_len_var = tk.StringVar(value='1100')
        self.roller_pitch_var = tk.StringVar(value='100')
        self.custom_rules_var = tk.StringVar(value='')
        self.custom_catalog_var = tk.StringVar(value='')
        self.machine_status_var = tk.StringVar(value='输入改前/改后箱宽，即时测算受影响零件、锁定外购件与规则冲突（离线预检，不启动 CAD）。')
        self.machine_conflict_var = tk.StringVar(value='')
        self.advanced_open = False
        self.machine_result: dict[str, Any] | None = None
        self.last_interference_report: dict[str, Any] | None = None

        # ---- 多件联动批量改长状态 ----
        self.batch_sources: list[str] = []
        self.batch_previews: dict[str, dict[str, Any]] = {}
        self.batch_dim_overrides: dict[str, str] = {}
        self.batch_plan: dict[str, Any] | None = None
        self.batch_result: dict[str, Any] | None = None
        self.batch_delta_var = tk.StringVar(value='100')
        self.batch_centered_var = tk.BooleanVar(value=False)
        self.batch_dim_var = tk.StringVar(value='')
        self.batch_files_summary_var = tk.StringVar(value='未选择多件零件（支持多选 .SLDPRT 或直接拖入多件零件）')
        self.batch_status_var = tk.StringVar(value='选择多份 .SLDPRT 零件并输入统一 ΔL，先批量读取只读预览再隔离生成副本。')

        self.frame.configure(padx=16, pady=12)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(1, weight=1)

        # ---- 顶部模式切换条（Apple 分段胶囊轨道） ----
        from ui.apple_ui import attach_glass_bg, is_dark_hex
        head = self.card(self.frame, padx=12, pady=8)
        head.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        self.mode_seg_track = tk.Frame(head, bg=self._c('SURFACE'), padx=4, pady=3, highlightthickness=0, bd=0)
        self.mode_seg_track.pack(side='left')
        attach_glass_bg(
            self.mode_seg_track,
            radius=12,
            fill_getter=lambda: self.tokens.get('NAV_TRACK', self._c('SURFACE2')),
            border_getter=lambda: self._c('LINE'),
            parent_bg_getter=lambda: self._c('SURFACE'),
            dark_getter=lambda: is_dark_hex(self._c('BG')),
            shadow=False,
            top_highlight=False,
            shadow_pad=0,
        )
        self.mode_part_btn = self.button(self.mode_seg_track, '单件原模型改长（滚筒 / 方管）', lambda: self.switch_submode('part'), variant='accent', padx=11, pady=4, size=9)
        self.mode_part_btn.pack(side='left', padx=(0, 3))
        self.mode_batch_btn = self.button(self.mode_seg_track, '多件联动批量改长', lambda: self.switch_submode('batch_part'), variant='chip', padx=11, pady=4, size=9)
        self.mode_batch_btn.pack(side='left', padx=(0, 3))
        self.mode_machine_btn = self.button(self.mode_seg_track, '整机改宽预检与影响（QL-5050PX）', lambda: self.switch_submode('machine'), variant='chip', padx=11, pady=4, size=9)
        self.mode_machine_btn.pack(side='left', padx=(0, 3))
        self.mode_verify_btn = self.button(self.mode_seg_track, 'F1–F5 改型闭环核验', lambda: self.switch_submode('verify'), variant='chip', padx=11, pady=4, size=9)
        self.mode_verify_btn.pack(side='left')
        for mb in (self.mode_part_btn, self.mode_batch_btn, self.mode_machine_btn, self.mode_verify_btn):
            mb._sw_radius = 9
            mb._sw_quiet = True
        self.label(head, '', textvariable=self.part_sw_var, size=9, color_key='INK2').pack(side='right')

        # ---- 内容承载区（四套视图互斥显示，互不挤压） ----
        self.mode_container = tk.Frame(self.frame, bg=self._c('BG'))
        self.mode_container.grid(row=1, column=0, sticky='nsew')
        self.mode_container.columnconfigure(0, weight=1)
        self.mode_container.rowconfigure(0, weight=1)

        self.part_view = tk.Frame(self.mode_container, bg=self._c('BG'))
        self.batch_view = tk.Frame(self.mode_container, bg=self._c('BG'))
        self.machine_view = tk.Frame(self.mode_container, bg=self._c('BG'))
        self.verify_view = tk.Frame(self.mode_container, bg=self._c('BG'))
        self.verify_controls: dict[str, Any] | None = None
        self._build_part_view()
        self._build_batch_part_view()
        self._build_machine_view()
        self.switch_submode('part')
        self.part_source_var.trace_add('write', self._part_source_changed)

    def _sync_sw_badge(self) -> None:
        ready, text = self.ctx.sw_status_summary()
        self.part_sw_var.set(('● ' if ready else '○ ') + text)

    def _build_part_view(self) -> None:
        tk, ttk = self.tk, self.ttk
        v = self.part_view
        v.columnconfigure(0, weight=1)
        v.rowconfigure(3, weight=1)

        # 1. 文件与模板行
        top = self.card(v, padx=14, pady=10)
        top.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        top.columnconfigure(1, weight=1)

        self.label(top, 'SolidWorks 零件 (.SLDPRT)', size=9, color_key='INK2').grid(row=0, column=0, sticky='w', pady=3)
        self.part_source_entry = ttk.Entry(top, textvariable=self.part_source_var)
        self.part_source_entry.grid(row=0, column=1, sticky='ew', padx=8, pady=3)
        self.button(top, '选择原件…', self.choose_part_source).grid(row=0, column=2, padx=(0, 6), pady=3)
        self.load_tpl_btn = self.button(top, '工厂模板库…', self.select_part_template)
        self.load_tpl_btn.grid(row=0, column=3, padx=(0, 6), pady=3)
        self.read_part_btn = self.button(top, '读取当前尺寸', self.preview_part_dimensions, variant='primary')
        self.read_part_btn.grid(row=0, column=4, pady=3)

        # 2. 参数设置与信息卡
        param_card = self.card(v, padx=14, pady=10)
        param_card.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        param_card.columnconfigure(1, weight=1)

        self.label(param_card, '', textvariable=self.part_info_var, size=9, color_key='INK', wraplength=820, justify='left').grid(
            row=0, column=0, columnspan=5, sticky='w', pady=(0, 8)
        )

        row_dim = tk.Frame(param_card, bg=self._c('SURFACE'))
        row_dim.grid(row=1, column=0, columnspan=5, sticky='ew', pady=(0, 6))
        self.label(row_dim, '驱动尺寸', size=9, color_key='INK2').pack(side='left')
        self.part_dim_combo = ttk.Combobox(row_dim, textvariable=self.part_dim_var, state='readonly', width=28)
        self.part_dim_combo.pack(side='left', padx=(6, 14))
        self.label(row_dim, '接口核对方式', size=9, color_key='INK2').pack(side='left')
        ttk.Combobox(
            row_dim,
            textvariable=self.part_policy_var,
            state='readonly',
            values=('保持两端局部位置', '孔组保持居中'),
            width=18,
        ).pack(side='left', padx=(6, 0))

        row_len = tk.Frame(param_card, bg=self._c('SURFACE'))
        row_len.grid(row=2, column=0, columnspan=5, sticky='ew')
        self.label(row_len, '目标总长 (mm)', size=9, color_key='INK2').pack(side='left')
        self.numeric_entry(row_len, self.part_target_var, width=10).pack(side='left', padx=(6, 8))
        for delta in (-50, -20, 10, 20, 50, 100):
            self.button(
                row_len,
                f'{delta:+d}',
                lambda d=delta: self.apply_length_delta(d),
                variant='chip',
                padx=8,
                pady=2,
                size=8,
            ).pack(side='left', padx=(0, 4))
        self.part_exec_btn = self.button(row_len, '生成并重开核对副本', self.execute_part_resize, variant='primary', padx=14, pady=5)
        self.part_exec_btn.configure(state='disabled')
        self.part_exec_btn.pack(side='right')

        # 3. 7 项复验状态条
        checks_card = self.card(v, padx=12, pady=8)
        checks_card.grid(row=2, column=0, sticky='ew', pady=(0, 8))
        self.label(checks_card, '保存重开 7 项几何复验：', size=9, bold=True, color_key='INK2').pack(side='left', padx=(0, 8))
        for key, caption in _CHECK_ITEMS:
            badge = tk.Label(
                checks_card,
                text=f'○ {caption}',
                bg=self._c('SURFACE2'),
                fg=self._c('INK3'),
                highlightbackground=self._c('LINE'),
                highlightthickness=1,
                padx=9,
                pady=4,
                font=(self.family, 8),
            )
            badge.pack(side='left', padx=(0, 5))
            self._check_badges[key] = (badge, caption)

        # 4. 改前/改后投影包络对比画布 + 下游操作条
        cmp_card = self.card(v, padx=12, pady=8)
        cmp_card.grid(row=3, column=0, sticky='nsew')
        cmp_card.columnconfigure(0, weight=1)
        cmp_card.rowconfigure(1, weight=1)

        cmp_head = tk.Frame(cmp_card, bg=self._c('SURFACE'))
        cmp_head.grid(row=0, column=0, sticky='ew', pady=(0, 4))
        self.cmp_meta_var = tk.StringVar(value='蓝线=原件包络 · 橙虚线=副本包络 · 圆点=轴端/孔位圆柱面中心')
        self.label(cmp_head, '', textvariable=self.cmp_meta_var, size=8, color_key='INK2').pack(side='left')
        self.cmp_hover_var = tk.StringVar(value='悬停圆点查看直径与中心坐标')
        self.label(cmp_head, '', textvariable=self.cmp_hover_var, size=8, color_key='ACCENT').pack(side='right')

        self.cmp_canvas = tk.Canvas(
            cmp_card,
            bg=self._c('CANVAS_BG'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            height=170,
        )
        self.cmp_canvas.grid(row=1, column=0, sticky='nsew')
        self.cmp_canvas.bind('<Configure>', lambda _e: self._draw_comparison_canvas())

        cmp_actions = tk.Frame(cmp_card, bg=self._c('SURFACE'))
        cmp_actions.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        self.open_part_out_btn = self.button(cmp_actions, '打开结果目录', self.open_part_output)
        self.open_part_out_btn.configure(state='disabled')
        self.open_part_out_btn.pack(side='left', padx=(0, 6))
        self.save_tpl_btn = self.button(cmp_actions, '保存为工厂模板', self.save_part_template)
        self.save_tpl_btn.configure(state='disabled')
        self.save_tpl_btn.pack(side='left')
        self.send_part_draw_btn = self.button(cmp_actions, '送去一键出图 →', self.send_resized_to_delivery, variant='accent')
        self.send_part_draw_btn.configure(state='disabled')
        self.send_part_draw_btn.pack(side='right')

    def _build_batch_part_view(self) -> None:
        tk, ttk = self.tk, self.ttk
        v = self.batch_view
        v.columnconfigure(0, weight=1)
        v.rowconfigure(2, weight=1)

        # 1. 多文件选择卡片
        top = self.card(v, padx=14, pady=10)
        top.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        top.columnconfigure(0, weight=1)

        row_files = tk.Frame(top, bg=self._c('SURFACE'))
        row_files.grid(row=0, column=0, sticky='ew')
        self.label(row_files, '', textvariable=self.batch_files_summary_var, size=9, color_key='INK').pack(side='left', fill='x', expand=True)
        self.batch_clear_btn = self.button(row_files, '清空列表', self.clear_batch_parts, variant='chip', padx=9, pady=3, size=8)
        self.batch_clear_btn.pack(side='right', padx=(6, 0))
        self.batch_pick_btn = self.button(row_files, '选择多个 .SLDPRT…', self.choose_batch_parts, padx=10, pady=4)
        self.batch_pick_btn.pack(side='right', padx=(6, 0))
        self.batch_preview_btn = self.button(row_files, '批量读取尺寸预览', self.preview_batch_parts, variant='primary', padx=12, pady=4)
        self.batch_preview_btn.pack(side='right')

        # 2. 统一增量与驱动尺寸覆盖控制卡
        ctrl = self.card(v, padx=14, pady=10)
        ctrl.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        ctrl.columnconfigure(0, weight=1)

        r_delta = tk.Frame(ctrl, bg=self._c('SURFACE'))
        r_delta.grid(row=0, column=0, sticky='ew')
        self.label(r_delta, '统一长度增量 ΔL (mm)', size=9, color_key='INK2').pack(side='left')
        self.numeric_entry(r_delta, self.batch_delta_var, width=9).pack(side='left', padx=(6, 8))
        for d in (-100, -50, 50, 100, 150, 200):
            self.button(
                r_delta,
                f'{d:+d}',
                lambda val=d: self._set_batch_delta(val),
                variant='chip',
                padx=8,
                pady=2,
                size=8,
            ).pack(side='left', padx=(0, 4))
        ttk.Checkbutton(r_delta, text='孔组保持居中', variable=self.batch_centered_var, command=self.recompute_batch_plan).pack(side='left', padx=(10, 0))
        self.batch_replan_btn = self.button(r_delta, '重算改长规划', self.recompute_batch_plan, variant='accent', padx=10, pady=3, size=8)
        self.batch_replan_btn.pack(side='right')

        r_dim = tk.Frame(ctrl, bg=self._c('SURFACE'))
        r_dim.grid(row=1, column=0, sticky='ew', pady=(6, 0))
        self.label(r_dim, '选中件驱动尺寸指定：', size=8, color_key='INK2').pack(side='left')
        self.batch_dim_combo = ttk.Combobox(r_dim, textvariable=self.batch_dim_var, state='readonly', width=28)
        self.batch_dim_combo.pack(side='left', padx=(4, 6))
        self.batch_apply_dim_btn = self.button(r_dim, '应用到选中件', self._apply_batch_selected_dim, variant='chip', padx=8, pady=2, size=8)
        self.batch_apply_dim_btn.configure(state='disabled')
        self.batch_apply_dim_btn.pack(side='left')

        # 3. 批量规划与复验结果表
        mid = self.card(v, padx=10, pady=8)
        mid.grid(row=2, column=0, sticky='nsew')
        mid.columnconfigure(0, weight=1)
        mid.rowconfigure(0, weight=1)

        cols = ('part', 'before', 'target', 'dimension', 'status')
        self.batch_tree = ttk.Treeview(mid, columns=cols, show='headings', height=8, selectmode='browse')
        for key, heading, width in (
            ('part', '零件名称', 180),
            ('before', '原总长 (mm)', 105),
            ('target', '目标总长 (mm)', 110),
            ('dimension', '驱动尺寸', 165),
            ('status', '规划 / 复验状态', 260),
        ):
            self.batch_tree.heading(key, text=heading, anchor='w')
            self.batch_tree.column(key, width=width, anchor='w', stretch=(key == 'status'))
        self.batch_tree.grid(row=0, column=0, sticky='nsew')
        b_scroll = ttk.Scrollbar(mid, orient='vertical', command=self.batch_tree.yview)
        b_scroll.grid(row=0, column=1, sticky='ns')
        self.batch_tree.configure(yscrollcommand=b_scroll.set)
        self.batch_tree.bind('<<TreeviewSelect>>', self._on_batch_tree_select)

        # 4. 底部执行条
        bot = self.card(v, padx=12, pady=8)
        bot.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        bot.columnconfigure(0, weight=1)
        self.label(bot, '', textvariable=self.batch_status_var, size=9, color_key='INK2', wraplength=820, justify='left').grid(
            row=0, column=0, columnspan=4, sticky='w', pady=(0, 6)
        )
        act_row = tk.Frame(bot, bg=self._c('SURFACE'))
        act_row.grid(row=1, column=0, sticky='ew')
        self.batch_open_out_btn = self.button(act_row, '打开批量结果目录', self.open_batch_output)
        self.batch_open_out_btn.configure(state='disabled')
        self.batch_open_out_btn.pack(side='left', padx=(0, 6))
        self.batch_send_draw_btn = self.button(act_row, '全部副本送去一键出图 →', self.send_batch_to_delivery, variant='accent')
        self.batch_send_draw_btn.configure(state='disabled')
        self.batch_send_draw_btn.pack(side='left')
        self.batch_exec_btn = self.button(act_row, '确认批量生成副本并复验', self.execute_batch_resize, variant='primary', padx=14, pady=5)
        self.batch_exec_btn.configure(state='disabled')
        self.batch_exec_btn.pack(side='right')

    def _build_machine_view(self) -> None:
        tk, ttk = self.tk, self.ttk
        v = self.machine_view
        v.columnconfigure(0, weight=1)
        v.rowconfigure(2, weight=1)

        # 1. 直观输入卡片（零 JSON 输入框）
        top = self.card(v, padx=14, pady=10)
        top.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        top.columnconfigure(0, weight=1)

        r1 = tk.Frame(top, bg=self._c('SURFACE'))
        r1.grid(row=0, column=0, sticky='ew')
        for lbl, var, w in (
            ('改前箱宽 (mm)', self.before_w_var, 7),
            ('改后箱宽 (mm)', self.after_w_var, 7),
            ('输送段长 (mm)', self.conveyor_len_var, 7),
            ('滚筒间距 (mm)', self.roller_pitch_var, 6),
        ):
            self.label(r1, lbl, size=9, color_key='INK2').pack(side='left')
            self.numeric_entry(r1, var, width=w).pack(side='left', padx=(4, 10))

        self.run_machine_btn = self.button(r1, '测算改宽影响', self.run_widening_preview, variant='primary', padx=14, pady=5)
        self.run_machine_btn.pack(side='right')

        r2 = tk.Frame(top, bg=self._c('SURFACE'))
        r2.grid(row=1, column=0, sticky='ew', pady=(8, 0))
        self.label(r2, '常用改宽方案：', size=8, color_key='INK3').pack(side='left')
        for bw, aw in ((500, 600), (500, 700), (500, 800)):
            self.button(
                r2,
                f'{bw}→{aw}',
                lambda b=bw, a=aw: self._apply_widening_preset(b, a),
                variant='chip',
                padx=8,
                pady=2,
                size=8,
            ).pack(side='left', padx=(0, 5))

        self.binder_btn = self.button(r2, '打开真实总装母体映射…', self.open_master_binder, variant='accent')
        self.binder_btn.pack(side='right')
        self.interference_preflight_btn = self.button(r2, '3D 干涉预检', self.run_machine_interference_preflight, variant='chip', padx=10, pady=3)
        self.interference_preflight_btn.pack(side='right', padx=(0, 6))

        r3 = tk.Frame(top, bg=self._c('SURFACE'))
        r3.grid(row=2, column=0, sticky='ew', pady=(6, 0))
        self.label(r3, '工程选型与校核：', size=8, color_key='INK3').pack(side='left')
        self.drive_sel_btn = self.button(r3, '输送线动力选型…', self.open_conveyor_drive_dialog, variant='chip', padx=9, pady=2, size=8)
        self.drive_sel_btn.pack(side='left', padx=(2, 6))
        self.std_mobilize_btn = self.button(
            r3,
            '外部标准件活动化 (STEP/SLDASM)…',
            self.open_standard_part_mobilizer_dialog,
            variant='outline_accent',
            padx=9,
            pady=2,
            size=8,
        )
        self.std_mobilize_btn.pack(side='left', padx=(0, 6))
        self.hole_stackup_btn = self.button(r3, '孔位 / 公差链…', self.open_clearance_stackup_dialog, variant='chip', padx=9, pady=2, size=8)
        self.hole_stackup_btn.pack(side='left', padx=(0, 6))
        self.resize_toolbox_btn = self.build_page_toolbox_menu_button(
            r3,
            page_key='resize',
            label='🧰 更多选型与力学校核 ▾',
        )
        self.resize_toolbox_btn.pack(side='right')

        # 2. 影响 KPI  strip
        kpi_row = tk.Frame(v, bg=self._c('BG'))
        kpi_row.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        self.machine_kpis: dict[str, Any] = {}
        for idx, (key, title, tone) in enumerate((
            ('affected', '需联动改型零件', 'accent'),
            ('reusable', '锁定外购 / 保持不变', 'ok'),
            ('conflicts', '规则冲突 / 拦截项', 'danger'),
        )):
            kpi_row.columnconfigure(idx, weight=1, uniform='machine_kpi')
            box, var, _ = self.kpi_pill(kpi_row, title, '0', tone=tone)
            box.grid(row=0, column=idx, sticky='ew', padx=(0, 8) if idx < 2 else 0)
            self.machine_kpis[key] = var

        # 3. 结果表格与说明
        mid = self.card(v, padx=10, pady=8)
        mid.grid(row=2, column=0, sticky='nsew')
        mid.columnconfigure(0, weight=1)
        mid.rowconfigure(1, weight=1)

        self.label(mid, '', textvariable=self.machine_status_var, size=9, color_key='INK2', wraplength=840, justify='left').grid(
            row=0, column=0, columnspan=2, sticky='w', pady=(0, 6)
        )

        cols = ('part', 'module', 'kind', 'action', 'detail')
        self.machine_tree = ttk.Treeview(mid, columns=cols, show='headings', height=8, selectmode='browse')
        for key, heading, width in (
            ('part', '零件 / 组件', 135),
            ('module', '所属模块', 100),
            ('kind', '性质', 95),
            ('action', '处理方式', 110),
            ('detail', '影响说明 / 规则结论', 360),
        ):
            self.machine_tree.heading(key, text=heading, anchor='w')
            self.machine_tree.column(key, width=width, anchor='w', stretch=(key == 'detail'))
        self.machine_tree.grid(row=1, column=0, sticky='nsew')
        m_scroll = ttk.Scrollbar(mid, orient='vertical', command=self.machine_tree.yview)
        m_scroll.grid(row=1, column=1, sticky='ns')
        self.machine_tree.configure(yscrollcommand=m_scroll.set)

        self.machine_conflict_label = self.label(
            mid,
            '',
            textvariable=self.machine_conflict_var,
            size=9,
            color_key='WARN',
            wraplength=840,
            justify='left',
        )
        self.machine_conflict_label.grid(row=2, column=0, columnspan=2, sticky='w', pady=(6, 0))

        # 4. 默认折叠的高级工程核验抽屉（JSON / F1-F5 仅在展开后可见）
        adv_bar = tk.Frame(v, bg=self._c('BG'))
        adv_bar.grid(row=3, column=0, sticky='ew', pady=(8, 0))
        self.adv_toggle_btn = self.button(
            adv_bar,
            '▸ 高级工程核验（导入自定义规则 JSON / 特征快照 / 配合诊断 / 图纸同步）',
            self.toggle_advanced_drawer,
            variant='chip',
            padx=10,
            pady=4,
            size=8,
        )
        self.adv_toggle_btn.pack(anchor='w')

        self.adv_drawer = self.card(v, padx=12, pady=8)
        self.adv_drawer.columnconfigure(1, weight=1)
        self.label(self.adv_drawer, '自定义规则 JSON', size=8, color_key='INK2').grid(row=0, column=0, sticky='w', pady=2)
        ttk.Entry(self.adv_drawer, textvariable=self.custom_rules_var).grid(row=0, column=1, sticky='ew', padx=6, pady=2)
        self.button(self.adv_drawer, '选择…', lambda: self._pick_json(self.custom_rules_var, '选择设计规则 JSON'), padx=8, pady=2, size=8).grid(row=0, column=2, pady=2)

        self.label(self.adv_drawer, '自定义目录 JSON', size=8, color_key='INK2').grid(row=1, column=0, sticky='w', pady=2)
        ttk.Entry(self.adv_drawer, textvariable=self.custom_catalog_var).grid(row=1, column=1, sticky='ew', padx=6, pady=2)
        self.button(self.adv_drawer, '选择…', lambda: self._pick_json(self.custom_catalog_var, '选择装配目录 JSON'), padx=8, pady=2, size=8).grid(row=1, column=2, pady=2)

        adv_btns = tk.Frame(self.adv_drawer, bg=self._c('SURFACE'))
        adv_btns.grid(row=2, column=0, columnspan=3, sticky='ew', pady=(6, 0))
        self.button(adv_btns, '恢复内置 QL-5050PX 规则', self._clear_custom_rules, variant='chip', padx=8, pady=3, size=8).pack(side='left')
        self.button(
            adv_btns,
            '切换到内嵌离线核验台（F1–F5）',
            lambda: self.switch_submode('verify'),
            variant='accent',
            padx=10,
            pady=3,
            size=8,
        ).pack(side='right')
        # 默认隐藏抽屉
        self.adv_drawer.grid_remove()

    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        self.machine_tree.tag_configure('affected', foreground=tokens['ACCENT'])
        self.machine_tree.tag_configure('conflict', foreground=tokens['DANGER'])
        self.machine_tree.tag_configure('reuse', foreground=tokens['INK2'])
        self.apply_tree_stripes(self.machine_tree)
        if hasattr(self, 'batch_tree'):
            self.batch_tree.tag_configure('ready', foreground=tokens['OK'])
            self.batch_tree.tag_configure('blocked', foreground=tokens['WARN'])
            self.batch_tree.tag_configure('failed', foreground=tokens['DANGER'])
            self.apply_tree_stripes(self.batch_tree)
        self._draw_comparison_canvas()
        if hasattr(self, 'mode_part_btn'):
            self.switch_submode(self.active_mode)

    def _ensure_verify_panel(self) -> dict[str, Any]:
        if self.verify_controls is None:
            from ui.resize_workbench import build_resize_workbench_panel

            host = self.frame.winfo_toplevel()
            self.verify_controls = build_resize_workbench_panel(
                self.verify_view,
                host_window=host,
                journal=getattr(self.ctx, 'journal', None),
            )
        return self.verify_controls

    def switch_submode(self, mode: str) -> None:
        self.active_mode = mode if mode in {'part', 'batch_part', 'machine', 'verify'} else 'part'
        track_bg = self.tokens.get('NAV_TRACK', self._c('SURFACE2'))
        active_bg = self.tokens.get('NAV_ACTIVE', self._c('SURFACE'))
        active_fg = self.tokens.get('NAV_INK_ACTIVE', self._c('ACCENT'))
        hover_bg = self.tokens.get('NAV_HOVER', self._c('SURFACE3'))
        idle_fg = self.tokens.get('NAV_INK', self._c('INK2'))
        for m_key, btn in (
            ('part', self.mode_part_btn),
            ('batch_part', self.mode_batch_btn),
            ('machine', self.mode_machine_btn),
            ('verify', self.mode_verify_btn),
        ):
            on = (self.active_mode == m_key)
            btn._sw_glass_style = 'segment_active' if on else 'flat'
            btn._sw_border = self._c('LINE') if on else track_bg
            btn._idle_bg = active_bg if on else track_bg
            btn._hover_bg = active_bg if on else hover_bg
            btn._pressed_bg = active_bg
            btn.configure(
                bg=btn._idle_bg,
                fg=active_fg if on else idle_fg,
                activebackground=btn._hover_bg,
                activeforeground=active_fg if on else idle_fg,
                font=(self.family, 9, 'bold' if on else 'normal'),
            )
        for view in (self.part_view, self.batch_view, self.machine_view, self.verify_view):
            view.grid_forget()
        if self.active_mode == 'part':
            self.part_view.grid(row=0, column=0, sticky='nsew')
        elif self.active_mode == 'batch_part':
            self.batch_view.grid(row=0, column=0, sticky='nsew')
        elif self.active_mode == 'machine':
            self.machine_view.grid(row=0, column=0, sticky='nsew')
        else:
            self._ensure_verify_panel()
            self.verify_view.grid(row=0, column=0, sticky='nsew')

    def accept_handoff(self, payload: dict[str, Any] | None = None) -> None:
        if not isinstance(payload, dict) or self.is_busy():
            return
        models = payload.get('models')
        if isinstance(models, (list, tuple)) and models:
            self.set_batch_sources([str(m) for m in models if str(m).strip()])
            self.switch_submode('batch_part')
            return
        src = str(payload.get('source') or '').strip()
        if src:
            suffix = Path(src).suffix.casefold()
            if suffix == '.sldasm':
                self.assembly_source_var.set(src)
                if hasattr(self.ctx, 'record_recent_item'):
                    self.ctx.record_recent_item('assembly', src)
                self.switch_submode('machine')
                self.machine_status_var.set(f"已带入总装：{Path(src).name} · 请测算改宽影响或点击「打开真实总装母体映射…」标定参数。")
            else:
                if src != self.part_source_var.get():
                    if self.part_source_var.get().strip():
                        self.part_state['delta'] = None
                    self.part_source_var.set(src)
                if hasattr(self.ctx, 'record_recent_item'):
                    self.ctx.record_recent_item('part', src)
                self.switch_submode('part')
        req_mode = payload.get('submode') or payload.get('mode')
        if req_mode in {'part', 'batch_part', 'machine', 'verify'}:
            self.switch_submode(str(req_mode))

    # ---- Mode 1 逻辑 ----
    def _part_source_changed(self, *_args: Any) -> None:
        if self.part_state.get('preview'):
            self.part_state['delta'] = None
        self.part_state.update(preview=None, output=None, template=None, comparison=None, copy=None)
        self.part_target_var.set('')
        self.part_dim_var.set('')
        self.part_dim_combo.configure(values=[])
        self._reset_check_badges()
        self._draw_comparison_canvas()
        self._sync_part_buttons()
        self.part_info_var.set('请点击「读取当前尺寸」核对所选原件。')

    def choose_part_source(self) -> None:
        from tkinter import filedialog
        if self.is_busy():
            return
        chosen = filedialog.askopenfilename(parent=self.frame, title='选择 .SLDPRT 原件', filetypes=[('SolidWorks 零件', '*.sldprt')])
        if chosen:
            self.accept_handoff({'source': chosen})

    def apply_length_delta(self, delta: float) -> None:
        self.part_state['delta'] = delta
        reviewed = self.part_state.get('preview')
        if reviewed and 'span_mm' in reviewed and 'axis' in reviewed:
            base = float(reviewed['span_mm'][reviewed['axis']])
            self.part_target_var.set(f'{base + delta:g}')
        else:
            self.part_target_var.set('')
            self.part_info_var.set(f'已记下长度调整 {delta:+g} mm。请选择原件并读取当前尺寸。')

    def _reset_check_badges(self) -> None:
        t = self.tokens
        for badge, caption in self._check_badges.values():
            badge.configure(text=f'○ {caption}', bg=t['SURFACE2'], fg=t['INK3'])

    def _sync_part_buttons(self) -> None:
        busy = self._busy_flag
        self.part_source_entry.configure(state='readonly' if busy else 'normal')
        has_src = bool(self.part_source_var.get().strip())
        has_preview = self.part_state.get('preview') is not None
        has_output = bool(self.part_state.get('output'))
        has_copy = bool(self.part_state.get('copy') and Path(str(self.part_state['copy'])).is_file())
        self.read_part_btn.configure(state='disabled' if busy or not has_src else 'normal')
        self.load_tpl_btn.configure(state='disabled' if busy else 'normal')
        self.part_exec_btn.configure(state='disabled' if busy or not has_preview else 'normal')
        self.save_tpl_btn.configure(state='disabled' if busy or not has_preview else 'normal')
        self.open_part_out_btn.configure(state='disabled' if busy or not has_output else 'normal')
        self.send_part_draw_btn.configure(state='disabled' if busy or not has_copy else 'normal')
        if hasattr(self, 'batch_preview_btn'):
            has_sources = bool(self.batch_sources)
            has_ready = bool(self.batch_plan and int(self.batch_plan.get('ready_count') or 0) > 0)
            b_res = self.batch_result if isinstance(self.batch_result, dict) else None
            has_b_out = bool(b_res and b_res.get('out_dir') and Path(str(b_res['out_dir'])).is_dir())
            has_b_copies = bool(b_res and any(r.get('copy') for r in (b_res.get('results') or ())))
            self.batch_preview_btn.configure(state='disabled' if busy or not has_sources else 'normal')
            self.batch_pick_btn.configure(state='disabled' if busy else 'normal')
            self.batch_clear_btn.configure(state='disabled' if busy or not has_sources else 'normal')
            self.batch_replan_btn.configure(state='disabled' if busy or not self.batch_previews else 'normal')
            self.batch_exec_btn.configure(state='disabled' if busy or not has_ready else 'normal')
            self.batch_open_out_btn.configure(state='disabled' if busy or not has_b_out else 'normal')
            self.batch_send_draw_btn.configure(state='disabled' if busy or not has_b_copies else 'normal')

    def _ensure_sw_exe(self) -> str:
        from tkinter import filedialog
        sw = self.ctx.sw_exe
        if sw:
            return sw
        chosen = filedialog.askopenfilename(parent=self.frame, title='请选择本机 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
        if chosen:
            self.ctx.sw_exe = chosen
            self.ctx.save_preferences()
        return chosen

    def preview_part_dimensions(self) -> None:
        from tkinter import messagebox
        src = self.part_source_var.get().strip()
        if not src:
            messagebox.showerror('请选择零件', '请先选择 .SLDPRT 文件。', parent=self.frame)
            return
        sw_exe = self._ensure_sw_exe()
        if not sw_exe:
            return
        self.part_state.update(preview=None, output=None, comparison=None, copy=None)
        self._reset_check_badges()
        self._draw_comparison_canvas()
        self._dispatch_part('preview', '正在连接独立 SolidWorks 会话读取原件尺寸…', lambda: self._call_resize('preview', src, sw_exe))

    @staticmethod
    def _available_preview_dims(preview: dict[str, Any]) -> dict[str, float]:
        merged: dict[str, float] = {}
        for k, v in (preview.get('candidates') or {}).items():
            merged[k] = float(v)
        for k, v in (preview.get('all_linear_dimensions') or {}).items():
            if k not in merged:
                merged[k] = float(v)
        return merged

    def apply_part_preview(self, result: dict[str, Any]) -> bool:
        self.part_state['preview'] = result
        candidates = dict(result.get('candidates') or {})
        available = self._available_preview_dims(result)
        names = tuple(available.keys())
        self.part_dim_combo.configure(values=names)
        if len(candidates) == 1:
            self.part_dim_var.set(next(iter(candidates)))
        elif not candidates and names:
            self.part_dim_var.set(names[0])
        elif len(candidates) > 1:
            self.part_dim_var.set('')
        else:
            self.part_dim_var.set('')

        tpl = self.part_state.get('template')
        if tpl is not None:
            if (
                result.get('source_sha256') != tpl.get('source_sha256')
                or result.get('configuration') != tpl.get('configuration')
                or tpl.get('dimension') not in names
            ):
                self.part_state['preview'] = None
                self.part_dim_var.set('')
                self.part_info_var.set('模板来源、配置或驱动尺寸与实机读回不一致，请重新选择原件。')
                self._sync_part_buttons()
                return False
            self.part_dim_var.set(tpl['dimension'])

        length = float(result['span_mm'][result['axis']])
        if self.part_state.get('delta') is not None:
            self.part_target_var.set(f"{length + float(self.part_state['delta']):g}")
        elif not self.part_target_var.get().strip():
            self.part_target_var.set(f'{length:g}')

        if candidates:
            self.part_info_var.set(f"当前配置 {result['configuration']}，实测实体总长 {length:g} mm。请确认驱动尺寸与目标总长。")
        else:
            chosen = self.part_dim_var.get().strip()
            chosen_tip = f'（默认已选：{chosen} = {available[chosen]:g} mm）' if chosen in available else ''
            self.part_info_var.set(
                f"当前配置 {result['configuration']}，实测总长 {length:g} mm；未找到等于总长的单一尺寸，"
                f"已列出 {len(names)} 个线性尺寸{chosen_tip}，选中后将按总长差值联动加减。"
            )
        self._sync_part_buttons()
        return True

    def execute_part_resize(self) -> None:
        from tkinter import filedialog, messagebox
        from existing_part_resize import compute_target_dimension_value

        reviewed = self.part_state.get('preview')
        if not reviewed:
            return
        dim_name = self.part_dim_var.get().strip()
        policy = self.part_policy_var.get().strip()
        try:
            length = float(self.part_target_var.get().strip())
            dim_plan = compute_target_dimension_value(reviewed, dim_name, length)
        except (ValueError, TypeError) as exc:
            messagebox.showerror('请核对尺寸', str(exc) or '请选择驱动尺寸并输入有效的目标总长（mm）。', parent=self.frame)
            return
        sw_exe = self._ensure_sw_exe()
        if not sw_exe:
            return
        dest_parent = filedialog.askdirectory(
            parent=self.frame,
            title='选择新副本结果保存目录',
            initialdir=self.ctx.output_parent or None,
        )
        if not dest_parent:
            return
        out_root = Path(dest_parent) / ('原件改型-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        if dim_plan['mode'] == 'manual_delta_dimension':
            dim_line = (
                f"目标总长：{dim_plan['before_total_mm']:g} → {length:g} mm（差值 {dim_plan['delta_mm']:+g} mm）\n"
                f"联动尺寸 {dim_name}：{dim_plan['dim_before_mm']:g} → {dim_plan['dim_target_mm']:g} mm"
            )
        else:
            dim_line = f"{dim_name}：{dim_plan['dim_before_mm']:g} → {dim_plan['dim_target_mm']:g} mm"
        if not messagebox.askyesno(
            '确认在工作副本执行改长',
            f"{Path(reviewed['source']).name}\n{dim_line}\n接口核对：{policy}\n\n原件保持只读，结果写入新目录。",
            parent=self.frame,
        ):
            return
        self._dispatch_part(
            'resize',
            '正在副本执行改长、保存重开并做逐项几何与接口核验…',
            lambda: self._call_resize('resize', reviewed, dim_name, length, policy == '孔组保持居中', str(out_root), sw_exe),
        )

    @staticmethod
    def _call_resize(action: str, *args: Any) -> Any:
        from existing_part_resize import call_resize_worker
        return call_resize_worker(action, *args)

    def _dispatch_part(self, kind: str, msg: str, fn: Callable[[], Any]) -> None:
        if self.is_busy():
            return
        if hasattr(self.ctx, 'acquire_cad_lock'):
            ok, reason = self.ctx.acquire_cad_lock(
                'resize',
                f'模型改型 ({kind})',
                is_alive=lambda: bool(self._busy_flag),
            )
            if not ok:
                self.part_info_var.set(reason)
                return
            self._holds_cad_lock = True
        self._busy_flag = True
        self.part_info_var.set(msg)
        self._sync_part_buttons()

        def worker() -> None:
            try:
                self._part_queue.put((kind, fn(), None))
            except Exception as exc:
                self._part_queue.put((kind, None, exc))

        Thread(target=worker, daemon=True, name=f'resize-page-{kind}').start()
        self.frame.after(90, self._poll_part)

    def _try_acquire_cad_lock(self, desc: str) -> bool:
        if not hasattr(self.ctx, 'acquire_cad_lock'):
            self._busy_flag = True
            return True
        ok, reason = self.ctx.acquire_cad_lock(
            'resize',
            desc,
            is_alive=lambda: bool(self._busy_flag),
        )
        if not ok:
            if hasattr(self, 'machine_status_var'):
                self.machine_status_var.set(reason)
            if hasattr(self, 'part_info_var'):
                self.part_info_var.set(reason)
            return False
        self._holds_cad_lock = True
        self._busy_flag = True
        return True

    def _release_cad_lock(self) -> None:
        self._busy_flag = False
        if getattr(self, '_holds_cad_lock', False):
            self._holds_cad_lock = False
            if hasattr(self.ctx, 'release_cad_lock'):
                self.ctx.release_cad_lock('resize')

    def _poll_part(self) -> None:
        if not self.frame.winfo_exists():
            self._release_cad_lock()
            return
        try:
            kind, result, error = self._part_queue.get_nowait()
        except Empty:
            if self._busy_flag:
                self.frame.after(100, self._poll_part)
            return
        self._busy_flag = False
        held_lock = self._holds_cad_lock
        task_id = None
        if held_lock and hasattr(self.ctx, 'active_cad_job'):
            aj = self.ctx.active_cad_job()
            task_id = str(aj['task_id']) if isinstance(aj, dict) and aj.get('task_id') else None
        if held_lock and hasattr(self.ctx, 'release_cad_lock'):
            self._holds_cad_lock = False
            self.ctx.release_cad_lock('resize')
        if error is not None:
            from tkinter import messagebox
            self._journal_exc('existing_part_resize_failed', error, phase=kind)
            self.part_info_var.set(f'处理失败：{error}')
            if kind.startswith('batch_') and hasattr(self, 'batch_status_var'):
                self.batch_status_var.set(f'批量处理失败：{error}')
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event('resize', f'模型改型 ({kind})', 'failed', detail=str(error), task_id=task_id)
            messagebox.showerror('处理失败', str(error), parent=self.frame)
            self._sync_part_buttons()
            return

        if kind == 'preview':
            self.apply_part_preview(result)
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event('resize', '模型改型 · 尺寸只读预览', 'finished', task_id=task_id)
        elif kind == 'interference':
            self.apply_interference_preflight_result(result)
            if hasattr(self.ctx, 'record_task_event'):
                out_dir = str(Path(str(result.get('report_path') or '')).parent) if isinstance(result, dict) and result.get('report_path') else ''
                self.ctx.record_task_event('resize', '整机 3D 干涉预检', 'finished', output_dir=out_dir, task_id=task_id)
        elif kind == 'batch_preview':
            self.apply_batch_previews(result)
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event('resize', '多件批量尺寸只读预览', 'finished', task_id=task_id)
        elif kind == 'batch_execute':
            self.apply_batch_execution_result(result)
            if hasattr(self.ctx, 'record_task_event'):
                out_dir = str(result.get('out_dir') or '') if isinstance(result, dict) else ''
                st = 'finished' if isinstance(result, dict) and result.get('status') == 'verified' else 'needs_review'
                self.ctx.record_task_event('resize', '多件联动批量改长副本', st, output_dir=out_dir, task_id=task_id)
        else:
            self.apply_resize_result(result)
            if hasattr(self.ctx, 'record_task_event'):
                cpath = str(result.get('copy') or '') if isinstance(result, dict) else ''
                out_dir = str(Path(cpath).parent) if cpath else ''
                st = 'finished' if isinstance(result, dict) and result.get('status') == 'verified' else 'needs_review'
                self.ctx.record_task_event('resize', '原件副本改长与 7 项复验', st, output_dir=out_dir, task_id=task_id)
        self._sync_part_buttons()

    def apply_resize_result(self, result: dict[str, Any]) -> None:
        """更新单件改长后的 7 项复验徽章与投影对照图（支持单测离线校验）。"""
        copy_path = result.get('copy')
        self.part_state['copy'] = copy_path
        self.part_state['output'] = str(Path(copy_path).parent) if copy_path else None
        self.part_state['comparison'] = result.get('comparison')
        self._journal('existing_part_resize_finished', result=result)

        checks = result.get('checks') or {}
        t = self.tokens
        for key, (badge, caption) in self._check_badges.items():
            if key in checks:
                ok = bool(checks[key])
                badge.configure(
                    text=('✓ ' if ok else '✕ ') + caption,
                    bg=t['OK_SOFT'] if ok else t['DANGER_SOFT'],
                    fg=t['OK'] if ok else t['DANGER'],
                )
            else:
                badge.configure(text=f'○ {caption}', bg=t['SURFACE2'], fg=t['INK3'])

        status_map = {
            'verified': '保存重开 7 项复验全部通过（未批准投产，仍待人工核验）',
            'needs_review': '副本已生成，部分核对未通过，请查看红标项',
            'failed': '改型失败，请核对原因',
        }
        msg = status_map.get(result.get('status', ''), str(result.get('status', '')))
        deviations = result.get('deviations') or []
        if deviations:
            summary = '；'.join(str(d.get('message') or d.get('label') or d.get('item', '')) for d in deviations[:2])
            msg += ' · ' + summary
        if result.get('error'):
            msg += ' · ' + str(result['error'])
        self.part_info_var.set(msg)
        self._draw_comparison_canvas()
        self._sync_part_buttons()

    def _draw_comparison_canvas(self) -> None:
        c = self.cmp_canvas
        t = self.tokens
        c.delete('all')
        comp = self.part_state.get('comparison')
        if not isinstance(comp, dict) or 'original' not in comp or 'resized' not in comp:
            w = max(c.winfo_width(), 240)
            h = max(c.winfo_height(), 120)
            c.create_text(w / 2, h / 2, text='执行「生成并重开核对副本」后，在此显示原件与副本的包络及孔端对齐图', fill=t['INK3'], font=(self.family, 9))
            return

        orig, resz = comp['original'], comp['resized']
        ax, ay, bx, by = orig['bounds_mm']
        cx, cy, dx, dy = resz['bounds_mm']
        lowx, highx = min(ax, cx), max(bx, dx)
        lowy, highy = min(ay, cy), max(by, dy)
        cw = max(c.winfo_width(), 360)
        ch = max(c.winfo_height(), 150)
        scale = min(max(1.0, cw - 70) / max(1e-6, highx - lowx), max(1.0, ch - 55) / max(1e-6, highy - lowy))

        def pt(x: float, y: float) -> tuple[float, float]:
            return 35 + (x - lowx) * scale, 18 + (highy - y) * scale

        for data, color, dashed in ((orig, t['ACCENT'], None), (resz, t['WARN'], (6, 3))):
            x0, y0, x1, y1 = data['bounds_mm']
            c.create_rectangle(*pt(x0, y0), *pt(x1, y1), outline=color, dash=dashed, width=2)
            for x, y, dia in data.get('cylinder_markers') or ():
                px, py = pt(x, y)
                item = c.create_oval(px - 4, py - 4, px + 4, py + 4, outline=color, width=2)
                c.tag_bind(
                    item,
                    '<Enter>',
                    lambda _e, d=dia, xx=x, yy=y: self.cmp_hover_var.set(f'Φ{d:g} mm · 中心 ({xx:g}, {yy:g}) mm'),
                )
        aligned = '孔组居中' if comp.get('alignment') == 'center' else '始端对齐'
        c.create_text(
            35,
            ch - 14,
            anchor='w',
            text=f"{comp.get('axis', 'X')} 轴向总长 {bx - ax:g} → {dx - cx:g} mm（{aligned}）",
            fill=t['INK'],
            font=(self.family, 8, 'bold'),
        )

    def select_part_template(self) -> None:
        from tkinter import messagebox
        from factory_part_templates import list_part_templates, require_current_template, templates_directory
        rows = list_part_templates(templates_directory())
        if not rows:
            messagebox.showinfo('工厂模板库', '请先读取一份原件并确认驱动尺寸后保存模板。', parent=self.frame)
            return
        from ui.apple_ui import present_modal_dialog
        picker = self.tk.Toplevel(self.frame)
        picker.title('选择工厂模板')
        lb = self.tk.Listbox(picker, width=62, height=11, exportselection=False)
        lb.pack(fill='both', expand=True, padx=12, pady=12)
        for row in rows:
            lb.insert('end', f"{row['name']} · {row['revision']}　{Path(row['source']).name}")

        def _close_picker() -> None:
            try:
                picker.grab_release()
            except Exception:
                pass
            try:
                if picker.winfo_exists():
                    picker.destroy()
            except Exception:
                pass

        def apply() -> None:
            sel = lb.curselection()
            if not sel:
                return
            tpl = rows[sel[0]]
            try:
                path = require_current_template(tpl)
            except (OSError, ValueError) as exc:
                messagebox.showerror('模板需复核', str(exc), parent=picker)
                return
            self.part_source_var.set(str(path))
            self.part_state.update(preview=None, output=None, template=tpl, comparison=None, copy=None)
            self.part_dim_combo.configure(values=[])
            self.part_dim_var.set('')
            self.part_policy_var.set(tpl['policy'])
            self.part_info_var.set('已选工厂模板，请点击「读取当前尺寸」核对一致后改型。')
            self._sync_part_buttons()
            _close_picker()

        self.button(picker, '使用模板', apply, variant='primary').pack(pady=(0, 10))
        lb.bind('<Double-1>', lambda _e: apply())
        picker.protocol('WM_DELETE_WINDOW', _close_picker)
        picker.bind('<Escape>', lambda _e: _close_picker())
        present_modal_dialog(picker, self.frame, focus_widget=lb, modal=True)

    def save_part_template(self) -> None:
        from tkinter import messagebox, simpledialog
        from factory_part_templates import register_part_template, templates_directory
        preview = self.part_state.get('preview')
        if not preview:
            return
        name = simpledialog.askstring('保存工厂模板', '模板名称', parent=self.frame, initialvalue=Path(self.part_source_var.get()).stem)
        if not name:
            return
        rev = simpledialog.askstring('保存工厂模板', '版次', parent=self.frame, initialvalue='01')
        if not rev:
            return
        try:
            entry = register_part_template(
                templates_directory(),
                name=name,
                revision=rev,
                preview=preview,
                dimension=self.part_dim_var.get(),
                policy=self.part_policy_var.get(),
            )
            self.part_info_var.set(f"已保存工厂模板：{entry['name']} · {entry['revision']}")
            self._journal('factory_part_template_saved', name=entry['name'], revision=entry['revision'])
        except (OSError, ValueError) as exc:
            messagebox.showerror('保存模板失败', str(exc), parent=self.frame)

    def open_part_output(self) -> None:
        from tkinter import messagebox
        out = self.part_state.get('output')
        if out:
            try:
                self.ctx.open_in_explorer(out)
            except Exception as exc:
                messagebox.showerror('无法打开目录', str(exc), parent=self.frame)

    def send_resized_to_delivery(self) -> None:
        copy_path = self.part_state.get('copy')
        if copy_path:
            self.ctx.navigate('delivery', {'models': [str(copy_path)]})

    # ---- Mode 4: 多件联动批量改长 ----
    def set_batch_sources(self, paths: list[str] | tuple[str, ...]) -> None:
        uniq = list(dict.fromkeys(str(Path(p).expanduser().resolve()) for p in paths if str(p).strip()))
        self.batch_sources = uniq
        self.batch_previews = {}
        self.batch_dim_overrides = {}
        self.batch_plan = None
        self.batch_result = None
        if not uniq:
            self.batch_files_summary_var.set('未选择多件零件（支持多选 .SLDPRT 或直接拖入多件零件）')
        elif len(uniq) == 1:
            self.batch_files_summary_var.set(f'已选 1 件：{Path(uniq[0]).name}（可继续添加多件）')
        else:
            self.batch_files_summary_var.set(f'已选 {len(uniq)} 件：{Path(uniq[0]).name}、{Path(uniq[1]).name} 等')
        self._render_batch_tree()
        self._sync_part_buttons()

    def choose_batch_parts(self) -> None:
        from tkinter import filedialog
        if self.is_busy():
            return
        chosen = filedialog.askopenfilenames(
            parent=self.frame,
            title='选择多个待联动改长的 .SLDPRT 零件',
            filetypes=[('SolidWorks 零件', '*.sldprt')],
        )
        if chosen:
            self.set_batch_sources(list(chosen))

    def clear_batch_parts(self) -> None:
        if self.is_busy():
            return
        self.set_batch_sources([])
        self.batch_status_var.set('已清空多件改长列表。')

    def _set_batch_delta(self, delta: float) -> None:
        self.batch_delta_var.set(f'{delta:g}')
        if self.batch_previews:
            self.recompute_batch_plan()

    def preview_batch_parts(self) -> None:
        from tkinter import messagebox
        if not self.batch_sources:
            messagebox.showwarning('请选择零件', '请先选择 1 个或多个 .SLDPRT 文件。', parent=self.frame)
            return
        sw_exe = self._ensure_sw_exe()
        if not sw_exe:
            return
        sources = list(self.batch_sources)

        def op() -> list[dict[str, Any]]:
            return [self._call_resize('preview', src, sw_exe) for src in sources]

        self.batch_status_var.set(f'正在批量只读读取 {len(sources)} 件零件尺寸与候选维度…')
        self._dispatch_part('batch_preview', f'正在批量读取 {len(sources)} 件 .SLDPRT 只读尺寸预览…', op)

    def apply_batch_previews(self, previews: list[dict[str, Any]]) -> dict[str, Any] | None:
        self.batch_previews = {str(p['source']): p for p in previews if isinstance(p, dict) and p.get('source')}
        return self.recompute_batch_plan()

    def recompute_batch_plan(self) -> dict[str, Any] | None:
        from batch_part_resize import plan_batch_delta_resize
        if not self.batch_previews:
            self.batch_plan = None
            self._render_batch_tree()
            self._sync_part_buttons()
            return None
        try:
            delta_val = float(self.batch_delta_var.get().strip())
        except ValueError:
            self.batch_status_var.set('请输入有效的统一长度增量 ΔL（mm），例如 +150 或 -50。')
            return None
        ordered = [self.batch_previews[s] for s in self.batch_sources if s in self.batch_previews]
        if not ordered:
            ordered = list(self.batch_previews.values())
        plan = plan_batch_delta_resize(
            ordered,
            delta_mm=delta_val,
            dim_overrides=self.batch_dim_overrides,
            keep_holes_centered=bool(self.batch_centered_var.get()),
        )
        self.batch_plan = plan
        self._render_batch_tree()
        self.batch_status_var.set(
            f"规划就绪（ΔL={delta_val:+g} mm）：可执行 {plan['ready_count']} 件，待指定尺寸/拦截 {plan['blocked_count']} 件（未写入 CAD）。"
        )
        self._sync_part_buttons()
        return plan

    def _render_batch_tree(self) -> None:
        if not hasattr(self, 'batch_tree'):
            return
        self.batch_tree.delete(*self.batch_tree.get_children())
        if self.batch_plan and self.batch_plan.get('items'):
            for item in self.batch_plan['items']:
                st = str(item.get('status') or '')
                tag = 'ready' if st == 'ready' else ('failed' if st == 'invalid' else 'blocked')
                status_txt = f"就绪 · {item.get('reason', '')}" if st == 'ready' else f"待处理 · {item.get('reason', '')}"
                self.batch_tree.insert(
                    '',
                    'end',
                    iid=str(item['source']),
                    values=(
                        item.get('part_name', ''),
                        f"{item['before_total_mm']:g}",
                        f"{item['target_total_mm']:g}",
                        item.get('dimension') or '（待指定）',
                        status_txt,
                    ),
                    tags=(tag,),
                )
        else:
            for src in self.batch_sources:
                self.batch_tree.insert('', 'end', iid=src, values=(Path(src).name, '—', '—', '—', '待读取预览'), tags=('blocked',))
        self.batch_tree.tag_configure('ready', foreground=self._c('OK'))
        self.batch_tree.tag_configure('blocked', foreground=self._c('WARN'))
        self.batch_tree.tag_configure('failed', foreground=self._c('DANGER'))
        self.apply_tree_stripes(self.batch_tree)

    def _on_batch_tree_select(self, _event: Any = None) -> None:
        sel = self.batch_tree.selection()
        if not sel:
            self.batch_dim_combo.configure(values=[])
            self.batch_dim_var.set('')
            self.batch_apply_dim_btn.configure(state='disabled')
            return
        src = sel[0]
        prev = self.batch_previews.get(src)
        if not prev:
            self.batch_dim_combo.configure(values=[])
            self.batch_dim_var.set('')
            self.batch_apply_dim_btn.configure(state='disabled')
            return
        avail = tuple(self._available_preview_dims(prev).keys())
        self.batch_dim_combo.configure(values=avail)
        cur = self.batch_dim_overrides.get(src, '')
        if not cur and avail:
            cur = next(iter((prev.get('candidates') or {}).keys()), avail[0])
        self.batch_dim_var.set(cur)
        self.batch_apply_dim_btn.configure(state='normal' if avail else 'disabled')

    def _apply_batch_selected_dim(self) -> None:
        sel = self.batch_tree.selection()
        dim = self.batch_dim_var.get().strip()
        if not sel or not dim:
            return
        self.batch_dim_overrides[sel[0]] = dim
        self.recompute_batch_plan()

    def execute_batch_resize(self) -> None:
        from tkinter import filedialog, messagebox
        from batch_part_resize import execute_batch_delta_resize

        plan = self.batch_plan
        if not plan or int(plan.get('ready_count') or 0) <= 0:
            messagebox.showwarning('无可改长零件', '请先读取预览并确保至少 1 个零件处于「就绪」状态。', parent=self.frame)
            return
        sw_exe = self._ensure_sw_exe()
        if not sw_exe:
            return
        dest_parent = filedialog.askdirectory(
            parent=self.frame,
            title='选择多件联动改长副本保存父目录',
            initialdir=self.ctx.output_parent or None,
        )
        if not dest_parent:
            return
        out_root = Path(dest_parent) / ('批量联动改长-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        if not messagebox.askyesno(
            '确认批量生成工作副本',
            f"将对 {plan['ready_count']} 件就绪零件在隔离新目录中依次执行改长与 7 项复验：\n{out_root}\n\n原件保持严格只读。",
            parent=self.frame,
        ):
            return
        self._dispatch_part(
            'batch_execute',
            f"正在批量执行 {plan['ready_count']} 件改长副本与保存重开 7 项复验…",
            lambda: execute_batch_delta_resize(plan, str(out_root), sw_exe=sw_exe, worker_fn=self._call_resize),
        )

    def apply_batch_execution_result(self, manifest: dict[str, Any]) -> dict[str, Any]:
        self.batch_result = manifest
        self.batch_tree.delete(*self.batch_tree.get_children())
        for row in manifest.get('results') or ():
            st = str(row.get('status') or 'failed')
            tag = 'ready' if st == 'verified' else ('failed' if st == 'failed' else 'blocked')
            msg = '✓ 7项复验通过（待放行）' if st == 'verified' else (row.get('error') or '需复核')
            self.batch_tree.insert(
                '',
                'end',
                values=(
                    row.get('part_name', ''),
                    f"{row.get('before_total_mm', 0):g}",
                    f"{row.get('target_total_mm', 0):g}",
                    row.get('dimension', ''),
                    msg,
                ),
                tags=(tag,),
            )
        for row in manifest.get('skipped') or ():
            self.batch_tree.insert(
                '',
                'end',
                values=(row.get('part_name', ''), '—', '—', '—', f"已跳过：{row.get('reason', '')}"),
                tags=('blocked',),
            )
        self.apply_tree_stripes(self.batch_tree)
        self.batch_status_var.set(
            f"批量完成：通过 {manifest.get('verified_count', 0)} 件 · 待复核 {manifest.get('needs_review_count', 0)} 件 · "
            f"失败 {manifest.get('failed_count', 0)} 件（原件未改，未批准投产）。"
        )
        self._sync_part_buttons()
        return manifest

    def open_batch_output(self) -> None:
        from tkinter import messagebox
        res = self.batch_result if isinstance(self.batch_result, dict) else None
        out = str(res.get('out_dir') or '') if res else ''
        if out and Path(out).is_dir():
            try:
                self.ctx.open_in_explorer(out)
            except Exception as exc:
                messagebox.showerror('无法打开目录', str(exc), parent=self.frame)

    def send_batch_to_delivery(self) -> None:
        res = self.batch_result if isinstance(self.batch_result, dict) else None
        copies = [str(r['copy']) for r in ((res or {}).get('results') or ()) if r.get('copy')]
        if copies:
            self.ctx.navigate('delivery', {'models': copies})

    def _prefill_width_mm(self, *, offset_mm: float = 0.0, fallback: float = 600.0) -> float:
        try:
            raw = float(str(self.after_w_var.get() or '').strip())
            if math.isfinite(raw) and raw > 0:
                return round(raw + offset_mm, 3)
        except Exception:
            pass
        return fallback

    def open_clearance_stackup_dialog(self) -> Any:
        """打开 1D 装配间隙公差链与跨零件对接孔同轴核对工具（委派至 `ui.dialogs.mechanics_tolerance_dialogs`）。"""
        from ui.dialogs.mechanics_tolerance_dialogs import open_clearance_stackup_dialog

        return open_clearance_stackup_dialog(self)

    def open_rodless_selection_dialog(self) -> None:
        """打开无杆气缸推包选型与五步节拍防撞校核器（委派至 `ui.dialogs.selection_drive_dialogs`）。"""
        from ui.dialogs.selection_drive_dialogs import open_rodless_selection_dialog

        open_rodless_selection_dialog(self)

    def open_standard_mounting_dialog(
        self,
        *,
        preset_component: str | None = None,
        preset_stroke_mm: float | None = None,
    ) -> None:
        """打开标准件安装接口预览与支架 DXF 自动配孔窗口（委派至 `ui.dialogs.selection_drive_dialogs`）。"""
        from ui.dialogs.selection_drive_dialogs import open_standard_mounting_dialog

        open_standard_mounting_dialog(
            self,
            preset_component=preset_component,
            preset_stroke_mm=preset_stroke_mm,
        )

    def open_conveyor_drive_dialog(self) -> None:
        """打开动力滚筒/皮带输送线电机功率、速比与滚筒挠度选型器（委派至 `ui.dialogs.selection_drive_dialogs`）。"""
        from ui.dialogs.selection_drive_dialogs import open_conveyor_drive_dialog

        open_conveyor_drive_dialog(self)

    # ---- Mode 2 逻辑 ----
    def _apply_widening_preset(self, before_mm: int, after_mm: int) -> None:
        self.before_w_var.set(str(before_mm))
        self.after_w_var.set(str(after_mm))
        self.run_widening_preview()

    def _pick_json(self, var: Any, title: str) -> None:
        from tkinter import filedialog
        chosen = filedialog.askopenfilename(parent=self.frame, title=title, filetypes=[('JSON 文件', '*.json'), ('所有文件', '*.*')])
        if chosen:
            var.set(chosen)

    def _clear_custom_rules(self) -> None:
        self.custom_rules_var.set('')
        self.custom_catalog_var.set('')
        self.machine_status_var.set('已恢复使用内置 QL-5050PX 试算规则。')

    def toggle_advanced_drawer(self) -> None:
        self.advanced_open = not self.advanced_open
        if self.advanced_open:
            self.adv_drawer.grid(row=4, column=0, sticky='ew', pady=(6, 0))
            self.adv_toggle_btn.configure(text='▾ 收起高级工程核验')
        else:
            self.adv_drawer.grid_remove()
            self.adv_toggle_btn.configure(text='▸ 高级工程核验（导入自定义规则 JSON / 特征快照 / 配合诊断 / 图纸同步）')

    def open_master_binder(self) -> None:
        self._invoke_callback('open_assembly_binder', self.assembly_source_var.get().strip(), sw_exe=self.ctx.sw_exe)

    def apply_interference_preflight_result(self, report: dict[str, Any]) -> dict[str, Any]:
        """展示整机 3D 干涉与最小间隙预检结果（保持 production_approved=False）。"""
        self.last_interference_report = report
        err_cnt = int(report.get('error_count') or 0)
        warn_cnt = int(report.get('warning_count') or 0)
        int_cnt = int(report.get('interference_count') or 0)
        findings = list(report.get('findings') or ())

        self.machine_kpis['conflicts'].set(str(err_cnt))
        self.machine_tree.delete(*self.machine_tree.get_children())
        for f in findings:
            sev = str(f.get('severity') or 'info')
            comps = ' × '.join(f.get('components') or ()) or '装配体'
            tag = 'conflict' if sev == 'error' else ('affected' if sev == 'warning' else 'reuse')
            act = '⚠ 阻断拦截' if sev == 'error' else ('待复核' if sev == 'warning' else '提示')
            self.machine_tree.insert(
                '',
                'end',
                values=(comps, '3D 干涉预检', sev, act, str(f.get('message') or '')),
                tags=(tag,),
            )
        if not findings:
            self.machine_tree.insert(
                '',
                'end',
                values=('整机装配', '3D 干涉预检', 'ok', '无干涉', '未检出硬干涉或最小间隙违例（仍待人工确认放行）'),
                tags=('reuse',),
            )
        self.machine_tree.tag_configure('affected', foreground=self._c('ACCENT'))
        self.machine_tree.tag_configure('conflict', foreground=self._c('DANGER'))
        self.machine_tree.tag_configure('reuse', foreground=self._c('INK2'))
        self.apply_tree_stripes(self.machine_tree)

        if err_cnt > 0:
            self.machine_conflict_var.set(f'⚠ 检出 {err_cnt} 处严重干涉/负间隙阻断项，请先修复再出图！')
            self.machine_conflict_label.configure(fg=self._c('DANGER'))
        elif warn_cnt > 0:
            self.machine_conflict_var.set(f'检出 {warn_cnt} 处轻微过盈或间隙不足警告，请工程师逐项复核。')
            self.machine_conflict_label.configure(fg=self._c('WARN'))
        else:
            self.machine_conflict_var.set('3D 干涉预检通过 · 未修改原件，仍保持未批准投产（待人工放行）')
            self.machine_conflict_label.configure(fg=self._c('OK'))

        mode_txt = '离线夹具' if report.get('offline') else 'SolidWorks 只读实机'
        self.machine_status_var.set(
            f'3D 干涉预检完成（{mode_txt}）：干涉 {int_cnt} 处 · 错误 {err_cnt} · 警告 {warn_cnt}。'
        )
        return report

    def run_machine_interference_preflight(
        self,
        *,
        offline_fixture: dict[str, Any] | str | Path | None = None,
        asm_path: str | Path | None = None,
    ) -> dict[str, Any] | None:
        """在整机改型页执行装配体 3D 干涉与最小间隙预检（支持离线 JSON 夹具或只读 SW2025）。"""
        from assembly_interference_preflight import run_assembly_interference_preflight

        if offline_fixture is not None:
            rep = run_assembly_interference_preflight(offline_fixture=offline_fixture)
            return self.apply_interference_preflight_result(rep)

        from tkinter import filedialog
        chosen = str(asm_path or self.assembly_source_var.get() or '').strip()
        if not chosen:
            chosen = filedialog.askopenfilename(
                parent=self.frame,
                title='选择待检总装 (.SLDASM) 或离线干涉夹具 (.json)',
                filetypes=[('SolidWorks 总装或夹具', '*.sldasm *.json'), ('所有文件', '*.*')],
            )
            if not chosen:
                return None
        p = Path(chosen).expanduser().resolve()
        if p.suffix.casefold() == '.json':
            rep = run_assembly_interference_preflight(offline_fixture=p)
            return self.apply_interference_preflight_result(rep)

        self.assembly_source_var.set(str(p))
        sw_exe = self.ctx.sw_exe
        if not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='选择 SLDWORKS.exe（只读 3D 干涉预检）', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return None
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()

        from isolated_cad_worker import call_isolated_cad_worker

        out_dir = Path(self.ctx.root) / 'runtime' / 'preflight-reports' / f'{p.stem}-interference'
        self.machine_status_var.set(f'正在只读运行 SolidWorks 3D 干涉预检：{p.name}…')
        self._dispatch_part(
            'interference',
            f'正在只读运行 3D 干涉预检：{p.name}…',
            lambda: call_isolated_cad_worker(
                'assembly_interference',
                asm_path=str(p),
                sw_exe=sw_exe,
                out_dir=str(out_dir),
            ),
        )
        return None

    def run_widening_preview(self) -> dict[str, Any] | None:
        from tkinter import messagebox
        from ui.resize_workbench import run_rules_and_impact, sample_ql5050px_widening_fixture

        try:
            b_w = float(self.before_w_var.get().strip())
            a_w = float(self.after_w_var.get().strip())
            c_len = float(self.conveyor_len_var.get().strip())
            pitch = float(self.roller_pitch_var.get().strip())
            if not all(math.isfinite(x) and x > 0 for x in (b_w, a_w, c_len, pitch)):
                raise ValueError('箱宽、输送段长和滚筒间距必须为大于 0 的数值')

            fx = sample_ql5050px_widening_fixture()
            r_path = self.custom_rules_var.get().strip()
            c_path = self.custom_catalog_var.get().strip()
            ruleset = json.loads(Path(r_path).read_text(encoding='utf-8-sig')) if r_path else fx['ruleset']
            catalog = json.loads(Path(c_path).read_text(encoding='utf-8-sig')) if c_path else fx['catalog']

            before_inputs = {**fx['before_inputs'], 'box_width': b_w, 'conveyor_length': c_len, 'roller_pitch': pitch}
            after_inputs = {**fx['after_inputs'], 'box_width': a_w, 'conveyor_length': c_len, 'roller_pitch': pitch}
            res = run_rules_and_impact(ruleset, catalog, before_inputs, after_inputs)
        except Exception as exc:
            messagebox.showerror('测算失败', str(exc), parent=self.frame)
            return None

        self.machine_result = res
        impact = res['impact']
        summary = impact.get('summary') or {}
        conflicts = list(impact.get('conflicts') or ()) + list(res['evaluation'].get('conflicts') or ())

        self.machine_kpis['affected'].set(str(summary.get('affected', len(impact.get('affected_parts') or ()))))
        self.machine_kpis['reusable'].set(str(summary.get('reusable', len(impact.get('reusable_parts') or ()))))
        self.machine_kpis['conflicts'].set(str(len(conflicts)))

        self.machine_tree.delete(*self.machine_tree.get_children())
        for p in impact.get('affected_parts') or ():
            action_txt = {'resize': '联动改尺寸', 'remake': '重制下料', 'review': '人工复核'}.get(p.get('action'), str(p.get('action', '')))
            self.machine_tree.insert(
                '',
                'end',
                values=(p.get('id', ''), p.get('module', ''), '可改型零件', action_txt, p.get('change_summary', '')),
                tags=('affected',),
            )
        for c in impact.get('conflicts') or ():
            self.machine_tree.insert(
                '',
                'end',
                values=(c.get('id', ''), c.get('module', ''), '固定件', '⚠ 规则冲突', c.get('reason', '')),
                tags=('conflict',),
            )
        for p in impact.get('reusable_parts') or ():
            self.machine_tree.insert(
                '',
                'end',
                values=(p.get('id', ''), p.get('module', ''), '外购 / 未涉件', '锁定复用', p.get('reason', '')),
                tags=('reuse',),
            )

        self.machine_tree.tag_configure('affected', foreground=self._c('ACCENT'))
        self.machine_tree.tag_configure('conflict', foreground=self._c('DANGER'))
        self.machine_tree.tag_configure('reuse', foreground=self._c('INK2'))
        self.apply_tree_stripes(self.machine_tree)

        pending_notes = list(impact.get('pending_confirmation') or ())
        if conflicts:
            conflict_lines = [c.get('reason') or c.get('conflict_reason') or '规则冲突' for c in conflicts]
            self.machine_conflict_var.set('⚠ 发现冲突拦截：' + '；'.join(conflict_lines[:3]))
            self.machine_conflict_label.configure(fg=self._c('DANGER'))
        elif pending_notes:
            self.machine_conflict_var.set('待人工确认：' + '；'.join(pending_notes[:3]))
            self.machine_conflict_label.configure(fg=self._c('WARN'))
        else:
            self.machine_conflict_var.set('影响清单清晰 · 仍需结合真实母体映射确认后方可在副本执行实机改型')
            self.machine_conflict_label.configure(fg=self._c('OK'))

        self.machine_status_var.set(
            f'箱宽 {b_w:g} → {a_w:g} mm 离线试算完成：联动改型 {summary.get("affected", 0)} 件，锁定不变 {summary.get("reusable", 0)} 件（未写入 CAD，未批准投产）。'
        )
        self._journal('resize_page_widening_preview', before_mm=b_w, after_mm=a_w, affected=summary.get('affected', 0))
        return res

    def open_beam_deflection_dialog(self) -> dict[str, Any]:
        """打开机架横梁 / 滚筒轴体挠度与弯曲强度解析校核弹窗（委派至 `ui.dialogs.mechanics_tolerance_dialogs`）。"""
        from ui.dialogs.mechanics_tolerance_dialogs import open_beam_deflection_dialog

        return open_beam_deflection_dialog(self)

    def open_iso_fit_dialog(self) -> dict[str, Any]:
        """打开 GB/T 1800.2 / ISO 286 轴孔配合公差实时查表弹窗（委派至 `ui.dialogs.mechanics_tolerance_dialogs`）。"""
        from ui.dialogs.mechanics_tolerance_dialogs import open_iso_fit_dialog

        return open_iso_fit_dialog(self)

    def open_drive_belt_chain_dialog(self, *, initial_mode: str = 'roller_chain') -> dict[str, Any]:
        """打开链条偶数节 / 同步带 / 输送平皮带计算器弹窗（委派至 `ui.dialogs.selection_drive_dialogs`）。"""
        from ui.dialogs.selection_drive_dialogs import open_drive_belt_chain_dialog

        return open_drive_belt_chain_dialog(self, initial_mode=initial_mode)

    def open_pneumatic_kit_dialog(self, *, initial_cylinders: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        """打开多工位气动回路耗气量核算与防漏买配套汇总弹窗（委派至 `ui.dialogs.selection_drive_dialogs`）。"""
        from ui.dialogs.selection_drive_dialogs import open_pneumatic_kit_dialog

        return open_pneumatic_kit_dialog(self, initial_cylinders=initial_cylinders)

    def open_standard_part_mobilizer_dialog(
        self,
        *,
        offline_fixture: dict[str, Any] | str | Path | None = None,
        out_dir: str | Path | None = None,
        library_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """打开外部下载标准件一键活动化改造器与复用库弹窗（委派至 `ui.dialogs.mobilizer_dialogs`）。"""
        from ui.dialogs.mobilizer_dialogs import open_standard_part_mobilizer_dialog

        return open_standard_part_mobilizer_dialog(
            self,
            offline_fixture=offline_fixture,
            out_dir=out_dir,
            library_dir=library_dir,
        )

    def open_flexible_subassembly_dialog(
        self,
        *,
        offline_fixture: dict[str, Any] | str | Path | None = None,
        out_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """打开总装子装配体一键切柔性或切换极限配置弹窗（委派至 `ui.dialogs.mobilizer_dialogs`）。"""
        from ui.dialogs.mobilizer_dialogs import open_flexible_subassembly_dialog

        return open_flexible_subassembly_dialog(
            self,
            offline_fixture=offline_fixture,
            out_dir=out_dir,
        )

    def open_gdt_dfa_audit_dialog(self, *, dxf_path: str | Path | None = None) -> dict[str, Any]:
        """打开机加图纸 GD&T 与 DFA 扳手空间审查弹窗（委派至 `ui.dialogs.mechanics_tolerance_dialogs`）。"""
        from ui.dialogs.mechanics_tolerance_dialogs import open_gdt_dfa_audit_dialog

        return open_gdt_dfa_audit_dialog(self, dxf_path=dxf_path)
