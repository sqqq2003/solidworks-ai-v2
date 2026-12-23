# -*- coding: utf-8 -*-
"""报价成本与物流发货弹窗（焊材喷塑估算、整机总报价、外购历史价库、设备分段装箱与超限预警；零顶层 tkinter / COM）。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def open_weldment_estimator_dialog(page: Any) -> dict[str, Any]:
    """打开焊接机架理论重量、喷塑外表面积与焊缝焊材工时估算弹窗（仅估算参考，未批准投产）。"""
    from weldment_frame_estimator import estimate_weldment_frame

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    try:
        sets_val = max(1, int(page.sets_qty_var.get().strip() or '1'))
    except ValueError:
        sets_val = 1

    raw_rows = page.collect_weldment_frame_rows()
    dlg = tk.Toplevel(page.frame)
    dlg.title('机架方管/型材焊接焊材与外表面喷塑面积估算（报价/备料参考）')
    dlg.geometry('840x480')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    mat_rate_var = tk.StringVar(value='5.2')
    weld_rate_var = tk.StringVar(value='65.0')
    coat_rate_var = tk.StringVar(value='28.0')
    summary_var = tk.StringVar(value='')
    last_est: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 6))
    for lbl, var in (
        ('型材单价(元/kg)', mat_rate_var),
        ('焊工工价(元/h)', weld_rate_var),
        ('静电喷塑(元/m²)', coat_rate_var),
    ):
        tk.Label(top, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(top, textvariable=var, width=7).pack(side='left', padx=(3, 10))

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=10, pady=6)
    mid.grid(row=1, column=0, sticky='nsew', padx=12)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)

    cols = ('section', 'length_mm', 'qty', 'weight_kg', 'area_m2', 'weld_m', 'wire_kg')
    tree = ttk.Treeview(mid, columns=cols, show='headings', height=9)
    for ck, ct, cw in (
        ('section', '解析型材截面', 165),
        ('length_mm', '单支长(mm)', 95),
        ('qty', '总支数', 75),
        ('weight_kg', '理论净重(kg)', 100),
        ('area_m2', '喷塑面积(m²)', 100),
        ('weld_m', '角焊缝(m)', 95),
        ('wire_kg', '焊丝消耗(kg)', 100),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'section'))
    tree.grid(row=0, column=0, sticky='nsew')
    sc = ttk.Scrollbar(mid, orient='vertical', command=tree.yview)
    sc.grid(row=0, column=1, sticky='ns')
    tree.configure(yscrollcommand=sc.set)

    def _recalc() -> dict[str, Any]:
        try:
            est = estimate_weldment_frame(
                raw_rows,
                sets_qty=sets_val,
                material_rmb_per_kg=float(mat_rate_var.get().strip() or '5.2'),
                welder_rmb_per_hour=float(weld_rate_var.get().strip() or '65.0'),
                powder_coat_rmb_per_m2=float(coat_rate_var.get().strip() or '28.0'),
            )
        except Exception as exc:
            summary_var.set(f'估算参数有误：{exc}')
            return {}
        last_est['data'] = est
        tree.delete(*tree.get_children())
        for idx, it in enumerate(est.get('items') or ()):
            tree.insert(
                '',
                'end',
                iid=f'wf_{idx}',
                values=(
                    it['section'],
                    f"{it['length_mm']:g}",
                    it['qty'],
                    f"{it['weight_kg']:.2f}",
                    f"{it['outer_area_m2']:.3f}",
                    f"{it['weld_length_m']:.2f}",
                    f"{it['weld_wire_kg']:.3f}",
                ),
            )
        tot = est.get('totals') or {}
        summary_var.set(
            f"机架估算（{sets_val} 台/套 · 仅作参考，未批准投产）：共 {tot.get('total_pieces', 0)} 支 · "
            f"理论净重 {tot.get('total_weight_kg', 0):.2f} kg · 喷塑外表面积 {tot.get('outer_surface_area_m2', 0):.2f} m² · "
            f"角焊缝 {tot.get('estimated_weld_length_m', 0):.2f} m · 焊丝 {tot.get('weld_wire_kg', 0):.2f} kg / 保护气 {tot.get('shielding_gas_L', 0):.0f} L · "
            f"组焊打磨 {tot.get('welding_grinding_hours', 0):.2f} h · 总估算 ￥{tot.get('total_estimated_cost_rmb', 0):.2f}"
        )
        return est

    page.button(top, '重新测算', _recalc, variant='accent', padx=10, pady=3, size=8).pack(side='left')
    tk.Label(dlg, textvariable=summary_var, bg=t['BG'], fg=t['INK'], font=(page.family, 9, 'bold'), wraplength=800, justify='left').grid(
        row=2, column=0, sticky='ew', padx=12, pady=(6, 4)
    )
    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=6)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=12, pady=4, size=8).pack(side='right')

    _recalc()
    return last_est['data']


def open_price_catalog_dialog(
    page: Any,
    *,
    catalog_file: str | Path | None = None,
    on_updated: Any = None,
) -> dict[str, Any]:
    """打开本厂外购件历史采购价与供应商物料库管理弹窗。"""
    from tkinter import messagebox
    from purchased_price_catalog import delete_price_catalog_item, list_price_catalog, upsert_price_catalog_item

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('本厂外购件历史采购价与供应商物料库')
    dlg.geometry('820x480')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    kw_var = tk.StringVar(value='')
    n_var = tk.StringVar(value='')
    s_var = tk.StringVar(value='')
    sup_var = tk.StringVar(value='')
    p_var = tk.StringVar(value='')
    res_holder: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
    tk.Label(top, text='关键词搜索：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(top, textvariable=kw_var, width=26).pack(side='left', padx=(4, 6))

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=8, pady=6)
    mid.grid(row=1, column=0, sticky='nsew', padx=12)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)
    cols = ('name', 'spec', 'price', 'supplier', 'date', 'status')
    tree = ttk.Treeview(mid, columns=cols, show='headings', height=9)
    for ck, ct, cw in (
        ('name', '外购件名称', 170),
        ('spec', '规格型号', 180),
        ('price', '历史单价(元)', 90),
        ('supplier', '供应商/品牌', 130),
        ('date', '报价日期', 95),
        ('status', '时效', 80),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'spec'))
    tree.grid(row=0, column=0, sticky='nsew')

    def _refresh() -> dict[str, Any]:
        rep = list_price_catalog(keyword=kw_var.get().strip(), catalog_file=catalog_file)
        res_holder['data'] = rep
        tree.delete(*tree.get_children())
        for e in rep['entries']:
            tree.insert(
                '',
                'end',
                iid=e['id'],
                values=(
                    e['name'],
                    e['spec'],
                    f"{e['unit_price_rmb']:.2f}",
                    e.get('supplier') or e.get('brand') or '-',
                    e.get('quoted_date') or '-',
                    '超期复核' if e.get('is_stale') else '有效',
                ),
            )
        return rep

    def _upsert() -> None:
        try:
            upsert_price_catalog_item(
                n_var.get().strip(),
                float(p_var.get().strip()),
                spec=s_var.get().strip(),
                supplier=sup_var.get().strip(),
                catalog_file=catalog_file,
            )
            _refresh()
            if callable(on_updated):
                on_updated()
        except Exception as exc:
            messagebox.showerror('保存单价失败', str(exc), parent=dlg)

    def _delete() -> None:
        sel = tree.selection()
        if not sel:
            return
        delete_price_catalog_item(sel[0], catalog_file=catalog_file)
        _refresh()
        if callable(on_updated):
            on_updated()

    page.button(top, '查询/刷新', _refresh, variant='accent', padx=9, pady=2, size=8).pack(side='left', padx=(0, 6))
    page.button(top, '删除选中记录', _delete, variant='chip', padx=8, pady=2, size=8).pack(side='right')

    add_f = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    add_f.grid(row=2, column=0, sticky='ew', padx=12, pady=(4, 4))
    for lbl, var, w in (('件名', n_var, 16), ('规格', s_var, 18), ('供应商', sup_var, 12), ('单价(元)', p_var, 8)):
        tk.Label(add_f, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(add_f, textvariable=var, width=w).pack(side='left', padx=(2, 7))
    page.button(add_f, '+ 写入/更新历史价库', _upsert, variant='primary', padx=10, pady=2, size=8).pack(side='left')

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=6)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=12, pady=4, size=8).pack(side='right')

    _refresh()
    return res_holder['data']


def open_machine_quote_dialog(
    page: Any,
    *,
    purchased_unit_prices: dict[str, float] | None = None,
    catalog_file: str | Path | None = None,
) -> dict[str, Any]:
    """打开整机总报价汇总弹窗：汇总钣金、焊接喷塑、外购件（支持自动匹配与沉淀历史采购价库）与装配调试含税报价。"""
    from tkinter import filedialog, messagebox
    from machine_quote_rollup import rollup_machine_quote
    from purchased_price_catalog import upsert_price_catalog_item

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    try:
        sets_val = max(1, int(page.sets_qty_var.get().strip() or '1'))
    except ValueError:
        sets_val = 1

    five_m = dict(page._draw_manifest) if isinstance(page._draw_manifest, dict) else {}
    if page._editable_bom:
        five_m['bom'] = [dict(r) for r in page._editable_bom]
    laser_m = dict(page._laser_manifest) if isinstance(getattr(page, '_laser_manifest', None), dict) else None
    if not five_m and laser_m is None:
        five_m = {'sheets': [], 'bom': []}

    dlg = tk.Toplevel(page.frame)
    dlg.title('整机成本与含税总报价汇总（钣金 + 机架喷塑 + 外购件 + 装配调试）')
    dlg.geometry('880x560')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    prices_map: dict[str, float] = dict(purchased_unit_prices or {})
    asm_hrs_var = tk.StringVar(value='8')
    asm_rate_var = tk.StringVar(value='75')
    oh_var = tk.StringVar(value='10')
    prof_var = tk.StringVar(value='15')
    tax_var = tk.StringVar(value='13')
    use_catalog_var = tk.BooleanVar(value=True)
    save_catalog_var = tk.BooleanVar(value=True)
    summary_var = tk.StringVar(value='')
    item_name_var = tk.StringVar(value='')
    item_price_var = tk.StringVar(value='')
    quote_holder: dict[str, Any] = {'data': {}}

    ctrl = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=8)
    ctrl.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 6))
    for lbl, var in (
        ('单台装配工时(h)', asm_hrs_var),
        ('装配工价(元/h)', asm_rate_var),
        ('管理费(%)', oh_var),
        ('毛利率(%)', prof_var),
        ('税率(%)', tax_var),
    ):
        tk.Label(ctrl, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        page.numeric_entry(ctrl, var, width=5).pack(side='left', padx=(3, 9))

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=10, pady=6)
    mid.grid(row=1, column=0, sticky='nsew', padx=12)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)

    cols = ('category', 'scale', 'amount', 'share', 'note')
    tree = ttk.Treeview(mid, columns=cols, show='headings', height=11)
    for ck, ct, cw in (
        ('category', '费用项 / 待核价外购件', 210),
        ('scale', '规模 / 数量', 150),
        ('amount', '估算金额 (元)', 120),
        ('share', '直接成本占比', 100),
        ('note', '核对说明（禁止虚构单价）', 250),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'note'))
    tree.grid(row=0, column=0, sticky='nsew')
    sc = ttk.Scrollbar(mid, orient='vertical', command=tree.yview)
    sc.grid(row=0, column=1, sticky='ns')
    tree.configure(yscrollcommand=sc.set)
    tree.tag_configure('missing', foreground=t['WARN'])
    tree.tag_configure('total', foreground=t['ACCENT'])

    def _on_tree_select(_e: Any) -> None:
        sel = tree.selection()
        if sel and sel[0].startswith('pur_'):
            vals = tree.item(sel[0], 'values')
            if vals:
                item_name_var.set(str(vals[0]).replace('  └ [未填单价] ', '').strip())

    tree.bind('<<TreeviewSelect>>', _on_tree_select)

    def _recalc() -> dict[str, Any]:
        try:
            q = rollup_machine_quote(
                five_sheets_manifest=five_m,
                laser_manifest=laser_m,
                sets_qty=sets_val,
                purchased_unit_prices=prices_map,
                assembly_hours=float(asm_hrs_var.get().strip() or '8'),
                assembly_rate_rmb_per_h=float(asm_rate_var.get().strip() or '75'),
                overhead_pct=float(oh_var.get().strip() or '10'),
                profit_pct=float(prof_var.get().strip() or '15'),
                tax_pct=float(tax_var.get().strip() or '13'),
                order=page.shop_order_var.get().strip(),
                revision=page.shop_rev_var.get().strip(),
                use_price_catalog=bool(use_catalog_var.get()),
                catalog_file=catalog_file,
            )
        except Exception as exc:
            summary_var.set(f'报价参数有误：{exc}')
            return {}

        quote_holder['data'] = q
        tree.delete(*tree.get_children())
        qt = q['totals']
        qp = q['purchased_parts']
        rows_show = [
            ('q_1', '1. 钣金套料及加工', f"{q['sheet_metal']['part_kinds']}种 / {q['sheet_metal']['sheets_needed']}张整板", f"￥{qt['sheet_cost_rmb']:,.2f}", f"{q['cost_share_pct']['sheet']}%", '含板材、激光切割、穿孔与折弯', ()),
            ('q_2', '2. 焊接机架与喷塑', f"{q['weldment_frame']['total_pieces']}支 / {q['weldment_frame']['outer_surface_area_m2']}m²", f"￥{qt['weldment_cost_rmb']:,.2f}", f"{q['cost_share_pct']['weldment']}%", '含方管/型材、焊材工时与静电喷塑', ()),
            ('q_3', '3. 外购标准件采购', f"已核价 {qp['priced_count']}/{qp['total_items']} 项", f"￥{qt['purchased_cost_rmb']:,.2f}", f"{q['cost_share_pct']['purchased']}%", '下方可补填未报价外购件单价' if qp['unpriced_count'] else '单价齐备', ()),
            ('q_4', '4. 装配电控与调试', f"{q['assembly_labor']['total_hours']:g} h", f"￥{qt['assembly_cost_rmb']:,.2f}", f"{q['cost_share_pct']['assembly']}%", '整机总装 + 厂内联调', ()),
            ('q_tot', '含税总报价 / 单台参考', f"{q['sets_qty']} 台/套", f"￥{qt['total_incl_tax_rmb']:,.2f}", '含税', f"单台含税 ￥{qt['per_set_incl_tax_rmb']:,.2f}（未批准投产）", ('total',)),
        ]
        for iid, c1, c2, c3, c4, c5, tags in rows_show:
            tree.insert('', 'end', iid=iid, values=(c1, c2, c3, c4, c5), tags=tags)
        for idx, unp in enumerate(q.get('unpriced_purchased_items') or ()):
            tree.insert(
                '',
                'end',
                iid=f'pur_{idx}',
                values=(f"  └ [未填单价] {unp['name']}", f"{unp['total_qty']} 件", '待填单价', '-', unp.get('spec', '')),
                tags=('missing',),
            )
        warn_unp = f" · ⚠ 尚有 {qp['unpriced_count']} 项外购件未填单价" if qp['unpriced_count'] else ' · ✓ 报价齐备'
        summary_var.set(
            f"整机直接成本 ￥{qt['direct_cost_rmb']:,.2f} → 未税 ￥{qt['subtotal_excl_tax_rmb']:,.2f} → "
            f"含税总报价 ￥{qt['total_incl_tax_rmb']:,.2f}（单台 ￥{qt['per_set_incl_tax_rmb']:,.2f}）{warn_unp} · estimation_only=True"
        )
        return q

    def _apply_item_price() -> None:
        k = item_name_var.get().strip()
        if not k:
            return
        try:
            p = float(item_price_var.get().strip())
            if p < 0:
                raise ValueError('单价不能为负')
        except Exception as exc:
            messagebox.showerror('单价无效', str(exc), parent=dlg)
            return
        prices_map[k] = p
        if bool(save_catalog_var.get()):
            try:
                upsert_price_catalog_item(k, p, catalog_file=catalog_file)
            except Exception:
                pass
        item_price_var.set('')
        _recalc()

    def _export_quote_json() -> None:
        q = quote_holder.get('data') or _recalc()
        chosen = filedialog.asksaveasfilename(
            parent=dlg,
            title='导出整机成本汇总报价 JSON',
            defaultextension='.json',
            initialfile=f"{page.shop_order_var.get().strip() or '整机'}_quote_rollup.json",
            filetypes=[('JSON 文件', '*.json')],
        )
        if not chosen:
            return
        Path(chosen).write_text(json.dumps(q, ensure_ascii=False, indent=2), encoding='utf-8')
        page.shop_status_var.set(f'已导出整机报价 JSON：{Path(chosen).name}')

    page.button(ctrl, '重新汇总报价', _recalc, variant='primary', padx=10, pady=3, size=8).pack(side='right')

    pur_bar = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=6)
    pur_bar.grid(row=2, column=0, sticky='ew', padx=12, pady=(6, 2))
    tk.Label(pur_bar, text='外购件补价（选中或输入件名）：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Entry(pur_bar, textvariable=item_name_var, width=22).pack(side='left', padx=(4, 8))
    tk.Label(pur_bar, text='单价(元/件)：', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    page.numeric_entry(pur_bar, item_price_var, width=9).pack(side='left', padx=(4, 6))
    page.button(pur_bar, '录入单价并重算', _apply_item_price, variant='accent', padx=10, pady=2, size=8).pack(side='left', padx=(0, 8))
    ttk.Checkbutton(pur_bar, text='匹配历史价库', variable=use_catalog_var, command=_recalc).pack(side='left', padx=(0, 6))
    ttk.Checkbutton(pur_bar, text='同步存库', variable=save_catalog_var).pack(side='left', padx=(0, 8))
    page.button(
        pur_bar,
        '管理历史价库…',
        lambda: open_price_catalog_dialog(page, catalog_file=catalog_file, on_updated=_recalc),
        variant='chip',
        padx=8,
        pady=2,
        size=8,
    ).pack(side='right')

    tk.Label(dlg, textvariable=summary_var, bg=t['BG'], fg=t['INK'], font=(page.family, 9, 'bold'), wraplength=840, justify='left').grid(
        row=3, column=0, sticky='ew', padx=12, pady=(4, 4)
    )
    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=6)
    bot.grid(row=4, column=0, sticky='ew')
    page.button(bot, '导出报价 JSON…', _export_quote_json, variant='outline_accent', padx=10, pady=4, size=8).pack(side='left')
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=12, pady=4, size=8).pack(side='right')

    _recalc()
    return quote_holder['data']


def open_shipping_crate_dialog(page: Any) -> dict[str, Any]:
    """打开设备分段发货拆解、免熏蒸木箱/托盘尺寸核算与货车/海运柜门框超宽超高预警弹窗。"""
    from tkinter import filedialog, messagebox
    from shipping_crate_planner import PACKAGING_STYLES, VEHICLE_CONTAINERS, plan_shipping_crates

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    ov = (page._draw_manifest or {}).get('overall_dims') if isinstance(page._draw_manifest, dict) else None
    ov = ov if isinstance(ov, dict) else {}

    dlg = tk.Toplevel(page.frame)
    dlg.title('设备分段发货装箱、免熏蒸木箱外廓与货车/集装箱超宽超高预警')
    dlg.geometry('880x540')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    len_var = tk.StringVar(value=str(ov.get('length') or '3600'))
    wid_var = tk.StringVar(value=str(ov.get('width') or '850'))
    hei_var = tk.StringVar(value=str(ov.get('height') or '850'))
    wt_var = tk.StringVar(value='240')
    sec_var = tk.StringVar(value='2200')
    veh_var = tk.StringVar(value='6.8m货车')
    pkg_var = tk.StringVar(value='wooden_crate')
    sets_var = tk.StringVar(value=page.sets_qty_var.get().strip() or '1')
    summary_var = tk.StringVar(value='')
    plan_holder: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 6))
    for lbl, var, w in (
        ('整机长L(mm)', len_var, 6),
        ('宽W(mm)', wid_var, 5),
        ('高H(mm)', hei_var, 5),
        ('单台净重(kg)', wt_var, 5),
        ('分段上限(mm)', sec_var, 6),
        ('台数', sets_var, 3),
    ):
        tk.Label(top, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(top, textvariable=var, width=w).pack(side='left', padx=(2, 6))
    tk.Label(top, text='车型/柜型', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(top, textvariable=veh_var, values=tuple(VEHICLE_CONTAINERS.keys()), state='readonly', width=9).pack(side='left', padx=(2, 6))
    tk.Label(top, text='包装', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(top, textvariable=pkg_var, values=tuple(PACKAGING_STYLES.keys()), state='readonly', width=12).pack(side='left', padx=(2, 6))

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=10, pady=6)
    mid.grid(row=1, column=0, sticky='nsew', padx=12)
    mid.columnconfigure(0, weight=1)
    mid.rowconfigure(0, weight=1)
    cols = ('no', 'sec_l', 'inner', 'outer', 'net_gross', 'cbm', 'fork')
    tree = ttk.Treeview(mid, columns=cols, show='headings', height=8)
    for ck, ct, cw in (
        ('no', '箱号', 55),
        ('sec_l', '机身段长(mm)', 95),
        ('inner', '箱内径 L×W×H (mm)', 165),
        ('outer', '木箱外廓 L×W×H (mm)', 175),
        ('net_gross', '净重 / 毛重 (kg)', 130),
        ('cbm', '体积(m³)', 80),
        ('fork', '叉车铲距', 90),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck == 'outer'))
    tree.grid(row=0, column=0, sticky='nsew')

    msg_lbl = tk.Label(dlg, textvariable=summary_var, bg=t['BG'], fg=t['INK'], font=(page.family, 9, 'bold'), wraplength=840, justify='left')
    msg_lbl.grid(row=2, column=0, sticky='ew', padx=12, pady=(6, 4))

    def _recalc() -> dict[str, Any]:
        try:
            plan = plan_shipping_crates(
                float(len_var.get().strip()),
                float(wid_var.get().strip()),
                float(hei_var.get().strip()),
                float(wt_var.get().strip()),
                max_section_length_mm=float(sec_var.get().strip()),
                vehicle=veh_var.get().strip(),
                packaging=pkg_var.get().strip(),
                sets_qty=max(1, int(sets_var.get().strip() or '1')),
                order=page.shop_order_var.get().strip(),
            )
        except Exception as exc:
            messagebox.showerror('分箱计算错误', str(exc), parent=dlg)
            return {}
        plan_holder['data'] = plan
        tree.delete(*tree.get_children())
        for idx, c in enumerate(plan['crates']):
            il, iw, ih = c['inner_dims_mm']
            ol, ow, oh = c['outer_dims_mm']
            tree.insert(
                '',
                'end',
                iid=f'cr_{idx}',
                values=(
                    c['crate_no'],
                    f"{c['machine_section_length_mm']:g}",
                    f'{il} × {iw} × {ih}',
                    f'{ol} × {ow} × {oh}',
                    f"{c['net_weight_kg']:g} / {c['gross_weight_kg']:g}",
                    f"{c['volume_cbm']:.3f}",
                    f"{c['forklift_pocket_center_mm']} mm",
                ),
            )
        tot = plan['totals']
        lines = [
            f"共拆 {plan['total_crates']} 箱（单台 {plan['section_count_per_machine']} 段）· 总净重 {tot['total_net_weight_kg']:g} kg · "
            f"总毛重 {tot['total_gross_weight_kg']:g} kg · 总体积 {tot['total_volume_cbm']:.3f} CBM · 预计需 {tot['estimated_vehicles_needed']} 台 {plan['vehicle']['code']}"
        ]
        lines.extend(plan['alerts'])
        lines.extend(plan['design_reminders'])
        msg_lbl.configure(fg=t['DANGER'] if plan['alerts'] else t['INK'])
        summary_var.set('\n'.join(lines))
        return plan

    def _export_html() -> None:
        cur = plan_holder.get('data') or _recalc()
        if not cur:
            return
        chosen = filedialog.asksaveasfilename(
            parent=dlg,
            title='保存发货分段装箱单 (HTML)',
            defaultextension='.html',
            initialfile=f"{page.shop_order_var.get().strip() or '设备'}_分段装箱单.html",
            filetypes=[('HTML 文件', '*.html')],
        )
        if not chosen:
            return
        saved = plan_shipping_crates(
            float(len_var.get().strip()),
            float(wid_var.get().strip()),
            float(hei_var.get().strip()),
            float(wt_var.get().strip()),
            max_section_length_mm=float(sec_var.get().strip()),
            vehicle=veh_var.get().strip(),
            packaging=pkg_var.get().strip(),
            sets_qty=max(1, int(sets_var.get().strip() or '1')),
            order=page.shop_order_var.get().strip(),
            output_html=chosen,
        )
        plan_holder['data'] = saved
        page.shop_status_var.set(f"已导出发货分段装箱单：{Path(chosen).name}")

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '重新核算分箱与超限', _recalc, variant='primary', padx=12, pady=4, size=8).pack(side='left')
    page.button(bot, '导出装箱核验单 (HTML)…', _export_html, variant='outline_accent', padx=12, pady=4, size=8).pack(side='left', padx=(8, 0))
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _recalc()
    return plan_holder['data']
