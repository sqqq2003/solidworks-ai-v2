# -*- coding: utf-8 -*-
"""② 图纸转 3D 钣金产线工作页（左清单 + 右 2D 矢量交互画布 + 底部参数核对生成）。

顶层不导入 tkinter 或 COM。所有写操作必须先经过逐件核对、批次计划与显式确认。
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Any, Callable
import uuid

from ui.pages._common import StyledPageBase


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
        self.output_var = tk.StringVar(value='')
        self.delivery_var = tk.BooleanVar(value=False)
        self.confirmed_var = tk.BooleanVar(value=False)
        self.summary_var = tk.StringVar(value='选择 DXF 图纸开始只读轮廓识别；支持在右侧直接缩放、拖拽与点选核对。')
        self.thickness_hint_var = tk.StringVar(value='板厚未识别件需人工填写或点击常用板厚')

        self.report: dict[str, Any] | None = None
        self._candidates: list[dict[str, Any]] = []
        self._by_profile: dict[int, dict[str, Any]] = {}
        self._iid_by_profile: dict[int, str] = {}
        self._profile_by_iid: dict[str, int] = {}
        self.checked_labels: set[str] = set()
        self.selected_profile: int | None = None
        self._line_review_binding: dict[str, Any] | None = None
        self._queue: Queue[tuple[Any, Exception | None]] = Queue()
        self._inspect_token = 0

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
        for var in (self.source_var, self.thickness_var, self.radius_var, self.angle_var, self.output_var):
            var.trace_add('write', self._invalidate_confirmation)
        self.delivery_var.trace_add('write', self._invalidate_confirmation)

        self.frame.configure(padx=16, pady=12)
        self.frame.columnconfigure(0, weight=1)
        self.frame.rowconfigure(1, weight=1)

        # ---- 顶部文件操作栏 ----
        top_card = self.card(self.frame, padx=14, pady=9)
        top_card.grid(row=0, column=0, sticky='ew', pady=(0, 8))
        top_card.columnconfigure(1, weight=1)

        self.label(top_card, '钣金图纸 (.DXF)', size=9, bold=True, color_key='INK2').grid(row=0, column=0, sticky='w')
        ttk.Entry(top_card, textvariable=self.source_var).grid(row=0, column=1, sticky='ew', padx=8)
        self.button(top_card, '选择图纸…', self.choose_file).grid(row=0, column=2, padx=(0, 6))
        self.reinspect_btn = self.button(top_card, '重新识别', self.inspect_current)
        self.reinspect_btn.grid(row=0, column=3, padx=(0, 6))
        self.line_review_btn = self.button(top_card, '逐线用途核对…', self.open_line_review, variant='accent')
        self.line_review_btn.configure(state='disabled')
        self.line_review_btn.grid(row=0, column=4, padx=(0, 6))
        self.overview_btn = self.button(top_card, '详细概览', self.open_overview)
        self.overview_btn.configure(state='disabled')
        self.overview_btn.grid(row=0, column=5)

        # ---- 中部左右分栏：零件清单 + 交互 2D 矢量预览 ----
        paned = tk.PanedWindow(
            self.frame,
            orient='horizontal',
            bg=self._c('LINE'),
            sashwidth=5,
            bd=0,
            relief='flat',
        )
        paned.grid(row=1, column=0, sticky='nsew')

        left_card = self.card(paned, padx=10, pady=8)
        left_card.columnconfigure(0, weight=1)
        left_card.rowconfigure(1, weight=1)
        lhead = tk.Frame(left_card, bg=self._c('SURFACE'))
        lhead.grid(row=0, column=0, columnspan=2, sticky='ew', pady=(0, 6))
        self.label(lhead, '', textvariable=self.summary_var, size=9, color_key='INK2', wraplength=410, justify='left').pack(
            side='left', fill='x', expand=True
        )
        sel_bar = tk.Frame(lhead, bg=self._c('SURFACE'))
        sel_bar.pack(side='right')
        self.button(sel_bar, '全选', self.select_all, variant='chip', padx=8, pady=2, size=8).pack(side='left', padx=(0, 4))
        self.button(sel_bar, '全不选', self.select_none, variant='chip', padx=8, pady=2, size=8).pack(side='left', padx=(0, 4))
        self.button(sel_bar, '仅选无警示件', self.select_safe_only, variant='chip', padx=8, pady=2, size=8).pack(side='left')

        cols = ('checked', 'part_no', 'size', 'thickness', 'bends', 'qty', 'pending')
        self.tree = ttk.Treeview(left_card, columns=cols, show='headings', height=10, selectmode='browse')
        for key, heading, width in (
            ('checked', '导出', 46),
            ('part_no', '编号', 62),
            ('size', '外形 (mm)', 105),
            ('thickness', '板厚及来源', 120),
            ('bends', '折弯', 46),
            ('qty', '件数', 46),
            ('pending', '待核对说明', 145),
        ):
            self.tree.heading(key, text=heading, anchor='w')
            self.tree.column(key, width=width, anchor='w', stretch=(key == 'pending'))
        self.tree.grid(row=1, column=0, sticky='nsew')
        t_scroll = ttk.Scrollbar(left_card, orient='vertical', command=self.tree.yview)
        t_scroll.grid(row=1, column=1, sticky='ns')
        self.tree.configure(yscrollcommand=t_scroll.set)
        self.tree.bind('<<TreeviewSelect>>', self._on_tree_select)
        self.tree.bind('<Button-1>', self._on_tree_click)
        self.tree.bind('<Double-1>', self._on_tree_double_click)
        self.tree.bind('<space>', self._on_tree_space)
        paned.add(left_card, minsize=380)

        right_card = self.card(paned, padx=10, pady=8)
        right_card.columnconfigure(0, weight=1)
        right_card.rowconfigure(1, weight=1)
        rhead = tk.Frame(right_card, bg=self._c('SURFACE'))
        rhead.grid(row=0, column=0, sticky='ew', pady=(0, 6))
        self.label(rhead, '2D 矢量交互预览', size=9, bold=True, color_key='INK').pack(side='left')
        self.label(rhead, '实线=轮廓 · 虚线=折弯 · 橙=标注', size=8, color_key='INK3').pack(side='left', padx=(8, 0))
        self.button(rhead, '适应', self.fit_canvas, variant='chip', padx=8, pady=2, size=8).pack(side='right')
        self.button(rhead, '－', lambda: self.zoom_by(0.8), variant='chip', padx=8, pady=2, size=8).pack(side='right', padx=(0, 4))
        self.button(rhead, '＋', lambda: self.zoom_by(1.25), variant='chip', padx=8, pady=2, size=8).pack(side='right', padx=(0, 4))

        self.canvas = tk.Canvas(
            right_card,
            bg=self._c('CANVAS_BG'),
            highlightbackground=self._c('LINE'),
            highlightthickness=1,
            width=360,
        )
        self.canvas.grid(row=1, column=0, sticky='nsew')
        self.canvas.bind('<Configure>', lambda _e: self._draw_canvas())
        self.canvas.bind('<MouseWheel>', self._on_canvas_wheel)
        self.canvas.bind('<Button-4>', lambda e: self._on_canvas_wheel(e, delta=120))
        self.canvas.bind('<Button-5>', lambda e: self._on_canvas_wheel(e, delta=-120))
        self.canvas.bind('<ButtonPress-1>', self._on_canvas_press)
        self.canvas.bind('<B1-Motion>', self._on_canvas_drag)
        self.canvas.bind('<ButtonRelease-1>', self._on_canvas_release)
        paned.add(right_card, minsize=300)

        # ---- 底部参数确认与生成区 ----
        bottom_card = self.card(self.frame, padx=14, pady=10)
        bottom_card.grid(row=2, column=0, sticky='ew', pady=(8, 0))
        bottom_card.columnconfigure(1, weight=1)

        param_row = tk.Frame(bottom_card, bg=self._c('SURFACE'))
        param_row.grid(row=0, column=0, columnspan=3, sticky='ew')
        self.label(param_row, '未识别件板厚 (mm)', size=9, color_key='INK2').pack(side='left')
        ttk.Entry(param_row, textvariable=self.thickness_var, width=8).pack(side='left', padx=(6, 6))
        for val in ('1.5', '2.0', '3.0', '4.0'):
            btn = self.button(param_row, val, lambda v=val: self.set_explicit_thickness(v), variant='chip', padx=7, pady=2, size=8)
            btn.pack(side='left', padx=(0, 4))
            self.quick_thickness_buttons[val] = btn

        self.thickness_hint_label = self.label(param_row, '', textvariable=self.thickness_hint_var, size=8, color_key='WARN')
        self.thickness_hint_label.pack(side='left', padx=(8, 12))

        self.label(param_row, '折弯内 R (mm)', size=9, color_key='INK2').pack(side='left')
        ttk.Entry(param_row, textvariable=self.radius_var, width=6).pack(side='left', padx=(4, 10))
        self.label(param_row, '角度 (°)', size=9, color_key='INK2').pack(side='left')
        ttk.Entry(param_row, textvariable=self.angle_var, width=6).pack(side='left', padx=(4, 10))
        ttk.Checkbutton(param_row, text='同时导出下料 DXF 与工艺说明', variable=self.delivery_var).pack(side='right')

        out_row = tk.Frame(bottom_card, bg=self._c('SURFACE'))
        out_row.grid(row=1, column=0, columnspan=3, sticky='ew', pady=(8, 0))
        out_row.columnconfigure(1, weight=1)
        self.label(out_row, '输出目录', size=9, color_key='INK2').grid(row=0, column=0, sticky='w')
        ttk.Entry(out_row, textvariable=self.output_var).grid(row=0, column=1, sticky='ew', padx=6)
        self.button(out_row, '选择…', self._choose_output).grid(row=0, column=2, padx=(0, 12))
        ttk.Checkbutton(
            out_row,
            text='我已核对勾选零件、板厚、折弯方向与警示项',
            variable=self.confirmed_var,
        ).grid(row=0, column=3, sticky='w', padx=(0, 10))
        self.generate_btn = self.button(out_row, '生成 3D 钣金模型', self.generate_selected, variant='primary', padx=16, pady=6)
        self.generate_btn.configure(state='disabled')
        self.generate_btn.grid(row=0, column=4, sticky='e')

        self._draw_canvas()

    def _invalidate_confirmation(self, *_args: Any) -> None:
        self.confirmed_var.set(False)

    def _on_theme_applied(self, tokens: dict[str, str]) -> None:
        self.tree.tag_configure('warn', foreground=tokens['WARN'])
        self.tree.tag_configure('frame', foreground=tokens['INK3'])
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

    def _choose_output(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askdirectory(parent=self.frame, title='选择新输出父目录')
        if chosen:
            stem = Path(self.source_var.get().strip() or 'sheet').stem
            self.output_var.set(str(Path(chosen) / f'{stem}-{uuid.uuid4().hex[:6]}'))

    def load_file(self, path: str | Path) -> None:
        src = str(Path(path))
        self.source_var.set(src)
        stem = Path(src).stem
        out_base = Path(self.ctx.output_parent or (Path.home() / 'Desktop' / 'text')) / '图纸转模型'
        self.output_var.set(str(out_base / f'{stem}-{uuid.uuid4().hex[:6]}'))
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
            self.overview_btn.configure(state='disabled')
            self.line_review_btn.configure(state='disabled')
            return
        self._inspect_token += 1
        token = self._inspect_token
        self._busy_flag = True
        self.reinspect_btn.configure(state='disabled')
        self.generate_btn.configure(state='disabled')
        self.summary_var.set('正在只读分析 DXF 轮廓、折弯线与标注…')

        def worker() -> None:
            try:
                from sheet_batch_review import inspect_sheet_batch
                rep = inspect_sheet_batch(src)
                self._queue.put(((token, rep), None))
            except Exception as exc:
                self._queue.put(((token, None), exc))

        Thread(target=worker, daemon=True, name='sheet-pipeline-inspect').start()
        self.frame.after(80, self._poll)

    def _poll(self) -> None:
        if not self.frame.winfo_exists():
            return
        try:
            payload, error = self._queue.get_nowait()
        except Empty:
            if self._busy_flag:
                self.frame.after(90, self._poll)
            return
        token, rep = payload
        if token != self._inspect_token:
            return
        self._busy_flag = False
        self.reinspect_btn.configure(state='normal')
        if error is not None:
            from tkinter import messagebox
            self._journal_exc('sheet_batch_review_failed', error, source=self.source_var.get())
            self.summary_var.set(f'图纸识别失败：{error}')
            messagebox.showerror('无法识别图纸', str(error), parent=self.frame)
            return
        self._apply_report(rep)

    def _apply_report(self, report: dict[str, Any]) -> None:
        self.report = report
        self._candidates = list(report.get('candidates') or ())
        self._by_profile = {int(c['profile']): c for c in self._candidates if 'profile' in c}
        self._iid_by_profile.clear()
        self._profile_by_iid.clear()
        self.checked_labels.clear()
        self.confirmed_var.set(False)

        for c in self._candidates:
            if not c.get('text_frame') and not c.get('line_role_pending'):
                self.checked_labels.add(str(c['label']))

        self.tree.delete(*self.tree.get_children())
        all_pts: list[tuple[float, float]] = []
        for c in self._candidates:
            prof = int(c['profile'])
            label = str(c['label'])
            checked_mark = '☑' if label in self.checked_labels else '☐'
            if c.get('thickness_conflict'):
                thk_str = '板厚冲突'
            elif c.get('thickness_mm') is not None:
                thk_str = f"{float(c['thickness_mm']):g} ({c.get('thickness_source') or '图面'})"
            else:
                thk_str = '未识别'
            pending_txt = '；'.join(c.get('pending_items') or ()) or '待确认'
            tag = 'frame' if c.get('text_frame') else ('warn' if (c.get('thickness_conflict') or c.get('has_local_special_note')) else '')
            iid = self.tree.insert(
                '',
                'end',
                values=(
                    checked_mark,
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

        first_real = next((int(c['profile']) for c in self._candidates if not c.get('text_frame')), None)
        if first_real is None and self._candidates:
            first_real = int(self._candidates[0]['profile'])
        self.selected_profile = first_real
        if first_real is not None and first_real in self._iid_by_profile:
            self.tree.selection_set(self._iid_by_profile[first_real])

        self.overview_btn.configure(state='normal')
        self.line_review_btn.configure(state='normal')
        self.generate_btn.configure(state='normal')
        self._refresh_counts()
        self._draw_canvas()

    def _refresh_counts(self) -> None:
        real = [c for c in self._candidates if not c.get('text_frame')]
        selected = [c for c in real if str(c['label']) in self.checked_labels]
        warn_cnt = sum(1 for c in real if c.get('thickness_conflict') or c.get('has_local_special_note'))
        missing_thk = sum(1 for c in selected if c.get('thickness_mm') is None)
        self.summary_var.set(f'识别 {len(real)} 件实体轮廓 · 已勾选 {len(selected)} 件 · 警示 {warn_cnt} 件')
        if not selected:
            self.thickness_hint_var.set('请至少勾选 1 个零件')
            self.thickness_hint_label.configure(fg=self._c('WARN'))
        elif missing_thk:
            self.thickness_hint_var.set(f'有 {missing_thk} 件未识别板厚，请填写或点选常用板厚')
            self.thickness_hint_label.configure(fg=self._c('WARN'))
        else:
            self.thickness_hint_var.set('已选件均有图纸标注板厚')
            self.thickness_hint_label.configure(fg=self._c('OK'))

    def set_explicit_thickness(self, value: str) -> None:
        """由操作员主动点击常用板厚按钮写入目标值（绝不未经操作员触发自动填值）。"""
        self.thickness_var.set(str(value))
        self.confirmed_var.set(False)

    def _toggle_profile_check(self, prof: int) -> None:
        cand = self._by_profile.get(prof)
        iid = self._iid_by_profile.get(prof)
        if not cand or not iid:
            return
        label = str(cand['label'])
        if label in self.checked_labels:
            self.checked_labels.remove(label)
        else:
            self.checked_labels.add(label)
        vals = list(self.tree.item(iid, 'values'))
        vals[0] = '☑' if label in self.checked_labels else '☐'
        self.tree.item(iid, values=vals)
        self.confirmed_var.set(False)
        self._refresh_counts()

    def select_all(self) -> None:
        for c in self._candidates:
            if not c.get('text_frame'):
                self.checked_labels.add(str(c['label']))
        self._sync_tree_checks()

    def select_none(self) -> None:
        self.checked_labels.clear()
        self._sync_tree_checks()

    def select_safe_only(self) -> None:
        self.checked_labels = {
            str(c['label'])
            for c in self._candidates
            if not c.get('text_frame') and not c.get('thickness_conflict') and not c.get('has_local_special_note')
        }
        self._sync_tree_checks()

    def _sync_tree_checks(self) -> None:
        for prof, iid in self._iid_by_profile.items():
            cand = self._by_profile[prof]
            vals = list(self.tree.item(iid, 'values'))
            vals[0] = '☑' if str(cand['label']) in self.checked_labels else '☐'
            self.tree.item(iid, values=vals)
        self.confirmed_var.set(False)
        self._refresh_counts()

    def _on_tree_select(self, _event: Any = None) -> None:
        sel = self.tree.selection()
        if not sel:
            return
        prof = self._profile_by_iid.get(sel[0])
        if prof is not None and prof != self.selected_profile:
            self.selected_profile = prof
            self._draw_canvas()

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

    def zoom_by(self, factor: float) -> None:
        self._zoom = max(0.3, min(12.0, self._zoom * factor))
        self._draw_canvas()

    def _on_canvas_wheel(self, event: Any, delta: int | None = None) -> str:
        d = delta if delta is not None else getattr(event, 'delta', 0)
        self.zoom_by(1.15 if d > 0 else 0.87)
        return 'break'

    def _on_canvas_press(self, event: Any) -> None:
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
        self._pan_x = self._drag_origin_pan[0] + dx
        self._pan_y = self._drag_origin_pan[1] + dy
        self._draw_canvas()

    def _on_canvas_release(self, event: Any) -> None:
        was_drag = self._drag_moved
        self._drag_start = None
        self._drag_moved = False
        if not was_drag:
            self._select_contour_at(event.x, event.y)

    def _select_contour_at(self, px: float, py: float) -> None:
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
        if best_prof is not None and best_prof in self._iid_by_profile:
            iid = self._iid_by_profile[best_prof]
            self.tree.selection_set(iid)
            self.tree.see(iid)
            self.selected_profile = best_prof
            self._draw_canvas()

    def _draw_canvas(self) -> None:
        c = self.canvas
        t = self.tokens
        c.delete('all')
        if not self._candidates or not self._world_bounds:
            w = max(c.winfo_width(), 240)
            h = max(c.winfo_height(), 180)
            c.create_text(w / 2, h / 2, text='选择 DXF 图纸后在此交互预览轮廓与折弯警示', fill=t['INK3'], font=(self.family, 9))
            self._last_transform = None
            return

        x0, y0, x1, y1 = self._world_bounds
        cw = max(c.winfo_width(), 320)
        ch = max(c.winfo_height(), 220)
        base_scale = min(max(cw - 40, 1) / max(x1 - x0, 1e-6), max(ch - 40, 1) / max(y1 - y0, 1e-6))
        scale = base_scale * self._zoom
        pad_x = 20.0
        self._last_transform = (x0, y0, scale, ch, pad_x)

        def to_px(wx: float, wy: float) -> tuple[float, float]:
            return (pad_x + (wx - x0) * scale + self._pan_x, ch - 20 - (wy - y0) * scale + self._pan_y)

        for cand in self._candidates:
            prof = int(cand['profile'])
            is_sel = prof == self.selected_profile
            is_frame = bool(cand.get('text_frame'))
            pts = cand.get('contour_points') or ()
            if len(pts) >= 2:
                flat = [coord for wx, wy in pts for coord in to_px(wx, wy)]
                c.create_line(
                    *flat,
                    fill=t['ACCENT'] if is_sel else (t['INK3'] if is_frame else t['CANVAS_LINE']),
                    width=3 if is_sel else 1,
                    dash=(3, 3) if is_frame and not is_sel else (),
                )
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
            if b and len(b) == 4:
                lx, ly = to_px(b[0], b[3])
                c.create_text(
                    lx + 2, ly - 8,
                    anchor='sw',
                    text=str(cand.get('part_no') or f'#{prof}'),
                    fill=t['ACCENT'] if is_sel else t['INK2'],
                    font=(self.family, 8, 'bold' if is_sel else 'normal'),
                )
            if is_sel:
                for txt in cand.get('nearby_texts') or ():
                    tx, ty = to_px(txt['x'], txt['y'])
                    c.create_oval(tx - 4, ty - 4, tx + 4, ty + 4, outline=t['WARN'], width=2)
                    c.create_text(tx + 6, ty, anchor='w', text=str(txt.get('text', ''))[:18], fill=t['WARN'], font=(self.family, 8, 'bold'))

    def open_overview(self) -> None:
        src = self.source_var.get().strip()
        if src:
            self._invoke_callback('open_dxf_overview', src)

    def open_line_review(self) -> None:
        src = self.source_var.get().strip()
        if src:
            self._invoke_callback('open_batch_line_review', src, self.frame, on_applied=self.inspect_current)

    def generate_selected(self) -> None:
        from tkinter import filedialog, messagebox
        import math

        src = self.source_var.get().strip()
        if not src or not Path(src).is_file():
            messagebox.showerror('请选择图纸', '请先选择有效的 DXF 文件。', parent=self.frame)
            return
        if not self.confirmed_var.get():
            messagebox.showwarning('请先人工核对', '请先勾选「我已核对勾选零件、板厚、折弯方向与警示项」。', parent=self.frame)
            return

        selected_cands = [c for c in self._candidates if not c.get('text_frame') and str(c['label']) in self.checked_labels]
        if not selected_cands:
            messagebox.showwarning('未勾选零件', '请至少勾选一个要生成 3D 模型的零件。', parent=self.frame)
            return

        sw_exe = self.ctx.sw_exe
        if not sw_exe:
            sw_exe = filedialog.askopenfilename(parent=self.frame, title='首次使用，选择 SLDWORKS.exe', filetypes=[('SolidWorks', 'SLDWORKS.exe')])
            if not sw_exe:
                return
            self.ctx.sw_exe = sw_exe
            self.ctx.save_preferences()

        # 仅当选中件全都有自身图纸板厚时才允许未填通用板厚；否则必须显式填写
        raw_t = self.thickness_var.get().strip()
        if not raw_t and all(c.get('thickness_mm') is not None for c in selected_cands):
            raw_t = str(selected_cands[0]['thickness_mm'])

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

        try:
            source_path = Path(src).resolve(strict=True)
            source_sha = hashlib.sha256(source_path.read_bytes()).hexdigest()
            if self.report and self.report.get('source_sha256') and source_sha != self.report['source_sha256']:
                raise ValueError('图纸在预检之后已变化，请先点击「重新识别」。')

            from cad_analyzer import analyze_cad_file
            from batch_export import batch_process_plan, discover_sheet_parts, require_batch_process_ready, selected_sheet_jobs
            from batch_line_reviews import load_batch_line_reviews
            from project_workbench import confirm_job

            analysis = analyze_cad_file(source_path)
            binding = self.callbacks.get('get_batch_line_binding')() if callable(self.callbacks.get('get_batch_line_binding')) else self._line_review_binding
            entries = binding['entries'] if binding and binding.get('source') == str(source_path) else []
            jobs = discover_sheet_parts(analysis, line_role_reviews=load_batch_line_reviews(analysis, entries))
            selected_jobs = selected_sheet_jobs(jobs, tuple(c['label'] for c in selected_cands))
            selected_profiles = {j.profile_index + 1 for j in selected_jobs}
            selected_entries = [e for e in entries if e['profile'] in selected_profiles]
            process_plan = batch_process_plan(selected_jobs, t_mm, r_mm, a_deg)
            require_batch_process_ready(process_plan)
            table_hashes = {row['factory_selection']['table_file_sha256'] for row in process_plan if row['factory_selection']}
            if len(table_hashes) > 1:
                raise ValueError('本厂折弯扣除表在检查期间发生变化，请重新识别。')

            job = confirm_job({
                'kind': 'sheet',
                'action': 'batch',
                'name': source_path.name,
                'source': str(source_path),
                'sw_exe': sw_exe,
                'output_dir': out_dir,
                'thickness': t_mm,
                'radius': r_mm,
                'angle': a_deg,
                'selected_labels': [j.label for j in selected_jobs],
                'factory_bend_table_sha256': next(iter(table_hashes), None),
                **({'sheet_delivery': True} if self.delivery_var.get() else {}),
                **({'batch_line_reviews': selected_entries} if selected_entries else {}),
            })
            self._journal('sheet_pipeline_job_submitted', source=str(source_path), count=len(selected_jobs))
            self._invoke_callback('start_jobs', [job])
        except Exception as exc:
            self._journal_exc('sheet_pipeline_confirm_failed', exc, source=src)
            messagebox.showerror('无法生成', str(exc), parent=self.frame)
