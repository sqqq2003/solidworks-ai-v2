"""Workbench entry for an explicitly reviewed SolidWorks part resize."""
from datetime import datetime
from pathlib import Path
from queue import Empty, Queue
import os
from threading import Thread


def open_existing_part_resize(parent, sw_exe, journal):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from existing_part_resize import call_resize_worker
    from factory_part_templates import (list_part_templates, register_part_template,
                                        require_current_template, templates_directory)

    window = tk.Toplevel(parent)
    window.title('原件改型')
    window.geometry('710x420')
    window.transient(parent)
    body = ttk.Frame(window, padding=16)
    body.pack(fill='both', expand=True)
    body.columnconfigure(1, weight=1)

    source = tk.StringVar()
    executable = tk.StringVar(value=sw_exe)
    target = tk.StringVar()
    dimension = tk.StringVar()
    policy = tk.StringVar(value='保持两端局部位置')
    status = tk.StringVar(value='选择滚筒或打孔方管的 .SLDPRT 原件。请先在 SolidWorks 中保存并关闭其他文档。')
    messages = Queue()
    state = {'preview': None, 'output': None, 'busy': False, 'delta': None, 'template': None, 'comparison': None}
    ttk.Label(body, text='SolidWorks 原件').grid(row=0, column=0, sticky='w', pady=6)
    ttk.Entry(body, textvariable=source, state='readonly').grid(row=0, column=1, sticky='ew', padx=8)
    ttk.Label(body, text='SolidWorks 程序').grid(row=1, column=0, sticky='w', pady=6)
    ttk.Entry(body, textvariable=executable, state='readonly').grid(row=1, column=1, sticky='ew', padx=8)
    ttk.Label(body, text='驱动尺寸').grid(row=2, column=0, sticky='w', pady=6)
    choices = ttk.Combobox(body, textvariable=dimension, state='readonly')
    choices.grid(row=2, column=1, sticky='ew', padx=8)
    ttk.Label(body, text='目标总长（mm）').grid(row=3, column=0, sticky='w', pady=6)
    ttk.Entry(body, textvariable=target, width=18).grid(row=3, column=1, sticky='w', padx=8)
    ttk.Label(body, text='轴端 / 孔位核对方式').grid(row=4, column=0, sticky='w', pady=6)
    ttk.Combobox(body, textvariable=policy, state='readonly', values=(
        '保持两端局部位置', '孔组保持居中')).grid(row=4, column=1, sticky='w', padx=8)
    ttk.Label(body, textvariable=status, wraplength=650, justify='left').grid(
        row=6, column=0, columnspan=3, sticky='w', pady=16)

    def set_busy(busy):
        state['busy'] = busy
        browse.configure(state='disabled' if busy else 'normal')
        browse_exe.configure(state='disabled' if busy else 'normal')
        load_template.configure(state='disabled' if busy else 'normal')
        save_template.configure(state='disabled' if busy or state['preview'] is None else 'normal')
        preview_button.configure(state='disabled' if busy or not source.get() else 'normal')
        generate.configure(state='disabled' if busy or state['preview'] is None else 'normal')
        folder.configure(state='disabled' if busy or state['output'] is None else 'normal')
        compare.configure(state='normal' if not busy and state['comparison'] is not None else 'disabled')

    def set_length_change(delta):
        if state['busy']:
            return False
        state['delta'] = delta
        reviewed = state['preview']
        if reviewed:
            target.set(f"{reviewed['span_mm'][reviewed['axis']] + delta:g}")
        else:
            target.set('')
            status.set(f'已记录长度变化 {delta:+g} mm，请选择并预览原件。')
        return True

    window.set_length_change = set_length_change

    def choose():
        selected = filedialog.askopenfilename(parent=window, filetypes=[('SolidWorks 零件', '*.sldprt')])
        if selected:
            source.set(selected)
            state.update(preview=None, output=None, template=None, comparison=None)
            choices.configure(values=[])
            dimension.set('')
            status.set('点击预览，读取当前配置、实体总长及候选驱动尺寸。')
            set_busy(False)

    def store_template():
        from tkinter import simpledialog
        preview = state['preview']
        name = simpledialog.askstring('保存工厂模板', '模板名称', parent=window, initialvalue=Path(source.get()).stem)
        if not name:
            return
        revision = simpledialog.askstring('保存工厂模板', '模板版次', parent=window, initialvalue='01')
        if not revision:
            return
        try:
            entry = register_part_template(templates_directory(), name=name, revision=revision,
                                           preview=preview, dimension=dimension.get(), policy=policy.get())
        except (OSError, ValueError) as error:
            messagebox.showerror('模板保存失败', str(error), parent=window)
            return
        status.set(f"已保存模板 {entry['name']} · {entry['revision']}。")
        journal.record('factory_part_template_saved', name=entry['name'], revision=entry['revision'])

    def select_template():
        rows = list_part_templates(templates_directory())
        if not rows:
            messagebox.showinfo('工厂模板', '读取一份原件并选择驱动尺寸后，即可保存模板。', parent=window)
            return
        picker = tk.Toplevel(window)
        picker.title('选择工厂模板')
        picker.transient(window)
        picker.grab_set()
        entries = tk.Listbox(picker, width=65, height=12, exportselection=False)
        entries.pack(fill='both', expand=True, padx=12, pady=12)
        for row in rows:
            entries.insert('end', f"{row['name']} · {row['revision']}　{Path(row['source']).name}")

        def apply():
            if not entries.curselection():
                return
            template = rows[entries.curselection()[0]]
            try:
                path = require_current_template(template)
            except (OSError, ValueError) as error:
                messagebox.showerror('模板需复核', str(error), parent=picker)
                return
            source.set(str(path))
            state.update(preview=None, output=None, template=template, comparison=None)
            choices.configure(values=[])
            dimension.set('')
            policy.set(template['policy'])
            status.set('已选择工厂模板。读取并预览，核对当前配置和驱动尺寸。')
            set_busy(False)
            picker.destroy()

        ttk.Button(picker, text='使用模板', command=apply).pack(pady=(0, 10))
        entries.bind('<Double-1>', lambda event: apply())

    def choose_executable():
        path = filedialog.askopenfilename(parent=window, filetypes=[('SolidWorks 程序', 'SLDWORKS.exe')])
        if path:
            executable.set(path)
            state.update(preview=None, output=None, comparison=None)
            choices.configure(values=[])
            dimension.set('')
            set_busy(False)

    def dispatch(kind, action):
        state['comparison'] = None
        set_busy(True)
        status.set('正在读取原件…' if kind == 'preview' else '正在改长副本并重开核对…')

        def run():
            try:
                messages.put((action(), None))
            except Exception as error:
                messages.put((None, error))

        def poll():
            try:
                result, error = messages.get_nowait()
            except Empty:
                window.after(100, poll)
                return
            if error:
                journal.exception('existing_part_resize_failed', error, phase=kind)
                status.set(str(error))
            elif kind == 'preview':
                state['preview'] = result
                names = tuple(result['candidates'])
                choices.configure(values=names)
                dimension.set(names[0] if len(names) == 1 else '')
                template = state['template']
                if template is not None:
                    if (result['source_sha256'] != template['source_sha256']
                            or result['configuration'] != template['configuration']
                            or template['dimension'] not in names):
                        state['preview'] = None
                        dimension.set('')
                        status.set('模板来源、配置或驱动尺寸与实机读回不一致。请重新选择原件。')
                        set_busy(False)
                        return
                    dimension.set(template['dimension'])
                length = result['span_mm'][result['axis']]
                if state['delta'] is not None:
                    target.set(f"{length + state['delta']:g}")
                status.set(f"当前配置 {result['configuration']}，实体总长 {length:g} mm。请选择驱动尺寸和核对方式。")
            else:
                state['output'] = str(Path(result['copy']).parent)
                state['comparison'] = result.get('comparison')
                journal.record('existing_part_resize_finished', result=result)
                labels = dict(verified='保存重开核对通过', needs_review='副本已生成，部分核对未通过',
                              failed='改型失败')
                failed = [name for name, passed in result.get('checks', {}).items() if not passed]
                detail = result.get('error') or '、'.join({
                    'length': '总长', 'section': '截面', 'topology': '实体拓扑',
                    'cylindrical_interfaces': '轴端或孔位', 'configuration': '配置',
                    'dimension': '驱动尺寸', 'source_hash': '原件版本',
                }.get(name, name) for name in failed)
                status.set(labels[result['status']] + ('。' + detail if detail else '') + '\n' + state['output'])
            set_busy(False)

        Thread(target=run, daemon=True).start()
        window.after(100, poll)

    def inspect():
        path, program = source.get(), executable.get()
        if not program:
            messagebox.showerror('请选择 SolidWorks', '请选择已运行的 SLDWORKS.exe。', parent=window)
            return
        state.update(preview=None, output=None)
        dispatch('preview', lambda: call_resize_worker('preview', path, program))

    def create():
        reviewed = state['preview']
        name, check_policy, program = dimension.get(), policy.get(), executable.get()
        try:
            import math
            length = float(target.get())
            if not math.isfinite(length) or length <= 0 or name not in reviewed['candidates']:
                raise ValueError()
        except ValueError:
            messagebox.showerror('请核对尺寸', '请选择驱动尺寸并输入有效的目标总长。', parent=window)
            return
        destination = filedialog.askdirectory(parent=window, title='选择结果保存位置')
        if not destination:
            return
        root = Path(destination) / ('原件改型-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
        if messagebox.askyesno('确认改长副本',
                              f"{Path(reviewed['source']).name}\n{name}  {reviewed['candidates'][name]:g} → {length:g} mm\n{check_policy}",
                              parent=window):
            dispatch('generate', lambda: call_resize_worker('resize', reviewed, name, length, check_policy == '孔组保持居中', str(root), program))

    browse = ttk.Button(body, text='选择原件', command=choose)
    browse.grid(row=0, column=2)
    browse_exe = ttk.Button(body, text='选择程序', command=choose_executable)
    browse_exe.grid(row=1, column=2)
    preview_button = ttk.Button(body, text='读取并预览', command=inspect)
    preview_button.grid(row=2, column=2, sticky='ew')
    generate = ttk.Button(body, text='生成并核对副本', command=create)
    generate.grid(row=5, column=1, sticky='w', padx=8, pady=10)
    folder = ttk.Button(body, text='打开结果目录', command=lambda: os.startfile(state['output']))
    folder.grid(row=5, column=2)
    load_template = ttk.Button(body, text='工厂模板库', command=select_template)
    load_template.grid(row=7, column=0, sticky='w')
    save_template = ttk.Button(body, text='保存为工厂模板', command=store_template)
    save_template.grid(row=7, column=1, sticky='w', padx=8)
    compare = ttk.Button(body, text='查看改型前后差异', command=lambda: show_resize_comparison(window, state['comparison']))
    compare.grid(row=7, column=2)
    window.protocol('WM_DELETE_WINDOW', lambda: None if state['busy'] else window.destroy())
    set_busy(False)
    return window


def show_resize_comparison(parent, comparison):
    import tkinter as tk
    from tkinter import ttk

    window = tk.Toplevel(parent)
    window.title('原件改型差异')
    window.geometry('840x410')
    aligned = '中心对齐' if comparison['alignment'] == 'center' else '始端对齐'
    ttk.Label(window, text=f"{comparison['axis']}–{comparison['transverse']} 投影包络与圆柱面中心 · {aligned}").pack(anchor='w', padx=16, pady=10)
    ttk.Label(window, text='蓝色为原件，橙色为副本。方框为实测包络，圆点仅表示圆柱面中心。').pack(anchor='w', padx=16)
    canvas = tk.Canvas(window, background='white')
    canvas.pack(fill='both', expand=True, padx=16, pady=10)

    def draw(_event=None):
        canvas.delete('all')
        original = comparison['original']
        resized = comparison['resized']
        ax, ay, bx, by = original['bounds_mm']
        cx, cy, dx, dy = resized['bounds_mm']
        lowx, highx = min(ax, cx), max(bx, dx)
        lowy, highy = min(ay, cy), max(by, dy)
        scale = min(max(1, canvas.winfo_width() - 70) / max(1, highx - lowx),
                    max(1, canvas.winfo_height() - 80) / max(1, highy - lowy))

        def point(x, y):
            return 30 + (x - lowx) * scale, 25 + (highy - y) * scale

        for data, color, dashed in ((original, '#1565a6', None), (resized, '#be5b16', (6, 3))):
            x0, y0, x1, y1 = data['bounds_mm']
            canvas.create_rectangle(*point(x0, y0), *point(x1, y1), outline=color, dash=dashed, width=2)
            for x, y, diameter in data['cylinder_markers']:
                px, py = point(x, y)
                item = canvas.create_oval(px-4, py-4, px+4, py+4, outline=color, width=2)
                canvas.tag_bind(item, '<Enter>', lambda event, d=diameter, x=x, y=y:
                                labels.set(f"Φ{d:g} mm，投影中心 ({x:g}, {y:g}) mm"))
        canvas.create_text(30, canvas.winfo_height()-25, anchor='w',
                           text=f"轴向总长 {bx-ax:g} → {dx-cx:g} mm", fill='#222222')

    labels = tk.StringVar(value='将鼠标移到圆点上可查看直径和位置。')
    ttk.Label(window, textvariable=labels).pack(anchor='w', padx=16, pady=(0,12))
    canvas.bind('<Configure>', draw)
    return window
