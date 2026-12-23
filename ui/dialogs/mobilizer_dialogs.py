# -*- coding: utf-8 -*-
"""外部下载标准件活动化改造与总装柔性子装配体弹窗（零顶层 tkinter / COM）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
import re
from threading import Thread
from typing import Any


def _run_cad_dialog_async(
    page: Any,
    dlg: Any,
    *,
    lock_desc: str,
    busy_widgets: list[Any],
    on_start_status: Any,
    work_fn: Any,
    on_success: Any,
    on_error: Any,
) -> bool:
    """在后台线程执行隔离 SolidWorks 调用并用 after 轮询，绝不阻塞 Tk 主线程。"""
    if hasattr(page, '_try_acquire_cad_lock') and not page._try_acquire_cad_lock(lock_desc):
        return False
    for w in busy_widgets:
        try:
            if w is not None and w.winfo_exists():
                w.configure(state='disabled')
        except Exception:
            pass
    try:
        on_start_status()
    except Exception:
        pass

    q: Queue[tuple[Any, Exception | None]] = Queue()

    def _worker() -> None:
        try:
            q.put((work_fn(), None))
        except Exception as exc:
            q.put((None, exc))

    def _release_and_restore() -> None:
        if hasattr(page, '_release_cad_lock'):
            try:
                page._release_cad_lock()
            except Exception:
                pass
        for w in busy_widgets:
            try:
                if w is not None and w.winfo_exists():
                    w.configure(state='normal')
            except Exception:
                pass

    def _poll() -> None:
        try:
            payload, err = q.get_nowait()
        except Empty:
            if dlg.winfo_exists():
                dlg.after(90, _poll)
            else:
                # 窗口虽关闭，仍须等待工作线程完成再由 page.frame 轮询释放锁
                if page.frame.winfo_exists():
                    page.frame.after(120, _poll)
                else:
                    _release_and_restore()
            return
        _release_and_restore()
        if not dlg.winfo_exists():
            return
        if err is not None:
            on_error(err)
        else:
            on_success(payload)

    Thread(target=_worker, daemon=True, name='mobilizer-cad-worker').start()
    dlg.after(80, _poll)
    return True


def open_standard_part_mobilizer_dialog(
    page: Any,
    *,
    offline_fixture: dict[str, Any] | str | Path | None = None,
    out_dir: str | Path | None = None,
    library_dir: str | Path | None = None,
) -> dict[str, Any]:
    """打开外部下载标准件（STEP/X_T/IGES/SLDASM/多实体）一键活动化改造器与本机可动标准件库弹窗。"""
    from tkinter import filedialog, messagebox
    import uuid
    from standard_part_mobilizer import (
        list_mobilized_library,
        mobilize_standard_part,
        scan_external_standard_part,
    )

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('外部下载标准件一键活动化改造器（解绑 / 拆动子 / 极限配合 / 多配置 / 外购属性）')
    dlg.geometry('880x610')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    src_var = tk.StringVar(value='')
    motion_var = tk.StringVar(value='linear')
    axis_var = tk.StringVar(value='Z')
    min_var = tk.StringVar(value='0')
    max_var = tk.StringVar(value='100')
    flip_var = tk.BooleanVar(value=False)
    model_var = tk.StringVar(value='')
    brand_var = tk.StringVar(value='外购标准件')
    cat_var = tk.StringVar(value='气缸')
    cfg_var = tk.BooleanVar(value=True)
    lib_save_var = tk.BooleanVar(value=True)
    lib_kw_var = tk.StringVar(value='')

    scan_items: list[dict[str, Any]] = []
    res_holder: dict[str, Any] = {'data': {}, 'scan': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
    top.columnconfigure(1, weight=1)
    tk.Label(top, text='下载标准件：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).grid(row=0, column=0, sticky='w')
    ttk.Entry(top, textvariable=src_var, width=48).grid(row=0, column=1, sticky='ew', padx=(4, 6))

    def _browse_std() -> None:
        chosen = filedialog.askopenfilename(
            parent=dlg,
            title='选择外部下载标准件（原件严格只读不修改）',
            filetypes=[
                ('3D 标准件 / 装配', '*.step *.stp *.igs *.iges *.x_t *.x_b *.sldasm *.sldprt'),
                ('所有文件', '*.*'),
            ],
        )
        if chosen:
            src_var.set(chosen)
            _scan_source()

    page.button(top, '选文件…', _browse_std, variant='chip', padx=8, pady=2, size=8).grid(row=0, column=2, padx=(0, 6))
    scan_btn = page.button(top, '扫描定子/动子', lambda: _scan_source(), variant='accent', padx=9, pady=2, size=8)
    scan_btn.grid(row=0, column=3)
    mobilize_btn_holder: list[Any] = []

    nb = ttk.Notebook(dlg)
    nb.grid(row=1, column=0, sticky='nsew', padx=12, pady=4)

    tab_work = tk.Frame(nb, bg=t['BG'])
    tab_lib = tk.Frame(nb, bg=t['BG'])
    tab_work.columnconfigure(0, weight=1)
    tab_work.rowconfigure(0, weight=1)
    tab_lib.columnconfigure(0, weight=1)
    tab_lib.rowconfigure(1, weight=1)
    nb.add(tab_work, text='  1. 定子/动子分组与限位生成  ')
    nb.add(tab_lib, text='  2. 本机可动标准件复用库  ')

    comp_box = tk.Frame(tab_work, bg=t['SURFACE'], padx=8, pady=6)
    comp_box.grid(row=0, column=0, sticky='nsew', pady=(4, 4))
    comp_box.columnconfigure(0, weight=1)
    comp_box.rowconfigure(0, weight=1)

    cols = ('name', 'kind', 'role', 'bbox', 'reason')
    tree = ttk.Treeview(comp_box, columns=cols, show='headings', height=6)
    for ck, ct, cw in (
        ('name', '实体 / 子零件名称', 180),
        ('kind', '类型', 85),
        ('role', '运动角色 (定子/动子)', 130),
        ('bbox', '包围盒尺寸 (mm)', 140),
        ('reason', '识别依据 / 说明', 250),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'reason'))
    tree.grid(row=0, column=0, sticky='nsew')

    role_bar = tk.Frame(comp_box, bg=t['SURFACE'])
    role_bar.grid(row=1, column=0, sticky='ew', pady=(6, 0))
    tk.Label(role_bar, text='提示：双击列表行或选中后点击按钮即可在「定子(固定)」与「动子(活动)」之间切换', bg=t['SURFACE'], fg=t['INK3'], font=(page.family, 8)).pack(side='left')

    def _render_scan_tree() -> None:
        tree.delete(*tree.get_children())
        for idx, it in enumerate(scan_items):
            role_txt = '动子 (可移动)' if it.get('role') == 'moving' else '定子 (固定)'
            bb = it.get('bbox_mm')
            bb_txt = f"{abs(bb[3]-bb[0]):.0f}×{abs(bb[4]-bb[1]):.0f}×{abs(bb[5]-bb[2]):.0f}" if isinstance(bb, (list, tuple)) and len(bb) == 6 else '-'
            tree.insert(
                '',
                'end',
                iid=f'sp_{idx}',
                values=(it['name'], it.get('kind', ''), role_txt, bb_txt, it.get('reason', '')),
            )

    def _toggle_selected_role(_evt: Any = None) -> None:
        sel = tree.selection()
        if not sel:
            return
        idx = int(str(sel[0]).split('_', 1)[1])
        if 0 <= idx < len(scan_items):
            cur = scan_items[idx].get('role')
            scan_items[idx]['role'] = 'fixed' if cur == 'moving' else 'moving'
            scan_items[idx]['reason'] = '工程师手动指定'
            _render_scan_tree()

    tree.bind('<Double-1>', _toggle_selected_role)
    page.button(role_bar, '切换选中件 定子⇄动子', _toggle_selected_role, variant='chip', padx=8, pady=2, size=8).pack(side='right')

    cfg_f = tk.Frame(tab_work, bg=t['SURFACE2'], padx=10, pady=8)
    cfg_f.grid(row=1, column=0, sticky='ew', pady=(0, 4))
    r_m1 = tk.Frame(cfg_f, bg=t['SURFACE2'])
    r_m1.pack(fill='x', pady=(0, 4))
    tk.Label(r_m1, text='运动方式', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(r_m1, textvariable=motion_var, values=('linear', 'rotary'), state='readonly', width=8).pack(side='left', padx=(3, 8))
    tk.Label(r_m1, text='运动轴', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(r_m1, textvariable=axis_var, values=('X', 'Y', 'Z'), state='readonly', width=4).pack(side='left', padx=(3, 8))
    for lbl, var, w in (('下限(mm/°)', min_var, 6), ('上限行程(mm/°)', max_var, 7)):
        tk.Label(r_m1, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(r_m1, textvariable=var, width=w).pack(side='left', padx=(3, 8))
    ttk.Checkbutton(r_m1, text='反转行程方向', variable=flip_var).pack(side='left')

    r_m2 = tk.Frame(cfg_f, bg=t['SURFACE2'])
    r_m2.pack(fill='x')
    for lbl, var, w in (('型号', model_var, 16), ('品牌', brand_var, 11), ('分类', cat_var, 10)):
        tk.Label(r_m2, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(r_m2, textvariable=var, width=w).pack(side='left', padx=(3, 8))
    ttk.Checkbutton(r_m2, text='自动创建缩回/中位/伸出配置', variable=cfg_var).pack(side='left', padx=(4, 8))
    ttk.Checkbutton(r_m2, text='存入本机复用库', variable=lib_save_var).pack(side='left')

    out_box = tk.Text(tab_work, height=7, bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 9), relief='flat', padx=10, pady=6)
    out_box.grid(row=2, column=0, sticky='ew')

    lib_top = tk.Frame(tab_lib, bg=t['SURFACE2'], padx=10, pady=8)
    lib_top.grid(row=0, column=0, sticky='ew', pady=(4, 4))
    tk.Label(lib_top, text='搜索已改造可动标准件：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(lib_top, textvariable=lib_kw_var, width=28).pack(side='left', padx=(4, 6))
    lib_tree = ttk.Treeview(tab_lib, columns=('model', 'brand', 'cat', 'travel', 'configs', 'path'), show='headings', height=10)
    for ck, ct, cw in (
        ('model', '型号', 120),
        ('brand', '品牌', 90),
        ('cat', '分类', 85),
        ('travel', '极限行程', 110),
        ('configs', '可用配置', 180),
        ('path', '可动子装配体路径', 230),
    ):
        lib_tree.heading(ck, text=ct, anchor='w')
        lib_tree.column(ck, width=cw, anchor='w', stretch=(ck == 'path'))
    lib_tree.grid(row=1, column=0, sticky='nsew', pady=(0, 4))

    def _refresh_lib() -> None:
        rep = list_mobilized_library(keyword=lib_kw_var.get().strip(), library_dir=library_dir)
        lib_tree.delete(*lib_tree.get_children())
        for idx, e in enumerate(rep['entries']):
            lib_tree.insert(
                '',
                'end',
                iid=f"lib_{idx}",
                values=(
                    e.get('model_code', ''),
                    e.get('brand', ''),
                    e.get('category', ''),
                    f"{e.get('min_travel', 0):g}~{e.get('max_travel', 0):g}{e.get('unit', 'mm')} ({e.get('axis', 'Z')})",
                    ', '.join(e.get('configurations') or ()),
                    e.get('output_assembly_path', ''),
                ),
            )

    page.button(lib_top, '检索 / 刷新复用库', _refresh_lib, variant='accent', padx=9, pady=2, size=8).pack(side='left')

    def _set_output_log(text: str) -> None:
        out_box.configure(state='normal')
        out_box.delete('1.0', 'end')
        out_box.insert('1.0', text)
        out_box.configure(state='disabled')

    def _apply_scan_result(rep: dict[str, Any]) -> dict[str, Any]:
        nonlocal scan_items
        res_holder['scan'] = rep
        scan_items = [dict(it) for it in rep['items']]
        _render_scan_tree()
        motion_var.set(rep.get('motion_type', 'linear'))
        axis_var.set(rep.get('recommended_axis', 'Z'))
        min_var.set(f"{rep.get('recommended_min_travel', 0.0):g}")
        max_var.set(f"{rep.get('recommended_max_travel', 100.0):g}")
        cat_var.set(rep.get('category', '气缸'))
        if not model_var.get().strip():
            model_var.set(rep.get('name', ''))
        lines = [
            f"扫描完成：{rep['name']} · 类型={rep['source_kind']} · 共 {rep['item_count']} 个实体/子件 · 3D Interconnect={rep['has_3d_interconnect']}",
            f"智能初判：{rep['category']} | 推荐运动={rep['motion_type']} ({rep['recommended_axis']}轴 {rep['recommended_min_travel']:g}~{rep['recommended_max_travel']:g})",
        ]
        lines.extend(f'⚠ {w}' for w in rep.get('warnings') or ())
        _set_output_log('\n'.join(lines))
        return rep

    def _scan_source() -> dict[str, Any]:
        src_txt = src_var.get().strip()
        if offline_fixture is None and (not src_txt or not Path(src_txt).is_file()):
            messagebox.showinfo('请选择标准件', '请先选择外部下载的 STEP / X_T / IGES / SLDASM / SLDPRT 文件。', parent=dlg)
            return {}
        if offline_fixture is not None:
            rep = scan_external_standard_part(src_txt or None, offline_fixture=offline_fixture)
            return _apply_scan_result(rep)
        sw_exe = getattr(page.ctx, 'sw_exe', '')
        if not sw_exe:
            messagebox.showwarning('未配置 SolidWorks', '请先配置 SLDWORKS.exe 路径后再扫描实机模型。', parent=dlg)
            return {}
        from full_delivery_pipeline import run_isolated_sw_call

        _run_cad_dialog_async(
            page,
            dlg,
            lock_desc='扫描外部标准件定子/动子',
            busy_widgets=[scan_btn, *mobilize_btn_holder],
            on_start_status=lambda: _set_output_log('正在后台通过独立 SolidWorks 进程扫描定子/动子，界面可正常响应…'),
            work_fn=lambda: run_isolated_sw_call(
                'standard_part_mobilizer',
                'scan_external_standard_part',
                {'source_path': src_txt, 'sw_exe': sw_exe},
            ),
            on_success=_apply_scan_result,
            on_error=lambda exc: (
                _set_output_log(f'扫描标准件失败：{exc}'),
                messagebox.showerror('扫描标准件失败', str(exc), parent=dlg),
            ),
        )
        return {}

    def _apply_mobilize_result(rep: dict[str, Any]) -> dict[str, Any]:
        res_holder['data'] = rep
        bp = rep['blueprint']
        cfgs = ', '.join(c['name'] for c in bp['configurations'])
        lines = [
            f"✓ 已生成可动标准件装配体：{rep['output_assembly_path']}（源文件零改动 = {rep['source_unchanged']}）",
            f"解除外部链接：{rep['links_broken_count']} 处 · 运动方式：{bp['motion_type']} ({bp['axis']}轴 {bp['min_travel']:g}~{bp['max_travel']:g}{bp['unit']})",
            f"已自动创建配置：{cfgs}",
            f"已写入自定义属性：备注={bp['custom_properties']['备注']} · 型号={bp['custom_properties']['型号']} · 行程={bp['custom_properties']['运动行程']}",
            '提示：将该子装配体插入总装后切为「柔性 (Flexible)」即可直接拖动，大总装也可直接切换缩回/伸出配置（production_approved = False）。',
        ]
        _set_output_log('\n'.join(lines))
        _refresh_lib()
        write_bom_btn.configure(state='normal')
        page.machine_status_var.set(f"可动标准件已生成：{Path(rep['output_assembly_path']).name}")
        return rep

    def _mobilize_now() -> dict[str, Any]:
        if not scan_items and offline_fixture is not None:
            _scan_source()
        fixed_list = [it['name'] for it in scan_items if it.get('role') == 'fixed']
        moving_list = [it['name'] for it in scan_items if it.get('role') == 'moving']
        if not fixed_list or not moving_list:
            messagebox.showwarning('定子/动子分组未完成', '请先点击「扫描定子/动子」，并确保列表中同时存在至少 1 个定子(固定) 和 1 个动子(活动) 组件/实体。', parent=dlg)
            return {}

        if out_dir is not None:
            dst = Path(out_dir) / f'mob_{uuid.uuid4().hex[:4]}' if Path(out_dir).exists() and any(Path(out_dir).iterdir()) else Path(out_dir)
        else:
            out_base = (
                page.ctx.resolve_output_dir('可动标准件库')
                if hasattr(page.ctx, 'resolve_output_dir')
                else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / '可动标准件库'
            )
            safe_m = re.sub(r'[<>:"/\\|?*\s]+', '_', model_var.get().strip() or 'std')[:24]
            dst = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{safe_m}-{uuid.uuid4().hex[:4]}"

        kwargs: dict[str, Any] = {
            'source_path': src_var.get().strip() or None,
            'out_dir': str(dst),
            'motion_type': motion_var.get().strip(),
            'axis': axis_var.get().strip(),
            'min_travel': float(min_var.get().strip() or '0'),
            'max_travel': float(max_var.get().strip() or '100'),
            'flip_direction': bool(flip_var.get()),
            'fixed_items': fixed_list,
            'moving_items': moving_list,
            'model_code': model_var.get().strip(),
            'brand': brand_var.get().strip(),
            'category': cat_var.get().strip(),
            'create_configurations': bool(cfg_var.get()),
            'save_to_library': bool(lib_save_var.get()),
            'library_dir': str(library_dir) if library_dir is not None else None,
        }
        if offline_fixture is not None:
            rep = mobilize_standard_part(**kwargs, offline_fixture=offline_fixture)
            return _apply_mobilize_result(rep)
        sw_exe = getattr(page.ctx, 'sw_exe', '')
        if not sw_exe:
            messagebox.showwarning('未配置 SolidWorks', '请先配置 SLDWORKS.exe 路径后再执行活动化生成。', parent=dlg)
            return {}
        from full_delivery_pipeline import run_isolated_sw_call

        kwargs['sw_exe'] = sw_exe
        _run_cad_dialog_async(
            page,
            dlg,
            lock_desc='外部标准件一键活动化改造',
            busy_widgets=[scan_btn, *mobilize_btn_holder],
            on_start_status=lambda: _set_output_log('正在后台通过独立 SolidWorks 进程生成可动标准件装配体，界面可正常响应…'),
            work_fn=lambda: run_isolated_sw_call('standard_part_mobilizer', 'mobilize_standard_part', kwargs),
            on_success=_apply_mobilize_result,
            on_error=lambda exc: (
                _set_output_log(f'活动化改造失败：{exc}'),
                messagebox.showerror('活动化改造失败', str(exc), parent=dlg),
            ),
        )
        return {}

    def _write_bom() -> None:
        rep = res_holder.get('data') or {}
        row = (rep.get('blueprint') or {}).get('bom_row')
        if row and hasattr(page.ctx, 'navigate'):
            page.ctx.navigate('delivery', {'append_bom_rows': [row]})
            dlg.destroy()

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=2, column=0, sticky='ew')
    mob_btn = page.button(bot, '一键生成可动标准件 (.SLDASM)', _mobilize_now, variant='primary', padx=12, pady=4, size=8)
    mob_btn.pack(side='left')
    mobilize_btn_holder.append(mob_btn)
    write_bom_btn = page.button(bot, '写入当前交付 BOM →', _write_bom, variant='accent', padx=12, pady=4, size=8)
    write_bom_btn.configure(state='disabled')
    write_bom_btn.pack(side='left', padx=(8, 0))
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _refresh_lib()
    if offline_fixture is not None:
        sc = _scan_source()
        if sc.get('can_mobilize'):
            _mobilize_now()
    else:
        _set_output_log('提示：选择从米思米/亚德客/SMC/上银/怡合达下载的 STEP/X_T/SLDASM 后点击「扫描定子/动子」，原下载文件绝对只读不变。')
    return res_holder['data']


def open_flexible_subassembly_dialog(
    page: Any,
    *,
    offline_fixture: dict[str, Any] | str | Path | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """打开现有总装子装配体一键切「柔性(Flexible)」或切换「缩回/伸出」极限配置弹窗（隔离副本操作，不改原总装）。"""
    from tkinter import filedialog, messagebox
    import uuid
    from standard_part_mobilizer import inspect_assembly_subassemblies, set_subassemblies_flexible_copy

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('总装标准件子装配体一键切柔性 (Flexible) / 极限行程配置切换')
    dlg.geometry('800x480')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    default_asm = page.assembly_source_var.get().strip() if hasattr(page, 'assembly_source_var') else ''
    asm_var = tk.StringVar(value=default_asm)
    solving_var = tk.StringVar(value='flexible')
    cfg_var = tk.StringVar(value='默认_自由拖动')
    status_var = tk.StringVar(value='选择总装 .SLDASM 后点击「扫描子装配体」即可识别被锁死的刚性气缸/导轨。')
    res_holder: dict[str, Any] = {'data': {}, 'subs': []}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
    top.columnconfigure(1, weight=1)
    tk.Label(top, text='总装 (.SLDASM)：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).grid(row=0, column=0, sticky='w')
    ttk.Entry(top, textvariable=asm_var, width=44).grid(row=0, column=1, sticky='ew', padx=(4, 6))

    def _pick_asm() -> None:
        chosen = filedialog.askopenfilename(parent=dlg, title='选择总装模型 (.SLDASM)', filetypes=[('SolidWorks 总装', '*.sldasm')])
        if chosen:
            asm_var.set(chosen)
            _scan()

    page.button(top, '选总装…', _pick_asm, variant='chip', padx=8, pady=2, size=8).grid(row=0, column=2, padx=(0, 6))
    flex_scan_btn = page.button(top, '扫描子装配体', lambda: _scan(), variant='accent', padx=9, pady=2, size=8)
    flex_scan_btn.grid(row=0, column=3)
    flex_apply_btn_holder: list[Any] = []

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=8, pady=6)
    mid.grid(row=1, column=0, sticky='nsew', padx=12)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)
    cols = ('name', 'solving', 'cur_cfg', 'avail_cfgs', 'rec')
    tree = ttk.Treeview(mid, columns=cols, show='headings', height=8, selectmode='extended')
    for ck, ct, cw in (
        ('name', '子装配体组件名', 165),
        ('solving', '当前状态', 80),
        ('cur_cfg', '当前激活配置', 110),
        ('avail_cfgs', '可用极限配置', 175),
        ('rec', '工程建议', 210),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'rec'))
    tree.grid(row=0, column=0, sticky='nsew')

    ctrl = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=6)
    ctrl.grid(row=2, column=0, sticky='ew', padx=12, pady=(4, 0))
    tk.Label(ctrl, text='目标求解模式：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(ctrl, textvariable=solving_var, values=('flexible', 'rigid'), state='readonly', width=9).pack(side='left', padx=(3, 10))
    tk.Label(ctrl, text='切换目标配置(可选)：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(ctrl, textvariable=cfg_var, width=18).pack(side='left', padx=(3, 8))

    tk.Label(dlg, textvariable=status_var, bg=t['BG'], fg=t['INK'], font=(page.family, 8, 'bold'), wraplength=760, justify='left').grid(
        row=3, column=0, sticky='ew', padx=12, pady=(6, 4)
    )

    def _apply_scan_subs(rep: dict[str, Any]) -> dict[str, Any]:
        res_holder['subs'] = list(rep['subassemblies'])
        tree.delete(*tree.get_children())
        auto_sel = []
        for idx, s in enumerate(rep['subassemblies']):
            iid = f'sub_{idx}'
            tree.insert(
                '',
                'end',
                iid=iid,
                values=(
                    s['name'],
                    '柔性(Flexible)' if s['solving'] == 'flexible' else '刚性(Rigid)',
                    s['active_configuration'],
                    ', '.join(s['available_configurations']),
                    s['recommendation'],
                ),
            )
            if s.get('is_likely_actuator') and s.get('solving') == 'rigid':
                auto_sel.append(iid)
        if auto_sel:
            tree.selection_set(auto_sel)
        status_var.set(f"共检测到 {rep['subassembly_count']} 个子装配体，其中 {rep['rigid_actuator_count']} 个疑似刚性气缸/导轨已默认选中。")
        return rep

    def _scan() -> dict[str, Any]:
        if offline_fixture is None and (not asm_var.get().strip() or not Path(asm_var.get().strip()).is_file()):
            messagebox.showwarning('请选择总装', '请先选择有效的 .SLDASM 总装文件。', parent=dlg)
            return {}
        if offline_fixture is not None:
            rep = inspect_assembly_subassemblies(asm_var.get().strip() or None, offline_fixture=offline_fixture)
            return _apply_scan_subs(rep)
        sw_exe = getattr(page.ctx, 'sw_exe', '')
        if not sw_exe:
            messagebox.showwarning('未配置 SolidWorks', '请先配置 SLDWORKS.exe 路径。', parent=dlg)
            return {}
        from full_delivery_pipeline import run_isolated_sw_call

        asm_p = asm_var.get().strip()
        _run_cad_dialog_async(
            page,
            dlg,
            lock_desc='扫描总装子装配体柔性状态',
            busy_widgets=[flex_scan_btn, *flex_apply_btn_holder],
            on_start_status=lambda: status_var.set('正在后台通过独立 SolidWorks 进程扫描总装子装配体，界面可正常响应…'),
            work_fn=lambda: run_isolated_sw_call('standard_part_mobilizer', 'inspect_assembly_subassemblies', {'asm_path': asm_p, 'sw_exe': sw_exe}),
            on_success=_apply_scan_subs,
            on_error=lambda exc: (
                status_var.set(f'扫描子装配体失败：{exc}'),
                messagebox.showerror('扫描子装配体失败', str(exc), parent=dlg),
            ),
        )
        return {}

    def _apply_flex_copy_result(rep: dict[str, Any]) -> dict[str, Any]:
        res_holder['data'] = rep
        status_var.set(f"✓ 已在隔离副本中更新 {rep['updated_count']} 个子装配体为 {solving_var.get()}（原总装零改动）：{rep['copy_asm_path']}")
        return rep

    def _apply_copy() -> dict[str, Any]:
        sel = [tree.item(iid, 'values')[0] for iid in tree.selection()]
        if not sel:
            sel = [s['name'] for s in res_holder['subs'] if s.get('is_likely_actuator')]
        if not sel:
            messagebox.showinfo('未选中组件', '请在列表中选择至少 1 个需要切柔性的子装配体。', parent=dlg)
            return {}
        if out_dir is not None:
            dst = Path(out_dir) / f'flex_{uuid.uuid4().hex[:4]}' if Path(out_dir).exists() and any(Path(out_dir).iterdir()) else Path(out_dir)
        else:
            out_base = (
                page.ctx.resolve_output_dir('总装柔性副本')
                if hasattr(page.ctx, 'resolve_output_dir')
                else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / '总装柔性副本'
            )
            dst = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}-flex-{uuid.uuid4().hex[:4]}"

        cfg_val = cfg_var.get().strip() or None
        if offline_fixture is not None:
            rep = set_subassemblies_flexible_copy(
                asm_var.get().strip() or None,
                dst,
                sel,
                solving=solving_var.get().strip(),
                target_configuration=cfg_val,
                offline_fixture=offline_fixture,
            )
            return _apply_flex_copy_result(rep)
        sw_exe = getattr(page.ctx, 'sw_exe', '')
        if not sw_exe:
            messagebox.showwarning('未配置 SolidWorks', '请先配置 SLDWORKS.exe 路径。', parent=dlg)
            return {}
        from full_delivery_pipeline import run_isolated_sw_call

        payload_kw = {
            'asm_path': asm_var.get().strip(),
            'out_dir': str(dst),
            'target_subassemblies': sel,
            'solving': solving_var.get().strip(),
            'target_configuration': cfg_val,
            'sw_exe': sw_exe,
        }
        _run_cad_dialog_async(
            page,
            dlg,
            lock_desc='总装子装配体切柔性(隔离副本)',
            busy_widgets=[flex_scan_btn, *flex_apply_btn_holder],
            on_start_status=lambda: status_var.set('正在后台生成柔性隔离总装副本，界面可正常响应…'),
            work_fn=lambda: run_isolated_sw_call('standard_part_mobilizer', 'set_subassemblies_flexible_copy', payload_kw),
            on_success=_apply_flex_copy_result,
            on_error=lambda exc: (
                status_var.set(f'切换柔性失败：{exc}'),
                messagebox.showerror('切换柔性失败', str(exc), parent=dlg),
            ),
        )
        return {}

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=4, column=0, sticky='ew')
    flex_apply_btn = page.button(bot, '生成柔性隔离总装副本', _apply_copy, variant='primary', padx=12, pady=4, size=8)
    flex_apply_btn.pack(side='left')
    flex_apply_btn_holder.append(flex_apply_btn)
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    if offline_fixture is not None:
        _scan()
        _apply_copy()
    return res_holder['data']
