# -*- coding: utf-8 -*-
"""订单与模型整理弹窗（旧母版安全克隆、全链路规范重命名、3D 模型缩略图速览；零顶层 tkinter / COM）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any


def open_clone_master_dialog(page: Any) -> None:
    """打开「从旧母版克隆新建订单（母版只读）」弹窗。"""
    from tkinter import filedialog, messagebox

    if page.is_busy():
        return
    master_raw = page.order_var.get().strip()
    if not master_raw or not Path(master_raw).is_dir():
        messagebox.showerror('请选择母版目录', '请先在上方选择旧母版订单文件夹。', parent=page.frame)
        return

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('从旧母版克隆新建订单（母版只读）')
    dlg.geometry('620x250')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(1, weight=1)

    master_var = tk.StringVar(value=master_raw)
    prefix_var = tk.StringVar(value=f"ORD-{datetime.now().strftime('%m%d')}")
    dest_parent_default = page.ctx.output_parent or str(Path(master_raw).resolve().parent)
    dest_var = tk.StringVar(value=str(Path(dest_parent_default) / f"{Path(master_raw).name}-新单副本-{datetime.now().strftime('%H%M%S')}"))
    relink_var = tk.BooleanVar(value=bool(page.ctx.sw_exe))

    tk.Label(dlg, text='母版目录（只读）', bg=t['BG'], fg=t['INK2'], font=(page.family, 9)).grid(row=0, column=0, sticky='w', padx=12, pady=(14, 6))
    ttk.Entry(dlg, textvariable=master_var).grid(row=0, column=1, sticky='ew', padx=6, pady=(14, 6))

    tk.Label(dlg, text='新订单前缀(可选)', bg=t['BG'], fg=t['INK2'], font=(page.family, 9)).grid(row=1, column=0, sticky='w', padx=12, pady=6)
    ttk.Entry(dlg, textvariable=prefix_var).grid(row=1, column=1, sticky='ew', padx=6, pady=6)

    tk.Label(dlg, text='新副本目标文件夹', bg=t['BG'], fg=t['INK2'], font=(page.family, 9)).grid(row=2, column=0, sticky='w', padx=12, pady=6)
    ttk.Entry(dlg, textvariable=dest_var).grid(row=2, column=1, sticky='ew', padx=6, pady=6)

    def _pick_dest_parent() -> None:
        p = filedialog.askdirectory(parent=dlg, title='选择新订单副本父目录')
        if p:
            pfx = prefix_var.get().strip() or Path(master_var.get()).name
            dest_var.set(str(Path(p) / f"{pfx}-新订单副本-{datetime.now().strftime('%H%M%S')}"))

    page.button(dlg, '选择父目录…', _pick_dest_parent, variant='chip', padx=8, pady=3, size=8).grid(row=2, column=2, padx=(0, 12))
    ttk.Checkbutton(dlg, text='使用本机 SolidWorks 隔离重链总装参考路径', variable=relink_var).grid(row=3, column=0, columnspan=3, sticky='w', padx=12, pady=8)

    def _confirm() -> None:
        m_dir = master_var.get().strip()
        d_dir = dest_var.get().strip()
        pfx = prefix_var.get().strip()
        use_sw = bool(relink_var.get())
        sw_exe = page.ctx.sw_exe if use_sw else None
        if use_sw and not sw_exe:
            messagebox.showwarning('未设置 SolidWorks', '未配置 SLDWORKS.exe；将跳过装配重链（可取消勾选仅执行安全克隆）。', parent=dlg)
            return
        dlg.destroy()

        def op() -> Any:
            if use_sw and sw_exe:
                from isolated_cad_worker import call_isolated_cad_worker
                return call_isolated_cad_worker(
                    'clone_order_master',
                    master_dir=m_dir,
                    destination_dir=d_dir,
                    order_prefix=pfx,
                    sw_exe=sw_exe,
                )
            from order_master_clone import clone_order_from_master
            return clone_order_from_master(m_dir, d_dir, order_prefix=pfx, sw_exe=None)

        page.status_var.set(f'正在安全克隆母版订单至新目录 → {Path(d_dir).name}…')
        page._run_relink_step('clone_master', op)

    btns = tk.Frame(dlg, bg=t['BG'])
    btns.grid(row=4, column=0, columnspan=3, sticky='ew', padx=12, pady=(8, 12))
    page.button(btns, '开始安全克隆', _confirm, variant='primary', padx=12, pady=4).pack(side='right')
    page.button(btns, '取消', dlg.destroy, variant='chip', padx=10, pady=4).pack(side='right', padx=(0, 8))


def open_batch_rename_dialog(
    page: Any,
    *,
    source_dir: str | Path | None = None,
    out_dir: str | Path | None = None,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """打开装配树全链路批量重命名与图号统一同步弹窗（隔离新目录不断引用，源目录只读）。"""
    from tkinter import filedialog, messagebox
    import uuid
    from assembly_batch_rename import execute_assembly_batch_rename, plan_assembly_batch_rename

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('装配树全链路批量规范重命名与图号同步（隔离副本不断引用）')
    dlg.geometry('840x520')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    src_default = str(source_dir or page.order_var.get().strip() or '')
    prefix_default = Path(src_default).name[:12] if src_default else 'QL2601'
    src_var = tk.StringVar(value=src_default)
    prefix_var = tk.StringVar(value=prefix_default or 'QL2601')
    grp_var = tk.StringVar(value='01')
    skip_pur_var = tk.BooleanVar(value=True)
    pair_drw_var = tk.BooleanVar(value=True)
    status_var = tk.StringVar(value='')
    res_holder: dict[str, Any] = {'plan': {}, 'exec': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 6))
    top.columnconfigure(1, weight=1)
    tk.Label(top, text='模型目录：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).grid(row=0, column=0, sticky='w')
    ttk.Entry(top, textvariable=src_var, width=42).grid(row=0, column=1, sticky='ew', padx=(4, 6))

    def _pick_dir() -> None:
        chosen = filedialog.askdirectory(parent=dlg, title='选择含 SolidWorks 装配/零件/工程图的源目录')
        if chosen:
            src_var.set(chosen)
            _preview_plan()

    page.button(top, '选目录…', _pick_dir, variant='chip', padx=8, pady=2, size=8).grid(row=0, column=2, padx=(0, 6))
    page.button(top, '预览图号映射', lambda: _preview_plan(), variant='accent', padx=9, pady=2, size=8).grid(row=0, column=3)

    opt = tk.Frame(top, bg=t['SURFACE2'])
    opt.grid(row=1, column=0, columnspan=4, sticky='ew', pady=(6, 0))
    tk.Label(opt, text='订单前缀', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(opt, textvariable=prefix_var, width=11).pack(side='left', padx=(3, 8))
    tk.Label(opt, text='部件组号', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(opt, textvariable=grp_var, width=5).pack(side='left', padx=(3, 10))
    ttk.Checkbutton(opt, text='保留外购标准件原名', variable=skip_pur_var).pack(side='left', padx=(0, 10))
    ttk.Checkbutton(opt, text='同名 .SLDDRW 工程图自动同号配对', variable=pair_drw_var).pack(side='left')

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=8, pady=6)
    mid.grid(row=1, column=0, sticky='nsew', padx=12)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)
    cols = ('old', 'new', 'dwg', 'kind', 'reason')
    tree = ttk.Treeview(mid, columns=cols, show='headings', height=10)
    for ck, ct, cw in (
        ('old', '原文件名（保持只读）', 200),
        ('new', '规范新文件名', 230),
        ('dwg', '分配图号', 110),
        ('kind', '类别', 65),
        ('reason', '处理说明', 190),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'reason'))
    tree.grid(row=0, column=0, sticky='nsew')

    tk.Label(dlg, textvariable=status_var, bg=t['BG'], fg=t['INK'], font=(page.family, 8, 'bold'), wraplength=800, justify='left').grid(
        row=2, column=0, sticky='ew', padx=12, pady=(6, 4)
    )

    def _preview_plan() -> dict[str, Any]:
        src_txt = src_var.get().strip()
        if not src_txt or not Path(src_txt).exists():
            status_var.set('提示：请先选择包含 .SLDASM/.SLDPRT/.SLDDRW 的订单源目录。')
            return {}
        try:
            plan = plan_assembly_batch_rename(
                src_txt,
                order_prefix=prefix_var.get().strip() or 'QL2601',
                group_code=grp_var.get().strip() or '01',
                skip_purchased=bool(skip_pur_var.get()),
                pair_drawings=bool(pair_drw_var.get()),
            )
        except Exception as exc:
            messagebox.showerror('扫描重命名目录失败', str(exc), parent=dlg)
            return {}
        res_holder['plan'] = plan
        tree.delete(*tree.get_children())
        for idx, it in enumerate(plan['items']):
            tree.insert('', 'end', iid=f'rn_{idx}', values=(it['old_name'], it['new_name'], it['dwg_no'] or '-', it['kind'], it['reason']))
        status_var.set(
            f"预览完成：共 {plan['total_files']} 个文件 · 将规范改名 {plan['rename_count']} 份 · "
            f"保留外购件原名 {plan['keep_count']} 份 · 工程图同号配对 {plan['paired_drawing_count']} 份。"
        )
        return plan

    def _execute_rename() -> dict[str, Any]:
        src_txt = src_var.get().strip()
        if not src_txt or not Path(src_txt).exists():
            messagebox.showwarning('请选择源目录', '请先选择有效的源模型目录。', parent=dlg)
            return {}
        if out_dir is not None:
            dst = Path(out_dir) / f'ren_{uuid.uuid4().hex[:4]}' if Path(out_dir).exists() and any(Path(out_dir).iterdir()) else Path(out_dir)
        else:
            out_base = (
                page.ctx.resolve_output_dir('规范重命名副本')
                if hasattr(page.ctx, 'resolve_output_dir')
                else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / '规范重命名副本'
            )
            dst = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{prefix_var.get().strip() or 'rename'}-{uuid.uuid4().hex[:4]}"

        try:
            rep = execute_assembly_batch_rename(
                src_txt,
                dst,
                order_prefix=prefix_var.get().strip() or 'QL2601',
                group_code=grp_var.get().strip() or '01',
                skip_purchased=bool(skip_pur_var.get()),
                pair_drawings=bool(pair_drw_var.get()),
                sw_exe=None if offline_fixture is not None else (getattr(page.ctx, 'sw_exe', None) or None),
                offline_fixture=offline_fixture,
            )
        except Exception as exc:
            messagebox.showerror('批量重命名失败', str(exc), parent=dlg)
            return {}

        res_holder['exec'] = rep
        status_var.set(
            f"✓ 已生成隔离重命名副本（源目录 SHA256 零改动={rep['source_unchanged']} · 重连引用边 {rep['relinked_reference_edges']} 条）：{rep['out_dir']}"
        )
        return rep

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '创建规范重命名隔离副本', _execute_rename, variant='primary', padx=12, pady=4, size=8).pack(side='left')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    if src_var.get().strip() and Path(src_var.get().strip()).exists():
        _preview_plan()
        if offline_fixture is not None:
            _execute_rename()
    return res_holder['exec'] or res_holder['plan']


def open_selected_3d_preview(
    page: Any,
    *,
    file_path: str | Path | None = None,
    cache_dir: str | Path | None = None,
) -> dict[str, Any]:
    """零 SolidWorks 秒速抽取 3D 模型内嵌缩略图或解析 STEP 几何复杂度并在弹窗预览。"""
    from tkinter import filedialog, messagebox
    from PIL import Image, ImageTk
    from cad_thumbnail_preview import extract_cad_thumbnail_and_info

    target = str(file_path or ((page.current_row() or {}).get('path') or ''))
    if (not target or not Path(target).is_file()) and file_path is None:
        chosen = filedialog.askopenfilename(
            parent=page.frame,
            title='选择 3D 模型 (.SLDPRT / .SLDASM / .SLDDRW / .STEP)',
            filetypes=[('3D CAD 模型', '*.sldprt *.sldasm *.slddrw *.step *.stp'), ('所有文件', '*.*')],
        )
        if chosen:
            target = chosen
    if not target or not Path(target).is_file():
        messagebox.showinfo('请选择 3D 模型', '请先在列表中选择 .SLDPRT / .SLDASM / .STEP 文件。', parent=page.frame)
        return {}

    info = extract_cad_thumbnail_and_info(target, cache_dir=cache_dir)
    tk = page.tk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title(f"3D 缩略图与结构速览 — {Path(target).name}")
    dlg.geometry('520x390')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())

    with Image.open(info['thumbnail_png']) as im:
        im.thumbnail((480, 280))
        photo = ImageTk.PhotoImage(im)
    lbl = tk.Label(dlg, image=photo, bg=t['SURFACE2'], relief='flat')
    lbl._photo_ref = photo
    lbl.pack(padx=14, pady=(12, 8), fill='both', expand=True)

    meta = info['metadata']
    meta_txt = f"来源：{info['thumbnail_source']} · 大小：{meta.get('size_kb', 0)} KB · 源文件零改动 (SHA256 前缀 {info['source_sha256'][:12]})"
    if meta.get('heavy_geometry_warning'):
        meta_txt += f"\n⚠ 该 STEP 含 {meta['advanced_face_count']} 个曲面，装入大总装建议先做外廓简化！"
    tk.Label(dlg, text=meta_txt, bg=t['BG'], fg=t['WARN'] if meta.get('heavy_geometry_warning') else t['INK2'], font=(page.family, 8), justify='left').pack(padx=14, pady=(0, 8), anchor='w')
    page.button(dlg, '关闭', dlg.destroy, variant='chip', padx=12, pady=4, size=8).pack(pady=(0, 10))
    return info
