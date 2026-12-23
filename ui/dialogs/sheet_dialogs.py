# -*- coding: utf-8 -*-
"""钣金工艺校验弹窗（激光切割 DXF 拓扑净化、压铆/拉铆螺母螺柱底孔防错；零顶层 tkinter / COM）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def open_laser_dxf_cleaner_dialog(page: Any) -> dict[str, Any]:
    """对当前图纸执行激光切割闭合/重线/非切割层体检，并支持导出净化 DXF 副本（原图零改动）。"""
    from tkinter import filedialog, messagebox
    from dxf_laser_cleaner import audit_and_clean_laser_dxf

    src = page.source_var.get().strip()
    if not src or not Path(src).is_file():
        messagebox.showinfo('请选择图纸', '请先打开一份 DXF 图纸。', parent=page.frame)
        return {}

    tk = page.tk
    t = page.tokens
    res = audit_and_clean_laser_dxf(src, dry_run=True)

    dlg = tk.Toplevel(page.frame)
    dlg.title('激光切割 DXF 拓扑体检与安全净化副本')
    dlg.geometry('640x410')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    state_txt = '✓ 净化后拓扑全闭合，可直接下发激光切割（原图未改动）' if res['clean_passed'] else '⚠ 净化后仍存在大缺口/相交轮廓，请用 CAD 人工修补'
    tk.Label(dlg, text=state_txt, bg=t['BG'], fg=t['OK'] if res['clean_passed'] else t['WARN'], font=(page.family, 10, 'bold'), anchor='w').grid(
        row=0, column=0, sticky='ew', padx=14, pady=(12, 6)
    )

    txt = tk.Text(dlg, wrap='word', bg=t['SURFACE'], fg=t['INK'], font=(page.family, 9), relief='flat', bd=1, padx=10, pady=8)
    txt.grid(row=1, column=0, sticky='nsew', padx=14)
    before_iss = ', '.join(res['before_audit'].get('issues') or ()) or '无明显异常'
    after_iss = ', '.join(res['after_audit'].get('issues') or ()) or '✓ 闭合、零重线、零自交、轮廓层级正确'
    body = (
        f"原 DXF：{Path(src).name}\n"
        f"体检前问题：{before_iss}\n"
        f"清理非切割文字/标注/折弯虚线：{res['removed_non_cutting']} 个\n"
        f"剔除零长/碎线段 (<0.05mm)：{res['removed_tiny_segments']} 段\n"
        f"合并重叠/正反重合图元：{res['removed_duplicates']} 组\n"
        f"自动桥接微缺口 (<=0.15mm)：{res['closed_micro_gap_count']} 处\n"
        f"保留有效切割图元：{res['remaining_primitive_count']} 个 · 总切长 {res['total_cut_length_m']:g} m · 估算穿孔 {res['pierce_count']} 次\n"
        f"净化后拓扑结果：{after_iss}\n"
        '注：production_approved = False，导出路径强制与原件隔离，绝不覆盖原图。'
    )
    txt.insert('1.0', body)
    txt.configure(state='disabled')

    result_holder: dict[str, Any] = {'data': res}

    def _export_clean() -> None:
        default_dir = page.output_var.get().strip() or str(Path(src).parent)
        chosen = filedialog.asksaveasfilename(
            parent=dlg,
            title='另存激光净化 DXF 副本（禁止覆盖原图）',
            initialdir=default_dir,
            initialfile=f'{Path(src).stem}_laser_clean.dxf',
            defaultextension='.dxf',
            filetypes=[('DXF 图纸', '*.dxf')],
        )
        if not chosen:
            return
        try:
            saved_res = audit_and_clean_laser_dxf(src, chosen, dry_run=False)
            result_holder['data'] = saved_res
            page.summary_var.set(f"已导出激光净化副本：{Path(saved_res['output_path']).name}（原图零改动）")
            page._journal('laser_dxf_cleaned', source=src, output=saved_res['output_path'])
            messagebox.showinfo('净化副本已导出', f"保存位置：{saved_res['output_path']}\n去重线：{saved_res['removed_duplicates']} 组 · 补微缺口：{saved_res['closed_micro_gap_count']} 处", parent=dlg)
        except Exception as exc:
            messagebox.showerror('导出失败', str(exc), parent=dlg)

    bot = tk.Frame(dlg, bg=t['BG'], padx=14, pady=10)
    bot.grid(row=2, column=0, sticky='ew')
    page.button(bot, '导出净化激光副本 (.dxf)…', _export_clean, variant='primary', padx=12, pady=4).pack(side='left')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4).pack(side='right')
    return result_holder['data']


def open_pem_fastener_audit_dialog(
    page: Any,
    *,
    dxf_path: str | Path | None = None,
    expected_specs: list[str] | None = None,
) -> dict[str, Any]:
    """打开钣金压铆螺母 / 压铆螺柱 / 拉铆螺母底孔孔径与边距防鼓包只读核查弹窗。"""
    from tkinter import filedialog, messagebox
    from pem_fastener_audit import PEM_RIVET_SPEC_TABLE, audit_pem_fasteners_dxf, lookup_pem_spec

    src = str(dxf_path or page.source_var.get().strip())
    tk, ttk = page.tk, page.ttk
    t = page.tokens

    dlg = tk.Toplevel(page.frame)
    dlg.title('压铆螺母 / 压铆螺柱 / 拉铆螺母底孔防错与边距核查（只读）')
    dlg.geometry('740x480')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    thk_default = page.thickness_var.get().strip() if hasattr(page, 'thickness_var') else ''
    dxf_var = tk.StringVar(value=src)
    thk_var = tk.StringVar(value=thk_default)
    spec_var = tk.StringVar(value=','.join(expected_specs) if expected_specs else '')
    quick_code_var = tk.StringVar(value='S-M6')
    res_holder: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 6))
    tk.Label(top, text='DXF文件', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=dxf_var, width=26).pack(side='left', padx=(3, 4))

    def _browse() -> None:
        chosen = filedialog.askopenfilename(parent=dlg, title='选择展开 DXF', filetypes=[('DXF 图纸', '*.dxf')])
        if chosen:
            dxf_var.set(chosen)
            _run_audit()

    page.button(top, '浏览…', _browse, variant='chip', padx=6, pady=2, size=8).pack(side='left', padx=(0, 8))
    tk.Label(top, text='板厚(mm)', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=thk_var, width=5).pack(side='left', padx=(3, 8))
    tk.Label(top, text='指定核对型号(逗号分隔)', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=spec_var, width=16).pack(side='left', padx=(3, 6))
    ttk.Combobox(top, textvariable=quick_code_var, values=tuple(PEM_RIVET_SPEC_TABLE.keys()), state='readonly', width=9).pack(side='left', padx=(0, 4))

    out_box = tk.Text(dlg, wrap='word', bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 9), relief='flat', padx=10, pady=8)
    out_box.grid(row=1, column=0, sticky='nsew', padx=12)

    def _append_quick_code() -> None:
        cur = [x.strip() for x in spec_var.get().split(',') if x.strip()]
        code = quick_code_var.get().strip()
        if code and code not in cur:
            cur.append(code)
            spec_var.set(','.join(cur))
        _run_audit()

    def _run_audit() -> dict[str, Any]:
        cur_dxf = dxf_var.get().strip()
        specs = [x.strip() for x in spec_var.get().split(',') if x.strip()]
        thk_raw = thk_var.get().strip()
        thk_val = float(thk_raw) if thk_raw else None
        lines: list[str] = []
        if cur_dxf and Path(cur_dxf).is_file():
            try:
                rep = audit_pem_fasteners_dxf(cur_dxf, sheet_thickness_mm=thk_val, expected_specs=specs or None)
            except Exception as exc:
                messagebox.showerror('压铆核查失败', str(exc), parent=dlg)
                return {}
            res_holder['data'] = rep
            status_head = '✓ 底孔孔径、最小板厚与孔心距边核查通过' if rep['passed'] else f"✕ 检出 {rep['error_count']} 项底孔/板厚/边距错误！"
            lines.append(f"{status_head}（DXF：{Path(cur_dxf).name} · 圆孔 {rep['circle_count']} 个 · 原图只读未改）")
            for grp in rep['matched_groups']:
                edge_str = f"{grp['min_edge_actual_mm']:.2f}mm" if grp['min_edge_actual_mm'] is not None else '未知'
                lines.append(
                    f"  • {grp['label']} ({grp['full_code']}) ×{grp['effective_qty']}：标准底孔 Φ{grp['expected_hole_mm']:g} vs 实测 Φ{grp['actual_hole_mm']:g} "
                    f"· 最小孔心距边 {edge_str} (要求≥{grp['required_edge_mm']:g}mm)"
                )
            for f_item in rep['findings']:
                prefix = '✕' if f_item['severity'] == 'error' else '⚠'
                lines.append(f"  {prefix} {f_item['message']}")
            if rep['inferred_candidates']:
                lines.append('图面疑似压铆/拉铆特征孔提示：' + ' ； '.join(
                    f"Φ{c['hole_diameter_mm']:g}×{c['count']}处 → 可能为 {'/'.join(c['possible_specs'])}"
                    for c in rep['inferred_candidates']
                ))
            write_btn.configure(state='normal' if rep.get('bom_rows') else 'disabled')
        else:
            sp = lookup_pem_spec(quick_code_var.get().strip() or 'S-M6')
            res_holder['data'] = {'spec_lookup': sp, 'production_approved': False}
            lines.append(f"【速查标准表】{sp['label']} ({sp['code']})：")
            lines.append(f"  • 激光标准底孔：Φ{sp['mounting_hole_mm']:g} (+{sp['tol_plus_mm']:.2f}/-0.00) mm —— 严禁画成螺纹底孔或普通通孔！")
            lines.append(f"  • 允许最小板厚：≥ {sp['min_sheet_mm']:g} mm · 最小孔心距边：≥ {sp['min_edge_center_mm']:g} mm（防压铆涨边鼓包）")
            lines.append('提示：先在钣金页打开 DXF 或点击上方「浏览…」即可自动扫描全图圆孔与文字标注。')
            write_btn.configure(state='disabled')
        lines.append('注：production_approved = False。')
        out_box.configure(state='normal')
        out_box.delete('1.0', 'end')
        out_box.insert('1.0', '\n'.join(lines))
        out_box.configure(state='disabled')
        return res_holder['data']

    def _write_bom() -> None:
        rep = res_holder.get('data') or {}
        if rep.get('bom_rows') and hasattr(page.ctx, 'navigate'):
            page.ctx.navigate('delivery', {'append_bom_rows': rep['bom_rows']})
            dlg.destroy()

    page.button(top, '+加入核对', _append_quick_code, variant='chip', padx=6, pady=2, size=8).pack(side='left')
    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=2, column=0, sticky='ew')
    page.button(bot, '执行底孔与边距核查', _run_audit, variant='primary', padx=12, pady=4, size=8).pack(side='left')
    write_btn = page.button(bot, '写入压铆件到交付 BOM →', _write_bom, variant='accent', padx=12, pady=4, size=8)
    write_btn.configure(state='disabled')
    write_btn.pack(side='left', padx=(8, 0))
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _run_audit()
    return res_holder['data']


def open_sheet_pre_generate_dialog(page: Any, *, selected_cands: list[dict[str, Any]] | None = None) -> str:
    """One-stop pre-generation engineering confirmation sheet.

    Returns:
        - ``'confirm'``: operator confirmed (and any valid pending length drafts were confirmed)
        - ``'review_frames'``: operator wants to inspect excluded suspected text frames first
        - ``'cancel'``: aborted, keep all form state intact
    """
    import math
    import tkinter as tk
    from tkinter import ttk
    from ui.apple_ui import attach_glass_bg, is_dark_hex, run_modal_wait
    from ui.pill_button import PillButton

    tokens = page.tokens
    dark_mode = is_dark_hex(tokens['BG'])
    real_cands = list(
        selected_cands
        if selected_cands is not None
        else [c for c in page._candidates if not page._is_text_frame(c) and str(c['label']) in page.checked_labels]
    )
    excluded_frames = [c for c in page._candidates if page._is_text_frame(c)]

    pending_drafts: list[tuple[int, float]] = []
    for c in real_cands:
        prof = int(c['profile'])
        if prof in page.length_drafts and prof not in page.confirmed_lengths:
            try:
                val = float(page.length_drafts[prof])
                if math.isfinite(val) and val > 0:
                    pending_drafts.append((prof, val))
            except (TypeError, ValueError):
                pass

    dlg = tk.Toplevel(page.frame)
    dlg.title('生成前工艺核对确认单')
    dlg.configure(bg=tokens['BG'])
    dlg.resizable(True, True)

    wrap = tk.Frame(dlg, bg=tokens['BG'], padx=16, pady=12)
    wrap.pack(fill='both', expand=True)
    wrap.columnconfigure(0, weight=1)
    wrap.rowconfigure(2, weight=1)

    header = tk.Frame(wrap, bg=tokens['BG'])
    header.grid(row=0, column=0, sticky='ew', pady=(0, 8))
    tk.Label(
        header,
        text=f'即将生成 {len(real_cands)} 件 3D 钣金模型',
        bg=tokens['BG'],
        fg=tokens['INK'],
        font=(page.family, 13, 'bold'),
        anchor='w',
    ).pack(side='left')
    tk.Label(
        header,
        text='原 DXF 保持只读，结果写入新目录',
        bg=tokens['BG'],
        fg=tokens['INK3'],
        font=(page.family, 9),
    ).pack(side='right')

    banner_slot = tk.Frame(wrap, bg=tokens['BG'])
    banner_slot.grid(row=1, column=0, sticky='ew', pady=(0, 8))

    outcome = {'action': 'cancel'}

    def _review_frames() -> None:
        outcome['action'] = 'review_frames'
        dlg.destroy()

    if excluded_frames:
        f_box = tk.Frame(
            banner_slot,
            bg=tokens['WARN_SOFT'],
            highlightbackground=tokens['WARN_BORDER'],
            highlightthickness=1,
            padx=10,
            pady=7,
        )
        f_box.pack(fill='x', pady=(0, 5))
        sample_names = '、'.join(str(c.get('part_no') or f"#{c['profile']}") for c in excluded_frames[:4])
        extra_txt = f' 等 {len(excluded_frames)} 项' if len(excluded_frames) > 4 else ''
        tk.Label(
            f_box,
            text=f'⚠ 另有 {len(excluded_frames)} 个轮廓被判为疑似文字框未纳入：{sample_names}{extra_txt}（若其中含大侧板，请先返回核对）',
            bg=tokens['WARN_SOFT'],
            fg=tokens['WARN'],
            font=(page.family, 9, 'bold'),
            wraplength=540,
            justify='left',
            anchor='w',
        ).pack(side='left', fill='x', expand=True)
        rev_btn = PillButton(
            f_box,
            text='返回逐个核对图框',
            command=_review_frames,
            bg=tokens['SURFACE'],
            fg=tokens['WARN'],
            activebackground=tokens['SURFACE2'],
            activeforeground=tokens['WARN'],
            relief='flat',
            bd=0,
            highlightthickness=0,
            highlightbackground=tokens['WARN_BORDER'],
            padx=10,
            pady=3,
            cursor='hand2',
            font=(page.family, 8, 'bold'),
            theme_getter=lambda k, _t=tokens: _t[k],
        )
        rev_btn._sw_glass_style = 'clear'
        rev_btn.pack(side='right', padx=(8, 0))

    if pending_drafts:
        d_box = tk.Frame(
            banner_slot,
            bg=tokens['ACCENT_SOFT'],
            highlightbackground=tokens['ACCENT'],
            highlightthickness=1,
            padx=10,
            pady=5,
        )
        d_box.pack(fill='x')
        tk.Label(
            d_box,
            text=f'检测到 {len(pending_drafts)} 件已填目标长度但尚未点击确认；点击下方确认生成将一并锁定这些目标长度。',
            bg=tokens['ACCENT_SOFT'],
            fg=tokens['ACCENT'],
            font=(page.family, 8, 'bold'),
            anchor='w',
        ).pack(fill='x')

    table_card = tk.Frame(wrap, bg=tokens['BG'], padx=10, pady=8, highlightthickness=0, bd=0)
    table_card.grid(row=2, column=0, sticky='nsew')
    table_card.columnconfigure(0, weight=1)
    table_card.rowconfigure(0, weight=1)
    attach_glass_bg(
        table_card,
        radius=12,
        fill_getter=lambda: tokens['SURFACE'],
        border_getter=lambda: tokens['LINE'],
        parent_bg_getter=lambda: tokens['BG'],
        dark_getter=lambda: dark_mode,
        shadow=True,
        top_highlight=True,
        shadow_pad=3,
    )

    cols = ('part_no', 'size', 'thickness', 'bend', 'qty')
    tree = ttk.Treeview(table_card, columns=cols, show='headings', height=min(10, max(4, len(real_cands))), selectmode='none')
    for key, heading, width in (
        ('part_no', '编号', 74),
        ('size', '目标尺寸 / 改长', 148),
        ('thickness', '生效板厚与来源', 150),
        ('bend', '折弯与扣除规则', 210),
        ('qty', '件数', 56),
    ):
        tree.heading(key, text=heading, anchor='w')
        tree.column(key, width=width, anchor='w', stretch=(key == 'bend'))
    tree.grid(row=0, column=0, sticky='nsew')
    sb = ttk.Scrollbar(table_card, orient='vertical', command=tree.yview)
    sb.grid(row=0, column=1, sticky='ns')
    tree.configure(yscrollcommand=sb.set)
    tree.tag_configure('stripe', background=tokens.get('STRIPE', tokens['SURFACE2']))
    tree.tag_configure('warn', foreground=tokens['WARN'])

    for idx, c in enumerate(real_cands):
        prof = int(c['profile'])
        pno = str(c.get('part_no') or f'#{prof}')
        sz = str(c.get('size_hint') or '')
        if prof in page.length_drafts:
            try:
                sz = f'{float(page.length_drafts[prof]):g} mm (改长)'
            except (TypeError, ValueError):
                pass
        thk_str = page._thickness_display_for(c)
        b_cnt = len(c.get('bend_indices') or ()) or int(c.get('candidate_bend_count', 0) or 0)
        b_st = page._inspect_part_bend_status(c)
        if b_cnt <= 0:
            b_txt = '平板件（无折弯）'
        else:
            b_txt = f'{b_cnt} 道 · {b_st.get("short") or b_st.get("status", "")}'
        tags = []
        if b_st.get('status') in {'missing_rule', 'unconfirmed_rule', 'ambiguous_rules', 'no_thickness'}:
            tags.append('warn')
        if idx % 2 == 1:
            tags.append('stripe')
        tree.insert('', 'end', values=(pno, sz, thk_str, b_txt, str(c.get('quantity', 1))), tags=tuple(tags))

    out_row = tk.Frame(wrap, bg=tokens['BG'])
    out_row.grid(row=3, column=0, sticky='ew', pady=(8, 4))
    tk.Label(
        out_row,
        text='输出目录：' + str(page.output_var.get().strip() or '（未指定）'),
        bg=tokens['BG'],
        fg=tokens['INK2'],
        font=(page.family, 8),
        anchor='w',
        wraplength=680,
        justify='left',
    ).pack(fill='x')

    def _confirm() -> None:
        if pending_drafts:
            page._push_sheet_undo_snapshot()
            for prof, val in pending_drafts:
                page.confirmed_lengths.add(prof)
                page.last_confirmed_length[prof] = f'{val:g}'
                if prof in page._iid_by_profile:
                    page.tree.set(page._iid_by_profile[prof], 'size', f'{val:g} mm · 已确认')
            page._update_changed_count()
        page.confirmed_var.set(True)
        outcome['action'] = 'confirm'
        dlg.destroy()

    def _cancel() -> None:
        outcome['action'] = 'cancel'
        dlg.destroy()

    btn_row = tk.Frame(wrap, bg=tokens['BG'])
    btn_row.grid(row=4, column=0, sticky='ew', pady=(6, 0))

    cancel_btn = PillButton(
        btn_row,
        text='取消',
        command=_cancel,
        bg=tokens['SURFACE2'],
        fg=tokens['INK2'],
        activebackground=tokens['SURFACE3'],
        activeforeground=tokens['INK'],
        relief='flat',
        bd=0,
        highlightthickness=0,
        highlightbackground=tokens['LINE_STRONG'],
        padx=14,
        pady=5,
        cursor='hand2',
        font=(page.family, 9),
        theme_getter=lambda k, _t=tokens: _t[k],
    )
    cancel_btn._sw_glass_style = 'clear'
    cancel_btn.pack(side='left')

    confirm_btn = PillButton(
        btn_row,
        text=f'确认无误，立即生成 {len(real_cands)} 件 3D 模型 (Enter)',
        command=_confirm,
        bg=tokens['BTN_BG'],
        fg=tokens['BTN_INK'],
        activebackground=tokens['BTN_HOVER'],
        activeforeground=tokens['BTN_INK'],
        relief='flat',
        bd=0,
        highlightthickness=0,
        highlightbackground=tokens['BTN_BG'],
        padx=18,
        pady=6,
        cursor='hand2',
        font=(page.family, 9, 'bold'),
        theme_getter=lambda k, _t=tokens: _t[k],
    )
    confirm_btn._sw_glass_style = 'primary'
    confirm_btn.pack(side='right')

    dlg.protocol('WM_DELETE_WINDOW', _cancel)
    dlg.bind('<Escape>', lambda _e: _cancel())
    dlg.bind('<Return>', lambda _e: _confirm())

    dlg.update_idletasks()
    dw = max(680, min(860, int(dlg.winfo_reqwidth()) + 28))
    dh = max(320, min(600, int(dlg.winfo_reqheight()) + 20))
    dlg.geometry(f'{dw}x{dh}')
    dlg.minsize(640, 300)

    run_modal_wait(
        dlg,
        page.frame,
        focus_widget=confirm_btn,
        theme_name='dark' if dark_mode else 'light',
        palette=tokens,
    )
    return str(outcome['action'])
