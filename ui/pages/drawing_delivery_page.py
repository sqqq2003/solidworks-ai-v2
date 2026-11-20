# -*- coding: utf-8 -*-
"""④ 一键出图与车间交付工作页（批量出图实时表 + 自动扫描清单与零 SHA256 手填打包）。

顶层不导入 tkinter 或 COM。所有产物保留 production_approved=False 与完整文件哈希溯源。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
from threading import Thread
from typing import Any, Callable
import uuid

from ui.pages._common import StyledPageBase


def scan_workshop_source(source_root: str | Path) -> dict[str, Any]:
    """只读扫描来源目录内合法的出图回执、展开清单与独立下料表，自动排除重复引用文件。"""
    root = Path(source_root).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError(f'来源目录不存在：{source_root}')

    reports: list[Path] = []
    referenced_files: set[Path] = set()
    summary_rows: list[str] = []

    for cand in sorted(root.rglob('*.json')):
        if not cand.is_file():
            continue
        if cand.name in {'batch_drawing_progress.json', '车间交付清单.json'}:
            continue
        try:
            data = json.loads(cand.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeError, ValueError):
            continue
        if not isinstance(data, dict) or data.get('schema_version') != 1:
            continue
        if cand.name == 'batch_drawing_manifest.json':
            reports.append(cand)
            bindings = data.get('output_bindings') or []
            passed = sum(1 for item in (data.get('items') or []) if item.get('status') == 'passed')
            summary_rows.append(f'出图清单：{cand.relative_to(root).as_posix()}（通过 {passed}/{len(data.get("items") or ())} 件）')
            for b in bindings:
                arts = (b.get('artifacts') or {}) if isinstance(b, dict) else {}
                for art in arts.values():
                    p = (art or {}).get('path') if isinstance(art, dict) else None
                    if p:
                        try:
                            referenced_files.add(Path(p).resolve())
                        except OSError:
                            pass
        elif data.get('status') == 'exported_pending_engineering_review' and data.get('model_path') and data.get('artifacts'):
            reports.append(cand)
            summary_rows.append(f'下料展开：{cand.relative_to(root).as_posix()}（{Path(data["model_path"]).stem}）')
            for name in ('下料.DXF', '折弯参考.DXF', '尺寸与工艺说明.txt'):
                if (cand.parent / name).is_file():
                    referenced_files.add((cand.parent / name).resolve())

    # 仅收集未被上述回执引用的独立下料表文件，避免与车间 manifest 冲突
    cut_lists: list[Path] = []
    for cand in sorted(root.rglob('*')):
        if not cand.is_file() or cand.suffix.casefold() not in {'.csv', '.xlsx', '.pdf'}:
            continue
        resolved = cand.resolve()
        if resolved in referenced_files:
            continue
        lower = cand.name.casefold()
        if ('下料' in cand.name or 'cut' in lower) and '交付' not in cand.name:
            cut_lists.append(resolved)
            summary_rows.append(f'独立下料表：{cand.relative_to(root).as_posix()}')

    return {
        'source_root': str(root),
        'reports': [str(p) for p in reports],
        'cut_lists': [str(p) for p in cut_lists],
        'summary_lines': summary_rows,
    }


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
        self.models_summary_var = tk.StringVar(value='未选择模型（支持单件 .SLDPRT / 总装 .SLDASM 或多件批量出图）')
        self.sheet_var = tk.StringVar(value='A2')
        self.scale_var = tk.StringVar(value='1:10')
        self.preset_var = tk.StringVar(value=getattr(ctx, 'drawing_preset', '') or '')
        self.draw_out_var = tk.StringVar(value=self._suggest_drawing_output())
        self.draw_status_var = tk.StringVar(value='选择模型并确认图幅与比例后，一键后台生成三视图、球标、PDF 与 BOM CSV。')

        # 出图后台进程与状态
        self._draw_process: Any = None
        self._draw_out_dir: Path | None = None
        self._draw_models_root: Path | None = None
        self._draw_log_path: Path | None = None
        self._draw_manifest: dict[str, Any] | None = None
        self._draw_done = True

        # 车间交付状态
        default_order = Path(ctx.active_order_dir).name if getattr(ctx, 'active_order_dir', '') else ''
        self.shop_order_var = tk.StringVar(value=default_order)
        self.shop_rev_var = tk.StringVar(value='R01')
        self.shop_source_var = tk.StringVar(value=getattr(ctx, 'last_drawing_output_dir', '') or '')
        self.shop_status_var = tk.StringVar(value='无需手动粘贴 SHA256：自动扫描出图/展开清单，一键校验并生成带溯源车间交付包。')
        self._scanned_workshop: dict[str, Any] | None = None
        self._last_package_dir: str = ''
        self._pkg_queue: Queue[tuple[Any, Exception | None]] = Queue()

        self._sheet_buttons: dict[str, Any] = {}
        self._scale_buttons: dict[str, Any] = {}

        # 读取 user_settings 里的上次 drawing 偏好（只读 sheet/scale/preset）
        self._load_drawing_prefs()

        self.frame.configure(padx=12, pady=10)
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

        # ==== 上卡片：步骤 ① 一键批量出图 ====
        draw_card = self.card(self.inner, padx=14, pady=10)
        draw_card.grid(row=0, column=0, sticky='ew', pady=(0, 10))
        draw_card.columnconfigure(1, weight=1)

        h1 = tk.Frame(draw_card, bg=self._c('SURFACE'))
        h1.grid(row=0, column=0, columnspan=4, sticky='ew', pady=(0, 8))
        self.label(h1, '① 模型一键三视图 / 球标 / BOM / PDF', size=11, bold=True, color_key='INK').pack(side='left')
        self.label(h1, '保持所选比例 · 自动 PDF 重开核验与 BOM 清洗', size=8, color_key='INK3').pack(side='left', padx=(10, 0))

        # 模型选择行
        self.label(draw_card, '出图模型', size=9, color_key='INK2').grid(row=1, column=0, sticky='w', pady=3)
        self.label(draw_card, '', textvariable=self.models_summary_var, size=9, color_key='INK', anchor='w').grid(
            row=1, column=1, sticky='ew', padx=8, pady=3
        )
        m_btns = tk.Frame(draw_card, bg=self._c('SURFACE'))
        m_btns.grid(row=1, column=2, columnspan=2, sticky='e', pady=3)
        self.button(m_btns, '选择单件/总装…', self.choose_single_model).pack(side='left', padx=(0, 6))
        self.button(m_btns, '多选批量模型…', self.choose_multi_models).pack(side='left', padx=(0, 6))
        self.button(m_btns, '清空', self.clear_models, variant='chip', padx=8, pady=4).pack(side='left')

        # 图幅 + 比例快捷芯片 + 模板
        spec_row = tk.Frame(draw_card, bg=self._c('SURFACE'))
        spec_row.grid(row=2, column=0, columnspan=4, sticky='ew', pady=6)
        self.label(spec_row, '图幅：', size=9, color_key='INK2').pack(side='left')
        for sh in ('A2', 'A3'):
            b = self.button(spec_row, sh, lambda s=sh: self.select_sheet(s), variant='accent' if self.sheet_var.get() == sh else 'chip', padx=10, pady=3)
            b.pack(side='left', padx=(0, 5))
            self._sheet_buttons[sh] = b

        self.label(spec_row, '  比例：', size=9, color_key='INK2').pack(side='left', padx=(8, 0))
        for sc in ('1:2', '1:5', '1:10', '1:20'):
            b = self.button(spec_row, sc, lambda s=sc: self.select_scale(s), variant='accent' if self.scale_var.get() == sc else 'chip', padx=9, pady=3)
            b.pack(side='left', padx=(0, 4))
            self._scale_buttons[sc] = b

        self.button(spec_row, '保存当前图框与 BOM 为模板…', self.save_preset_dialog, variant='chip', padx=9, pady=3, size=8).pack(side='right')
        self.button(spec_row, '选择工厂模板…', self.choose_preset, variant='chip', padx=9, pady=3, size=8).pack(side='right', padx=(0, 6))

        # 模板路径 & 输出目录行
        self.label(draw_card, '工厂出图模板', size=9, color_key='INK2').grid(row=3, column=0, sticky='w', pady=3)
        ttk.Entry(draw_card, textvariable=self.preset_var).grid(row=3, column=1, sticky='ew', padx=8, pady=3)
        self.button(draw_card, '清除模板', lambda: self._set_preset(''), variant='chip', padx=8, pady=3, size=8).grid(row=3, column=2, padx=(0, 6))

        self.label(draw_card, '出图输出目录', size=9, color_key='INK2').grid(row=4, column=0, sticky='w', pady=3)
        ttk.Entry(draw_card, textvariable=self.draw_out_var).grid(row=4, column=1, sticky='ew', padx=8, pady=3)
        self.button(draw_card, '选择…', self.choose_draw_output).grid(row=4, column=2, padx=(0, 6))
        self.start_draw_btn = self.button(draw_card, '一键批量出图（PDF + BOM）', self.start_batch_drawing, variant='primary', padx=14, pady=5)
        self.start_draw_btn.grid(row=4, column=3, sticky='e')

        self.label(draw_card, '', textvariable=self.draw_status_var, size=9, color_key='INK2', wraplength=820, justify='left').grid(
            row=5, column=0, columnspan=4, sticky='w', pady=(6, 4)
        )

        # 内嵌进度与逐件清单表
        cols = ('id', 'spec', 'status', 'detail', 'advice')
        tree_wrap = tk.Frame(draw_card, bg=self._c('SURFACE'))
        tree_wrap.grid(row=6, column=0, columnspan=4, sticky='ew')
        tree_wrap.columnconfigure(0, weight=1)
        self.draw_tree = ttk.Treeview(tree_wrap, columns=cols, show='headings', height=6, selectmode='extended')
        for k, h, w in (
            ('id', '条目编号', 130),
            ('spec', '图幅 / 比例', 95),
            ('status', '状态', 85),
            ('detail', '实际出图文件 / 失败原因', 290),
            ('advice', '处理建议', 210),
        ):
            self.draw_tree.heading(k, text=h, anchor='w')
            self.draw_tree.column(k, width=w, anchor='w', stretch=(k == 'detail'))
        self.draw_tree.grid(row=0, column=0, sticky='ew')
        ds = ttk.Scrollbar(tree_wrap, orient='vertical', command=self.draw_tree.yview)
        ds.grid(row=0, column=1, sticky='ns')
        self.draw_tree.configure(yscrollcommand=ds.set)

        draw_bar = tk.Frame(draw_card, bg=self._c('SURFACE'))
        draw_bar.grid(row=7, column=0, columnspan=4, sticky='ew', pady=(6, 0))
        self.open_draw_btn = self.button(draw_bar, '打开出图目录', self.open_draw_output)
        self.open_draw_btn.configure(state='disabled')
        self.open_draw_btn.pack(side='left', padx=(0, 6))
        self.retry_selected_btn = self.button(draw_bar, '补跑选中未完成项…', self.retry_selected)
        self.retry_selected_btn.configure(state='disabled')
        self.retry_selected_btn.pack(side='left')
        self.retry_oversized_btn = self.button(draw_bar, '放不下条目自动调比例重试…', self.retry_oversized, variant='accent')
        self.retry_oversized_btn.configure(state='disabled')
        self.retry_oversized_btn.pack(side='right')

        # ==== 下卡片：步骤 ② 一键打包发车间 ====
        shop_card = self.card(self.inner, padx=14, pady=10)
        shop_card.grid(row=1, column=0, sticky='ew')
        shop_card.columnconfigure(1, weight=1)

        h2 = tk.Frame(shop_card, bg=self._c('SURFACE'))
        h2.grid(row=0, column=0, columnspan=4, sticky='ew', pady=(0, 8))
        self.label(h2, '② 一键打包发车间（自动校验与溯源）', size=11, bold=True, color_key='INK').pack(side='left')
        self.button(h2, '高级审核 / 验收回传工具…', lambda: self._invoke_callback('open_legacy_delivery'), variant='chip', padx=9, pady=3, size=8).pack(
            side='right'
        )

        top_shop = tk.Frame(shop_card, bg=self._c('SURFACE'))
        top_shop.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(0, 6))
        self.label(top_shop, '订单编号', size=9, color_key='INK2').pack(side='left')
        ttk.Entry(top_shop, textvariable=self.shop_order_var, width=20).pack(side='left', padx=(6, 16))
        self.label(top_shop, '交付版次', size=9, color_key='INK2').pack(side='left')
        ttk.Entry(top_shop, textvariable=self.shop_rev_var, width=10).pack(side='left', padx=(6, 16))
        self.label(top_shop, '自动收集该目录下的 PDF / BOM CSV / 下料 DXF 与独立下料表', size=8, color_key='INK3').pack(side='left')

        self.label(shop_card, '结果来源目录', size=9, color_key='INK2').grid(row=2, column=0, sticky='w', pady=3)
        ttk.Entry(shop_card, textvariable=self.shop_source_var).grid(row=2, column=1, sticky='ew', padx=8, pady=3)
        self.button(shop_card, '选择目录…', self.choose_shop_source).grid(row=2, column=2, padx=(0, 6))
        self.scan_shop_btn = self.button(shop_card, '扫描可打包资料', self.scan_shop_inputs)
        self.scan_shop_btn.grid(row=2, column=3)

        self.shop_listbox = tk.Listbox(
            shop_card,
            height=4,
            bg=self._c('SURFACE2'),
            fg=self._c('INK'),
            bd=0,
            highlightthickness=1,
            highlightbackground=self._c('LINE'),
            font=(self.family, 9),
        )
        self.shop_listbox.grid(row=3, column=0, columnspan=4, sticky='ew', pady=(6, 6))

        shop_bottom = tk.Frame(shop_card, bg=self._c('SURFACE'))
        shop_bottom.grid(row=4, column=0, columnspan=4, sticky='ew')
        self.label(shop_bottom, '', textvariable=self.shop_status_var, size=9, color_key='INK2', wraplength=540, justify='left').pack(
            side='left', fill='x', expand=True
        )
        self.build_pkg_btn = self.button(shop_bottom, '一键生成车间交付包', self.build_workshop_pkg, variant='primary', padx=14, pady=5)
        self.build_pkg_btn.pack(side='right')
        self.open_pkg_btn = self.button(shop_bottom, '打开交付包目录', self.open_package_folder)
        self.open_pkg_btn.configure(state='disabled')
        self.open_pkg_btn.pack(side='right', padx=(0, 6))

        if self.shop_source_var.get().strip() and Path(self.shop_source_var.get().strip()).is_dir():
            self.scan_shop_inputs(silent=True)

    def _on_scroll(self, event: Any) -> str:
        widget = getattr(event, 'widget', None)
        if widget is self.draw_tree or widget is self.shop_listbox:
            return ''
        delta = getattr(event, 'delta', 0)
        direction = -1 if getattr(event, 'num', None) == 4 or delta > 0 else 1
        self.v_canvas.yview_scroll(direction * 3, 'units')
        return 'break'

    def _suggest_drawing_output(self) -> str:
        base = Path(self.ctx.output_parent or (Path.home() / 'Desktop' / 'text')) / '出图测试'
        return str(base / f'drawing-{uuid.uuid4().hex[:8]}')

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

    def accept_handoff(self, payload: dict[str, Any] | None = None) -> None:
        if not isinstance(payload, dict):
            return
        models = payload.get('models')
        if models:
            self.target_models = [Path(m).expanduser().resolve() for m in models if str(m).strip()]
            self._refresh_models_label()
            self.draw_out_var.set(self._suggest_drawing_output())
        if payload.get('source_dir'):
            self.shop_source_var.set(str(payload['source_dir']))
            self.scan_shop_inputs(silent=True)

    # ---- 上段：模型与出图操作 ----
    def _refresh_models_label(self) -> None:
        if not self.target_models:
            self.models_summary_var.set('未选择模型（支持单件 .SLDPRT / 总装 .SLDASM 或多件批量出图）')
        elif len(self.target_models) == 1:
            self.models_summary_var.set(f'1 件：{self.target_models[0].name}（{self.target_models[0].parent}）')
        else:
            self.models_summary_var.set(f'已选 {len(self.target_models)} 件：{self.target_models[0].name} 等')

    def choose_single_model(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askopenfilename(parent=self.frame, title='选择零件或总装工作副本', filetypes=[('SolidWorks 模型', '*.sldasm *.sldprt')])
        if chosen:
            self.target_models = [Path(chosen).resolve()]
            self._refresh_models_label()
            self.draw_out_var.set(self._suggest_drawing_output())

    def choose_multi_models(self) -> None:
        from tkinter import filedialog
        chosen = filedialog.askopenfilenames(parent=self.frame, title='多选批量出图模型', filetypes=[('SolidWorks 模型', '*.sldasm *.sldprt')])
        if chosen:
            self.target_models = [Path(p).resolve() for p in chosen]
            self._refresh_models_label()
            self.draw_out_var.set(self._suggest_drawing_output())

    def clear_models(self) -> None:
        self.target_models = []
        self._refresh_models_label()

    def select_sheet(self, sheet: str) -> None:
        self.sheet_var.set(sheet)
        for k, btn in self._sheet_buttons.items():
            self.set_button_variant(btn, 'accent' if k == sheet else 'chip')

    def select_scale(self, scale: str) -> None:
        self.scale_var.set(scale)
        for k, btn in self._scale_buttons.items():
            self.set_button_variant(btn, 'accent' if k == scale else 'chip')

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

        if not self._draw_done:
            messagebox.showinfo('出图进行中', '请等待当前批量出图任务结束。', parent=self.frame)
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

        try:
            with log_path.open('x', encoding='utf-8') as stream:
                proc = subprocess.Popen(cmd, cwd=self.ctx.root, stdout=stream, stderr=subprocess.STDOUT)
        except OSError as exc:
            messagebox.showerror('无法启动批量出图', str(exc), parent=self.frame)
            return

        self._launch_drawing_monitor(out_dir, log_path, models_root, proc)

    def _launch_drawing_monitor(self, out_dir: Path, log_path: Path, models_root: Path, proc: Any) -> None:
        self._draw_out_dir = out_dir
        self._draw_log_path = log_path
        self._draw_models_root = models_root
        self._draw_process = proc
        self._draw_manifest = None
        self._draw_done = False
        self._busy_flag = True
        self.start_draw_btn.configure(state='disabled')
        self.open_draw_btn.configure(state='normal')
        self.retry_selected_btn.configure(state='disabled')
        self.retry_oversized_btn.configure(state='disabled')
        self.draw_tree.delete(*self.draw_tree.get_children())
        self.draw_status_var.set(f'已在独立受控 SolidWorks 会话启动出图… 输出目录：{out_dir}')
        self.frame.after(250, self._poll_drawing)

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

        if finished:
            has_oversized = any(r.get('failure_category') == 'layout_does_not_fit' and r.get('fit_alternatives') for r in items)
            has_retryable = any(
                r.get('request') and r.get('status') in {'failed', 'needs_review'} and r.get('failure_category') != 'layout_does_not_fit'
                for r in items
            )
            self.retry_oversized_btn.configure(state='normal' if has_oversized else 'disabled')
            self.retry_selected_btn.configure(state='normal' if has_retryable else 'disabled')

    def _poll_drawing(self) -> None:
        if not self.frame.winfo_exists() or self._draw_done:
            return
        out_dir = self._draw_out_dir
        if out_dir is None:
            return
        manifest_file = out_dir / 'batch_drawing_manifest.json'
        progress_file = out_dir / 'batch_drawing_progress.json'
        if manifest_file.is_file():
            try:
                manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
                self._draw_manifest = manifest
                self._draw_done = True
                self._busy_flag = False
                self.start_draw_btn.configure(state='normal')
                self.draw_status_var.set(
                    f"批量出图结束：成功 {manifest.get('passed_count', 0)}/{manifest.get('total', 0)} 件，"
                    f"失败 {manifest.get('failed_count', 0)} 件，待复核 {manifest.get('review_count', 0)} 件。"
                )
                self._render_draw_rows(manifest.get('items') or [], finished=True)
                self.ctx.last_drawing_output_dir = str(out_dir)
                self.ctx.save_preferences()
                self.shop_source_var.set(str(out_dir))
                self.scan_shop_inputs(silent=True)
                self.draw_out_var.set(self._suggest_drawing_output())
                return
            except Exception:
                pass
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
        if self._draw_process is not None and self._draw_process.poll() is not None and not manifest_file.is_file():
            self._draw_done = True
            self._busy_flag = False
            self.start_draw_btn.configure(state='normal')
            self.draw_status_var.set(f'批量出图进程提前结束（退出码 {self._draw_process.returncode}），未生成清单，请查看日志。')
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

        if not self._draw_out_dir or not self._draw_models_root:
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
            with retry_log.open('x', encoding='utf-8') as stream:
                proc = subprocess.Popen(cmd, cwd=self.ctx.root, stdout=stream, stderr=subprocess.STDOUT)
            self._launch_drawing_monitor(retry_out, retry_log, self._draw_models_root, proc)
        except Exception as exc:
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
        else:
            for line in lines:
                self.shop_listbox.insert('end', line)
            self.shop_status_var.set(
                f"已自动识别 {len(scanned['reports'])} 份出图/下料清单、{len(scanned['cut_lists'])} 份独立下料表；可直接点击「一键生成车间交付包」。"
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
