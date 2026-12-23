# -*- coding: utf-8 -*-
"""① 订单预检与断链重链工作页（单窗嵌入，顶层无 tkinter / COM 导入）。"""

from __future__ import annotations

from datetime import datetime
import json
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Any, Callable

from ui.pages._common import StyledPageBase


_CATEGORY_LABELS = {
    'sheet': '钣金',
    'tube': '方管',
    'turned': '车件',
    'roller': '滚筒',
    'weldment': '焊件',
    'assembly': '总装',
}


class OrderPreflightPage(StyledPageBase):
    """订单目录只读预检、断链副本重链、与跨产线一键分发页。"""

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

        self.order_var = tk.StringVar(value=getattr(ctx, 'active_order_dir', '') or '')
        self.converted_var = tk.StringVar(value=getattr(ctx, 'converted_dxf_dir', '') or '')
        self.library_var = tk.StringVar(value=getattr(ctx, 'standard_library', '') or '')
        self.check_native_var = tk.BooleanVar(value=bool(getattr(ctx, 'sw_exe', '') or getattr(ctx, 'standard_library', '')))
        self.filter_var = tk.StringVar(value='all')
        self.status_var = tk.StringVar(value='选择订单文件夹后点击「开始只读预检」；原件全程只读。')

        self.report: dict[str, Any] | None = getattr(ctx, 'last_order_report', None)
        self.relink_state: dict[str, Any] = {'plan': None, 'result': None}
        self.last_diagnostics_report: dict[str, Any] | None = None
        self.last_interference_report: dict[str, Any] | None = None
        self._queue: Queue[tuple[str, Any, Exception | None]] = Queue()
        self._visible_indices: list[int] = []
        self._filter_buttons: dict[str, Any] = {}
        self._holds_cad_lock: bool = False

        self.frame.configure(padx=16, pady=12)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(3, weight=1)

        # ---- 顶部扫描配置卡片 ----
        top_card = self.card(self.frame, padx=14, pady=10)
        top_card.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        top_card.columnconfigure(1, weight=1)
        top_card.columnconfigure(4, weight=1)

        self.label(top_card, '订单文件夹', size=9, color_key='INK2').grid(row=0, column=0, sticky='w', pady=3)
        ttk.Entry(top_card, textvariable=self.order_var).grid(row=0, column=1, columnspan=3, sticky='ew', padx=6, pady=3)
        self.button(top_card, '选择…', lambda: self._pick_dir(self.order_var, '选择订单文件夹', 'active_order_dir')).grid(
            row=0, column=4, sticky='w', pady=3
        )

        self.label(top_card, '转换 DXF 目录', size=9, color_key='INK2').grid(row=1, column=0, sticky='w', pady=3)
        ttk.Entry(top_card, textvariable=self.converted_var).grid(row=1, column=1, sticky='ew', padx=6, pady=3)
        self.button(top_card, '选择…', lambda: self._pick_dir(self.converted_var, '选择转换后的 DXF 目录（可选）', 'converted_dxf_dir')).grid(
            row=1, column=2, sticky='w', padx=(0, 12), pady=3
        )

        self.label(top_card, '标准件库', size=9, color_key='INK2').grid(row=1, column=3, sticky='w', pady=3)
        lib_row = tk.Frame(top_card, bg=self._c('SURFACE'))
        lib_row.grid(row=1, column=4, columnspan=2, sticky='ew', pady=3)
        lib_row.columnconfigure(0, weight=1)
        ttk.Entry(lib_row, textvariable=self.library_var).grid(row=0, column=0, sticky='ew', padx=(6, 6))
        self.button(lib_row, '选择…', self._pick_library).grid(row=0, column=1)

        top_bar = tk.Frame(top_card, bg=self._c('SURFACE'))
        top_bar.grid(row=2, column=0, columnspan=6, sticky='ew', pady=(6, 0))
        # 先 pack 右侧主按钮，保证 1000×700 窄屏下「开始只读预检」等关键按钮永不被裁切
        self.start_btn = self.button(top_bar, '开始只读预检', self.scan, variant='primary', padx=12, pady=4, size=9)
        self.start_btn.pack(side='right')
        self.save_btn = self.button(top_bar, '保存预检清单', self.save_report, padx=8, pady=3, size=8)
        self.save_btn.configure(state='disabled')
        self.save_btn.pack(side='right', padx=(0, 5))
        self.convert_dwg_btn = self.button(
            top_bar,
            '批量转 DWG→DXF',
            self.convert_order_dwgs,
            variant='chip',
            padx=8,
            pady=3,
            size=8,
        )
        self.convert_dwg_btn.configure(state='disabled')
        self.convert_dwg_btn.pack(side='right', padx=(0, 5))
        self.clone_master_btn = self.button(
            top_bar,
            '克隆新建订单…',
            self.open_clone_master_dialog,
            variant='chip',
            padx=8,
            pady=3,
            size=8,
        )
        self.clone_master_btn.configure(state='disabled')
        self.clone_master_btn.pack(side='right', padx=(0, 5))
        ttk.Checkbutton(top_bar, text='读取 SW 装配引用（全局 SW）', variable=self.check_native_var).pack(side='left')

        # ---- KPI 概览条 ----
        kpi_row = tk.Frame(self.frame, bg=self._c('BG'))
        kpi_row.grid(row=1, column=0, sticky='ew', pady=(0, 8))
        self.kpi_vars: dict[str, Any] = {}
        for idx, (key, title, tone) in enumerate((
            ('total', '全部文件', 'neutral'),
            ('review', '待人工核对', 'warn'),
            ('assembly', '总装 / 断链', 'accent'),
            ('sheet', '钣金图纸 (DXF/DWG)', 'ok'),
            ('part', '零件模型', 'neutral'),
        )):
            kpi_row.columnconfigure(idx, weight=1, uniform='order_kpi')
            box, var, _ = self.kpi_pill(kpi_row, title, '0', tone=tone)
            box.grid(row=0, column=idx, sticky='ew', padx=(0, 8) if idx < 4 else 0)
            self.kpi_vars[key] = var

        # ---- 过滤与状态栏 ----
        filter_row = tk.Frame(self.frame, bg=self._c('BG'))
        filter_row.grid(row=2, column=0, sticky='ew', pady=(0, 6))
        for fkey, flabel in (
            ('all', '全部'),
            ('review', '仅看待核对'),
            ('assembly', '总装'),
            ('drawing', 'DXF / DWG'),
            ('part', '模型'),
        ):
            btn = self.button(filter_row, flabel, lambda k=fkey: self.set_filter(k), variant='accent' if fkey == 'all' else 'chip', padx=10, pady=3)
            btn.pack(side='left', padx=(0, 6))
            self._filter_buttons[fkey] = btn
        self.label(filter_row, '', textvariable=self.status_var, size=9, color_key='INK2', bg_key='BG', anchor='e').pack(
            side='right', fill='x', expand=True
        )

        # ---- 主工作区：文件表 + 详情框 ----
        paned = tk.PanedWindow(
            self.frame,
            orient='vertical',
            bg=self._c('LINE'),
            sashwidth=5,
            bd=0,
            relief='flat',
        )
        paned.grid(row=3, column=0, sticky='nsew')

        tree_wrap = self.card(paned, padx=0, pady=0)
        tree_wrap.columnconfigure(0, weight=1)
        tree_wrap.rowconfigure(0, weight=1)
        cols = ('relative', 'category', 'issue')
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show='headings', height=5, selectmode='browse')
        for key, heading, width in (
            ('relative', '相对路径', 300),
            ('category', '类别 / 格式', 105),
            ('issue', '状态与待核对事项', 470),
        ):
            self.tree.heading(key, text=heading, anchor='w')
            self.tree.column(key, width=width, anchor='w', stretch=(key != 'category'))
        self.tree.grid(row=0, column=0, sticky='nsew')
        t_scroll = ttk.Scrollbar(tree_wrap, orient='vertical', command=self.tree.yview)
        t_scroll.grid(row=0, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=t_scroll.set)
        self.tree.bind('<<TreeviewSelect>>', self._on_select)
        self.tree.bind('<Double-Button-1>', self._on_tree_double_click)
        self.tree.bind('<Button-3>', self._on_tree_right_click)
        self.tree_context_menu = tk.Menu(self.tree, tearoff=False)
        self.tree_context_menu.add_command(label='送去图纸转 3D →', command=self.send_to_sheet)
        self.tree_context_menu.add_command(label='送去模型改型 →', command=self.send_to_resize)
        self.tree_context_menu.add_command(label='送去一键出图 →', command=self.send_to_delivery)
        self.tree_context_menu.add_separator()
        self.tree_context_menu.add_command(label='3D 缩略图速览', command=self.open_selected_3d_preview)
        self.tree_context_menu.add_command(label='打开所在文件夹', command=self.open_selected_folder)
        self.tree_context_menu.add_command(label='复制完整路径', command=self._copy_selected_path)
        paned.add(tree_wrap, minsize=100, stretch='always')

        detail_wrap = self.card(paned, padx=8, pady=6)
        detail_wrap.columnconfigure(0, weight=1)
        detail_wrap.rowconfigure(0, weight=1)
        self.detail_text = tk.Text(
            detail_wrap,
            height=4,
            wrap='word',
            relief='flat',
            bd=0,
            bg=self._c('SURFACE'),
            fg=self._c('INK'),
            font=(self.family, 9),
            state='disabled',
        )
        self.detail_text.grid(row=0, column=0, sticky='nsew')
        d_scroll = ttk.Scrollbar(detail_wrap, orient='vertical', command=self.detail_text.yview)
        d_scroll.grid(row=0, column=1, sticky='ns')
        self.detail_text.configure(yscrollcommand=d_scroll.set)
        paned.add(detail_wrap, minsize=82, stretch='never')

        # ---- 跨产线流转 & 断链重链操作条（三行语义分组，1000×700 与 1280×820 均零裁切） ----
        action_card = self.card(self.frame, padx=10, pady=7)
        action_card.grid(row=4, column=0, sticky='ew', pady=(8, 0))

        row1 = tk.Frame(action_card, bg=self._c('SURFACE'))
        row1.pack(fill='x')
        self.label(row1, '单件：', size=8, bold=True, color_key='INK2').pack(side='left', padx=(0, 4))
        self.handoff_sheet_btn = self.button(row1, '送去图纸转 3D →', self.send_to_sheet, variant='accent', padx=9, pady=3, size=8)
        self.handoff_sheet_btn.configure(state='disabled')
        self.handoff_sheet_btn.pack(side='left', padx=(0, 5))

        self.handoff_resize_btn = self.button(row1, '送去模型改型 →', self.send_to_resize, variant='accent', padx=9, pady=3, size=8)
        self.handoff_resize_btn.configure(state='disabled')
        self.handoff_resize_btn.pack(side='left', padx=(0, 5))

        self.handoff_delivery_btn = self.button(row1, '送去一键出图 →', self.send_to_delivery, variant='accent', padx=9, pady=3, size=8)
        self.handoff_delivery_btn.configure(state='disabled')
        self.handoff_delivery_btn.pack(side='left', padx=(0, 5))

        self.open_folder_btn = self.button(row1, '打开目录', self.open_selected_folder, padx=8, pady=3, size=8)
        self.open_folder_btn.configure(state='disabled')
        self.open_folder_btn.pack(side='right')

        self.view_dxf_btn = self.button(row1, '图形概览', self.open_selected_overview, padx=8, pady=3, size=8)
        self.view_dxf_btn.configure(state='disabled')
        self.view_dxf_btn.pack(side='right', padx=(0, 5))

        self.preview_3d_btn = self.button(row1, '3D 速览', self.open_selected_3d_preview, variant='chip', padx=8, pady=3, size=8)
        self.preview_3d_btn.configure(state='disabled')
        self.preview_3d_btn.pack(side='right', padx=(0, 5))

        self.find_similar_btn = self.button(row1, '查相似旧件', self.find_similar_selected, variant='chip', padx=8, pady=3, size=8)
        self.find_similar_btn.configure(state='disabled')
        self.find_similar_btn.pack(side='right', padx=(0, 5))

        row2 = tk.Frame(action_card, bg=self._c('SURFACE'))
        row2.pack(fill='x', pady=(5, 0))
        self.label(row2, '整单：', size=8, bold=True, color_key='INK2').pack(side='left', padx=(0, 4))
        self.handoff_all_delivery_btn = self.button(row2, '整单3D送出图 →', self.send_all_models_to_delivery, variant='outline_accent', padx=9, pady=3, size=8)
        self.handoff_all_delivery_btn.configure(state='disabled')
        self.handoff_all_delivery_btn.pack(side='left', padx=(0, 5))

        self.handoff_batch_resize_btn = self.button(row2, '整单零件批量改型 →', self.send_all_parts_to_batch_resize, variant='chip', padx=9, pady=3, size=8)
        self.handoff_batch_resize_btn.configure(state='disabled')
        self.handoff_batch_resize_btn.pack(side='left', padx=(0, 5))

        self.batch_props_btn = self.button(row2, '批量属性核查…', self.open_order_custom_properties, variant='chip', padx=9, pady=3, size=8)
        self.batch_props_btn.configure(state='disabled')
        self.batch_props_btn.pack(side='left', padx=(0, 5))

        self.batch_rename_btn = self.button(row2, '批量规范重命名与图号…', self.open_batch_rename_dialog, variant='chip', padx=9, pady=3, size=8)
        self.batch_rename_btn.pack(side='left')

        row3 = tk.Frame(action_card, bg=self._c('SURFACE'))
        row3.pack(fill='x', pady=(5, 0))
        self.label(row3, '总装：', size=8, bold=True, color_key='INK2').pack(side='left', padx=(0, 4))
        self.prepare_relink_btn = self.button(row3, '1. 核对重链候选', self.prepare_relink, padx=9, pady=3, size=8)
        self.prepare_relink_btn.configure(state='disabled')
        self.prepare_relink_btn.pack(side='left', padx=(0, 5))

        self.apply_relink_btn = self.button(row3, '2. 创建隔离重链副本', self.apply_relink, padx=9, pady=3, size=8)
        self.apply_relink_btn.configure(state='disabled')
        self.apply_relink_btn.pack(side='left', padx=(0, 5))

        self.register_master_btn = self.button(row3, '3. 打开母体映射', self.register_master, padx=9, pady=3, size=8)
        self.register_master_btn.configure(state='disabled')
        self.register_master_btn.pack(side='left')

        self.interference_btn = self.button(row3, '3D 干涉预检', self.run_assembly_interference, variant='chip', padx=9, pady=3, size=8)
        self.interference_btn.configure(state='disabled')
        self.interference_btn.pack(side='right')

        self.diag_asm_btn = self.button(row3, '装配重建诊断', self.run_assembly_diagnostics, variant='chip', padx=9, pady=3, size=8)
        self.diag_asm_btn.configure(state='disabled')
        self.diag_asm_btn.pack(side='right', padx=(0, 5))

        if self.report:
            self.load_report(self.report)
        self._sync_selection_actions()
        self.order_var.trace_add('write', lambda *_: self._sync_selection_actions())

    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        self.tree.tag_configure('review', foreground=tokens['WARN'])
        self.tree.tag_configure('ok', foreground=tokens['OK'])
        self.apply_tree_stripes(self.tree)

    def accept_handoff(self, payload: dict[str, Any] | None = None) -> None:
        if not isinstance(payload, dict) or self.is_busy():
            return
        folder_val = payload.get('order_dir') or payload.get('folder') or payload.get('source')
        if folder_val and str(folder_val).strip():
            folder_txt = str(folder_val).strip()
            self.order_var.set(folder_txt)
            self.ctx.active_order_dir = folder_txt
            if hasattr(self.ctx, 'record_recent_item'):
                self.ctx.record_recent_item('order', folder_txt)
            self.ctx.save_preferences()
            self.status_var.set(f'已载入订单文件夹：{Path(folder_txt).name} · 请点击「开始只读预检」或「批量转 DWG → DXF 副本」。')
            self._sync_selection_actions()
        if payload.get('auto_scan') and self.order_var.get().strip():
            self.scan()

    def _pick_dir(self, var: Any, title: str, ctx_attr: str) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.frame, title=title)
        if chosen:
            var.set(chosen)
            setattr(self.ctx, ctx_attr, chosen)
            if ctx_attr == 'active_order_dir' and hasattr(self.ctx, 'record_recent_item'):
                self.ctx.record_recent_item('order', chosen)
            self.ctx.save_preferences()
            self._sync_selection_actions()

    def _pick_library(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.frame, title='选择标准件库目录')
        if chosen:
            self.library_var.set(chosen)
            self.ctx.standard_library = chosen
            self.check_native_var.set(True)
            self.ctx.save_preferences()
            self.status_var.set('已更新全局标准件库；开始预检后将自动匹配同名候选。')

    def set_filter(self, mode: str) -> None:
        self.filter_var.set(mode)
        for key, btn in self._filter_buttons.items():
            self.set_button_variant(btn, 'accent' if key == mode else 'chip')
        self._populate_tree()

    def _row_matches_filter(self, row: dict[str, Any], mode: str) -> bool:
        if mode == 'all':
            return True
        if mode == 'review':
            return row.get('status') == 'needs_review' or bool(row.get('issues'))
        if mode == 'assembly':
            return row.get('format') == 'assembly'
        if mode == 'drawing':
            return row.get('format') in {'dxf', 'dwg'}
        if mode == 'part':
            return row.get('format') in {'part', 'assembly'}
        return True

    def load_report(self, report: dict[str, Any]) -> None:
        self.report = report
        self.ctx.last_order_report = report
        if report.get('order_folder') and hasattr(self.ctx, 'record_recent_item'):
            self.ctx.record_recent_item('order', str(report['order_folder']))
        files = report.get('files') or []
        counts = report.get('format_counts') or {}
        asm_missing = sum(
            1
            for r in files
            if r.get('format') == 'assembly'
            and ((r.get('reference_audit') or {}).get('missing_count', 0) > 0 or r.get('status') == 'needs_review')
        )
        self.kpi_vars['total'].set(str(len(files)))
        self.kpi_vars['review'].set(str(report.get('review_count', 0)))
        self.kpi_vars['assembly'].set(f"{counts.get('assembly', 0)} 装 / {asm_missing} 需核")
        self.kpi_vars['sheet'].set(str(counts.get('dxf', 0) + counts.get('dwg', 0)))
        self.kpi_vars['part'].set(str(counts.get('part', 0)))
        self.save_btn.configure(state='normal')
        self._populate_tree()
        self.status_var.set(f"预检完成：共 {len(files)} 个文件，{report.get('review_count', 0)} 个待人工核对（原件只读）。")

    def _populate_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        self._visible_indices = []
        if not self.report:
            self._sync_selection_actions()
            return
        mode = self.filter_var.get()
        for idx, row in enumerate(self.report.get('files') or []):
            if not self._row_matches_filter(row, mode):
                continue
            cat = _CATEGORY_LABELS.get(row.get('category_hint'), str(row.get('format', '')).upper())
            issues = '；'.join(row.get('issues') or ()) or '已扫描（待人工复核）'
            tag = 'review' if row.get('status') == 'needs_review' else 'ok'
            self.tree.insert('', 'end', iid=str(idx), values=(row.get('relative', ''), cat, issues), tags=(tag,))
            self._visible_indices.append(idx)
        self.tree.tag_configure('review', foreground=self._c('WARN'))
        self.tree.tag_configure('ok', foreground=self._c('OK'))
        self.apply_tree_stripes(self.tree)
        if self._visible_indices:
            first_iid = str(self._visible_indices[0])
            self.tree.selection_set(first_iid)
        self._sync_selection_actions()

    def current_row(self) -> dict[str, Any] | None:
        sel = self.tree.selection()
        if not sel or not self.report:
            return None
        try:
            idx = int(sel[0])
            return (self.report.get('files') or [])[idx]
        except (ValueError, IndexError):
            return None

    def _on_select(self, _event: Any = None) -> None:
        self._sync_selection_actions()

    def _copy_selected_path(self) -> None:
        row = self.current_row()
        if not row:
            return
        path_txt = str(row.get('path') or '').strip()
        if not path_txt:
            return
        try:
            self.frame.clipboard_clear()
            self.frame.clipboard_append(path_txt)
            self.status_var.set('已复制完整路径：' + Path(path_txt).name)
        except Exception:
            pass

    def _on_tree_double_click(self, event: Any = None) -> None:
        if self.is_busy():
            return
        if event is not None:
            iid = self.tree.identify_row(event.y)
            if not iid:
                return
            self.tree.selection_set(iid)
        row = self.current_row()
        if not row:
            return
        fmt = str(row.get('format') or '')
        if fmt == 'dxf' or row.get('preview_dxf'):
            self.send_to_sheet()
        elif fmt in {'part', 'assembly'}:
            self.send_to_delivery()

    def _on_tree_right_click(self, event: Any) -> None:
        iid = self.tree.identify_row(event.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        self.tree.focus(iid)
        self._sync_selection_actions()
        row = self.current_row()
        if not row:
            return
        busy = self.is_busy()
        fmt = str(row.get('format') or '')
        can_sheet = (not busy) and bool(row.get('preview_dxf') or fmt == 'dxf')
        can_model = (not busy) and fmt in {'part', 'assembly'}
        can_3d = (not busy) and (fmt in {'part', 'assembly'} or Path(str(row.get('path') or '')).suffix.casefold() in {'.sldprt', '.sldasm', '.slddrw', '.step', '.stp'})
        self.tree_context_menu.entryconfigure('送去图纸转 3D →', state='normal' if can_sheet else 'disabled')
        self.tree_context_menu.entryconfigure('送去模型改型 →', state='normal' if can_model else 'disabled')
        self.tree_context_menu.entryconfigure('送去一键出图 →', state='normal' if can_model else 'disabled')
        self.tree_context_menu.entryconfigure('3D 缩略图速览', state='normal' if can_3d else 'disabled')
        self.tree_context_menu.entryconfigure('打开所在文件夹', state='normal' if not busy else 'disabled')
        self.tree_context_menu.entryconfigure('复制完整路径', state='normal' if bool(row.get('path')) else 'disabled')
        try:
            self.tree_context_menu.tk_popup(event.x_root, event.y_root)
        finally:
            self.tree_context_menu.grab_release()

    def _sync_selection_actions(self) -> None:
        row = self.current_row()
        busy = self.is_busy()
        order_raw = self.order_var.get().strip()
        dwg_count = int(((self.report or {}).get('format_counts') or {}).get('dwg', 0)) if self.report else None
        can_convert_dwg = (not busy) and bool(order_raw) and (dwg_count is None or dwg_count > 0)
        if hasattr(self, 'convert_dwg_btn'):
            self.convert_dwg_btn.configure(state='normal' if can_convert_dwg else 'disabled')
        if hasattr(self, 'clone_master_btn'):
            self.clone_master_btn.configure(state='normal' if (not busy and bool(order_raw)) else 'disabled')
        has_row = row is not None and not busy
        fmt = (row or {}).get('format', '')
        preview_dxf = (row or {}).get('preview_dxf')

        can_sheet = has_row and bool(preview_dxf or fmt == 'dxf')
        can_resize = has_row and fmt in {'part', 'assembly'}
        can_delivery = has_row and fmt in {'part', 'assembly'}
        can_overview = has_row and bool(preview_dxf)
        can_similar = has_row and (fmt == 'dxf' or bool(preview_dxf))

        self.handoff_sheet_btn.configure(state='normal' if can_sheet else 'disabled')
        self.handoff_resize_btn.configure(state='normal' if can_resize else 'disabled')
        self.handoff_delivery_btn.configure(state='normal' if can_delivery else 'disabled')
        self.open_folder_btn.configure(state='normal' if has_row else 'disabled')
        self.view_dxf_btn.configure(state='normal' if can_overview else 'disabled')
        if hasattr(self, 'find_similar_btn'):
            self.find_similar_btn.configure(state='normal' if can_similar else 'disabled')
        if hasattr(self, 'preview_3d_btn'):
            can_3d = has_row and (fmt in {'part', 'assembly'} or Path(str((row or {}).get('path') or '')).suffix.casefold() in {'.sldprt', '.sldasm', '.slddrw', '.step', '.stp'})
            self.preview_3d_btn.configure(state='normal' if can_3d else 'disabled')

        all_files = list((self.report or {}).get('files') or ()) if isinstance(self.report, dict) else []
        has_any_models = (not busy) and any(r.get('format') in {'part', 'assembly'} for r in all_files)
        has_any_parts = (not busy) and any(r.get('format') == 'part' for r in all_files)
        if hasattr(self, 'handoff_all_delivery_btn'):
            self.handoff_all_delivery_btn.configure(state='normal' if has_any_models else 'disabled')
        if hasattr(self, 'handoff_batch_resize_btn'):
            self.handoff_batch_resize_btn.configure(state='normal' if has_any_parts else 'disabled')
        if hasattr(self, 'batch_props_btn'):
            self.batch_props_btn.configure(state='normal' if (has_any_models or can_delivery) else 'disabled')

        selected_source = (row or {}).get('path')
        plan = self.relink_state.get('plan')
        result = self.relink_state.get('result')
        can_plan = (
            has_row
            and row.get('source_sha256')
            and (row.get('reference_audit') or {}).get('dependency_count')
        )
        can_apply = has_row and plan and plan.get('source_assembly') == selected_source
        can_master = (
            has_row
            and result
            and result.get('source_assembly') == selected_source
            and result.get('status') == 'ready_for_master_review'
        )
        self.prepare_relink_btn.configure(state='normal' if can_plan else 'disabled')
        self.apply_relink_btn.configure(state='normal' if can_apply else 'disabled')
        self.register_master_btn.configure(state='normal' if can_master else 'disabled')
        can_asm_diag = has_row and fmt == 'assembly'
        self.diag_asm_btn.configure(state='normal' if can_asm_diag else 'disabled')
        self.interference_btn.configure(state='normal' if can_asm_diag else 'disabled')

        # 更新详情文本
        self.detail_text.configure(state='normal')
        self.detail_text.delete('1.0', 'end')
        if row:
            lines = [f"文件：{row.get('path', '')}"]
            for issue in row.get('issues') or ():
                lines.append(f"• {issue}")
            audit = row.get('reference_audit') or {}
            for key in ('missing_references', 'external_references'):
                for item in audit.get(key) or ():
                    lines.append(f"  缺失/外部引用：{item.get('name', '')}  ({item.get('path', '')})")
                    for cand in item.get('same_name_candidates') or ():
                        lines.append(f"    └ 订单内同名候选：{cand}")
                    for cand in item.get('standard_library_candidates') or ():
                        lines.append(f"    └ 标准件库候选：{cand}")
            for note in row.get('notes') or ():
                lines.append(f"  注记：{note.get('layout', '')} / 实体 {note.get('handle', '')}  {note.get('text', '')}")
            if plan and plan.get('source_assembly') == selected_source:
                lines.append('')
                lines.append('── 隔离重链方案（请核对后创建工作副本） ──')
                for item in (plan.get('candidates') or {}).values():
                    lines.append(f"  重链：{item['old_path']}  →  {item['path']}")
                for item in plan.get('unresolved') or ():
                    lines.append(f"  待人工补齐：{item['path']}（{item['reason']}）")
            if result and result.get('source_assembly') == selected_source:
                lines.append('')
                lines.append(f"隔离重链副本：{result.get('copy_assembly', '')}")
                for item in result.get('remaining_references') or ():
                    lines.append(f"  仍待处理：{item['old_path']} → {item['reason']}")
                for dup in result.get('duplicate_model_names') or ():
                    lines.append(f"  副本中存在重名模型：{dup}")
            diag_rep = self.last_diagnostics_report
            if diag_rep and (not selected_source or str(diag_rep.get('assembly_id') or '') in {selected_source, Path(selected_source).name}):
                lines.append('')
                lines.append(f"── 装配重建因果诊断（健康分 {diag_rep.get('health_score', 0)}/100 · 错误 {diag_rep.get('error_count', 0)} · 警告 {diag_rep.get('warning_count', 0)} · 未写入CAD） ──")
                seq = diag_rep.get('repair_sequence') or ()
                if not seq:
                    lines.append('  未发现外部引用、方程式、特征或装配配合阻断项。')
                for step in seq:
                    lines.append(f"  Phase {step['phase']}: {step['title']}（{step['item_count']} 项）")
                    for act in (step.get('actions') or ())[:4]:
                        lines.append(f"    • {act}")
            int_rep = self.last_interference_report
            if int_rep and (not selected_source or str(int_rep.get('assembly_path') or '') in {'', selected_source}):
                lines.append('')
                lines.append(
                    f"── 3D 干涉预检（干涉 {int_rep.get('interference_count', 0)} 处 · 错误 {int_rep.get('error_count', 0)} · 警告 {int_rep.get('warning_count', 0)} · 未批准投产） ──"
                )
                findings = int_rep.get('findings') or ()
                if not findings:
                    lines.append('  未发现实体干涉或最小间隙违例（仍需人工确认）。')
                for f in findings[:6]:
                    lines.append(f"  • [{f.get('severity', 'info')}] {f.get('message', '')}")
            self.detail_text.insert('end', '\n'.join(lines))
        else:
            self.detail_text.insert('end', '在上方列表选择一条文件记录，可查看断链诊断、标注提醒并一键送入对应产线。')
        self.detail_text.configure(state='disabled')

    # ---- 后台扫描与重链 ----
    def scan(self) -> None:
        from tkinter import messagebox
        if self.is_busy():
            return
        order_dir = self.order_var.get().strip()
        if not order_dir:
            messagebox.showerror('请选择订单文件夹', '请先选择一个订单根目录。', parent=self.frame)
            return
        converted_dir = self.converted_var.get().strip()
        library_dir = self.library_var.get().strip()
        check_native = bool(self.check_native_var.get())
        sw_exe = self.ctx.sw_exe

        if check_native and sw_exe and hasattr(self.ctx, 'acquire_cad_lock'):
            ok, reason = self.ctx.acquire_cad_lock(
                'order',
                '订单预检 · SolidWorks 引用审计',
                is_alive=lambda: bool(self._busy_flag),
            )
            if not ok:
                self.status_var.set(reason)
                return
            self._holds_cad_lock = True
            self._busy_flag = True

        self.ctx.active_order_dir = order_dir
        self.ctx.converted_dxf_dir = converted_dir
        self.ctx.standard_library = library_dir
        self.ctx.save_preferences()

        self.report = None
        self.relink_state.update(plan=None, result=None)
        self._busy_flag = True
        self.start_btn.configure(state='disabled')
        self.save_btn.configure(state='disabled')
        self.status_var.set('正在只读扫描订单文件与装配引用…')
        self._sync_selection_actions()

        def worker() -> None:
            try:
                if check_native and sw_exe:
                    from isolated_cad_worker import call_isolated_cad_worker

                    rep = call_isolated_cad_worker(
                        'inspect_order',
                        directory=order_dir,
                        converted_directory=converted_dir or None,
                        check_native=True,
                        standard_directory=library_dir or None,
                        sw_exe=sw_exe,
                    )
                else:
                    from order_preflight import inspect_order

                    rep = inspect_order(
                        order_dir,
                        converted_dir or None,
                        check_native=check_native,
                        standard_directory=library_dir or None,
                        sw_exe=sw_exe or None,
                    )
                rep['selected_standard_library'] = library_dir
                self._queue.put(('scan', rep, None))
            except Exception as exc:
                self._queue.put(('scan', None, exc))

        Thread(target=worker, daemon=True, name='order-preflight-scan').start()
        self.frame.after(80, self._poll)

    def _run_relink_step(self, kind: str, operation: Callable[[], Any]) -> None:
        if self.is_busy():
            return
        if hasattr(self.ctx, 'acquire_cad_lock'):
            ok, reason = self.ctx.acquire_cad_lock(
                'order',
                f'断链总装重链 ({kind})',
                is_alive=lambda: bool(self._busy_flag),
            )
            if not ok:
                self.status_var.set(reason)
                return
            self._holds_cad_lock = True
        self._busy_flag = True
        self.start_btn.configure(state='disabled')
        self._sync_selection_actions()

        def worker() -> None:
            try:
                self._queue.put((kind, operation(), None))
            except Exception as exc:
                self._queue.put((kind, None, exc))

        Thread(target=worker, daemon=True, name=f'order-{kind}').start()
        self.frame.after(80, self._poll)

    def _poll(self) -> None:
        if not self.frame.winfo_exists():
            self._busy_flag = False
            if getattr(self, '_holds_cad_lock', False):
                self._holds_cad_lock = False
                if hasattr(self.ctx, 'release_cad_lock'):
                    self.ctx.release_cad_lock('order')
            return
        try:
            kind, payload, error = self._queue.get_nowait()
        except Empty:
            if self.is_busy():
                self.frame.after(100, self._poll)
            return

        from tkinter import messagebox
        self._busy_flag = False
        held_lock = self._holds_cad_lock
        task_id = None
        if held_lock and hasattr(self.ctx, 'active_cad_job'):
            aj = self.ctx.active_cad_job()
            task_id = str(aj['task_id']) if isinstance(aj, dict) and aj.get('task_id') else None
        if held_lock and hasattr(self.ctx, 'release_cad_lock'):
            self._holds_cad_lock = False
            self.ctx.release_cad_lock('order')
        self.start_btn.configure(state='normal')
        if kind == 'scan':
            if error is not None:
                self._journal_exc('order_preflight_failed', error)
                self.status_var.set(f'预检失败：{error}')
                if hasattr(self.ctx, 'record_task_event'):
                    self.ctx.record_task_event('order', '订单预检扫描', 'failed', detail=str(error), task_id=task_id)
                messagebox.showerror('预检失败', str(error), parent=self.frame)
                self._sync_selection_actions()
                return
            self._journal(
                'order_preflight_complete',
                order=payload.get('order_folder'),
                review_count=payload.get('review_count'),
                counts=payload.get('format_counts'),
            )
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event(
                    'order',
                    '订单预检扫描',
                    'finished',
                    output_dir=str(payload.get('order_folder') or ''),
                    detail=f"待核对 {payload.get('review_count', 0)} 项",
                    task_id=task_id,
                )
            self.load_report(payload)
            return

        if error is not None:
            self._journal_exc('order_relink_failed', error, step=kind)
            self.status_var.set(f'重链处理失败：{error}')
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event('order', f'订单处理 ({kind})', 'failed', detail=str(error), task_id=task_id)
            messagebox.showerror('操作未完成', str(error), parent=self.frame)
            self._sync_selection_actions()
            return

        if kind == 'propose':
            self.relink_state['plan'] = payload
            self.status_var.set(
                f"已列出 {len(payload['candidates'])} 个唯一重链候选，{len(payload['unresolved'])} 个仍待人工确认。"
            )
        elif kind == 'apply':
            self.relink_state['result'] = payload
            ready = payload.get('status') == 'ready_for_master_review'
            self.status_var.set(
                '隔离副本引用已全部指向副本，可继续母体建档（仍需复核配置与配合）。'
                if ready
                else f"重链副本仍待复核，尚余 {len(payload.get('remaining_references') or ())} 条未隔离引用。"
            )
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event(
                    'order',
                    '断链总装隔离重链',
                    'finished' if ready else 'needs_review',
                    output_dir=str(Path(str(payload.get('copy_assembly') or '')).parent) if payload.get('copy_assembly') else '',
                    task_id=task_id,
                )
            self._journal(
                'order_relink_complete',
                order=(self.report or {}).get('order_folder'),
                status=payload.get('status'),
                copy_assembly=payload.get('copy_assembly'),
            )
        elif kind == 'verify_master':
            self.status_var.set('副本哈希一致，已打开母体映射绑定窗口。')
            self._invoke_callback('open_master', payload, sw_exe=self.ctx.sw_exe)
        elif kind == 'diagnostics':
            self.last_diagnostics_report = payload
            self.status_var.set(
                f"装配重建因果诊断完成：健康分 {payload.get('health_score', 0)}/100 · 错误 {payload.get('error_count', 0)} · 警告 {payload.get('warning_count', 0)}（只读，未改原件）。"
            )
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event(
                    'order',
                    '装配重建因果诊断',
                    'finished',
                    output_dir=str(Path(str(payload.get('report_path') or '')).parent) if payload.get('report_path') else '',
                    detail=f"健康分 {payload.get('health_score', 0)}/100",
                    task_id=task_id,
                )
        elif kind == 'interference':
            self.last_interference_report = payload
            self.status_var.set(
                f"3D 干涉预检完成：干涉 {payload.get('interference_count', 0)} 处 · 阻断错误 {payload.get('error_count', 0)} · 警告 {payload.get('warning_count', 0)}（只读，未批准投产）。"
            )
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event(
                    'order',
                    '装配 3D 干涉预检',
                    'finished',
                    output_dir=str(Path(str(payload.get('report_path') or '')).parent) if payload.get('report_path') else '',
                    detail=f"干涉 {payload.get('interference_count', 0)} 处",
                    task_id=task_id,
                )
        elif kind == 'convert_dwg':
            self.apply_dwg_convert_result(payload)
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event(
                    'order',
                    '批量转 DWG → DXF 副本',
                    'finished' if payload.get('status') in {'ok', 'no_dwg_files'} else 'needs_review',
                    output_dir=str(payload.get('out_dir') or ''),
                    detail=f"成功 {payload.get('converted_count', 0)} / 失败 {payload.get('failed_count', 0)}",
                    task_id=task_id,
                )
            if int((payload or {}).get('converted_count') or 0) > 0 and self.order_var.get().strip():
                self.frame.after(60, self.scan)
        elif kind == 'clone_master':
            self.apply_clone_result(payload)
            if hasattr(self.ctx, 'record_task_event'):
                self.ctx.record_task_event(
                    'order',
                    '母版订单安全克隆',
                    'finished' if payload.get('status') == 'ready' else 'needs_review',
                    output_dir=str(payload.get('destination_dir') or ''),
                    detail=f"克隆 {payload.get('file_count', 0)} 件（{payload.get('relink_status', '')}）",
                    task_id=task_id,
                )
        self._sync_selection_actions()

    def prepare_relink(self) -> None:
        row, rep = self.current_row(), self.report
        if not row or not rep:
            return
        self.relink_state.update(plan=None, result=None)
        self.status_var.set('正在锁定原件与标准库候选文件校验状态…')

        def op() -> Any:
            from order_relink import propose_order_relink
            return propose_order_relink(rep, row, rep.get('selected_standard_library') or self.ctx.standard_library or None)

        self._run_relink_step('propose', op)

    def apply_relink(self) -> None:
        from tkinter import filedialog, messagebox
        from uuid import uuid4

        plan = self.relink_state.get('plan')
        if not plan:
            return
        dest_parent = filedialog.askdirectory(
            parent=self.frame,
            title='选择订单与标准件库以外的重链副本存放位置',
            initialdir=self.ctx.output_parent or None,
        )
        if not dest_parent:
            return
        sw_exe = self.ctx.sw_exe
        if not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()

        destination = Path(dest_parent) / f"{Path(plan['source_assembly']).stem}-重链-{uuid4().hex[:8]}"
        if not messagebox.askyesno(
            '确认创建隔离重链副本',
            f"已核对 {len(plan['candidates'])} 个候选映射。\n确认在新目录创建工作副本并重链？\n{destination}",
            parent=self.frame,
        ):
            return
        self.relink_state['result'] = None
        self.status_var.set('正在创建隔离副本并写回路径引用…')

        def op() -> Any:
            from isolated_cad_worker import call_isolated_cad_worker
            return call_isolated_cad_worker(
                'run_order_relink',
                plan=plan,
                directory=str(destination),
                sw_exe=sw_exe,
                approved_sha256=plan['plan_sha256'],
            )

        self._run_relink_step('apply', op)

    def register_master(self) -> None:
        result = self.relink_state.get('result')
        if not result:
            return
        self.status_var.set('正在校验重链副本完整性…')

        def op() -> Any:
            from order_relink import verify_relinked_master
            return verify_relinked_master(result)

        self._run_relink_step('verify_master', op)

    def diagnose_selected_assembly_offline(self, row: dict[str, Any] | None = None) -> dict[str, Any]:
        """基于当前订单预检引用快照执行纯离线 4 层因果诊断（不启动 SolidWorks，绝不修改原件）。"""
        from assembly_reconstruction_diagnostics import diagnose_assembly_reconstruction

        target_row = row if row is not None else self.current_row()
        if not target_row:
            raise ValueError('请先在订单列表中选择一个总装 .SLDASM 文件')
        audit = target_row.get('reference_audit') or {}
        ext_refs: list[dict[str, Any]] = []
        for item in audit.get('missing_references') or ():
            ext_refs.append({
                'name': str(item.get('name') or ''),
                'path': str(item.get('path') or item.get('name') or ''),
                'status': 'missing',
            })
        for item in audit.get('external_references') or ():
            ext_refs.append({
                'name': str(item.get('name') or ''),
                'path': str(item.get('path') or item.get('name') or ''),
                'status': 'out_of_context',
            })
        snap = {
            'assembly_id': str(target_row.get('path') or target_row.get('relative') or 'assembly'),
            'external_references': ext_refs,
            'equations': [],
            'feature_errors': [],
            'components': [],
            'mates': [],
        }
        rep = diagnose_assembly_reconstruction(snap)
        rep['offline'] = True
        self.last_diagnostics_report = rep
        self.status_var.set(
            f"装配因果诊断（离线快照）：健康分 {rep['health_score']}/100 · 错误 {rep['error_count']} · 警告 {rep['warning_count']}（未启动 CAD）。"
        )
        self._sync_selection_actions()
        return rep

    def run_assembly_diagnostics(
        self,
        *,
        offline_fixture: dict[str, Any] | str | Path | None = None,
        use_live_sw: bool | None = None,
    ) -> dict[str, Any] | None:
        """执行总装 4 层重建因果诊断（优先只读实机 SW，离线夹具或无 SW 时自动离线分析）。"""
        from assembly_reconstruction_diagnostics import run_assembly_reconstruction_diagnostics

        if offline_fixture is not None:
            rep = run_assembly_reconstruction_diagnostics(offline_fixture=offline_fixture)
            self.last_diagnostics_report = rep
            self.status_var.set(
                f"装配重建因果诊断完成：健康分 {rep['health_score']}/100 · 错误 {rep['error_count']} · 警告 {rep['warning_count']}（只读）。"
            )
            self._sync_selection_actions()
            return rep

        row = self.current_row()
        if not row or row.get('format') != 'assembly':
            return None
        sw_exe = self.ctx.sw_exe
        if use_live_sw is False or not sw_exe:
            return self.diagnose_selected_assembly_offline(row)

        asm_path = str(row['path'])
        out_dir = Path(self.ctx.root) / 'runtime' / 'preflight-reports' / f"{Path(asm_path).stem}-diag"
        self.status_var.set(f'正在只读读取 SolidWorks 装配特征、方程式与配合进行因果诊断：{Path(asm_path).name}…')

        def op() -> Any:
            from isolated_cad_worker import call_isolated_cad_worker
            return call_isolated_cad_worker(
                'assembly_diagnostics',
                asm_path=asm_path,
                sw_exe=sw_exe,
                out_dir=str(out_dir),
            )

        self._run_relink_step('diagnostics', op)
        return None

    def run_assembly_interference(
        self,
        *,
        offline_fixture: dict[str, Any] | str | Path | None = None,
    ) -> dict[str, Any] | None:
        """执行装配体只读 3D 干涉与最小间隙预检（原件全程只读，结果保持未批准投产）。"""
        from assembly_interference_preflight import run_assembly_interference_preflight

        if offline_fixture is not None:
            rep = run_assembly_interference_preflight(offline_fixture=offline_fixture)
            self.last_interference_report = rep
            self.status_var.set(
                f"3D 干涉预检完成（离线）：干涉 {rep['interference_count']} 处 · 错误 {rep['error_count']} · 警告 {rep['warning_count']}。"
            )
            self._sync_selection_actions()
            return rep

        from tkinter import filedialog
        row = self.current_row()
        if not row or row.get('format') != 'assembly':
            return None
        sw_exe = self.ctx.sw_exe
        if not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='选择 SLDWORKS.exe（只读 3D 干涉预检）', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return None
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()

        asm_path = str(row['path'])
        out_dir = Path(self.ctx.root) / 'runtime' / 'preflight-reports' / f"{Path(asm_path).stem}-interference"
        self.status_var.set(f'正在只读运行 SolidWorks 3D 干涉预检：{Path(asm_path).name}…')

        def op() -> Any:
            from isolated_cad_worker import call_isolated_cad_worker
            return call_isolated_cad_worker(
                'assembly_interference',
                asm_path=asm_path,
                sw_exe=sw_exe,
                out_dir=str(out_dir),
            )

        self._run_relink_step('interference', op)
        return None

    def apply_dwg_convert_result(self, result: dict[str, Any]) -> dict[str, Any]:
        """写入 DWG 批量转 DXF 结果，自动回填转换目录并保持原件只读。"""
        out_dir = str(result.get('out_dir') or '').strip()
        if out_dir:
            self.converted_var.set(out_dir)
            self.ctx.converted_dxf_dir = out_dir
            self.ctx.save_preferences()
        status = str(result.get('status') or '')
        if status == 'no_dwg_files':
            self.status_var.set('订单目录中未发现 .dwg 文件，未执行转换。')
        else:
            ok_n = int(result.get('converted_count') or 0)
            fail_n = int(result.get('failed_count') or 0)
            backend = str(result.get('backend') or '')
            self.status_var.set(
                f"DWG 批量转换完成（{backend}）：成功 {ok_n} 份，失败 {fail_n} 份 · 已回填转换 DXF 目录（原 DWG 全程只读）。"
            )
        self._journal(
            'order_dwg_batch_converted',
            status=status,
            converted=int(result.get('converted_count') or 0),
            failed=int(result.get('failed_count') or 0),
            out_dir=out_dir,
        )
        return result

    def convert_order_dwgs(self, *, out_dir: str | Path | None = None, ask_rescan: bool = True) -> None:
        """一键将订单内全部 .dwg 批量转为隔离 DXF 副本。"""
        from tkinter import filedialog, messagebox
        from dwg_converter import has_libredwg

        if self.is_busy():
            return
        order_raw = self.order_var.get().strip()
        if not order_raw or not Path(order_raw).is_dir():
            messagebox.showerror('请选择订单目录', '请先选择有效的订单文件夹。', parent=self.frame)
            return
        order_root = Path(order_raw).expanduser().resolve()

        sw_exe = self.ctx.sw_exe
        use_libredwg = has_libredwg()
        if not use_libredwg and not sw_exe:
            sw_exe = filedialog.askopenfilename(
                parent=self.frame,
                title='未检测到 LibreDWG，请选择 SLDWORKS.exe 转换 DWG',
                filetypes=[('SolidWorks', 'SLDWORKS.exe')],
            )
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()

        if out_dir is None:
            dest_parent = filedialog.askdirectory(
                parent=self.frame,
                title='选择 DWG→DXF 隔离副本保存位置（需在原订单目录外）',
                initialdir=self.ctx.output_parent or str(order_root.parent),
            )
            if not dest_parent:
                return
            target_dir = Path(dest_parent) / f"{order_root.name}-DXF副本-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        else:
            target_dir = Path(out_dir).expanduser().resolve()

        self.status_var.set(f'正在批量将订单内 DWG 转为隔离 DXF 副本 → {target_dir.name}…')

        def op() -> Any:
            if use_libredwg:
                from dwg_converter import convert_order_dwgs_to_dxf
                return convert_order_dwgs_to_dxf(order_root, target_dir)
            from isolated_cad_worker import call_isolated_cad_worker
            return call_isolated_cad_worker(
                'convert_order_dwgs',
                order_dir=str(order_root),
                out_dir=str(target_dir),
                sw_exe=sw_exe,
                reuse_existing=True,
            )

        self._run_relink_step('convert_dwg', op)

    def apply_clone_result(self, result: dict[str, Any]) -> dict[str, Any]:
        """更新母版克隆结果并提示切换到新克隆订单目录。"""
        dest = str(result.get('destination_dir') or '')
        status_txt = (
            f"母版克隆完成：{result.get('file_count', 0)} 个模型（引用：{result.get('relink_status', '')} · 母版只读未改）→ {dest}"
        )
        self.status_var.set(status_txt)
        if dest and Path(dest).is_dir():
            self.order_var.set(dest)
            self.ctx.active_order_dir = dest
            self.ctx.save_preferences()
        self._journal('order_master_cloned', destination=dest, status=result.get('status'), file_count=result.get('file_count'))
        return result

    def open_clone_master_dialog(self) -> None:
        from ui.dialogs.order_dialogs import open_clone_master_dialog

        open_clone_master_dialog(self)

    def find_similar_selected(self) -> None:
        row = self.current_row()
        if not row:
            return
        target = row.get('preview_dxf') or (row.get('path') if row.get('format') == 'dxf' else None)
        if not target:
            return
        self.open_similar_parts_dialog(str(target), default_library=self.library_var.get().strip() or self.ctx.standard_library)

    def save_report(self) -> None:
        from tkinter import filedialog, messagebox
        if not self.report:
            return
        dest = filedialog.asksaveasfilename(
            parent=self.frame,
            defaultextension='.json',
            initialfile='整单预检.json',
            filetypes=[('预检报告', '*.json')],
        )
        if not dest:
            return
        try:
            with Path(dest).open('x', encoding='utf-8') as stream:
                json.dump(self.report, stream, ensure_ascii=False, indent=2)
            self.status_var.set(f'预检清单已保存：{Path(dest).name}')
        except OSError as exc:
            messagebox.showerror('保存失败', str(exc), parent=self.frame)

    # ---- 跨页面一键流转 ----
    def send_to_sheet(self) -> None:
        row = self.current_row()
        if not row:
            return
        target = row.get('preview_dxf') or row.get('path')
        self.ctx.navigate('sheet', {'source': target})

    def send_to_resize(self) -> None:
        row = self.current_row()
        if not row:
            return
        self.ctx.navigate('resize', {'source': row['path']})

    def send_to_delivery(self) -> None:
        row = self.current_row()
        if not row:
            return
        order_raw = self.order_var.get().strip()
        order_name = Path(order_raw).name if order_raw else ''
        self.ctx.navigate('delivery', {'models': [row['path']], 'order': order_name})

    def _collect_order_models(self, *, parts_only: bool = False) -> list[str]:
        files = list((self.report or {}).get('files') or ()) if isinstance(self.report, dict) else []
        if parts_only:
            return [str(r['path']) for r in files if r.get('format') == 'part' and r.get('path')]
        asms = [str(r['path']) for r in files if r.get('format') == 'assembly' and r.get('path')]
        parts = [str(r['path']) for r in files if r.get('format') == 'part' and r.get('path')]
        return asms + parts

    def send_all_models_to_delivery(self) -> int:
        models = self._collect_order_models(parts_only=False)
        if not models:
            return 0
        order_raw = self.order_var.get().strip()
        order_name = Path(order_raw).name if order_raw else ''
        self.ctx.navigate('delivery', {'models': models, 'order': order_name})
        return len(models)

    def send_all_parts_to_batch_resize(self) -> int:
        parts = self._collect_order_models(parts_only=True)
        if not parts:
            return 0
        self.ctx.navigate('resize', {'models': parts, 'submode': 'batch_part'})
        return len(parts)

    def open_order_custom_properties(self, *, offline_fixture: dict[str, Any] | str | Path | None = None) -> dict[str, Any]:
        models = self._collect_order_models(parts_only=False)
        if not models:
            row = self.current_row()
            if row and row.get('format') in {'part', 'assembly'} and row.get('path'):
                models = [str(row['path'])]
        order_raw = self.order_var.get().strip()
        order_name = Path(order_raw).name if order_raw else ''
        return self.open_batch_custom_properties_dialog(models, order_hint=order_name, offline_fixture=offline_fixture)

    def open_selected_folder(self) -> None:
        from tkinter import messagebox
        row = self.current_row()
        if not row:
            return
        try:
            self.ctx.open_in_explorer(Path(row['path']).parent)
        except Exception as exc:
            messagebox.showerror('无法打开文件夹', str(exc), parent=self.frame)

    def open_selected_overview(self) -> None:
        row = self.current_row()
        if not row or not row.get('preview_dxf'):
            return
        self._invoke_callback('open_dxf_overview', row['preview_dxf'])

    def open_batch_rename_dialog(
        self,
        *,
        source_dir: str | Path | None = None,
        out_dir: str | Path | None = None,
        offline_fixture: dict[str, Any] | str | Path | None = None,
    ) -> dict[str, Any]:
        """打开装配树全链路批量重命名与图号统一同步弹窗（委派至 `ui.dialogs.order_dialogs`）。"""
        from ui.dialogs.order_dialogs import open_batch_rename_dialog

        return open_batch_rename_dialog(
            self,
            source_dir=source_dir,
            out_dir=out_dir,
            offline_fixture=offline_fixture,
        )

    def open_selected_3d_preview(
        self,
        *,
        file_path: str | Path | None = None,
        cache_dir: str | Path | None = None,
    ) -> dict[str, Any]:
        """零 SolidWorks 秒速抽取 3D 模型内嵌缩略图或解析 STEP 几何复杂度并在弹窗预览（委派至 `ui.dialogs.order_dialogs`）。"""
        from ui.dialogs.order_dialogs import open_selected_3d_preview

        return open_selected_3d_preview(
            self,
            file_path=file_path,
            cache_dir=cache_dir,
        )
