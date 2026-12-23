# -*- coding: utf-8 -*-
"""交付放行、外协输出与质量检验弹窗（复核签认、红绿灯门禁、批量激光净化、机加 STEP、FAI 气泡图、BOM 序 PDF、客户脱敏外廓；零顶层 tkinter / COM）。"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from typing import Any


def open_release_signoff_dialog(page: Any) -> None:
    """打开工程师人工复核签认与 SHA-256 文件封存弹窗。"""
    from tkinter import messagebox
    from outsourcing_dispatch_sheet import record_engineering_release_signoff

    pkg_dir = page._last_package_dir or page.shop_source_var.get().strip()
    if not pkg_dir or not Path(pkg_dir).is_dir():
        messagebox.showwarning('无交付目录', '请先生成或指定车间交付包目录。', parent=page.frame)
        return

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('工程师人工复核签认与文件封存（审计留痕）')
    dlg.geometry('520x310')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(1, weight=1)

    reviewer_var = tk.StringVar()
    notes_var = tk.StringVar()
    checks = {
        'geometry_checked': tk.BooleanVar(value=False),
        'bend_rules_checked': tk.BooleanVar(value=False),
        'bom_checked': tk.BooleanVar(value=False),
        'drawings_checked': tk.BooleanVar(value=False),
    }

    tk.Label(dlg, text='签认目录', bg=t['BG'], fg=t['INK2'], font=(page.family, 9)).grid(row=0, column=0, sticky='w', padx=12, pady=(12, 4))
    tk.Label(dlg, text=pkg_dir, bg=t['BG'], fg=t['INK'], font=(page.family, 8), anchor='w').grid(row=0, column=1, sticky='ew', padx=6, pady=(12, 4))
    tk.Label(dlg, text='签认工程师姓名', bg=t['BG'], fg=t['INK2'], font=(page.family, 9)).grid(row=1, column=0, sticky='w', padx=12, pady=4)
    ttk.Entry(dlg, textvariable=reviewer_var).grid(row=1, column=1, sticky='ew', padx=(6, 12), pady=4)

    chk_labels = (
        ('geometry_checked', '已人工核对三维尺寸、孔位干涉与公差链'),
        ('bend_rules_checked', '已人工核对本厂折弯扣除与最小折边/V槽要求'),
        ('bom_checked', '已人工核对总 BOM、型材定尺与外购件规格数量'),
        ('drawings_checked', '已人工核对五张套图、激光 DXF 与发包明细无压线错漏'),
    )
    for idx, (ckey, clbl) in enumerate(chk_labels, start=2):
        ttk.Checkbutton(dlg, text=clbl, variable=checks[ckey]).grid(row=idx, column=0, columnspan=2, sticky='w', padx=12, pady=2)

    tk.Label(dlg, text='签认备注(可选)', bg=t['BG'], fg=t['INK2'], font=(page.family, 9)).grid(row=6, column=0, sticky='w', padx=12, pady=4)
    ttk.Entry(dlg, textvariable=notes_var).grid(row=6, column=1, sticky='ew', padx=(6, 12), pady=4)

    def _submit() -> None:
        try:
            rec = record_engineering_release_signoff(
                pkg_dir,
                reviewer_name=reviewer_var.get(),
                checklist_confirmed={k: bool(v.get()) for k, v in checks.items()},
                notes=notes_var.get(),
            )
        except Exception as exc:
            messagebox.showerror('无法生成签认回执', str(exc), parent=dlg)
            return
        if hasattr(page, 'release_guard_var'):
            page.release_guard_var.set(
                f"已记录工程师签认：{rec['reviewer_name']} @ {rec['signed_at_local']} · 已封存 {rec['file_count']} 份文件 SHA256（{rec['signoff_path']}）"
            )
        page.shop_status_var.set(f"已完成工程签认封存：{rec['reviewer_name']}（{rec['file_count']} 份文件）")
        dlg.destroy()

    bot = tk.Frame(dlg, bg=t['BG'])
    bot.grid(row=7, column=0, columnspan=2, sticky='ew', padx=12, pady=(10, 12))
    page.button(bot, '确认签认并封存哈希', _submit, variant='primary', padx=12, pady=4).pack(side='right')
    page.button(bot, '取消', dlg.destroy, variant='chip', padx=10, pady=4).pack(side='right', padx=(0, 8))


def open_pre_release_gate_dialog(page: Any, *, settings_file: str | Path | None = None) -> Any:
    """展示一页式红绿灯放行总检面板 + 机型联动历史踩坑防呆清单，并支持跳转补检与追加本厂防呆项。"""
    from tkinter import messagebox
    from shop_lesson_kb import add_custom_shop_lesson, get_lessons_for_machine

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    gate_rep = page.collect_pre_release_gate_status()
    if settings_file is not None:
        pack_hint = page.machine_pack_var.get().strip() if hasattr(page, 'machine_pack_var') else None
        gate_rep['machine_lessons'] = get_lessons_for_machine(pack_hint, settings_file=settings_file)

    dlg = tk.Toplevel(page.frame)
    dlg.title('放行前一页红绿灯总检面板 & 机型历史踩坑防呆核对（待人工放行）')
    dlg.geometry('830x600')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(2, weight=1)

    head = tk.Frame(dlg, bg=t['SURFACE'], padx=14, pady=10)
    head.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 6))
    col_top = t['DANGER'] if gate_rep['overall_status'] == 'blocked' else (t['OK'] if gate_rep['overall_status'] == 'ready_for_human_signoff' else t['WARN'])
    tk.Label(head, text=gate_rep['headline'], bg=t['SURFACE'], fg=col_top, font=(page.family, 10, 'bold'), anchor='w').pack(fill='x')
    tk.Label(head, text='注：所有自动检查均不能替代工程师最终签名放行 (production_approved = False)。', bg=t['SURFACE'], fg=t['INK3'], font=(page.family, 8), anchor='w').pack(fill='x', pady=(2, 0))

    body = tk.Frame(dlg, bg=t['BG'], padx=12)
    body.grid(row=1, column=0, sticky='ew')
    body.columnconfigure(0, weight=1)

    tone_map = {
        'green': ('● 绿灯通过', t['OK'], t['OK_SOFT']),
        'yellow': ('▲ 黄灯提醒', t['WARN'], t['WARN_SOFT']),
        'red': ('✕ 红灯阻断', t['DANGER'], t['DANGER_SOFT']),
        'unchecked': ('○ 尚未检验', t['INK3'], t['SURFACE2']),
    }

    def _jump_to(target_page: str) -> None:
        dlg.destroy()
        if hasattr(page.ctx, 'navigate'):
            page.ctx.navigate(target_page)

    for idx, g in enumerate(gate_rep['gates']):
        badge_txt, fg_c, bg_c = tone_map.get(g['status'], tone_map['unchecked'])
        row_f = tk.Frame(body, bg=t['SURFACE'], highlightbackground=t['LINE'], highlightthickness=1, padx=10, pady=6)
        row_f.grid(row=idx, column=0, sticky='ew', pady=2)
        row_f.columnconfigure(1, weight=1)
        tk.Label(row_f, text=badge_txt, bg=bg_c, fg=fg_c, font=(page.family, 8, 'bold'), padx=8, pady=2, width=11).grid(row=0, column=0, padx=(0, 10))
        txt_col = tk.Frame(row_f, bg=t['SURFACE'])
        txt_col.grid(row=0, column=1, sticky='ew')
        tk.Label(txt_col, text=g['title'], bg=t['SURFACE'], fg=t['INK'], font=(page.family, 9, 'bold'), anchor='w').pack(fill='x')
        tk.Label(txt_col, text=g['summary'], bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8), anchor='w').pack(fill='x')
        page.button(row_f, g['action_label'], lambda tp=g['target_page']: _jump_to(tp), variant='chip', padx=8, pady=2, size=8).grid(row=0, column=2, padx=(8, 0))

    kb_card = tk.Frame(dlg, bg=t['SURFACE2'], highlightbackground=t['LINE'], highlightthickness=1, padx=10, pady=8)
    kb_card.grid(row=2, column=0, sticky='nsew', padx=12, pady=(6, 0))
    kb_card.columnconfigure(0, weight=1)
    kb_card.rowconfigure(1, weight=1)

    ml_info = gate_rep.get('machine_lessons') or {'pack_key': 'general', 'lessons': []}
    kb_title_var = tk.StringVar(value='')
    tk.Label(kb_card, textvariable=kb_title_var, bg=t['SURFACE2'], fg=t['INK'], font=(page.family, 9, 'bold'), anchor='w').grid(row=0, column=0, sticky='ew')

    kb_box = tk.Text(kb_card, height=5, wrap='word', bg=t['SURFACE'], fg=t['INK'], font=(page.family, 8), relief='flat', padx=8, pady=5)
    kb_box.grid(row=1, column=0, sticky='nsew', pady=(4, 4))

    add_bar = tk.Frame(kb_card, bg=t['SURFACE2'])
    add_bar.grid(row=2, column=0, sticky='ew')
    new_title_var = tk.StringVar(value='')
    new_detail_var = tk.StringVar(value='')
    tk.Label(add_bar, text='追加本厂踩坑：标题', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(add_bar, textvariable=new_title_var, width=18).pack(side='left', padx=(3, 6))
    tk.Label(add_bar, text='防呆要点', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(add_bar, textvariable=new_detail_var, width=34).pack(side='left', padx=(3, 6))

    def _render_lessons(ml: dict[str, Any]) -> None:
        kb_title_var.set(f"📌 当前机型防呆核对清单（{ml.get('pack_key', 'general')} · 共 {len(ml.get('lessons') or ())} 条：内置 + 本厂沉淀）")
        kb_box.configure(state='normal')
        kb_box.delete('1.0', 'end')
        lines = []
        for item in ml.get('lessons') or ():
            tag = '[本厂踩坑]' if not item.get('builtin', True) else '[必检防呆]'
            lines.append(f"☐ {tag} {item['title']} —— {item['detail']}")
        kb_box.insert('1.0', '\n'.join(lines))
        kb_box.configure(state='disabled')

    def _add_lesson() -> None:
        try:
            pack_k = ml_info.get('pack_key') or 'general'
            add_custom_shop_lesson(
                pack_k,
                new_title_var.get(),
                new_detail_var.get(),
                settings_file=settings_file,
            )
            refreshed = get_lessons_for_machine(pack_k, settings_file=settings_file)
            gate_rep['machine_lessons'] = refreshed
            new_title_var.set('')
            new_detail_var.set('')
            _render_lessons(refreshed)
        except Exception as exc:
            messagebox.showerror('无法保存防呆条目', str(exc), parent=dlg)

    page.button(add_bar, '+ 记入知识库', _add_lesson, variant='accent', padx=8, pady=2, size=8).pack(side='left')
    _render_lessons(ml_info)

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=12, pady=4).pack(side='right')
    dlg._gate_report = gate_rep
    return dlg


def open_batch_laser_clean_dialog(
    page: Any,
    *,
    source_dir: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """批量清理目录下激光 DXF 的重复线/碎线/非切割标注并输出全新净化目录。"""
    from tkinter import filedialog, messagebox
    import uuid
    from dxf_laser_cleaner import batch_clean_laser_dxf_dir

    src = str(source_dir or page.shop_source_var.get().strip() or page.draw_out_var.get().strip())
    if not src or not Path(src).is_dir():
        src = filedialog.askdirectory(parent=page.frame, title='选择待净化的激光 DXF 目录')
        if not src:
            return {}
    if out_dir is None:
        out_base = (
            page.ctx.resolve_output_dir('激光DXF净化')
            if hasattr(page.ctx, 'resolve_output_dir')
            else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / '激光DXF净化'
        )
        dst = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{Path(src).name[:24]}-{uuid.uuid4().hex[:4]}"
    else:
        dst = Path(out_dir)

    try:
        rep = batch_clean_laser_dxf_dir(src, dst)
    except Exception as exc:
        messagebox.showerror('批量净化失败', str(exc), parent=page.frame)
        return {}

    page.shop_status_var.set(
        f"批量 DXF 净化完成：共 {rep['total_files']} 份 · 全闭合通过 {rep['passed_count']} 份 · "
        f"累计去重线 {rep['total_duplicates_removed']} 组 / 补微缺口 {rep['total_gaps_closed']} 处（原件零改动）"
    )
    page._journal('batch_laser_dxf_cleaned', total=rep['total_files'], passed=rep['passed_count'], out_dir=str(dst))
    return rep


def open_batch_step_export_dialog(
    page: Any,
    *,
    offline_fixture: dict[str, Any] | str | Path | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """打开外协机加件 3D 数模 (.STEP) 按『图号_名称_材质_数量』只读批量导出弹窗。"""
    from tkinter import filedialog, messagebox
    import uuid
    from batch_step_export import export_machined_steps

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('外协机加工件 3D 数模 (.STEP) 规范命名只读批量导出')
    dlg.geometry('760x470')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(2, weight=1)

    default_src = ';'.join(str(p) for p in getattr(page, 'target_models', ()))
    src_var = tk.StringVar(value=default_src)
    skip_pur_var = tk.BooleanVar(value=True)
    skip_sm_var = tk.BooleanVar(value=False)
    sets_var = tk.StringVar(value=page.sets_qty_var.get().strip() or '1')
    res_holder: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
    tk.Label(top, text='总装/零件源：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=src_var, width=42).pack(side='left', padx=(3, 6))

    def _pick_models() -> None:
        chosen = filedialog.askopenfilenames(
            parent=dlg,
            title='选择 SolidWorks 总装或机加零件（严格只读不改原件）',
            filetypes=[('SolidWorks 模型', '*.sldasm *.sldprt'), ('所有文件', '*.*')],
        )
        if chosen:
            src_var.set(';'.join(chosen))

    page.button(top, '选模型…', _pick_models, variant='chip', padx=7, pady=2, size=8).pack(side='left', padx=(0, 8))
    tk.Label(top, text='台套数', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=sets_var, width=5).pack(side='left', padx=(3, 4))

    opt = tk.Frame(dlg, bg=t['SURFACE'], padx=12, pady=6)
    opt.grid(row=1, column=0, sticky='ew', padx=12, pady=(0, 4))
    ttk.Checkbutton(opt, text='自动过滤紧固件与标准外购件（螺栓/轴承/气缸/电机/脚杯等）', variable=skip_pur_var).pack(side='left', padx=(0, 14))
    ttk.Checkbutton(opt, text='同时跳过钣金件（仅导 CNC/车铣机加工实体件）', variable=skip_sm_var).pack(side='left')

    out_box = tk.Text(dlg, wrap='word', bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 9), relief='flat', padx=10, pady=8)
    out_box.grid(row=2, column=0, sticky='nsew', padx=12)
    out_box.insert(
        '1.0',
        '说明：导出格式为 {图号_}{零件名}_{材质}_x{总数量}.step，输出到全新独立目录，并强制校验源模型 SHA256 零改动。',
    )

    export_btn_holder: list[Any] = []

    def _apply_step_result(rep: dict[str, Any]) -> dict[str, Any]:
        res_holder['data'] = rep
        lines = [
            f"✓ 导出完成（原模型 SHA256 校验未改动 = {rep['source_unchanged']}）：输出目录 {rep['out_dir']}",
            f"已导出机加件：{rep['exported_count']} 种 · 自动跳过标准件/外购件：{rep['skipped_count']} 种 · 失败：{rep['failed_count']} 种",
        ]
        for it in rep['exported_items']:
            lines.append(f"  • {it['step_filename']}  ({it['size_bytes']} B)")
        for sk in rep['skipped_items'][:8]:
            lines.append(f"  - 跳过 {sk['name']}：{sk['reason']}")
        lines.append('注：production_approved = False，下发 CNC 外协前请抽检关键螺纹与公差图纸。')
        out_box.delete('1.0', 'end')
        out_box.insert('1.0', '\n'.join(lines))
        page.shop_status_var.set(f"已导出机加 STEP 数模 {rep['exported_count']} 份（跳过外购件 {rep['skipped_count']} 种）：{rep['out_dir']}")
        return rep

    def _run_export() -> dict[str, Any]:
        sets_i = max(1, int(sets_var.get().strip() or '1'))
        if out_dir is not None:
            dst = Path(out_dir) / f'step_{uuid.uuid4().hex[:4]}' if Path(out_dir).exists() and any(Path(out_dir).iterdir()) else Path(out_dir)
        else:
            out_base = (
                page.ctx.resolve_output_dir('外协机加STEP数模')
                if hasattr(page.ctx, 'resolve_output_dir')
                else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / '外协机加STEP数模'
            )
            dst = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_机加STEP-{uuid.uuid4().hex[:4]}"

        if offline_fixture is not None:
            rep = export_machined_steps(
                None,
                dst,
                sets_qty=sets_i,
                skip_purchased=bool(skip_pur_var.get()),
                skip_sheet_metal=bool(skip_sm_var.get()),
                offline_fixture=offline_fixture,
            )
            return _apply_step_result(rep)

        srcs = [s.strip() for s in src_var.get().split(';') if s.strip()]
        if not srcs:
            messagebox.showwarning('请选择模型', '请先选择待导出的 .SLDASM 总装或 .SLDPRT 零件。', parent=dlg)
            return {}
        sw_exe = getattr(page.ctx, 'sw_exe', '')
        if not sw_exe:
            messagebox.showwarning('未配置 SolidWorks', '请先配置 SLDWORKS.exe 路径后再执行实机 STEP 导出。', parent=dlg)
            return {}
        if not page._try_acquire_cad_lock('批量只读导出机加 STEP'):
            return {}

        for b in export_btn_holder:
            try:
                b.configure(state='disabled')
            except Exception:
                pass
        out_box.delete('1.0', 'end')
        out_box.insert('1.0', '正在后台通过独立 SolidWorks 进程只读导出机加 STEP 数模，界面可正常响应…')
        q: Queue[tuple[Any, Exception | None]] = Queue()
        call_kw = {
            'sources': srcs,
            'out_dir': str(dst),
            'sw_exe': sw_exe,
            'sets_qty': sets_i,
            'skip_purchased': bool(skip_pur_var.get()),
            'skip_sheet_metal': bool(skip_sm_var.get()),
        }

        def _worker() -> None:
            try:
                from full_delivery_pipeline import run_isolated_sw_call

                q.put((run_isolated_sw_call('batch_step_export', 'export_machined_steps', call_kw), None))
            except Exception as exc:
                q.put((None, exc))

        def _poll() -> None:
            try:
                rep, err = q.get_nowait()
            except Empty:
                if dlg.winfo_exists():
                    dlg.after(90, _poll)
                elif page.frame.winfo_exists():
                    page.frame.after(120, _poll)
                else:
                    page._release_cad_lock()
                return
            try:
                page._release_cad_lock()
            finally:
                for b in export_btn_holder:
                    try:
                        if b.winfo_exists():
                            b.configure(state='normal')
                    except Exception:
                        pass
            if not dlg.winfo_exists():
                return
            if err is not None:
                out_box.delete('1.0', 'end')
                out_box.insert('1.0', f'STEP 批量导出失败：{err}')
                messagebox.showerror('STEP 批量导出失败', str(err), parent=dlg)
                return
            _apply_step_result(rep)

        Thread(target=_worker, daemon=True, name='delivery-step-export').start()
        dlg.after(80, _poll)
        return {}

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')
    exp_btn = page.button(bot, '开始只读导出 STEP', _run_export, variant='primary', padx=12, pady=4, size=8)
    exp_btn.pack(side='left')
    export_btn_holder.append(exp_btn)
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    if offline_fixture is not None:
        _run_export()
    return res_holder['data']


def open_fai_balloon_dialog(
    page: Any,
    *,
    dxf_path: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """打开工程图关键尺寸自动打气泡号 & FAI 首件检验表生成弹窗。"""
    from tkinter import filedialog, messagebox
    import uuid
    from drawing_fai_balloon import generate_drawing_fai_package

    src = str(dxf_path or (page._resolve_active_dxf_for_audit() or ''))
    if not src or not Path(src).is_file():
        src = filedialog.askopenfilename(parent=page.frame, title='选择待生成 FAI 首检单的工程图 DXF', filetypes=[('DXF 图纸', '*.dxf')])
        if not src:
            return {}
    if out_dir is None:
        out_base = (
            page.ctx.resolve_output_dir('FAI首件检验')
            if hasattr(page.ctx, 'resolve_output_dir')
            else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / 'FAI首件检验'
        )
        dst = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{Path(src).stem[:20]}-{uuid.uuid4().hex[:4]}"
    else:
        dst = Path(out_dir) / f'fai_{uuid.uuid4().hex[:4]}' if Path(out_dir).exists() and any(Path(out_dir).iterdir()) else Path(out_dir)

    try:
        rep = generate_drawing_fai_package(src, dst, dwg_no=page.shop_order_var.get().strip())
    except Exception as exc:
        messagebox.showerror('生成 FAI 检验包失败', str(exc), parent=page.frame)
        return {}

    page.shop_status_var.set(
        f"已生成 FAI 首件检验包（{rep['characteristic_count']} 处管控尺寸气泡 · 检验表：{Path(str(rep.get('fai_table_path') or '')).name} · 原图零改动）"
    )
    return rep


def open_bom_pdf_bundle_dialog(
    page: Any,
    *,
    drawing_dir: str | Path | None = None,
    out_dir: str | Path | None = None,
) -> dict[str, Any]:
    """打开零散工程图 PDF 按 BOM 顺序合并带书签合订本与按图幅 (A2/A3/A4) 分包工具。"""
    from tkinter import filedialog, messagebox
    import uuid
    from drawing_bundle_and_defeature import bundle_drawings_by_bom_order

    src = str(drawing_dir or page.shop_source_var.get().strip() or (str(page._draw_out_dir) if page._draw_out_dir else ''))
    if not src or not Path(src).is_dir():
        src = filedialog.askdirectory(parent=page.frame, title='选择含零散工程图 PDF 的目录')
        if not src:
            return {}
    if out_dir is None:
        out_base = (
            page.ctx.resolve_output_dir('BOM序合订PDF')
            if hasattr(page.ctx, 'resolve_output_dir')
            else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / 'BOM序合订PDF'
        )
        dst = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_合订本-{uuid.uuid4().hex[:4]}"
    else:
        dst = Path(out_dir) / f'pdf_{uuid.uuid4().hex[:4]}' if Path(out_dir).exists() and any(Path(out_dir).iterdir()) else Path(out_dir)

    bom_rows = list(page._editable_bom or ((page._draw_manifest or {}).get('bom') if isinstance(page._draw_manifest, dict) else []) or ())
    try:
        rep = bundle_drawings_by_bom_order(
            src,
            dst,
            bom_rows=bom_rows,
            order=page.shop_order_var.get().strip(),
            revision=page.shop_rev_var.get().strip(),
            split_by_sheet_size=True,
        )
    except Exception as exc:
        messagebox.showerror('合订工程图 PDF 失败', str(exc), parent=page.frame)
        return {}

    page.shop_status_var.set(
        f"✓ 已按 BOM 顺序合订 {rep['total_drawings']} 份图纸（共 {rep['total_pages']} 页 · 图幅分布 {rep['sheet_size_counts']}）：{Path(rep['merged_pdf_path']).name}"
    )
    return rep


def open_customer_envelope_dialog(
    page: Any,
    *,
    source_path: str | Path | None = None,
    out_dir: str | Path | None = None,
    offline_fixture: dict[str, Any] | str | Path | None = None,
) -> dict[str, Any]:
    """导出客户方案布局确认用「脱敏简化外廓 STEP」（隐去内部核心机构与采购价格属性）。"""
    from tkinter import filedialog, messagebox
    import uuid
    from drawing_bundle_and_defeature import export_customer_envelope_step

    src = str(source_path or (page.target_models[0] if getattr(page, 'target_models', None) else ''))
    if offline_fixture is None and (not src or not Path(src).is_file()):
        src = filedialog.askopenfilename(parent=page.frame, title='选择总装模型 (.SLDASM) 导出客户脱敏外廓 STEP', filetypes=[('SolidWorks 总装', '*.sldasm')])
        if not src:
            return {}
    if out_dir is None:
        out_base = (
            page.ctx.resolve_output_dir('客户脱敏外廓STEP')
            if hasattr(page.ctx, 'resolve_output_dir')
            else Path(getattr(page.ctx, 'output_parent', Path.cwd() / 'runtime')) / '客户脱敏外廓STEP'
        )
        dst = out_base / f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_脱敏外廓-{uuid.uuid4().hex[:4]}"
    else:
        dst = Path(out_dir) / f'env_{uuid.uuid4().hex[:4]}' if Path(out_dir).exists() and any(Path(out_dir).iterdir()) else Path(out_dir)

    if offline_fixture is not None:
        try:
            rep = export_customer_envelope_step(src or None, dst, offline_fixture=offline_fixture)
        except Exception as exc:
            messagebox.showerror('导出客户脱敏外廓失败', str(exc), parent=page.frame)
            return {}
        page.shop_status_var.set(
            f"✓ 已导出客户脱敏外廓 STEP（保留外壳 {rep['kept_count']} 件 · 隐去内部与紧固件 {rep['stripped_count']} 件 · 原模型零改动）：{Path(rep['step_path']).name}"
        )
        return rep

    sw_exe = getattr(page.ctx, 'sw_exe', '')
    if not sw_exe:
        messagebox.showwarning('未配置 SolidWorks', '请先配置 SLDWORKS.exe 路径。', parent=page.frame)
        return {}
    if not page._try_acquire_cad_lock('导出客户脱敏外廓 STEP'):
        return {}
    page.shop_status_var.set('正在后台通过独立 SolidWorks 进程导出客户脱敏外廓 STEP，界面可正常响应…')
    q: Queue[tuple[Any, Exception | None]] = Queue()

    def _worker() -> None:
        try:
            from full_delivery_pipeline import run_isolated_sw_call

            q.put((
                run_isolated_sw_call(
                    'drawing_bundle_and_defeature',
                    'export_customer_envelope_step',
                    {'source_path': src, 'out_dir': str(dst), 'sw_exe': sw_exe},
                ),
                None,
            ))
        except Exception as exc:
            q.put((None, exc))

    def _poll() -> None:
        try:
            rep, err = q.get_nowait()
        except Empty:
            if page.frame.winfo_exists():
                page.frame.after(100, _poll)
            else:
                page._release_cad_lock()
            return
        page._release_cad_lock()
        if not page.frame.winfo_exists():
            return
        if err is not None:
            page.shop_status_var.set(f'导出客户脱敏外廓失败：{err}')
            messagebox.showerror('导出客户脱敏外廓失败', str(err), parent=page.frame)
            return
        page.shop_status_var.set(
            f"✓ 已导出客户脱敏外廓 STEP（保留外壳 {rep['kept_count']} 件 · 隐去内部与紧固件 {rep['stripped_count']} 件 · 原模型零改动）：{Path(rep['step_path']).name}"
        )

    Thread(target=_worker, daemon=True, name='delivery-customer-envelope').start()
    page.frame.after(80, _poll)
    return {'async_pending': True}
