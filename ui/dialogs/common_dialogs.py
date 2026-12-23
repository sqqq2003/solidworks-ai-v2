# -*- coding: utf-8 -*-
"""公共工程弹窗（历史相似件检索、模型自定义属性批量核查与隔离副本写入；零顶层 tkinter / COM）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def open_similar_parts_dialog(
    page: Any,
    query_obj: Any,
    *,
    default_library: str = '',
    library_dir: str | None = None,
) -> dict[str, Any] | None:
    """打开本地历史零件库相似件检索窗口（或传入 library_dir 时同步返回检索结果）。"""
    from tkinter import filedialog, messagebox
    from part_similarity_index import search_similar_parts

    if library_dir is not None:
        return search_similar_parts(query_obj, library_dir)

    tk, ttk = page.tk, page.ttk
    init_lib = str(default_library or getattr(page.ctx, 'standard_library', '') or '').strip()
    if not init_lib:
        chosen = filedialog.askdirectory(parent=page.frame, title='选择本地历史钣金 DXF 图纸库目录')
        if not chosen:
            return None
        init_lib = chosen

    dlg = tk.Toplevel(page.frame)
    dlg.title('历史零件库相似件检索')
    dlg.geometry('820x460')
    dlg.transient(page.frame.winfo_toplevel())

    t = page.tokens
    dlg.configure(bg=t['BG'])
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(2, weight=1)

    lib_var = tk.StringVar(value=init_lib)
    status_var = tk.StringVar(value='准备检索…')

    top = tk.Frame(dlg, bg=t['SURFACE'], padx=12, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=10, pady=(10, 6))
    top.columnconfigure(1, weight=1)
    tk.Label(top, text='历史 DXF 库目录', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 9)).grid(row=0, column=0, sticky='w')
    ttk.Entry(top, textvariable=lib_var).grid(row=0, column=1, sticky='ew', padx=8)

    cols = ('score', 'type', 'file', 'part_no', 'diff')
    tree_wrap = tk.Frame(dlg, bg=t['SURFACE'], padx=8, pady=6)
    tree_wrap.grid(row=2, column=0, sticky='nsew', padx=10, pady=(0, 8))
    tree_wrap.columnconfigure(0, weight=1)
    tree_wrap.rowconfigure(0, weight=1)
    tree = ttk.Treeview(tree_wrap, columns=cols, show='headings', selectmode='browse')
    for k, h, w in (
        ('score', '相似度', 68),
        ('type', '分类判定', 145),
        ('file', '历史图纸相对路径', 200),
        ('part_no', '件号', 80),
        ('diff', '尺寸与孔距差异说明', 290),
    ):
        tree.heading(k, text=h, anchor='w')
        tree.column(k, width=w, anchor='w', stretch=(k == 'diff'))
    tree.grid(row=0, column=0, sticky='nsew')
    sc = ttk.Scrollbar(tree_wrap, orient='vertical', command=tree.yview)
    sc.grid(row=0, column=1, sticky='ns')
    tree.configure(yscrollcommand=sc.set)

    last_res: dict[str, Any] = {'data': None}
    path_by_iid: dict[str, str] = {}

    def _run_search() -> None:
        lib = lib_var.get().strip()
        if not lib or not Path(lib).is_dir():
            messagebox.showerror('目录无效', '请选择有效的历史图纸库目录。', parent=dlg)
            return
        try:
            res = search_similar_parts(query_obj, lib)
        except Exception as exc:
            messagebox.showerror('检索失败', str(exc), parent=dlg)
            return
        last_res['data'] = res
        tree.delete(*tree.get_children())
        path_by_iid.clear()
        for idx, m in enumerate(res.get('matches') or ()):
            iid = f'm_{idx}'
            path_by_iid[iid] = str(m.get('source_path') or '')
            tree.insert(
                '',
                'end',
                iid=iid,
                values=(
                    f"{m.get('score', 0):g}%",
                    m.get('match_label', ''),
                    m.get('rel_path', ''),
                    m.get('part_no', ''),
                    m.get('diff_summary', ''),
                ),
            )
        status_var.set(
            f"当前查询：{res.get('query_summary', '')} · 已索引 {res.get('indexed_files', 0)} 份图纸"
            f"（复用缓存 {res.get('reused_count', 0)} · 新增/更新 {res.get('updated_count', 0)}）· "
            f"命中 {res.get('match_count', 0)} 项（需人工确认是否复用）"
        )

    def _pick_lib() -> None:
        chosen = filedialog.askdirectory(parent=dlg, title='选择历史图纸库目录', initialdir=lib_var.get().strip() or None)
        if chosen:
            lib_var.set(chosen)
            _run_search()

    def _open_selected() -> None:
        sel = tree.selection()
        if not sel:
            return
        target = path_by_iid.get(sel[0], '')
        if target and Path(target).exists() and hasattr(page.ctx, 'open_in_explorer'):
            page.ctx.open_in_explorer(Path(target).parent)

    page.button(top, '浏览…', _pick_lib, variant='chip', padx=8, pady=3, size=8).grid(row=0, column=2, padx=(0, 6))
    page.button(top, '重新扫描检索', _run_search, variant='primary', padx=10, pady=3, size=8).grid(row=0, column=3)

    tk.Label(dlg, textvariable=status_var, bg=t['BG'], fg=t['INK2'], font=(page.family, 9), anchor='w').grid(
        row=1, column=0, sticky='ew', padx=12, pady=(0, 6)
    )
    bot = tk.Frame(dlg, bg=t['BG'], padx=10, pady=6)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '打开选中件所在目录', _open_selected, variant='accent', padx=10, pady=4, size=8).pack(side='left')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _run_search()
    return last_res['data']


def open_batch_custom_properties_dialog(
    page: Any,
    sources: list[str | Path] | str | Path,
    *,
    order_hint: str = '',
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """打开模型自定义属性只读巡检与安全隔离副本批量补齐工作台（严禁修改原件）。"""
    from datetime import datetime
    import json
    from threading import Thread
    from tkinter import filedialog, messagebox
    import uuid
    from batch_custom_properties import (
        audit_custom_property_completeness,
        read_assembly_properties,
        write_batch_custom_properties,
    )

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    raw_sources = [sources] if isinstance(sources, (str, Path)) else list(sources or ())
    resolved_sources = [Path(s).expanduser().resolve() for s in raw_sources if str(s).strip() and Path(s).exists()]
    if not resolved_sources:
        messagebox.showinfo('未选择模型', '请先选择 .SLDPRT / .SLDASM 模型或已扫描订单目录。', parent=page.frame)
        return {}

    dlg = tk.Toplevel(page.frame)
    dlg.title('SolidWorks 自定义属性核查与隔离副本批量补齐')
    dlg.geometry('880x560')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    out_base = (
        page.ctx.resolve_output_dir('属性补齐副本')
        if hasattr(page.ctx, 'resolve_output_dir')
        else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / '属性补齐副本'
    )
    safe_hint = ''.join(ch if ch.isalnum() or ch in '-_' else '_' for ch in (order_hint or resolved_sources[0].stem))[:28] or 'batch'
    default_out = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe_hint}-{uuid.uuid4().hex[:4]}"

    status_var = tk.StringVar(value=f'已选 {len(resolved_sources)} 个来源 · 点击「只读读取 SW 属性」或「导入离线属性 JSON…」核查缺项')
    mat_var = tk.StringVar(value='Q235A')
    finish_var = tk.StringVar(value='喷塑')
    proj_var = tk.StringVar(value=order_hint)
    prefix_var = tk.StringVar(value=f'{order_hint}-' if order_hint else '')
    auto_mass_var = tk.BooleanVar(value=True)
    out_dir_var = tk.StringVar(value=str(default_out))

    state: dict[str, Any] = {'audit': None, 'write_manifest': None, 'busy': False, 'copy_paths': []}

    top_bar = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    top_bar.grid(row=0, column=0, sticky='ew')
    tk.Label(top_bar, textvariable=status_var, bg=t['BG'], fg=t['INK'], font=(page.family, 9, 'bold'), anchor='w').pack(
        side='left', fill='x', expand=True
    )

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=10, pady=6)
    mid.grid(row=1, column=0, sticky='nsew', padx=12)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)

    cols = ('name', 'dwg_no', 'desc', 'material', 'finish', 'weight', 'missing')
    tree = ttk.Treeview(mid, columns=cols, show='headings', height=10)
    for ck, ct, cw in (
        ('name', '模型名称', 150),
        ('dwg_no', '图号/代号', 110),
        ('desc', '零件名称', 120),
        ('material', '材质', 95),
        ('finish', '表面处理', 95),
        ('weight', '重量', 80),
        ('missing', '缺项核查', 170),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'missing'))
    tree.grid(row=0, column=0, sticky='nsew')
    sc = ttk.Scrollbar(mid, orient='vertical', command=tree.yview)
    sc.grid(row=0, column=1, sticky='ns')
    tree.configure(yscrollcommand=sc.set)
    tree.tag_configure('ok', foreground=t['OK'])
    tree.tag_configure('warn', foreground=t['WARN'])

    def _render_items(raw_report_or_items: Any) -> dict[str, Any]:
        aud = audit_custom_property_completeness(raw_report_or_items)
        state['audit'] = aud
        tree.delete(*tree.get_children())
        for idx, r in enumerate(aud.get('items') or ()):
            res_map = r.get('resolved') or {}
            miss = r.get('missing_fields') or []
            tree.insert(
                '',
                'end',
                iid=f'p_{idx}',
                values=(
                    r.get('name', ''),
                    res_map.get('图号') or '-',
                    res_map.get('名称') or '-',
                    res_map.get('材质') or '-',
                    res_map.get('表面处理') or '-',
                    res_map.get('重量') or '-',
                    '✓ 齐全' if not miss else f"缺：{'/'.join(miss)}",
                ),
                tags=('ok' if not miss else 'warn',),
            )
        status_var.set(
            f"属性完整性核查：共 {aud['item_count']} 件 · 齐全 {aud['complete_count']} 件 · 缺项待补 {aud['incomplete_count']} 件（未改原件）"
        )
        return aud

    form = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=8)
    form.grid(row=2, column=0, sticky='ew', padx=12, pady=(8, 4))
    form.columnconfigure(1, weight=1)
    form.columnconfigure(3, weight=1)

    r0 = tk.Frame(form, bg=t['SURFACE2'])
    r0.grid(row=0, column=0, columnspan=4, sticky='ew', pady=(0, 4))
    for lbl, var, w in (
        ('统一材质', mat_var, 11),
        ('表面处理', finish_var, 11),
        ('项目/订单号', proj_var, 14),
        ('自动图号前缀', prefix_var, 14),
    ):
        tk.Label(r0, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(r0, textvariable=var, width=w).pack(side='left', padx=(3, 10))
    ttk.Checkbutton(r0, text='自动计算单重(kg)', variable=auto_mass_var).pack(side='left')

    r1 = tk.Frame(form, bg=t['SURFACE2'])
    r1.grid(row=1, column=0, columnspan=4, sticky='ew')
    tk.Label(r1, text='新隔离副本目录：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(r1, textvariable=out_dir_var).pack(side='left', fill='x', expand=True, padx=6)

    def _pick_out() -> None:
        p = filedialog.askdirectory(parent=dlg, title='选择新隔离副本父目录')
        if p:
            out_dir_var.set(str(Path(p) / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe_hint}"))

    page.button(r1, '选择…', _pick_out, variant='chip', padx=8, pady=2, size=8).pack(side='left')

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')

    handoff_btn_ref: dict[str, Any] = {'btn': None}

    def _read_sw_props() -> None:
        if state['busy']:
            return
        if offline_fixture is not None:
            rep = read_assembly_properties(None, offline_fixture=offline_fixture)
            _render_items(rep)
            return
        sw_exe = getattr(page.ctx, 'sw_exe', '')
        if not sw_exe:
            messagebox.showwarning('未设置 SolidWorks', '请先配置 SLDWORKS.exe，或点击「导入离线属性 JSON…」。', parent=dlg)
            return
        if hasattr(page.ctx, 'acquire_cad_lock'):
            ok, reason = page.ctx.acquire_cad_lock('props', '只读读取模型自定义属性', is_alive=lambda: bool(state['busy']))
            if not ok:
                status_var.set(reason)
                return
        state['busy'] = True
        status_var.set('正在通过 SolidWorks 只读读取模型自定义属性…')

        def _worker() -> None:
            try:
                asm = next((p for p in resolved_sources if p.suffix.casefold() == '.sldasm'), None)
                if asm is not None:
                    rep = read_assembly_properties(asm, sw_exe=sw_exe)
                else:
                    merged = []
                    for p in resolved_sources:
                        if p.suffix.casefold() in {'.sldprt', '.sldasm'}:
                            sub = read_assembly_properties(p, sw_exe=sw_exe)
                            merged.extend(sub.get('items') or ())
                    rep = {'items': merged}
                if dlg.winfo_exists():
                    dlg.after(0, lambda r=rep: _render_items(r))
            except Exception as exc:
                if dlg.winfo_exists():
                    dlg.after(0, lambda e=exc: status_var.set(f'读取失败：{e}'))
            finally:
                state['busy'] = False
                if hasattr(page.ctx, 'release_cad_lock'):
                    page.ctx.release_cad_lock('props')

        Thread(target=_worker, daemon=True, name='sw-props-read').start()

    def _load_json() -> None:
        chosen = filedialog.askopenfilename(parent=dlg, title='选择属性核查 JSON 清单', filetypes=[('JSON 文件', '*.json')])
        if not chosen:
            return
        try:
            data = json.loads(Path(chosen).read_text(encoding='utf-8-sig'))
            _render_items(data)
        except Exception as exc:
            messagebox.showerror('加载失败', str(exc), parent=dlg)

    def _write_copies() -> None:
        if state['busy']:
            return
        props_to_write: dict[str, str] = {}
        if mat_var.get().strip():
            props_to_write['材质'] = mat_var.get().strip()
        if finish_var.get().strip():
            props_to_write['表面处理'] = finish_var.get().strip()
        if proj_var.get().strip():
            props_to_write['订单号'] = proj_var.get().strip()
        dest = out_dir_var.get().strip()
        if not dest:
            messagebox.showerror('缺少输出目录', '请填写新隔离副本输出目录。', parent=dlg)
            return

        if offline_fixture is not None:
            try:
                man = write_batch_custom_properties(
                    resolved_sources,
                    dest,
                    props_to_write,
                    auto_drawing_prefix=prefix_var.get().strip(),
                    auto_mass=bool(auto_mass_var.get()),
                    offline_fixture=offline_fixture,
                )
                state['write_manifest'] = man
                state['copy_paths'] = [r['copy_path'] for r in man.get('items') or () if r.get('copy_path')]
                _render_items(man)
                status_var.set(f"副本写入并回读核验完成：{man['passed_count']}/{len(man.get('items') or ())} 通过 · 原件零改动")
                if handoff_btn_ref['btn'] is not None and state['copy_paths']:
                    handoff_btn_ref['btn'].configure(state='normal')
            except Exception as exc:
                messagebox.showerror('写入失败', str(exc), parent=dlg)
            return

        sw_exe = getattr(page.ctx, 'sw_exe', '')
        if not sw_exe:
            messagebox.showwarning('未设置 SolidWorks', '实机写入副本属性需要配置 SLDWORKS.exe。', parent=dlg)
            return
        if hasattr(page.ctx, 'acquire_cad_lock'):
            ok, reason = page.ctx.acquire_cad_lock('props', '隔离副本批量写入自定义属性', is_alive=lambda: bool(state['busy']))
            if not ok:
                status_var.set(reason)
                return
        state['busy'] = True
        status_var.set('正在复制隔离副本并写入回读 SolidWorks 自定义属性（原件只读保护）…')

        def _w_worker() -> None:
            try:
                man = write_batch_custom_properties(
                    resolved_sources,
                    dest,
                    props_to_write,
                    sw_exe=sw_exe,
                    auto_drawing_prefix=prefix_var.get().strip(),
                    auto_mass=bool(auto_mass_var.get()),
                )
                state['write_manifest'] = man
                state['copy_paths'] = [r['copy_path'] for r in man.get('items') or () if r.get('copy_path')]
                if dlg.winfo_exists():
                    def _done() -> None:
                        _render_items(man)
                        status_var.set(f"副本写入并回读核验完成：{man['passed_count']}/{len(man.get('items') or ())} 通过 · 原件零改动")
                        if handoff_btn_ref['btn'] is not None and state['copy_paths']:
                            handoff_btn_ref['btn'].configure(state='normal')
                    dlg.after(0, _done)
            except Exception as exc:
                if dlg.winfo_exists():
                    dlg.after(0, lambda e=exc: status_var.set(f'副本写入失败：{e}'))
            finally:
                state['busy'] = False
                if hasattr(page.ctx, 'release_cad_lock'):
                    page.ctx.release_cad_lock('props')

        Thread(target=_w_worker, daemon=True, name='sw-props-write').start()

    def _handoff_to_delivery() -> None:
        copies = list(state.get('copy_paths') or ())
        if not copies:
            return
        dlg.destroy()
        if hasattr(page.ctx, 'navigate'):
            page.ctx.navigate('delivery', {'models': copies, 'order': proj_var.get().strip()})

    page.button(bot, '只读读取 SW 属性', _read_sw_props, variant='accent', padx=10, pady=4, size=8).pack(side='left', padx=(0, 6))
    page.button(bot, '导入离线属性 JSON…', _load_json, variant='chip', padx=9, pady=4, size=8).pack(side='left', padx=(0, 6))
    page.button(bot, '写入新隔离副本（严禁改原件）', _write_copies, variant='primary', padx=12, pady=4, size=8).pack(side='left', padx=(0, 6))
    h_btn = page.button(bot, '将副本送去出图 →', _handoff_to_delivery, variant='outline_accent', padx=10, pady=4, size=8)
    h_btn.configure(state='disabled')
    h_btn.pack(side='left')
    handoff_btn_ref['btn'] = h_btn
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    if offline_fixture is not None:
        _read_sw_props()
    return state
