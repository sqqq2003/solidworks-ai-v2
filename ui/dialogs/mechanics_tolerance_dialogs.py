# -*- coding: utf-8 -*-
"""力学与公差校核弹窗（1D 间隙公差链/对接孔、梁挠度强度、GB/T 1800 轴孔配合、GD&T/DFA 扳手空间；零顶层 tkinter / COM）。"""

from __future__ import annotations

import json
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Any


def open_clearance_stackup_dialog(page: Any) -> Any:
    """打开 1D 装配间隙公差链与跨零件对接孔同轴核对工具（表格化交互 + 总装异步抽孔）。"""
    from tkinter import filedialog, messagebox
    from assembly_mate_clearance_audit import analyze_clearance_stackup, audit_mated_hole_pairs

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('跨零件对接孔核对与 1D 装配间隙公差链')
    dlg.geometry('920x600')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(0, weight=1)

    nb = ttk.Notebook(dlg)
    nb.grid(row=0, column=0, sticky='nsew', padx=10, pady=10)

    # ---- Tab 1: 1D 间隙公差链 ----
    tab1 = tk.Frame(nb, bg=t['BG'], padx=10, pady=10)
    tab1.columnconfigure(0, weight=1)
    tab1.rowconfigure(2, weight=1)
    nb.add(tab1, text='① 1D 间隙公差链（侧板内距 vs 滚筒）')

    cfg_bar = tk.Frame(tab1, bg=t['SURFACE'], padx=10, pady=8)
    cfg_bar.grid(row=0, column=0, sticky='ew', pady=(0, 6))
    chain_name_var = tk.StringVar(value='机架两侧板内距 vs 滚筒总长与挡圈间隙')
    min_clr_var = tk.StringVar(value='0.5')
    max_clr_var = tk.StringVar(value='3.0')
    tk.Label(cfg_bar, text='公差链名称', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(cfg_bar, textvariable=chain_name_var, width=26).pack(side='left', padx=(4, 8))
    tk.Label(cfg_bar, text='最小间隙(mm)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(cfg_bar, textvariable=min_clr_var, width=5).pack(side='left', padx=(3, 8))
    tk.Label(cfg_bar, text='最大间隙(mm)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(cfg_bar, textvariable=max_clr_var, width=5).pack(side='left', padx=(3, 8))

    frame_inner_nom = page._prefill_width_mm(offset_mm=50.0, fallback=650.0)
    roller_len_nom = page._prefill_width_mm(offset_mm=47.5, fallback=647.5)
    stack_items: list[dict[str, Any]] = [
        {'name': '机架左右侧板内距 (横撑定位)', 'nominal_mm': frame_inner_nom, 'sign': 1, 'tol_plus_mm': 0.5, 'tol_minus_mm': 0.5},
        {'name': '无动力滚筒轴肩总长', 'nominal_mm': roller_len_nom, 'sign': -1, 'tol_plus_mm': 0.4, 'tol_minus_mm': 0.4},
        {'name': '两侧尼龙垫片总厚', 'nominal_mm': 1.0, 'sign': -1, 'tol_plus_mm': 0.1, 'tol_minus_mm': 0.1},
    ]

    st_form = tk.Frame(tab1, bg=t['SURFACE'], padx=8, pady=6)
    st_form.grid(row=1, column=0, sticky='ew', pady=(0, 6))
    st_name_var = tk.StringVar()
    st_nom_var = tk.StringVar(value='100')
    st_sign_var = tk.StringVar(value='+1 (增环)')
    st_tp_var = tk.StringVar(value='0.2')
    st_tm_var = tk.StringVar(value='0.2')
    tk.Label(st_form, text='构成项', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(st_form, textvariable=st_name_var, width=20).pack(side='left', padx=(3, 6))
    tk.Label(st_form, text='公称(mm)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(st_form, textvariable=st_nom_var, width=7).pack(side='left', padx=(3, 6))
    tk.Label(st_form, text='方向', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(st_form, textvariable=st_sign_var, values=('+1 (增环)', '-1 (减环)'), state='readonly', width=10).pack(side='left', padx=(3, 6))
    tk.Label(st_form, text='上偏差+', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(st_form, textvariable=st_tp_var, width=5).pack(side='left', padx=(3, 4))
    tk.Label(st_form, text='下偏差±', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(st_form, textvariable=st_tm_var, width=5).pack(side='left', padx=(3, 6))

    st_wrap = tk.Frame(tab1, bg=t['SURFACE'])
    st_wrap.grid(row=2, column=0, sticky='nsew')
    st_wrap.columnconfigure(0, weight=1)
    st_wrap.rowconfigure(0, weight=1)
    stack_tree = ttk.Treeview(
        st_wrap,
        columns=('name', 'nominal', 'sign', 'tol_plus', 'tol_minus'),
        show='headings',
        height=9,
        selectmode='browse',
    )
    for sk, sh, sw in (
        ('name', '构成尺寸名称', 280),
        ('nominal', '公称尺寸(mm)', 110),
        ('sign', '方向系数', 90),
        ('tol_plus', '+偏差(mm)', 95),
        ('tol_minus', '-偏差幅度(mm)', 105),
    ):
        stack_tree.heading(sk, text=sh, anchor='w')
        stack_tree.column(sk, width=sw, anchor='w', stretch=(sk == 'name'))
    stack_tree.grid(row=0, column=0, sticky='nsew')
    st_scr = ttk.Scrollbar(st_wrap, orient='vertical', command=stack_tree.yview)
    st_scr.grid(row=0, column=1, sticky='ns')
    stack_tree.configure(yscrollcommand=st_scr.set)

    def _refresh_stack_tree() -> None:
        stack_tree.delete(*stack_tree.get_children())
        for i, it in enumerate(stack_items):
            tp = it.get('tol_plus_mm', it.get('upper_dev_mm', ''))
            tm = it.get('tol_minus_mm', abs(float(it['lower_dev_mm'])) if it.get('lower_dev_mm') is not None else '')
            sgn = '+1 (增环)' if int(it.get('sign', 1)) >= 0 else '-1 (减环)'
            stack_tree.insert('', 'end', iid=str(i), values=(it.get('name', ''), it.get('nominal_mm', ''), sgn, tp, tm))
        page.apply_tree_stripes(stack_tree)

    def _on_stack_sel(_e: Any = None) -> None:
        sel = stack_tree.selection()
        if not sel:
            return
        idx = int(sel[0])
        if 0 <= idx < len(stack_items):
            it = stack_items[idx]
            st_name_var.set(str(it.get('name', '')))
            st_nom_var.set(str(it.get('nominal_mm', '')))
            st_sign_var.set('+1 (增环)' if int(it.get('sign', 1)) >= 0 else '-1 (减环)')
            st_tp_var.set(str(it.get('tol_plus_mm', it.get('upper_dev_mm', ''))))
            st_tm_var.set(str(it.get('tol_minus_mm', abs(float(it['lower_dev_mm'])) if it.get('lower_dev_mm') is not None else '')))

    stack_tree.bind('<<TreeviewSelect>>', _on_stack_sel)

    def _read_stack_item_form() -> dict[str, Any]:
        nm = st_name_var.get().strip()
        if not nm:
            raise ValueError('构成尺寸名称不能为空')
        nom = float(st_nom_var.get().strip())
        sgn = 1 if st_sign_var.get().startswith('+1') else -1
        tp = float(st_tp_var.get().strip())
        tm = float(st_tm_var.get().strip())
        return {'name': nm, 'nominal_mm': nom, 'sign': sgn, 'tol_plus_mm': tp, 'tol_minus_mm': tm}

    def _add_stack_item() -> None:
        try:
            stack_items.append(_read_stack_item_form())
            _refresh_stack_tree()
        except Exception as exc:
            messagebox.showwarning('尺寸项无效', str(exc), parent=dlg)

    def _upd_stack_item() -> None:
        sel = stack_tree.selection()
        if not sel:
            return
        try:
            stack_items[int(sel[0])] = _read_stack_item_form()
            _refresh_stack_tree()
        except Exception as exc:
            messagebox.showwarning('更新尺寸项失败', str(exc), parent=dlg)

    def _del_stack_item() -> None:
        sel = stack_tree.selection()
        if not sel:
            return
        stack_items.pop(int(sel[0]))
        _refresh_stack_tree()

    def _import_stack_json() -> None:
        fp = filedialog.askopenfilename(parent=dlg, title='导入公差链 JSON', filetypes=[('JSON', '*.json')])
        if not fp:
            return
        try:
            data = json.loads(Path(fp).read_text(encoding='utf-8-sig'))
            if not isinstance(data, list):
                raise ValueError('JSON 必须是尺寸对象数组')
            stack_items[:] = data
            _refresh_stack_tree()
        except Exception as exc:
            messagebox.showerror('导入失败', str(exc), parent=dlg)

    def _export_stack_json() -> None:
        fp = filedialog.asksaveasfilename(parent=dlg, title='导出公差链 JSON', defaultextension='.json', initialfile='clearance_stackup.json', filetypes=[('JSON', '*.json')])
        if fp:
            Path(fp).write_text(json.dumps(stack_items, ensure_ascii=False, indent=2), encoding='utf-8')

    page.button(st_form, '＋添加环', _add_stack_item, variant='accent', padx=7, pady=2, size=8).pack(side='left', padx=(0, 3))
    page.button(st_form, '更新选中', _upd_stack_item, variant='chip', padx=7, pady=2, size=8).pack(side='left', padx=(0, 3))
    page.button(st_form, '删除', _del_stack_item, variant='chip', padx=7, pady=2, size=8).pack(side='left', padx=(0, 6))
    page.button(st_form, '导入 JSON…', _import_stack_json, variant='chip', padx=6, pady=2, size=8).pack(side='right')
    page.button(st_form, '导出 JSON…', _export_stack_json, variant='chip', padx=6, pady=2, size=8).pack(side='right', padx=(0, 4))

    stack_res_var = tk.StringVar(value='可直接编辑/增删公差环，或点击「计算极限 / RSS 间隙」测算最敏感公差项。')
    tk.Label(tab1, textvariable=stack_res_var, bg=t['BG'], fg=t['INK'], font=(page.family, 9), wraplength=860, justify='left').grid(
        row=3, column=0, sticky='ew', pady=(8, 4)
    )

    def _calc_stackup() -> None:
        try:
            min_v = float(min_clr_var.get().strip())
            max_raw = max_clr_var.get().strip()
            max_v = float(max_raw) if max_raw else None
            res = analyze_clearance_stackup(chain_name_var.get().strip() or '公差链', list(stack_items), min_clearance_mm=min_v, max_clearance_mm=max_v)
        except Exception as exc:
            messagebox.showerror('公差链计算失败', str(exc), parent=dlg)
            return
        tops = '；'.join(f"{r['name']}({r['variance_share_pct']}%)" for r in (res.get('top_contributors') or ()))
        stack_res_var.set(f"{res['message']}\n主要方差贡献：{tops or '暂无'}（未批准投产）")

    page.button(cfg_bar, '计算极限 / RSS 间隙', _calc_stackup, variant='primary', padx=10, pady=3, size=8).pack(side='right')
    _refresh_stack_tree()

    # ---- Tab 2: 跨零件对接孔核对 ----
    tab2 = tk.Frame(nb, bg=t['BG'], padx=10, pady=10)
    tab2.columnconfigure(0, weight=1)
    tab2.rowconfigure(2, weight=1)
    nb.add(tab2, text='② 跨零件对接孔对齐核对')

    h_bar = tk.Frame(tab2, bg=t['SURFACE'], padx=10, pady=8)
    h_bar.grid(row=0, column=0, sticky='ew', pady=(0, 6))
    tol_off_var = tk.StringVar(value='0.3')
    tk.Label(h_bar, text='允许偏心(mm)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(h_bar, textvariable=tol_off_var, width=5).pack(side='left', padx=(3, 8))

    holes_flat: list[dict[str, Any]] = [
        {'part_name': '左侧板', 'id': 'H1', 'x': 100.0, 'y': 50.0, 'diameter_mm': 9.0, 'kind': 'through', 'thread': ''},
        {'part_name': '横撑连接角钢', 'id': 'T1', 'x': 100.1, 'y': 50.0, 'diameter_mm': 6.8, 'kind': 'tap', 'thread': 'M8'},
    ]
    last_hole_audit: dict[str, Any] = {'rep': None}

    h_form = tk.Frame(tab2, bg=t['SURFACE'], padx=8, pady=6)
    h_form.grid(row=1, column=0, sticky='ew', pady=(0, 6))
    h_part_var = tk.StringVar(value='左侧板')
    h_id_var = tk.StringVar(value='H2')
    h_x_var = tk.StringVar(value='200')
    h_y_var = tk.StringVar(value='50')
    h_dia_var = tk.StringVar(value='9.0')
    h_kind_var = tk.StringVar(value='through')
    h_thread_var = tk.StringVar(value='')
    for lbl, var, w in (
        ('零件', h_part_var, 11),
        ('孔号', h_id_var, 6),
        ('X', h_x_var, 6),
        ('Y', h_y_var, 6),
        ('孔径', h_dia_var, 5),
    ):
        tk.Label(h_form, text=lbl, bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(h_form, textvariable=var, width=w).pack(side='left', padx=(2, 5))
    ttk.Combobox(h_form, textvariable=h_kind_var, values=('through', 'tap', 'slot', 'counterbore'), state='readonly', width=9).pack(side='left', padx=(2, 4))
    ttk.Combobox(h_form, textvariable=h_thread_var, values=('', 'M3', 'M4', 'M5', 'M6', 'M8', 'M10', 'M12', 'M16'), width=5).pack(side='left', padx=(0, 6))

    h_wrap = tk.Frame(tab2, bg=t['SURFACE'])
    h_wrap.grid(row=2, column=0, sticky='nsew')
    h_wrap.columnconfigure(0, weight=1)
    h_wrap.rowconfigure(0, weight=1)
    holes_tree = ttk.Treeview(
        h_wrap,
        columns=('part', 'id', 'x', 'y', 'dia', 'kind', 'thread'),
        show='headings',
        height=9,
        selectmode='browse',
    )
    for hk, hh, hw in (
        ('part', '所属零件', 150),
        ('id', '孔号', 80),
        ('x', 'X (mm)', 80),
        ('y', 'Y (mm)', 80),
        ('dia', '直径 Ø(mm)', 90),
        ('kind', '类型', 85),
        ('thread', '螺纹规格', 80),
    ):
        holes_tree.heading(hk, text=hh, anchor='w')
        holes_tree.column(hk, width=hw, anchor='w', stretch=(hk == 'part'))
    holes_tree.grid(row=0, column=0, sticky='nsew')
    h_scr = ttk.Scrollbar(h_wrap, orient='vertical', command=holes_tree.yview)
    h_scr.grid(row=0, column=1, sticky='ns')
    holes_tree.configure(yscrollcommand=h_scr.set)

    def _refresh_holes_tree() -> None:
        holes_tree.delete(*holes_tree.get_children())
        for i, row in enumerate(holes_flat):
            holes_tree.insert('', 'end', iid=str(i), values=(
                row.get('part_name', ''),
                row.get('id', ''),
                row.get('x', ''),
                row.get('y', ''),
                row.get('diameter_mm', ''),
                row.get('kind', 'through'),
                row.get('thread') or '',
            ))
        page.apply_tree_stripes(holes_tree)

    def _parts_holes_payload() -> list[dict[str, Any]]:
        grouped: dict[str, list[dict[str, Any]]] = {}
        for r in holes_flat:
            pname = str(r.get('part_name') or '零件').strip()
            item = {
                'id': str(r.get('id') or '').strip(),
                'x': float(r['x']),
                'y': float(r['y']),
                'diameter_mm': float(r['diameter_mm']),
                'kind': str(r.get('kind') or 'through'),
            }
            if str(r.get('thread') or '').strip():
                item['thread'] = str(r.get('thread')).strip()
            grouped.setdefault(pname, []).append(item)
        return [{'part_name': pn, 'holes': hs} for pn, hs in grouped.items()]

    def _load_parts_holes_payload(parts_list: list[dict[str, Any]]) -> None:
        flat: list[dict[str, Any]] = []
        for p_idx, part in enumerate(parts_list or (), start=1):
            if not isinstance(part, dict):
                continue
            pname = str(part.get('part_name') or part.get('name') or f'零件{p_idx}').strip()
            for h_idx, h in enumerate(part.get('holes') or (), start=1):
                flat.append({
                    'part_name': pname,
                    'id': str(h.get('id') or f'{pname}-H{h_idx}'),
                    'x': float(h['x']),
                    'y': float(h['y']),
                    'diameter_mm': float(h['diameter_mm']),
                    'kind': str(h.get('kind') or 'through'),
                    'thread': str(h.get('thread') or ''),
                })
        holes_flat[:] = flat
        _refresh_holes_tree()

    def _add_hole_row() -> None:
        try:
            holes_flat.append({
                'part_name': h_part_var.get().strip() or '零件',
                'id': h_id_var.get().strip() or f'H{len(holes_flat) + 1}',
                'x': float(h_x_var.get().strip()),
                'y': float(h_y_var.get().strip()),
                'diameter_mm': float(h_dia_var.get().strip()),
                'kind': h_kind_var.get().strip() or 'through',
                'thread': h_thread_var.get().strip(),
            })
            _refresh_holes_tree()
        except Exception as exc:
            messagebox.showwarning('孔位参数无效', str(exc), parent=dlg)

    def _del_hole_row() -> None:
        sel = holes_tree.selection()
        if sel:
            holes_flat.pop(int(sel[0]))
            _refresh_holes_tree()

    page.button(h_form, '＋添加孔', _add_hole_row, variant='accent', padx=7, pady=2, size=8).pack(side='left', padx=(0, 4))
    page.button(h_form, '删除选中', _del_hole_row, variant='chip', padx=7, pady=2, size=8).pack(side='left')

    holes_res_var = tk.StringVar(value='可直接在表格增删孔位、载入 JSON 快照或从总装 .SLDASM 异步只读抽孔。')
    tk.Label(tab2, textvariable=holes_res_var, bg=t['BG'], fg=t['INK'], font=(page.family, 9), wraplength=860, justify='left').grid(
        row=3, column=0, sticky='ew', pady=(8, 4)
    )

    def _load_hole_json() -> None:
        fp = filedialog.askopenfilename(parent=dlg, title='选择零件孔位快照 JSON', filetypes=[('JSON', '*.json')])
        if fp:
            try:
                data = json.loads(Path(fp).read_text(encoding='utf-8-sig'))
                if not isinstance(data, list):
                    raise ValueError('JSON 必须是零件孔位对象数组')
                _load_parts_holes_payload(data)
            except Exception as exc:
                messagebox.showerror('导入快照失败', str(exc), parent=dlg)

    def _export_hole_json() -> None:
        fp = filedialog.asksaveasfilename(parent=dlg, title='导出孔位快照 JSON', defaultextension='.json', initialfile='mated_holes.json', filetypes=[('JSON', '*.json')])
        if fp:
            Path(fp).write_text(json.dumps(_parts_holes_payload(), ensure_ascii=False, indent=2), encoding='utf-8')

    def _run_hole_audit() -> None:
        try:
            data = _parts_holes_payload()
            tol = float(tol_off_var.get().strip())
            rep = audit_mated_hole_pairs(data, max_offset_mm=tol)
        except Exception as exc:
            messagebox.showerror('对接孔核对失败', str(exc), parent=dlg)
            return
        last_hole_audit['rep'] = rep
        if rep['issues']:
            lines = [f"检出 {rep['issue_count']} 处异常（配对 {rep['pair_count']} 组）："]
            lines.extend(f"• {iss['message']}" for iss in rep['issues'][:5])
            holes_res_var.set('\n'.join(lines))
        else:
            holes_res_var.set(f"核对通过：共配对 {rep['pair_count']} 组对接孔，同轴与规格均符合要求（未配对孤立孔 {rep['unmatched_count']} 个，待人工复核）。")

    extract_state: dict[str, Any] = {'busy': False, 'queue': Queue()}
    extract_btn_holder: list[Any] = []

    def _poll_extract() -> None:
        if not dlg.winfo_exists():
            return
        try:
            ext_res, ext_err = extract_state['queue'].get_nowait()
        except Empty:
            if extract_state['busy']:
                dlg.after(100, _poll_extract)
            return
        extract_state['busy'] = False
        if extract_btn_holder:
            extract_btn_holder[0].configure(state='normal')
        if ext_err is not None:
            holes_res_var.set(f'总装抽孔失败：{ext_err}')
            messagebox.showerror('总装抽孔失败', str(ext_err), parent=dlg)
            return
        _load_parts_holes_payload(ext_res.get('parts_holes') or [])
        _run_hole_audit()

    def _extract_from_asm() -> None:
        if extract_state['busy']:
            return
        asm_raw = str(page.assembly_source_var.get() or '').strip()
        chosen = asm_raw or filedialog.askopenfilename(
            parent=dlg,
            title='选择要只读抽取孔位的 .SLDASM 总装或离线快照 JSON',
            filetypes=[('SolidWorks 总装或夹具', '*.sldasm *.json')],
        )
        if not chosen:
            return
        p = Path(chosen).expanduser().resolve()
        if p.suffix.casefold() == '.json':
            try:
                from assembly_hole_extractor import extract_assembly_holes_and_clearances
                ext = extract_assembly_holes_and_clearances(offline_fixture=p)
            except Exception as exc:
                messagebox.showerror('总装抽孔失败', str(exc), parent=dlg)
                return
            _load_parts_holes_payload(ext.get('parts_holes') or [])
            _run_hole_audit()
            return

        sw_exe = page._ensure_sw_exe()
        if not sw_exe:
            return
        if hasattr(page.ctx, 'acquire_cad_lock'):
            ok, reason = page.ctx.acquire_cad_lock(
                'resize',
                f'总装只读抽孔 ({p.name})',
                is_alive=lambda: bool(extract_state['busy']),
            )
            if not ok:
                messagebox.showwarning('CAD 会话忙', reason, parent=dlg)
                return
        extract_state['busy'] = True
        if extract_btn_holder:
            extract_btn_holder[0].configure(state='disabled')
        holes_res_var.set(f'正在后台隔离进程只读抽取 {p.name} 圆柱孔位，请稍候…')

        def _worker() -> None:
            try:
                from isolated_cad_worker import call_isolated_cad_worker
                ext = call_isolated_cad_worker('extract_assembly_holes', asm_path=str(p), sw_exe=sw_exe)
                extract_state['queue'].put((ext, None))
            except Exception as exc:
                extract_state['queue'].put((None, exc))
            finally:
                if hasattr(page.ctx, 'release_cad_lock'):
                    page.ctx.release_cad_lock('resize')

        Thread(target=_worker, daemon=True, name='asm-hole-extract').start()
        dlg.after(100, _poll_extract)

    page.button(h_bar, '导入 JSON…', _load_hole_json, variant='chip', padx=8, pady=3, size=8).pack(side='left')
    page.button(h_bar, '导出 JSON…', _export_hole_json, variant='chip', padx=8, pady=3, size=8).pack(side='left', padx=(4, 0))
    extract_btn = page.button(h_bar, '从总装 .SLDASM 只读抽孔…', _extract_from_asm, variant='chip', padx=8, pady=3, size=8)
    extract_btn.pack(side='left', padx=(6, 0))
    extract_btn_holder.append(extract_btn)
    page.button(h_bar, '执行对接孔核对', _run_hole_audit, variant='primary', padx=10, pady=3, size=8).pack(side='right')
    _refresh_holes_tree()

    fastener_bar = tk.Frame(tab2, bg=t['SURFACE'], padx=10, pady=7)
    fastener_bar.grid(row=4, column=0, sticky='ew', pady=(4, 0))
    clamp_mm_var = tk.StringVar(value='8')
    spare_pct_var = tk.StringVar(value='10')
    tk.Label(fastener_bar, text='连接板夹紧总厚(mm)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(fastener_bar, textvariable=clamp_mm_var, width=5).pack(side='left', padx=(3, 8))
    tk.Label(fastener_bar, text='现场余量(%)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(fastener_bar, textvariable=spare_pct_var, width=4).pack(side='left', padx=(3, 8))

    def _append_fastener_bom_to_delivery() -> None:
        from fastener_bom_rollup import rollup_fastener_kit
        try:
            data = _parts_holes_payload()
            tol = float(tol_off_var.get().strip())
            audit_rep = audit_mated_hole_pairs(data, max_offset_mm=tol)
            last_hole_audit['rep'] = audit_rep
            clamp_v = float(clamp_mm_var.get().strip() or '8')
            spare_v = float(spare_pct_var.get().strip() or '10') / 100.0
            kit = rollup_fastener_kit(audit_rep, clamp_thickness_mm=clamp_v, spare_ratio=spare_v)
        except Exception as exc:
            messagebox.showerror('生成紧固件配齐失败', str(exc), parent=dlg)
            return
        if not kit['bom_rows']:
            messagebox.showwarning('未识别到螺纹规格', '当前配对孔中未标明 M3~M16 螺纹规格，请至少为一侧孔填写「螺纹规格」后重试。', parent=dlg)
            return
        page.ctx.navigate('delivery', {'append_bom_rows': kit['bom_rows']})
        dlg.destroy()

    page.button(
        fastener_bar,
        '生成防漏买紧固件 BOM（含平弹垫/螺母）→',
        _append_fastener_bom_to_delivery,
        variant='accent',
        padx=10,
        pady=3,
        size=8,
    ).pack(side='right')

    dlg._stack_tree = stack_tree
    dlg._holes_tree = holes_tree
    dlg._hole_audit_holder = last_hole_audit
    dlg._holes_payload_fn = _parts_holes_payload
    dlg._tab2 = tab2
    return dlg


def open_beam_deflection_dialog(page: Any) -> dict[str, Any]:
    """打开机架横梁 / 滚筒轴体挠度与弯曲强度解析校核弹窗（估算参考，不自动改模型）。"""
    from structural_beam_check import STRUCTURAL_MATERIALS, evaluate_beam_deflection

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('机架方管横梁 / 滚筒轴体挠度与弯曲强度校核')
    dlg.geometry('720x460')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(2, weight=1)

    span_default = page.after_w_var.get().strip() or '1000'
    spec_var = tk.StringVar(value='40x40x3')
    span_var = tk.StringVar(value=span_default)
    load_var = tk.StringVar(value='80')
    cnt_var = tk.StringVar(value='2')
    mat_var = tk.StringVar(value='Q235B')
    case_var = tk.StringVar(value='simply_supported_uniform')
    res_holder: dict[str, Any] = {'data': {}}

    form = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=10)
    form.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 6))
    for i in (1, 3, 5):
        form.columnconfigure(i, weight=1)

    tk.Label(form, text='截面规格', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=0, column=0, sticky='w', pady=3)
    ttk.Entry(form, textvariable=spec_var, width=16).grid(row=0, column=1, sticky='ew', padx=(4, 10), pady=3)
    tk.Label(form, text='跨距/悬臂长(mm)', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=0, column=2, sticky='w', pady=3)
    page.numeric_entry(form, span_var, width=9).grid(row=0, column=3, sticky='ew', padx=(4, 10), pady=3)
    tk.Label(form, text='总载荷(kg)', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=0, column=4, sticky='w', pady=3)
    page.numeric_entry(form, load_var, width=9).grid(row=0, column=5, sticky='ew', padx=(4, 0), pady=3)

    tk.Label(form, text='材料牌号', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=1, column=0, sticky='w', pady=3)
    ttk.Combobox(form, textvariable=mat_var, values=tuple(STRUCTURAL_MATERIALS.keys()), state='readonly', width=14).grid(
        row=1, column=1, sticky='ew', padx=(4, 10), pady=3
    )
    tk.Label(form, text='承重根数', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=1, column=2, sticky='w', pady=3)
    page.numeric_entry(form, cnt_var, width=9).grid(row=1, column=3, sticky='ew', padx=(4, 10), pady=3)
    tk.Label(form, text='受力工况', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=1, column=4, sticky='w', pady=3)
    ttk.Combobox(
        form,
        textvariable=case_var,
        values=('simply_supported_uniform', 'simply_supported_center', 'cantilever_tip'),
        state='readonly',
        width=22,
    ).grid(row=1, column=5, sticky='ew', padx=(4, 0), pady=3)

    presets = tk.Frame(dlg, bg=t['BG'], padx=12)
    presets.grid(row=1, column=0, sticky='ew', pady=(0, 4))
    tk.Label(presets, text='常用截面：', bg=t['BG'], fg=t['INK3'], font=(page.family, 8)).pack(side='left')
    for s_opt in ('40x40x3', '40x80x3', '圆管 Φ50x3', '实心轴 Φ25'):
        page.button(presets, s_opt, lambda s=s_opt: (spec_var.set(s), _run()), variant='chip', padx=7, pady=2, size=8).pack(
            side='left', padx=(2, 4)
        )

    out_box = tk.Text(dlg, wrap='word', bg=t['SURFACE'], fg=t['INK'], font=(page.family, 9), relief='flat', bd=1, padx=12, pady=10)
    out_box.grid(row=2, column=0, sticky='nsew', padx=12)

    def _run() -> dict[str, Any]:
        try:
            ev = evaluate_beam_deflection(
                spec_var.get().strip(),
                float(span_var.get().strip()),
                float(load_var.get().strip()),
                load_case=case_var.get().strip(),
                material=mat_var.get().strip(),
                beam_count=max(1, int(float(cnt_var.get().strip() or '1'))),
            )
        except Exception as exc:
            out_box.configure(state='normal')
            out_box.delete('1.0', 'end')
            out_box.insert('1.0', f'校核输入有误：{exc}')
            out_box.configure(state='disabled')
            return {}
        res_holder['data'] = ev
        sec = ev['section']
        badge_txt = {'ok': '✓ 刚度与弯曲强度均满足要求', 'warn': '⚠ 接近许用临界值，建议留裕量', 'fail': '✕ 超出许用挠度或安全系数不足'}[ev['status']]
        up = ev.get('recommended_upgrade')
        up_line = (
            f"\n推荐升级规格：{up['section']}（预测挠度 {up['max_deflection_mm']:.3f} mm · 安全系数 {up['safety_factor']:.2f} · 单根自重 {up['self_mass_kg']:.2f} kg）"
            if up
            else ''
        )
        txt_body = (
            f"校核结论：{badge_txt}\n"
            f"解析截面：{sec['label']} · Ix = {sec['Ix_mm4']:,.1f} mm⁴ · Wx = {sec['Wx_mm3']:,.1f} mm³ · 单根自重 {ev['self_mass_kg']:.2f} kg\n"
            f"工况与材料：{ev['load_case_label']} · {ev['material']}（E={ev['material_props']['E_mpa']:g} MPa, 屈服 {ev['material_props']['yield_mpa']:g} MPa）\n"
            f"最大挠度：{ev['max_deflection_mm']:.3f} mm（≈ L/{ev['deflection_ratio_l_over_n']:.0f}） · 许用上限 {ev['allowable_deflection_mm']:.3f} mm\n"
            f"最大弯矩：{ev['max_bending_moment_nm']:.2f} N·m · 最大弯曲应力 {ev['max_bending_stress_mpa']:.2f} MPa · 安全系数 {ev['safety_factor']:.2f}（要求 ≥ {ev['min_safety_factor']:g}）"
            f"{up_line}\n"
            "注：解析力学估算仅供参考（estimation_only = True, production_approved = False），极端动载/焊缝集中应力需工程师复核。"
        )
        out_box.configure(state='normal')
        out_box.delete('1.0', 'end')
        out_box.insert('1.0', txt_body)
        out_box.configure(state='disabled')
        return ev

    page.button(presets, '开始校核', _run, variant='primary', padx=12, pady=3, size=8).pack(side='right')
    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _run()
    return res_holder['data']


def open_iso_fit_dialog(page: Any) -> dict[str, Any]:
    """打开 GB/T 1800.2 / ISO 286 轴孔配合公差实时查表与工程标注生成弹窗。"""
    from iso_fit_tolerance import APPLICATION_FIT_PRESETS, evaluate_iso_fit, recommend_fit_for_application

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('GB/T 1800.2 / ISO 286 轴孔配合公差查表与工程推荐')
    dlg.geometry('720x440')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(2, weight=1)

    preset_items = list(APPLICATION_FIT_PRESETS.items())
    preset_labels = [f"{k} | {v['label']}" for k, v in preset_items]
    app_var = tk.StringVar(value=preset_labels[0])
    nom_var = tk.StringVar(value='25')
    hole_var = tk.StringVar(value='H7')
    shaft_var = tk.StringVar(value='g6')
    res_holder: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=10)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 6))
    top.columnconfigure(1, weight=1)

    tk.Label(top, text='典型工况推荐：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=0, column=0, sticky='w', pady=3)
    app_cb = ttk.Combobox(top, textvariable=app_var, values=preset_labels, state='readonly')
    app_cb.grid(row=0, column=1, columnspan=4, sticky='ew', padx=(4, 6), pady=3)

    tk.Label(top, text='公称直径 Φ(mm)：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=1, column=0, sticky='w', pady=3)
    page.numeric_entry(top, nom_var, width=8).grid(row=1, column=1, sticky='w', padx=(4, 10), pady=3)
    tk.Label(top, text='孔公差带：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=1, column=2, sticky='w', pady=3)
    ttk.Combobox(top, textvariable=hole_var, values=('H6', 'H7', 'H8', 'H9', 'G7', 'F7', 'JS7', 'J7', 'K7', 'M7', 'N7'), width=7).grid(
        row=1, column=3, sticky='w', padx=(4, 10), pady=3
    )
    tk.Label(top, text='轴公差带：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 9)).grid(row=1, column=4, sticky='w', pady=3)
    ttk.Combobox(top, textvariable=shaft_var, values=('h6', 'h7', 'g6', 'f7', 'e8', 'js6', 'j6', 'k6', 'm6', 'n6', 'p6', 'r6'), width=7).grid(
        row=1, column=5, sticky='w', padx=(4, 0), pady=3
    )

    bar = tk.Frame(dlg, bg=t['BG'], padx=12)
    bar.grid(row=1, column=0, sticky='ew', pady=(0, 4))
    out_box = tk.Text(dlg, wrap='word', bg=t['SURFACE'], fg=t['INK'], font=(page.family, 9), relief='flat', bd=1, padx=12, pady=10)
    out_box.grid(row=2, column=0, sticky='nsew', padx=12)

    def _render_fit(ev: dict[str, Any]) -> None:
        res_holder['data'] = ev
        h, s = ev['hole'], ev['shaft']
        reason_line = f"\n选用理由：{ev['recommendation_reason']}" if ev.get('recommendation_reason') else ''
        body = (
            f"图面公差标注（可直接复制）：\n  {ev['drawing_callout']}\n\n"
            f"配合性质：{ev['fit_label']} ({ev['fit_code']})\n"
            f"• 孔 Φ{ev['nominal_mm']:g} {h['zone']}：上偏差 {h['upper_um']:+g} μm / 下偏差 {h['lower_um']:+g} μm"
            f" （极限尺寸 {h['min_size_mm']:.4f} ~ {h['max_size_mm']:.4f} mm，IT{h['it_grade']} = {h['it_um']} μm）\n"
            f"• 轴 Φ{ev['nominal_mm']:g} {s['zone']}：上偏差 {s['upper_um']:+g} μm / 下偏差 {s['lower_um']:+g} μm"
            f" （极限尺寸 {s['min_size_mm']:.4f} ~ {s['max_size_mm']:.4f} mm，IT{s['it_grade']} = {s['it_um']} μm）\n"
            f"装配评估：{ev['assembly_note']}{reason_line}\n"
            "注：未批准投产 (production_approved = False)，关键轴承/压装件请结合表面粗糙度与温升最终定稿。"
        )
        out_box.configure(state='normal')
        out_box.delete('1.0', 'end')
        out_box.insert('1.0', body)
        out_box.configure(state='disabled')

    def _apply_preset(*_args: Any) -> dict[str, Any]:
        key = app_var.get().split('|', 1)[0].strip()
        try:
            nom = float(nom_var.get().strip() or '25')
            ev = recommend_fit_for_application(key, nom)
            hole_var.set(ev['hole']['zone'])
            shaft_var.set(ev['shaft']['zone'])
            _render_fit(ev)
            return ev
        except Exception as exc:
            out_box.configure(state='normal')
            out_box.delete('1.0', 'end')
            out_box.insert('1.0', f'查表失败：{exc}')
            out_box.configure(state='disabled')
            return {}

    def _lookup_custom() -> dict[str, Any]:
        try:
            ev = evaluate_iso_fit(float(nom_var.get().strip()), hole_var.get().strip(), shaft_var.get().strip())
            _render_fit(ev)
            return ev
        except Exception as exc:
            out_box.configure(state='normal')
            out_box.delete('1.0', 'end')
            out_box.insert('1.0', f'查表失败：{exc}')
            out_box.configure(state='disabled')
            return {}

    def _copy_callout() -> None:
        callout = (res_holder.get('data') or {}).get('drawing_callout')
        if callout:
            try:
                dlg.clipboard_clear()
                dlg.clipboard_append(callout)
            except Exception:
                pass

    app_cb.bind('<<ComboboxSelected>>', _apply_preset)
    page.button(bar, '按选定工况推荐', _apply_preset, variant='chip', padx=9, pady=3, size=8).pack(side='left', padx=(0, 6))
    page.button(bar, '查当前孔/轴公差', _lookup_custom, variant='primary', padx=11, pady=3, size=8).pack(side='left', padx=(0, 6))
    page.button(bar, '复制图面标注文本', _copy_callout, variant='accent', padx=9, pady=3, size=8).pack(side='left')

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _lookup_custom()
    return res_holder['data']


def open_gdt_dfa_audit_dialog(page: Any, *, dxf_path: str | Path | None = None) -> dict[str, Any]:
    """打开机加图纸 GD&T 形位公差一致性与 DFA 紧固件扳手/套筒安装空间审查弹窗。"""
    from tkinter import filedialog, messagebox
    from gdt_dfa_audit import FASTENER_WRENCH_TABLE, audit_dfa_wrench_clearance, audit_drawing_gdt_consistency

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('GD&T 形位公差一致性 & DFA 螺栓套筒/扳手装机空间审查')
    dlg.geometry('840x520')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    dxf_var = tk.StringVar(value=str(dxf_path or ''))
    thd_var = tk.StringVar(value='M8')
    btype_var = tk.StringVar(value='socket_head')
    blen_var = tk.StringVar(value='25')
    wall_var = tk.StringVar(value='10')
    axial_var = tk.StringVar(value='45')
    res_holder: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
    tk.Label(top, text='机加DXF(可选)：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=dxf_var, width=28).pack(side='left', padx=(2, 4))

    def _pick_dxf() -> None:
        chosen = filedialog.askopenfilename(parent=dlg, title='选择待审查的工程图 DXF', filetypes=[('DXF 图纸', '*.dxf')])
        if chosen:
            dxf_var.set(chosen)
            _run_check()

    page.button(top, '选DXF…', _pick_dxf, variant='chip', padx=7, pady=2, size=8).pack(side='left', padx=(0, 10))
    tk.Label(top, text='螺纹', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(top, textvariable=thd_var, values=tuple(FASTENER_WRENCH_TABLE.keys()), state='readonly', width=5).pack(side='left', padx=(2, 6))
    tk.Label(top, text='头型', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(top, textvariable=btype_var, values=('socket_head', 'hex_bolt'), state='readonly', width=11).pack(side='left', padx=(2, 6))
    for lbl, var, w in (('螺钉长', blen_var, 4), ('孔心距壁', wall_var, 4), ('上方净空', axial_var, 4)):
        tk.Label(top, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(top, textvariable=var, width=w).pack(side='left', padx=(2, 5))

    out_box = tk.Text(dlg, wrap='word', bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 9), relief='flat', padx=10, pady=8)
    out_box.grid(row=1, column=0, sticky='nsew', padx=12)

    def _run_check() -> dict[str, Any]:
        try:
            dfa_res = audit_dfa_wrench_clearance([{
                'name': '当前校核紧固位',
                'thread': thd_var.get().strip(),
                'bolt_type': btype_var.get().strip(),
                'bolt_length_mm': float(blen_var.get().strip() or '25'),
                'distance_to_wall_mm': float(wall_var.get().strip() or '10'),
                'axial_clearance_mm': float(axial_var.get().strip()) if axial_var.get().strip() else None,
            }])
            gdt_res = None
            dp_txt = dxf_var.get().strip()
            if dp_txt and Path(dp_txt).is_file():
                gdt_res = audit_drawing_gdt_consistency(dp_txt)
        except Exception as exc:
            messagebox.showerror('审查参数错误', str(exc), parent=dlg)
            return {}

        it = dfa_res['items'][0]
        dfa_err_cnt = dfa_res['error_count']
        lines = [
            f"【DFA 扳手/套筒装机空间核查】{'✓ 通过' if dfa_res['passed'] else f'✕ 阻断 ({dfa_err_cnt} 项碰撞)'}",
            f"  • 规格 {it['thread']} ({it['bolt_type']}) · 孔心距壁 {it['distance_to_wall_mm']:g} mm (要求 ≥ {it['required_radial_mm']:g} mm)"
            f" · 上方净空 {it['axial_clearance_mm']} mm (要求 ≥ {it['required_axial_mm']:g} mm)",
        ]
        lines.extend(f"  ✕ {f['message']}" for f in dfa_res['findings'])
        if gdt_res is not None:
            gdt_err_cnt = gdt_res['error_count']
            lines.append('')
            lines.append(
                f"【GD&T 形位公差一致性核查】{'✓ 通过' if gdt_res['passed'] else f'✕ 检出 {gdt_err_cnt} 项缺基准错误'} · "
                f"警示 {gdt_res['warning_count']} 项（原DXF零改动）"
            )
            lines.extend(f"  {'✕' if f['severity'] == 'error' else '⚠'} {f['message']}" for f in gdt_res['findings'])
        lines.append('注：production_approved = False。')
        out_box.configure(state='normal')
        out_box.delete('1.0', 'end')
        out_box.insert('1.0', '\n'.join(lines))
        out_box.configure(state='disabled')
        combined = {'dfa': dfa_res, 'gdt': gdt_res, 'production_approved': False}
        res_holder['data'] = combined
        return combined

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=2, column=0, sticky='ew')
    page.button(bot, '执行 GD&T 与扳手空间核查', _run_check, variant='primary', padx=12, pady=4, size=8).pack(side='left')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _run_check()
    return res_holder['data']
