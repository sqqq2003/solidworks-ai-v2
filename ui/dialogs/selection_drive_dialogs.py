# -*- coding: utf-8 -*-
"""机构选型与驱动计算弹窗（无杆气缸推包、标准件配孔预览、输送线动力、链条同步带皮带、气动回路；零顶层 tkinter / COM）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any


def _open_finder_for_bom_rows(page: Any, dlg: Any, rows: list[dict[str, Any]] | None) -> Any:
    """将选型产出的 BOM 行列表送入选型配件与 3D 模型查找窗口。"""
    if not rows:
        return None
    from ui.dialogs.accessory_finder_dialog import open_accessory_finder_dialog

    return open_accessory_finder_dialog(
        dlg,
        ctx=getattr(page, 'ctx', None),
        tokens=getattr(page, 'tokens', None),
        family=getattr(page, 'family', 'Microsoft YaHei UI'),
        mono_family=getattr(page, 'mono_family', 'Cascadia Mono'),
        initial_bom_rows=list(rows),
        modal=False,
    )


def open_rodless_selection_dialog(page: Any) -> None:
    """打开无杆气缸推包选型与五步节拍防撞校核器，支持直接写入当前交付 BOM。"""
    from tkinter import messagebox
    from rodless_cylinder_selection import evaluate_rodless_pusher

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('无杆气缸推包选型与节拍防撞校核（参考）')
    dlg.geometry('800x520')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    form = tk.Frame(dlg, bg=t['SURFACE'], padx=12, pady=10)
    form.grid(row=0, column=0, sticky='ew', padx=10, pady=(10, 6))

    vars_map = {
        'load_mass_kg': tk.StringVar(value='25'),
        'friction_coeff': tk.StringVar(value='0.35'),
        'stroke_mm': tk.StringVar(value=f"{page._prefill_width_mm(fallback=550.0):g}"),
        'air_pressure_mpa': tk.StringVar(value='0.5'),
        'target_cycle_s': tk.StringVar(value='3.0'),
        'safety_factor': tk.StringVar(value='1.5'),
        'lx': tk.StringVar(value='120'),
        'ly': tk.StringVar(value='0'),
        'lz': tk.StringVar(value='80'),
        'qty': tk.StringVar(value='1'),
    }
    fields = (
        ('负载质量(kg)', 'load_mass_kg', 6),
        ('摩擦系数μ', 'friction_coeff', 5),
        ('行程(mm)', 'stroke_mm', 6),
        ('气压(MPa)', 'air_pressure_mpa', 5),
        ('目标节拍(s)', 'target_cycle_s', 5),
        ('安全系数', 'safety_factor', 5),
        ('偏心X(mm)', 'lx', 5),
        ('偏心Y(mm)', 'ly', 5),
        ('偏心Z(mm)', 'lz', 5),
        ('台套数', 'qty', 4),
    )
    for idx, (lbl, key, w) in enumerate(fields):
        r, c = divmod(idx, 5)
        tk.Label(form, text=lbl, bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).grid(row=r, column=c * 2, sticky='w', padx=(4, 2), pady=3)
        ttk.Entry(form, textvariable=vars_map[key], width=w).grid(row=r, column=c * 2 + 1, sticky='w', padx=(0, 8), pady=3)

    out_box = tk.Text(dlg, height=14, bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 9))
    out_box.grid(row=1, column=0, sticky='nsew', padx=10, pady=4)

    last_eval: dict[str, Any] = {'res': None}

    def _evaluate() -> None:
        try:
            spec = {
                'load_mass_kg': vars_map['load_mass_kg'].get(),
                'friction_coeff': vars_map['friction_coeff'].get(),
                'stroke_mm': vars_map['stroke_mm'].get(),
                'air_pressure_mpa': vars_map['air_pressure_mpa'].get(),
                'target_cycle_s': vars_map['target_cycle_s'].get(),
                'safety_factor': vars_map['safety_factor'].get(),
                'load_offset_mm': (
                    float(vars_map['lx'].get() or 0),
                    float(vars_map['ly'].get() or 0),
                    float(vars_map['lz'].get() or 0),
                ),
                'qty': int(float(vars_map['qty'].get() or 1)),
            }
            res = evaluate_rodless_pusher(spec)
        except Exception as exc:
            messagebox.showerror('计算失败', str(exc), parent=dlg)
            return
        last_eval['res'] = res
        out_box.delete('1.0', 'end')
        if res['status'] == 'pending_input':
            out_box.insert('end', res['message'])
            write_bom_btn.configure(state='disabled')
            find_3d_btn.configure(state='disabled')
            return
        calc = res['calculations']
        rec = res.get('recommended')
        lines = [
            f"选型状态：{res['status']}（{res['catalog_source']} · 未批准投产）",
            f"需克服推力：{calc['required_force_n']:g} N · 含安全系数设计力：{calc['design_force_n']:g} N",
            f"偏心矩 M1={calc['m1_pitch_nm']:g} N·m / M2={calc['m2_roll_nm']:g} N·m / M3={calc['m3_yaw_nm']:g} N·m · 动能={calc['kinetic_energy_j']:g} J",
        ]
        if rec:
            lines.append(
                f"推荐型号：{rec['series']}（Ø{rec['bore_mm']}，有效推力 {rec['effective_thrust_n']} N，"
                f"综合矩比 {rec['moment_load_ratio']}，外置缓冲器：{'必需' if rec['needs_external_shock_absorber'] else '内置可满足'}）"
            )
        else:
            lines.append('推荐型号：目录无直接满足项，请加导轨或调整方案。')
        lines.append('')
        lines.append(f"五步节拍时序（总耗时 {res['total_cycle_s']:g} s / 理论 {res['max_achievable_ppm']:g} PPM）：")
        for st in res['sequence_timeline']:
            flag = ' [超出目标周期!]' if st['exceeds_target_cycle'] else ''
            lines.append(f"  {st['step']}: {st['start_s']:g}s ~ {st['end_s']:g}s ({st['duration_s']:g}s){flag}")
        if res['warnings']:
            lines.append('')
            lines.extend('⚠ ' + w for w in res['warnings'])
        out_box.insert('end', '\n'.join(lines))
        has_rows = bool(res.get('bom_rows'))
        write_bom_btn.configure(state='normal' if has_rows else 'disabled')
        find_3d_btn.configure(state='normal' if has_rows else 'disabled')

    def _write_to_bom() -> None:
        res = last_eval.get('res')
        if not res or not res.get('bom_rows'):
            return
        page.ctx.navigate('delivery', {'append_bom_rows': res['bom_rows']})
        dlg.destroy()

    def _find_accessories_3d() -> None:
        res = last_eval.get('res')
        if res and res.get('bom_rows'):
            _open_finder_for_bom_rows(page, dlg, res['bom_rows'])

    def _open_mounting_from_pusher() -> None:
        res = last_eval.get('res') or {}
        rec = res.get('recommended') or {}
        cid = str(rec.get('series') or 'CY3B/MY1B-32')
        st_mm = float((res.get('inputs') or {}).get('stroke_mm') or vars_map['stroke_mm'].get() or 500)
        open_standard_mounting_dialog(page, preset_component=cid, preset_stroke_mm=st_mm)

    bot = tk.Frame(dlg, bg=t['BG'], padx=10, pady=8)
    bot.grid(row=2, column=0, sticky='ew')
    page.button(bot, '测算缸径与节拍防撞', _evaluate, variant='primary', padx=12, pady=4).pack(side='left')
    mount_btn = page.button(bot, '支架配孔预览…', _open_mounting_from_pusher, variant='chip', padx=10, pady=4)
    mount_btn.pack(side='left', padx=(8, 0))
    write_bom_btn = page.button(bot, '写入当前交付 BOM →', _write_to_bom, variant='accent', padx=12, pady=4)
    write_bom_btn.configure(state='disabled')
    write_bom_btn.pack(side='left', padx=(8, 0))
    find_3d_btn = page.button(bot, '查找这些配件 3D…', _find_accessories_3d, variant='chip', padx=10, pady=4)
    find_3d_btn.configure(state='disabled')
    find_3d_btn.pack(side='left', padx=(8, 0))
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4).pack(side='right')
    _evaluate()


def open_standard_mounting_dialog(
    page: Any,
    *,
    preset_component: str | None = None,
    preset_stroke_mm: float | None = None,
) -> None:
    """打开标准件安装接口预览与支架 DXF 自动配孔窗口（原图只读，可无残留换型）。"""
    from tkinter import filedialog, messagebox
    from standard_component_mounting import (
        apply_mounting_holes_to_bracket_dxf,
        list_mounting_components,
        preview_component_mounting,
    )

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('标准件安装预览与支架自动配孔（只读预览）')
    dlg.geometry('880x560')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    comps = list_mounting_components()
    comp_ids = [c['id'] for c in comps]
    comp_var = tk.StringVar(value=preset_component if preset_component in comp_ids else comp_ids[3])
    stroke_var = tk.StringVar(value=f'{float(preset_stroke_mm):g}' if preset_stroke_mm else '500')
    ox_var = tk.StringVar(value='450')
    oy_var = tk.StringVar(value='90')
    ang_var = tk.StringVar(value='0')
    pw_var = tk.StringVar(value='900')
    ph_var = tk.StringVar(value='180')
    prev_tag_var = tk.StringVar(value='')

    ctrl = tk.Frame(dlg, bg=t['SURFACE'], padx=10, pady=8)
    ctrl.grid(row=0, column=0, sticky='ew', padx=10, pady=(10, 6))

    tk.Label(ctrl, text='标准件型号', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).grid(row=0, column=0, sticky='w')
    ttk.Combobox(ctrl, textvariable=comp_var, values=tuple(comp_ids), state='readonly', width=18).grid(row=0, column=1, padx=(4, 8), pady=2)
    for idx, (lbl, var, w) in enumerate((
        ('行程(mm)', stroke_var, 6),
        ('安装X', ox_var, 5),
        ('安装Y', oy_var, 5),
        ('角度(°)', ang_var, 5),
    ), start=1):
        tk.Label(ctrl, text=lbl, bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).grid(row=0, column=idx * 2, sticky='w')
        ttk.Entry(ctrl, textvariable=var, width=w).grid(row=0, column=idx * 2 + 1, padx=(3, 8), pady=2)

    tk.Label(ctrl, text='支架板宽(mm)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).grid(row=1, column=0, sticky='w', pady=(4, 0))
    ttk.Entry(ctrl, textvariable=pw_var, width=8).grid(row=1, column=1, sticky='w', padx=(4, 8), pady=(4, 0))
    tk.Label(ctrl, text='支架板高(mm)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).grid(row=1, column=2, sticky='w', pady=(4, 0))
    ttk.Entry(ctrl, textvariable=ph_var, width=6).grid(row=1, column=3, padx=(3, 8), pady=(4, 0))
    tk.Label(ctrl, text='替换旧型号标记(可选)', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).grid(row=1, column=4, columnspan=2, sticky='w', pady=(4, 0))
    ttk.Entry(ctrl, textvariable=prev_tag_var, width=16).grid(row=1, column=6, columnspan=2, sticky='w', padx=(3, 8), pady=(4, 0))

    body = tk.Frame(dlg, bg=t['BG'])
    body.grid(row=1, column=0, sticky='nsew', padx=10, pady=4)
    body.columnconfigure(0, weight=3)
    body.columnconfigure(1, weight=2)
    body.rowconfigure(0, weight=1)

    pv_canvas = tk.Canvas(body, bg=t['CANVAS_BG'], highlightbackground=t['LINE'], highlightthickness=1)
    pv_canvas.grid(row=0, column=0, sticky='nsew', padx=(0, 8))
    info_txt = tk.Text(body, bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 8), width=36)
    info_txt.grid(row=0, column=1, sticky='nsew')

    last_preview: dict[str, Any] = {'data': None}

    def _refresh_preview() -> None:
        try:
            pw = float(pw_var.get().strip())
            ph = float(ph_var.get().strip())
            res = preview_component_mounting(
                comp_var.get().strip(),
                stroke_mm=float(stroke_var.get().strip() or 0),
                origin_xy=(float(ox_var.get().strip() or 0), float(oy_var.get().strip() or 0)),
                angle_deg=float(ang_var.get().strip() or 0),
                target_plate_size_mm=(pw, ph),
                previous_component_tag=prev_tag_var.get().strip() or None,
            )
        except Exception as exc:
            messagebox.showerror('安装配孔预览失败', str(exc), parent=dlg)
            return
        last_preview['data'] = res

        pv_canvas.delete('all')
        cw = max(pv_canvas.winfo_width(), 440)
        ch = max(pv_canvas.winfo_height(), 280)
        all_x = [0.0, pw] + [p[0] for p in res['body_envelope_mm']]
        all_y = [0.0, ph] + [p[1] for p in res['body_envelope_mm']]
        min_x, max_x = min(all_x), max(all_x)
        min_y, max_y = min(all_y), max(all_y)
        sc = min((cw - 40) / max(1.0, max_x - min_x), (ch - 40) / max(1.0, max_y - min_y))

        def px(wx: float, wy: float) -> tuple[float, float]:
            return 20 + (wx - min_x) * sc, ch - 20 - (wy - min_y) * sc

        p0, p1 = px(0, 0), px(pw, ph)
        pv_canvas.create_rectangle(p0[0], p1[1], p1[0], p0[1], outline=t['INK2'], width=2)
        body_flat = [coord for pt in res['body_envelope_mm'] for coord in px(pt[0], pt[1])]
        if len(body_flat) >= 6:
            pv_canvas.create_polygon(*body_flat, outline=t['ACCENT'], fill='', width=2)
        if res['stroke_envelope_mm']:
            sw_flat = [coord for pt in res['stroke_envelope_mm'] for coord in px(pt[0], pt[1])]
            pv_canvas.create_polygon(*sw_flat, outline=t['WARN'], fill='', dash=(4, 3), width=1)
        for h in res['holes_to_add']:
            hx0, hy0 = px(h['x_mm'] - h['radius_mm'], h['y_mm'] + h['radius_mm'])
            hx1, hy1 = px(h['x_mm'] + h['radius_mm'], h['y_mm'] - h['radius_mm'])
            col = t['OK'] if res['plate_fit_ok'] else t['DANGER']
            pv_canvas.create_oval(hx0, hy0, hx1, hy1, outline=col, width=2)

        info_txt.delete('1.0', 'end')
        lines = [
            f"型号：{res['component_name']}",
            f"总长度：{res['total_length_mm']} mm · 宽度：{res['body_width_mm']} mm",
            f"适装检查：{'通过' if res['plate_fit_ok'] else '发现越界/边距不足'}",
        ]
        lines.extend('⚠ ' + w for w in res['plate_fit_issues'])
        lines.append('')
        lines.append('配孔坐标与规格：')
        for h in res['holes_to_add']:
            lines.append(f"  {h['hole_id']}: ({h['x_mm']:g}, {h['y_mm']:g}) Ø{h['diameter_mm']:g} [{h['thread']}]")
        lines.append('')
        lines.append(f"配套螺钉：{res['fastener_bom_rows'][0]['name']} x{res['fastener_bom_rows'][0]['qty']}")
        info_txt.insert('end', '\n'.join(lines))

    last_exported_dxf: dict[str, str] = {'path': ''}
    send_dxf_btn_holder: list[Any] = []

    def _export_bracket_dxf() -> None:
        pv = last_preview.get('data')
        if not pv:
            return
        src_dxf = filedialog.askopenfilename(parent=dlg, title='选择原支架 DXF（只读）', filetypes=[('DXF', '*.dxf')])
        if not src_dxf:
            return
        dst_dxf = filedialog.asksaveasfilename(
            parent=dlg,
            title='保存带配孔新支架 DXF 副本',
            defaultextension='.dxf',
            initialfile=f"{Path(src_dxf).stem}-{pv['component_tag']}-配孔副本.dxf",
            filetypes=[('DXF', '*.dxf')],
        )
        if not dst_dxf:
            return
        try:
            out = apply_mounting_holes_to_bracket_dxf(src_dxf, dst_dxf, pv)
            last_exported_dxf['path'] = str(out['output_dxf'])
            if send_dxf_btn_holder:
                send_dxf_btn_holder[0].configure(state='normal')
            messagebox.showinfo('已导出配孔支架副本', f"新图纸：{out['output_dxf']}\n写入孔数：{out['added_hole_count']} 个（原图只读未改）", parent=dlg)
        except Exception as exc:
            messagebox.showerror('写入支架 DXF 失败', str(exc), parent=dlg)

    def _send_dxf_to_sheet() -> None:
        if not last_exported_dxf['path']:
            return
        page.ctx.navigate('sheet', {'source': last_exported_dxf['path']})
        dlg.destroy()

    def _append_fasteners() -> None:
        pv = last_preview.get('data')
        if pv and pv.get('fastener_bom_rows'):
            page.ctx.navigate('delivery', {'append_bom_rows': pv['fastener_bom_rows']})
            dlg.destroy()

    bot = tk.Frame(dlg, bg=t['BG'], padx=10, pady=8)
    bot.grid(row=2, column=0, sticky='ew')
    page.button(bot, '刷新安装预览', _refresh_preview, variant='primary', padx=10, pady=4).pack(side='left')
    page.button(bot, '导出带配孔支架 DXF 副本…', _export_bracket_dxf, variant='chip', padx=10, pady=4).pack(side='left', padx=(8, 0))
    send_dxf_btn = page.button(bot, '配孔副本送去钣金转 3D →', _send_dxf_to_sheet, variant='accent', padx=10, pady=4)
    send_dxf_btn.configure(state='disabled')
    send_dxf_btn.pack(side='left', padx=(8, 0))
    send_dxf_btn_holder.append(send_dxf_btn)
    page.button(bot, '螺钉清单写入交付 BOM →', _append_fasteners, variant='accent', padx=10, pady=4).pack(side='left', padx=(8, 0))
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4).pack(side='right')
    _refresh_preview()


def open_conveyor_drive_dialog(page: Any) -> None:
    """打开动力滚筒/皮带输送线电机功率、速比与滚筒挠度选型器，并支持写入交付 BOM。"""
    from tkinter import messagebox
    from conveyor_drive_selection import evaluate_conveyor_drive

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('输送线动力选型与滚筒挠度校核（参考）')
    dlg.geometry('800x520')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(1, weight=1)

    form = tk.Frame(dlg, bg=t['SURFACE'], padx=12, pady=10)
    form.grid(row=0, column=0, sticky='ew', padx=10, pady=(10, 6))

    vmap = {
        'conveyor_type': tk.StringVar(value='roller'),
        'total_load_kg': tk.StringVar(value='350'),
        'line_speed_m_min': tk.StringVar(value='15'),
        'roller_diameter_mm': tk.StringVar(value='60'),
        'friction_coeff': tk.StringVar(value='0.06'),
        'incline_deg': tk.StringVar(value='0'),
        'safety_factor': tk.StringVar(value='1.5'),
        'roller_length_mm': tk.StringVar(value=f"{page._prefill_width_mm(fallback=700.0):g}"),
        'roller_wall_mm': tk.StringVar(value='2.0'),
        'max_single_box_kg': tk.StringVar(value='35'),
    }
    tk.Label(form, text='线体类型', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).grid(row=0, column=0, sticky='w')
    ttk.Combobox(form, textvariable=vmap['conveyor_type'], values=('roller', 'belt'), state='readonly', width=8).grid(row=0, column=1, padx=(3, 8), pady=3)
    fields = (
        ('总载重(kg)', 'total_load_kg', 6),
        ('线速(m/min)', 'line_speed_m_min', 6),
        ('滚筒直径(mm)', 'roller_diameter_mm', 6),
        ('摩擦系数μ', 'friction_coeff', 5),
        ('倾角(°)', 'incline_deg', 5),
        ('安全系数', 'safety_factor', 5),
        ('滚筒跨长(mm)', 'roller_length_mm', 6),
        ('壁厚(mm)', 'roller_wall_mm', 5),
        ('单包重(kg)', 'max_single_box_kg', 5),
    )
    for idx, (lbl, key, w) in enumerate(fields, start=1):
        r, c = divmod(idx, 5)
        tk.Label(form, text=lbl, bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).grid(row=r, column=c * 2, sticky='w', padx=(4, 2), pady=3)
        ttk.Entry(form, textvariable=vmap[key], width=w).grid(row=r, column=c * 2 + 1, sticky='w', padx=(0, 8), pady=3)

    out_box = tk.Text(dlg, height=13, bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 9))
    out_box.grid(row=1, column=0, sticky='nsew', padx=10, pady=4)
    last_res: dict[str, Any] = {'data': None}

    def _evaluate() -> None:
        try:
            spec = {
                'conveyor_type': vmap['conveyor_type'].get(),
                'total_load_kg': vmap['total_load_kg'].get(),
                'line_speed_m_min': vmap['line_speed_m_min'].get(),
                'roller_diameter_mm': vmap['roller_diameter_mm'].get(),
                'friction_coeff': vmap['friction_coeff'].get(),
                'incline_deg': vmap['incline_deg'].get() or '0',
                'safety_factor': vmap['safety_factor'].get() or '1.5',
                'roller_length_mm': vmap['roller_length_mm'].get() or None,
                'roller_wall_mm': vmap['roller_wall_mm'].get() or None,
                'max_single_box_kg': vmap['max_single_box_kg'].get() or None,
            }
            res = evaluate_conveyor_drive(spec)
        except Exception as exc:
            messagebox.showerror('计算失败', str(exc), parent=dlg)
            return
        last_res['data'] = res
        out_box.delete('1.0', 'end')
        if res['status'] == 'pending_input':
            out_box.insert('end', res['message'])
            write_btn.configure(state='disabled')
            find_3d_btn.configure(state='disabled')
            return
        calc = res['calculations']
        rec = res['recommended']
        lines = [
            f"选型状态：{res['status']}（{res['catalog_source']} · 未批准投产）",
            f"牵引力 F={calc['tangential_pull_n']:g} N · 需求扭矩={calc['required_torque_nm']:g} N·m · 设计扭矩={calc['design_torque_nm']:g} N·m",
            f"计算设计功率：{calc['design_power_kw']:g} kW → 推荐电机：{rec['motor_power_kw']:g} kW · 标准减速比 i={rec['gear_ratio']:g}",
            f"链轮配齿建议：{rec['driver_sprocket_teeth']}T → {rec['driven_sprocket_teeth']}T · 实算线速 {rec['actual_speed_m_min']:g} m/min（误差 {rec['speed_error_pct']:+.2f}%）",
        ]
        dchk = res.get('deflection_check')
        if dchk:
            lines.append(
                f"滚筒挠度校核：L={dchk['roller_length_mm']:g}mm (壁厚{dchk['roller_wall_mm']:g}mm) → "
                f"δ={dchk['deflection_mm']:g} mm / 许用 {dchk['allowable_limit_mm']:g} mm ({'通过' if dchk['passed'] else '超限!'})"
            )
        if res['warnings']:
            lines.append('')
            lines.extend('⚠ ' + w for w in res['warnings'])
        out_box.insert('end', '\n'.join(lines))
        has_rows = bool(res.get('bom_rows'))
        write_btn.configure(state='normal' if has_rows else 'disabled')
        find_3d_btn.configure(state='normal' if has_rows else 'disabled')

    def _write_bom() -> None:
        res = last_res.get('data')
        if res and res.get('bom_rows'):
            page.ctx.navigate('delivery', {'append_bom_rows': res['bom_rows']})
            dlg.destroy()

    def _find_accessories_3d() -> None:
        res = last_res.get('data')
        if res and res.get('bom_rows'):
            _open_finder_for_bom_rows(page, dlg, res['bom_rows'])

    bot = tk.Frame(dlg, bg=t['BG'], padx=10, pady=8)
    bot.grid(row=2, column=0, sticky='ew')
    page.button(bot, '核算功率与速比', _evaluate, variant='primary', padx=12, pady=4).pack(side='left')
    write_btn = page.button(bot, '写入当前交付 BOM →', _write_bom, variant='accent', padx=12, pady=4)
    write_btn.configure(state='disabled')
    write_btn.pack(side='left', padx=(8, 0))
    find_3d_btn = page.button(bot, '查找这些配件 3D…', _find_accessories_3d, variant='chip', padx=10, pady=4)
    find_3d_btn.configure(state='disabled')
    find_3d_btn.pack(side='left', padx=(8, 0))
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4).pack(side='right')
    _evaluate()


def open_drive_belt_chain_dialog(page: Any, *, initial_mode: str = 'roller_chain') -> dict[str, Any]:
    """打开链条偶数节反推中心距 / 同步带标准长匹配 / 输送平皮带内周长与张紧槽计算器。"""
    from tkinter import messagebox
    from drive_belt_chain_calc import (
        ROLLER_CHAIN_SPECS,
        TIMING_BELT_SPECS,
        calculate_flat_conveyor_belt,
        calculate_roller_chain_drive,
        calculate_timing_belt_drive,
    )

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('链条 / 同步带 / 输送皮带周长、节数与张紧槽计算器')
    dlg.geometry('800x520')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(2, weight=1)

    mode_var = tk.StringVar(value=initial_mode if initial_mode in {'roller_chain', 'timing_belt', 'flat_belt'} else 'roller_chain')
    chain_no_var = tk.StringVar(value='08B')
    rows_var = tk.StringVar(value='1')
    profile_var = tk.StringVar(value='HTD-5M')
    z1_var = tk.StringVar(value='15')
    z2_var = tk.StringVar(value='15')
    center_var = tk.StringVar(value='350')
    belt_w_var = tk.StringVar(value=f"{page._prefill_width_mm(fallback=600.0):g}")
    d_drive_var = tk.StringVar(value='113')
    d_tail_var = tk.StringVar(value='89')
    thk_var = tk.StringVar(value='2.0')
    stroke_var = tk.StringVar(value='40')
    mat_var = tk.StringVar(value='绿色PVC')
    qty_var = tk.StringVar(value='1')

    top_bar = tk.Frame(dlg, bg=t['SURFACE2'], padx=12, pady=8)
    top_bar.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
    tk.Label(top_bar, text='传动类型：', bg=t['SURFACE2'], fg=t['INK'], font=(page.family, 9, 'bold')).pack(side='left')
    for m_key, m_lbl in (
        ('roller_chain', '精密滚子链（防半目过渡节）'),
        ('timing_belt', '环形同步带（标准节长匹配）'),
        ('flat_belt', '输送平皮带（热硫化内周长）'),
    ):
        ttk.Radiobutton(top_bar, text=m_lbl, value=m_key, variable=mode_var, command=lambda: _rebuild_form()).pack(side='left', padx=(6, 8))

    form = tk.Frame(dlg, bg=t['SURFACE'], padx=12, pady=8)
    form.grid(row=1, column=0, sticky='ew', padx=12, pady=(0, 6))

    out_box = tk.Text(dlg, height=13, bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 9), relief='flat', padx=10, pady=8)
    out_box.grid(row=2, column=0, sticky='nsew', padx=12)

    res_holder: dict[str, Any] = {'data': {}}

    def _compute() -> dict[str, Any]:
        m = mode_var.get()
        try:
            q = max(1, int(qty_var.get().strip() or '1'))
            if m == 'roller_chain':
                res = calculate_roller_chain_drive(
                    chain_no=chain_no_var.get().strip(),
                    z1=int(z1_var.get().strip()),
                    z2=int(z2_var.get().strip()),
                    target_center_mm=float(center_var.get().strip()),
                    rows=int(rows_var.get().strip() or '1'),
                    qty=q,
                )
                lines = [
                    f"【滚子链偶数节反推】链号 {res['chain_no']}-{res['rows']} (节距 p={res['pitch_mm']:g} mm) · 速比 i={res['speed_ratio']:g}",
                    f"主动轮 Z1={res['z1']}T (分度圆 Φ{res['sprocket_d1_mm']} mm) · 从动轮 Z2={res['z2']}T (分度圆 Φ{res['sprocket_d2_mm']} mm)",
                    f"理论链节 Lp={res['theoretical_links']} → 强制圆整偶数节：{res['even_links']} 节（零半目过渡节，总长 {res['chain_length_mm']} mm）",
                    f"目标中心距 C0={res['target_center_mm']} mm → 反推精确中心距 C_exact={res['exact_center_mm']} mm（偏差 {res['center_delta_mm']:+.2f} mm）",
                    f"小轮包角：{res['small_sprocket_wrap_deg']}° · {res['slot_callout']}",
                ]
            elif m == 'timing_belt':
                res = calculate_timing_belt_drive(
                    profile=profile_var.get().strip(),
                    z1=int(z1_var.get().strip()),
                    z2=int(z2_var.get().strip()),
                    target_center_mm=float(center_var.get().strip()),
                    belt_width_mm=float(belt_w_var.get().strip()),
                    qty=q,
                )
                lines = [
                    f"【同步带标准长匹配】型号 {res['belt_code']} ({res['belt_teeth']} 齿 · 节距 {res['pitch_mm']:g} mm) · 速比 i={res['speed_ratio']:g}",
                    f"主动轮 Z1={res['z1']}T (节圆 Φ{res['pulley_d1_mm']} mm) · 从动轮 Z2={res['z2']}T (节圆 Φ{res['pulley_d2_mm']} mm)",
                    f"理论节线长 {res['theoretical_pitch_length_mm']} mm → 匹配标准带长 {res['selected_pitch_length_mm']} mm",
                    f"反推精确中心距 C_exact={res['exact_center_mm']} mm（相对目标 {res['center_delta_mm']:+.2f} mm） · 小轮啮合齿数：{res['teeth_in_mesh']} 齿",
                    res['slot_callout'],
                ]
            else:
                res = calculate_flat_conveyor_belt(
                    d_drive_mm=float(d_drive_var.get().strip()),
                    d_tail_mm=float(d_tail_var.get().strip()),
                    center_distance_mm=float(center_var.get().strip()),
                    belt_width_mm=float(belt_w_var.get().strip()),
                    thickness_mm=float(thk_var.get().strip()),
                    takeup_stroke_mm=float(stroke_var.get().strip()),
                    material=mat_var.get().strip(),
                    qty=q,
                )
                lines = [
                    f"【输送环形平皮带】采购规格：{res['ordering_callout']}",
                    f"主动滚筒 Φ{res['d_drive_mm']:g} · 改向滚筒 Φ{res['d_tail_mm']:g} · 机架标称中心距 {res['nominal_center_mm']:g} mm（套带安装位 {res['install_center_mm']:g} mm）",
                    f"下单内周长 Li={res['order_inner_length_mm']} mm · 节线周长 Lp={res['order_pitch_length_mm']} mm",
                    f"丝杆张紧单边行程：{res['takeup_stroke_mm']:g} mm（有效正向拉紧 {res['effective_tension_travel_mm']:g} mm / 建议最小 {res['recommended_min_stroke_mm']:g} mm）",
                ]
            lines.append('配套防漏买明细：' + ' ； '.join(f"{r['name']} [{r['spec']}] ×{r['qty']}" for r in res['bom_rows']))
            for w in res.get('warnings') or ():
                lines.append(f'⚠ {w}')
            lines.append('注：仅作工程选型参考，production_approved = False。')
            res_holder['data'] = res
            out_box.configure(state='normal')
            out_box.delete('1.0', 'end')
            out_box.insert('1.0', '\n'.join(lines))
            out_box.configure(state='disabled')
            has_rows = bool(res.get('bom_rows'))
            write_btn.configure(state='normal' if has_rows else 'disabled')
            find_3d_btn.configure(state='normal' if has_rows else 'disabled')
            return res
        except Exception as exc:
            messagebox.showerror('计算参数错误', str(exc), parent=dlg)
            return {}

    def _rebuild_form() -> None:
        for ch in form.winfo_children():
            ch.destroy()
        m = mode_var.get()
        if m == 'roller_chain':
            if float(center_var.get() or '350') > 1500:
                center_var.set('350')
            tk.Label(form, text='链号', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
            ttk.Combobox(form, textvariable=chain_no_var, values=tuple(ROLLER_CHAIN_SPECS.keys()), state='readonly', width=6).pack(side='left', padx=(3, 8))
            for lbl, var, w in (('排数', rows_var, 3), ('主动齿Z1', z1_var, 5), ('从动齿Z2', z2_var, 5), ('目标中心距C(mm)', center_var, 7), ('套数', qty_var, 4)):
                tk.Label(form, text=lbl, bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
                ttk.Entry(form, textvariable=var, width=w).pack(side='left', padx=(3, 8))
        elif m == 'timing_belt':
            if z1_var.get().strip() == '15':
                z1_var.set('20')
                z2_var.set('40')
            if float(belt_w_var.get() or '15') > 100:
                belt_w_var.set('15')
            tk.Label(form, text='齿形', bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
            ttk.Combobox(form, textvariable=profile_var, values=tuple(TIMING_BELT_SPECS.keys()), state='readonly', width=8).pack(side='left', padx=(3, 8))
            for lbl, var, w in (('小轮Z1', z1_var, 5), ('大轮Z2', z2_var, 5), ('目标中心距(mm)', center_var, 7), ('带宽(mm)', belt_w_var, 5), ('套数', qty_var, 4)):
                tk.Label(form, text=lbl, bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
                ttk.Entry(form, textvariable=var, width=w).pack(side='left', padx=(3, 8))
        else:
            if float(center_var.get() or '350') < 600:
                center_var.set(page.conveyor_len_var.get().strip() or '2000')
            if float(belt_w_var.get() or '15') < 100:
                belt_w_var.set(f"{page._prefill_width_mm(fallback=600.0):g}")
            for lbl, var, w in (
                ('主滚筒Φ', d_drive_var, 5),
                ('尾滚筒Φ', d_tail_var, 5),
                ('中心距(mm)', center_var, 7),
                ('带宽B(mm)', belt_w_var, 6),
                ('带厚(mm)', thk_var, 4),
                ('张紧行程(mm)', stroke_var, 5),
                ('材质', mat_var, 8),
                ('条数', qty_var, 3),
            ):
                tk.Label(form, text=lbl, bg=t['SURFACE'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
                ttk.Entry(form, textvariable=var, width=w).pack(side='left', padx=(2, 6))
        _compute()

    def _write_bom() -> None:
        res = res_holder.get('data') or {}
        if res.get('bom_rows'):
            page.ctx.navigate('delivery', {'append_bom_rows': res['bom_rows']})
            dlg.destroy()

    def _find_accessories_3d() -> None:
        res = res_holder.get('data') or {}
        if res.get('bom_rows'):
            _open_finder_for_bom_rows(page, dlg, res['bom_rows'])

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '重新核算周长与中心距', _compute, variant='primary', padx=12, pady=4, size=8).pack(side='left')
    write_btn = page.button(bot, '写入当前交付 BOM →', _write_bom, variant='accent', padx=12, pady=4, size=8)
    write_btn.pack(side='left', padx=(8, 0))
    find_3d_btn = page.button(bot, '查找这些配件 3D…', _find_accessories_3d, variant='chip', padx=10, pady=4, size=8)
    find_3d_btn.pack(side='left', padx=(8, 0))
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _rebuild_form()
    return res_holder['data']


def open_pneumatic_kit_dialog(page: Any, *, initial_cylinders: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """打开多工位气动回路 ANR 耗气量核算与气管/调速阀/磁性开关/阀岛防漏买汇总弹窗。"""
    from tkinter import messagebox
    from pneumatic_kit_rollup import rollup_pneumatic_kit

    tk, ttk = page.tk, page.ttk
    t = page.tokens
    dlg = tk.Toplevel(page.frame)
    dlg.title('气动回路耗气量校核 & 气管/接头/磁开/阀岛防漏买配套生成')
    dlg.geometry('860x560')
    dlg.configure(bg=t['BG'])
    dlg.transient(page.frame.winfo_toplevel())
    dlg.columnconfigure(0, weight=1)
    dlg.rowconfigure(2, weight=1)

    stations: list[dict[str, Any]] = [
        dict(r)
        for r in (
            initial_cylinders
            or [
                {'name': '阻挡气缸', 'kind': 'guided', 'bore_mm': 32.0, 'stroke_mm': 50.0, 'cycles_per_min': 15.0, 'qty': 2, 'sensors_per_cyl': 2},
                {'name': '顶升移载缸', 'kind': 'compact', 'bore_mm': 50.0, 'stroke_mm': 80.0, 'cycles_per_min': 10.0, 'qty': 1, 'sensors_per_cyl': 2},
            ]
        )
    ]

    p_var = tk.StringVar(value='0.5')
    sets_var = tk.StringVar(value='1')
    st_name_var = tk.StringVar(value='推包气缸')
    st_kind_var = tk.StringVar(value='standard')
    st_bore_var = tk.StringVar(value='40')
    st_stroke_var = tk.StringVar(value='200')
    st_cpm_var = tk.StringVar(value='8')
    st_qty_var = tk.StringVar(value='1')
    res_holder: dict[str, Any] = {'data': {}}

    top = tk.Frame(dlg, bg=t['SURFACE2'], padx=10, pady=8)
    top.grid(row=0, column=0, sticky='ew', padx=12, pady=(10, 4))
    for lbl, var, w in (('供气压力(MPa)', p_var, 5), ('整机台套', sets_var, 4), ('工位名', st_name_var, 10)):
        tk.Label(top, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(top, textvariable=var, width=w).pack(side='left', padx=(2, 7))
    tk.Label(top, text='缸型', bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
    ttk.Combobox(top, textvariable=st_kind_var, values=('standard', 'compact', 'guided', 'rodless'), state='readonly', width=8).pack(side='left', padx=(2, 7))
    for lbl, var, w in (('缸径Φ', st_bore_var, 4), ('行程S', st_stroke_var, 5), ('次/min', st_cpm_var, 4), ('数量', st_qty_var, 3)):
        tk.Label(top, text=lbl, bg=t['SURFACE2'], fg=t['INK2'], font=(page.family, 8)).pack(side='left')
        ttk.Entry(top, textvariable=var, width=w).pack(side='left', padx=(2, 6))

    mid = tk.Frame(dlg, bg=t['SURFACE'], padx=8, pady=6)
    mid.grid(row=1, column=0, sticky='ew', padx=12, pady=(0, 4))
    mid.columnconfigure(0, weight=1)
    cols = ('name', 'kind', 'bore', 'stroke', 'cpm', 'qty', 'push_n', 'air', 'port')
    tree = ttk.Treeview(mid, columns=cols, show='headings', height=5)
    for ck, ct, cw in (
        ('name', '工位名称', 120),
        ('kind', '类型', 70),
        ('bore', '缸径(mm)', 68),
        ('stroke', '行程(mm)', 68),
        ('cpm', '节拍(/min)', 75),
        ('qty', '台数', 50),
        ('push_n', '70%安全推力(N)', 105),
        ('air', '平均耗气(L/min)', 105),
        ('port', '推荐支管/节流阀', 135),
    ):
        tree.heading(ck, text=ct, anchor='w')
        tree.column(ck, width=cw, anchor='w', stretch=(ck in {'name', 'port'}))
    tree.grid(row=0, column=0, sticky='ew')

    out_box = tk.Text(dlg, height=10, bg=t['SURFACE'], fg=t['INK'], font=(page.mono_family, 9), relief='flat', padx=10, pady=8)
    out_box.grid(row=2, column=0, sticky='nsew', padx=12)

    def _recalc() -> dict[str, Any]:
        try:
            res = rollup_pneumatic_kit(
                stations,
                supply_pressure_mpa=float(p_var.get().strip() or '0.5'),
                sets_qty=max(1, int(sets_var.get().strip() or '1')),
            )
        except Exception as exc:
            messagebox.showerror('气动核算错误', str(exc), parent=dlg)
            return {}
        res_holder['data'] = res
        tree.delete(*tree.get_children())
        for idx, st in enumerate(res['stations']):
            tree.insert(
                '',
                'end',
                iid=str(idx),
                values=(
                    st['name'],
                    st['kind'],
                    f"{st['bore_mm']:g}",
                    f"{st['stroke_mm']:g}",
                    f"{st['cycles_per_min']:g}",
                    st['qty'],
                    f"{st['safe_load_70pct_n']:g}",
                    f"{st['avg_air_l_min_anr']:.2f}",
                    f"{st['branch_tube']} / {st['speed_controller']}",
                ),
            )
        sm = res['summary']
        lines = [
            f"整机气源总览（P={res['supply_pressure_mpa']:g} MPa · 单机 {sm['total_cylinders_per_machine']} 支气缸）："
            f"平均耗气 {sm['avg_air_l_min_anr']:.2f} L/min (ANR) · 并发峰值 {sm['peak_air_l_min_anr']:.1f} L/min (ANR)",
            f"推荐主干气管：{sm['recommended_main_tube']} · 推荐气源二联件：{sm['recommended_frl']}",
            f"推荐汇流板阀岛：{sm['valve_manifold_stations']} 位底座（含 {sm['spare_valve_stations']} 位盲板预留） · 磁性开关共 {sm['total_sensors_per_machine']} 只/台",
            '防漏买配套 BOM 明细：',
        ]
        for r in res['bom_rows']:
            lines.append(f"  • {r['name']} | {r['spec']} | ×{r['qty']}")
        for w in res.get('warnings') or ():
            lines.append(f'⚠ {w}')
        lines.append('注：仅作采购与气源估算参考，production_approved = False。')
        out_box.configure(state='normal')
        out_box.delete('1.0', 'end')
        out_box.insert('1.0', '\n'.join(lines))
        out_box.configure(state='disabled')
        return res

    def _add_station() -> None:
        try:
            stations.append({
                'name': st_name_var.get().strip() or f'工位{len(stations) + 1}',
                'kind': st_kind_var.get().strip() or 'standard',
                'bore_mm': float(st_bore_var.get().strip()),
                'stroke_mm': float(st_stroke_var.get().strip()),
                'cycles_per_min': float(st_cpm_var.get().strip() or '10'),
                'qty': max(1, int(st_qty_var.get().strip() or '1')),
                'sensors_per_cyl': 2,
            })
            _recalc()
        except Exception as exc:
            messagebox.showerror('添加工位失败', str(exc), parent=dlg)

    def _remove_selected() -> None:
        sel = tree.selection()
        if not sel or len(stations) <= 1:
            return
        idx = int(sel[0])
        if 0 <= idx < len(stations):
            stations.pop(idx)
            _recalc()

    def _write_bom() -> None:
        res = res_holder.get('data') or {}
        if res.get('bom_rows'):
            page.ctx.navigate('delivery', {'append_bom_rows': res['bom_rows']})
            dlg.destroy()

    def _find_accessories_3d() -> None:
        res = res_holder.get('data') or {}
        if res.get('bom_rows'):
            _open_finder_for_bom_rows(page, dlg, res['bom_rows'])

    page.button(top, '+ 添加气缸', _add_station, variant='accent', padx=8, pady=2, size=8).pack(side='left', padx=(2, 4))
    page.button(top, '删除选中', _remove_selected, variant='chip', padx=7, pady=2, size=8).pack(side='left')

    bot = tk.Frame(dlg, bg=t['BG'], padx=12, pady=8)
    bot.grid(row=3, column=0, sticky='ew')
    page.button(bot, '重新汇总耗气与辅件', _recalc, variant='primary', padx=12, pady=4, size=8).pack(side='left')
    page.button(bot, '写入当前交付 BOM →', _write_bom, variant='accent', padx=12, pady=4, size=8).pack(side='left', padx=(8, 0))
    page.button(bot, '查找这些配件 3D…', _find_accessories_3d, variant='chip', padx=10, pady=4, size=8).pack(side='left', padx=(8, 0))
    page.button(bot, '关闭', dlg.destroy, variant='chip', padx=10, pady=4, size=8).pack(side='right')

    _recalc()
    return res_holder['data']
