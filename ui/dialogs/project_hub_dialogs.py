# -*- coding: utf-8 -*-
"""订单项目总档案持久化保存与跨重启一键恢复弹窗（零顶层 tkinter / COM）。"""

from __future__ import annotations

from typing import Any


def open_order_project_hub_dialog(workbench: Any, *, projects_dir: Any = None) -> dict[str, Any]:
    """打开「订单项目总档案」持久化保存与一键恢复弹窗。"""
    from tkinter import messagebox
    from order_project_hub import delete_order_project, list_order_projects, save_order_project
    from ui.workbench_context import get_palette

    tk, ttk = workbench.tk, workbench.ttk
    t = get_palette(getattr(workbench, 'theme', 'light'))

    dlg = tk.Toplevel(workbench.root)
    dlg.title('订单项目总档案（跨重启持久化保存 · 随时续做）')
    dlg.geometry('800x470')
    dlg.configure(bg=t['BG'])
    dlg.transient(workbench.root)
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    snap = workbench.capture_active_order_snapshot()
    oid_var = tk.StringVar(value=snap['order_id'])
    notes_var = tk.StringVar(value='')
    res_holder: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
    tk.Label(top, text='当前订单号', bg=t['SURFACE2'], fg=t['INK2'], font=(workbench.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=oid_var, width=20).pack(side='left', padx=(3, 8))
    tk.Label(top, text='进度备注', bg=t['SURFACE2'], fg=t['INK2'], font=(workbench.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=notes_var, width=28).pack(side='left', padx=(3, 8))

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=8, pady=6)
    mid.grid(row=1, column=0, sticky='nsew', padx=12)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)
    tree = ttk.Treeview(mid, columns=('order', 'rev', 'pack', 'bom', 'models', 'updated'), show='headings', height=9)
    for ck, ct, cw in (
        ('order', '订单号', 150),
        ('rev', '版次', 60),
        ('pack', '机型模板包', 150),
        ('bom', 'BOM行数', 75),
        ('models', '模型数', 70),
        ('updated', '最近保存时间', 150),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'order'))
    tree.grid(row=0, column=0, sticky='nsew')

    def _refresh() -> dict[str, Any]:
        rep = list_order_projects(projects_dir=projects_dir)
        res_holder['data'] = rep
        tree.delete(*tree.get_children())
        for p in rep['projects']:
            tree.insert('', 'end', iid=p['order_id'], values=(p['order_id'], p['revision'], p['machine_pack'] or '-', p['bom_count'], p['model_count'], p['updated_at']))
        return rep

    def _save_cur() -> None:
        try:
            cur_snap = workbench.capture_active_order_snapshot()
            cur_snap['notes'] = notes_var.get().strip()
            saved = save_order_project(oid_var.get().strip(), cur_snap, projects_dir=projects_dir)
            res_holder['saved'] = saved
            _refresh()
        except Exception as exc:
            messagebox.showerror('保存订单档案失败', str(exc), parent=dlg)

    def _restore_sel() -> None:
        sel = tree.selection()
        target_id = sel[0] if sel else oid_var.get().strip()
        if not target_id:
            return
        try:
            res_holder['restored'] = workbench.restore_order_project(target_id, projects_dir=projects_dir)
            dlg.destroy()
        except Exception as exc:
            messagebox.showerror('恢复订单档案失败', str(exc), parent=dlg)

    def _del_sel() -> None:
        sel = tree.selection()
        if sel:
            delete_order_project(sel[0], projects_dir=projects_dir)
            _refresh()

    tk.Button(top, text='保存当前订单进度', command=_save_cur, bg=t['BTN_BG'], fg=t['BTN_INK'], relief='flat', padx=10, pady=3, font=(workbench.family, 8, 'bold')).pack(side='left')
    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=2, column=0, sticky='ew')
    tk.Button(bot, text='一键恢复选中订单续做', command=_restore_sel, bg=t['BTN_BG'], fg=t['BTN_INK'], relief='flat', padx=12, pady=4, font=(workbench.family, 9)).pack(side='left')
    tk.Button(bot, text='删除档案索引', command=_del_sel, bg=t['SURFACE2'], fg=t['INK2'], relief='flat', padx=10, pady=4, font=(workbench.family, 8)).pack(side='left', padx=(8, 0))
    tk.Button(bot, text='关闭', command=dlg.destroy, bg=t['SURFACE2'], fg=t['INK2'], relief='flat', padx=12, pady=4, font=(workbench.family, 8)).pack(side='right')

    _refresh()
    return res_holder['data']
