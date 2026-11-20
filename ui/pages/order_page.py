# -*- coding: utf-8 -*-
"""① 订单预检与断链重链工作页（单窗嵌入，顶层无 tkinter / COM 导入）。"""

from __future__ import annotations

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
        self.relink_state: dict[str, Any] = {'busy': False, 'plan': None, 'result': None}
        self._queue: Queue[tuple[str, Any, Exception | None]] = Queue()
        self._visible_indices: list[int] = []
        self._filter_buttons: dict[str, Any] = {}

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
        ttk.Checkbutton(top_bar, text='读取 SolidWorks 装配引用（使用全局 SW 程序）', variable=self.check_native_var).pack(side='left')
        self.save_btn = self.button(top_bar, '保存预检清单', self.save_report)
        self.save_btn.configure(state='disabled')
        self.save_btn.pack(side='right', padx=(6, 0))
        self.start_btn = self.button(top_bar, '开始只读预检', self.scan, variant='primary')
        self.start_btn.pack(side='right')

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
        self.tree = ttk.Treeview(tree_wrap, columns=cols, show='headings', height=7, selectmode='browse')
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
        paned.add(tree_wrap, minsize=140)

        detail_wrap = self.card(paned, padx=8, pady=6)
        detail_wrap.columnconfigure(0, weight=1)
        detail_wrap.rowconfigure(0, weight=1)
        self.detail_text = tk.Text(
            detail_wrap,
            height=6,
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
        paned.add(detail_wrap, minsize=95)

        # ---- 跨产线流转 & 断链重链操作条 ----
        action_card = self.card(self.frame, padx=12, pady=8)
        action_card.grid(row=4, column=0, sticky='ew', pady=(8, 0))

        row1 = tk.Frame(action_card, bg=self._c('SURFACE'))
        row1.pack(fill='x')
        self.label(row1, '跨产线流转：', size=9, bold=True, color_key='INK2').pack(side='left', padx=(0, 6))
        self.handoff_sheet_btn = self.button(row1, '送去图纸转 3D →', self.send_to_sheet, variant='accent')
        self.handoff_sheet_btn.configure(state='disabled')
        self.handoff_sheet_btn.pack(side='left', padx=(0, 6))

        self.handoff_resize_btn = self.button(row1, '送去模型改型 →', self.send_to_resize, variant='accent')
        self.handoff_resize_btn.configure(state='disabled')
        self.handoff_resize_btn.pack(side='left', padx=(0, 6))

        self.handoff_delivery_btn = self.button(row1, '送去一键出图 →', self.send_to_delivery, variant='accent')
        self.handoff_delivery_btn.configure(state='disabled')
        self.handoff_delivery_btn.pack(side='left', padx=(0, 6))

        self.open_folder_btn = self.button(row1, '打开所在文件夹', self.open_selected_folder)
        self.open_folder_btn.configure(state='disabled')
        self.open_folder_btn.pack(side='right')

        self.view_dxf_btn = self.button(row1, '详细图形概览', self.open_selected_overview)
        self.view_dxf_btn.configure(state='disabled')
        self.view_dxf_btn.pack(side='right', padx=(0, 6))

        row2 = tk.Frame(action_card, bg=self._c('SURFACE'))
        row2.pack(fill='x', pady=(6, 0))
        self.label(row2, '断链总装隔离重链：', size=9, bold=True, color_key='INK2').pack(side='left', padx=(0, 6))
        self.prepare_relink_btn = self.button(row2, '1. 核对重链候选', self.prepare_relink)
        self.prepare_relink_btn.configure(state='disabled')
        self.prepare_relink_btn.pack(side='left', padx=(0, 6))

        self.apply_relink_btn = self.button(row2, '2. 创建隔离重链副本', self.apply_relink)
        self.apply_relink_btn.configure(state='disabled')
        self.apply_relink_btn.pack(side='left', padx=(0, 6))

        self.register_master_btn = self.button(row2, '3. 打开母体映射', self.register_master)
        self.register_master_btn.configure(state='disabled')
        self.register_master_btn.pack(side='left')

        if self.report:
            self.load_report(self.report)

    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        self.tree.tag_configure('review', foreground=tokens['WARN'])
        self.tree.tag_configure('ok', foreground=tokens['OK'])

    def accept_handoff(self, payload: dict[str, Any] | None = None) -> None:
        if not isinstance(payload, dict):
            return
        if payload.get('order_dir'):
            self.order_var.set(str(payload['order_dir']))
        if payload.get('auto_scan') and self.order_var.get().strip():
            self.scan()

    def _pick_dir(self, var: Any, title: str, ctx_attr: str) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.frame, title=title)
        if chosen:
            var.set(chosen)
            setattr(self.ctx, ctx_attr, chosen)
            self.ctx.save_preferences()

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

    def _sync_selection_actions(self) -> None:
        row = self.current_row()
        busy = self._busy_flag or self.relink_state['busy']
        has_row = row is not None and not busy
        fmt = (row or {}).get('format', '')
        preview_dxf = (row or {}).get('preview_dxf')

        can_sheet = has_row and bool(preview_dxf or fmt == 'dxf')
        can_resize = has_row and fmt in {'part', 'assembly'}
        can_delivery = has_row and fmt in {'part', 'assembly'}
        can_overview = has_row and bool(preview_dxf)

        self.handoff_sheet_btn.configure(state='normal' if can_sheet else 'disabled')
        self.handoff_resize_btn.configure(state='normal' if can_resize else 'disabled')
        self.handoff_delivery_btn.configure(state='normal' if can_delivery else 'disabled')
        self.open_folder_btn.configure(state='normal' if has_row else 'disabled')
        self.view_dxf_btn.configure(state='normal' if can_overview else 'disabled')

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
            self.detail_text.insert('end', '\n'.join(lines))
        else:
            self.detail_text.insert('end', '在上方列表选择一条文件记录，可查看断链诊断、标注提醒并一键送入对应产线。')
        self.detail_text.configure(state='disabled')

    # ---- 后台扫描与重链 ----
    def scan(self) -> None:
        from tkinter import messagebox
        order_dir = self.order_var.get().strip()
        if not order_dir:
            messagebox.showerror('请选择订单文件夹', '请先选择一个订单根目录。', parent=self.frame)
            return
        converted_dir = self.converted_var.get().strip()
        library_dir = self.library_var.get().strip()
        check_native = bool(self.check_native_var.get())
        sw_exe = self.ctx.sw_exe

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
        self.relink_state['busy'] = True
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
            return
        try:
            kind, payload, error = self._queue.get_nowait()
        except Empty:
            if self._busy_flag or self.relink_state['busy']:
                self.frame.after(100, self._poll)
            return

        from tkinter import messagebox
        if kind == 'scan':
            self._busy_flag = False
            self.start_btn.configure(state='normal')
            if error is not None:
                self._journal_exc('order_preflight_failed', error)
                self.status_var.set(f'预检失败：{error}')
                messagebox.showerror('预检失败', str(error), parent=self.frame)
                self._sync_selection_actions()
                return
            self._journal(
                'order_preflight_complete',
                order=payload.get('order_folder'),
                review_count=payload.get('review_count'),
                counts=payload.get('format_counts'),
            )
            self.load_report(payload)
            return

        self.relink_state['busy'] = False
        self.start_btn.configure(state='normal')
        if error is not None:
            self._journal_exc('order_relink_failed', error, step=kind)
            self.status_var.set(f'重链处理失败：{error}')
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
            self._journal(
                'order_relink_complete',
                order=(self.report or {}).get('order_folder'),
                status=payload.get('status'),
                copy_assembly=payload.get('copy_assembly'),
            )
        elif kind == 'verify_master':
            self.status_var.set('副本哈希一致，已打开母体映射绑定窗口。')
            self._invoke_callback('open_master', payload, sw_exe=self.ctx.sw_exe)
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
            from order_relink import run_order_relink
            return run_order_relink(plan, destination, sw_exe, approved_sha256=plan['plan_sha256'])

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
        self.ctx.navigate('delivery', {'models': [row['path']]})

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
