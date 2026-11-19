"""Order preflight window. File reads run independently of the CAD queue."""
import json
import os
from queue import Empty, Queue
from threading import Thread


def open_order_preflight(parent, open_dxf, journal, *, open_master=None, sw_exe=""):
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk
    from order_preflight import inspect_order

    window = tk.Toplevel(parent)
    window.title('整单预检')
    window.geometry('1050x650')
    body = ttk.Frame(window, padding=14)
    body.pack(fill='both', expand=True)
    body.columnconfigure(1, weight=1)
    body.rowconfigure(3, weight=1)
    order = tk.StringVar()
    converted = tk.StringVar()
    standard_library = tk.StringVar()
    check_native = tk.BooleanVar(value=False)
    cad_program = tk.StringVar(value=sw_exe)
    status = tk.StringVar(value='选择订单文件夹。若 DWG 已转换，可同时选择 DXF 副本所在文件夹。')
    report = None
    queue = Queue()
    relink = {'busy': False, 'plan': None, 'result': None}

    def select_folder(variable):
        selected = filedialog.askdirectory(parent=window)
        if selected:
            variable.set(selected)

    for row, (label, variable) in enumerate((('订单文件夹', order), ('转换后的 DXF（可选）', converted))):
        ttk.Label(body, text=label).grid(row=row, column=0, sticky='w', pady=4)
        ttk.Entry(body, textvariable=variable).grid(row=row, column=1, sticky='ew', padx=8)
        ttk.Button(body, text='选择', command=lambda v=variable: select_folder(v)).grid(row=row, column=2)

    ttk.Label(body, textvariable=status).grid(row=2, column=1, sticky='w', padx=8)
    columns = ('file', 'category', 'issue')
    tree = ttk.Treeview(body, columns=columns, show='headings', selectmode='browse')
    for key, label, width in (('file', '文件', 340), ('category', '类别线索', 115), ('issue', '待核对事项', 470)):
        tree.heading(key, text=label, anchor='w')
        tree.column(key, width=width, stretch=key != 'category')
    tree.grid(row=3, column=0, columnspan=2, sticky='nsew', pady=8)
    scroll = ttk.Scrollbar(body, orient='vertical', command=tree.yview)
    scroll.grid(row=3, column=2, sticky='ns', pady=8)
    tree.configure(yscrollcommand=scroll.set)
    detail = tk.Text(body, height=6, wrap='word', state='disabled')
    detail.grid(row=4, column=0, columnspan=3, sticky='ew', pady=(0,8))
    actions = ttk.Frame(body)
    actions.grid(row=5, column=0, columnspan=3, sticky='ew')

    def current():
        selected = tree.selection()
        return report['files'][int(selected[0])] if report and selected else None

    def sync(_event=None):
        row = current()
        view.configure(state='normal' if row and row.get('preview_dxf') else 'disabled')
        folder.configure(state='normal' if row else 'disabled')
        plan = relink['plan']
        result = relink['result']
        selected_source = row and row['path']
        can_plan = row and row.get('source_sha256') and row.get('reference_audit', {}).get('dependency_count')
        prepare.configure(state='normal' if can_plan and not relink['busy'] else 'disabled')
        apply.configure(state='normal' if plan and plan['source_assembly'] == selected_source and not relink['busy'] else 'disabled')
        register.configure(state='normal' if open_master and result and result['source_assembly'] == selected_source
                           and result['status'] == 'ready_for_master_review' and not relink['busy'] else 'disabled')
        detail.configure(state='normal')
        detail.delete('1.0', 'end')
        if row:
            detail.insert('end', row['path'] + '\n')
            for issue in row['issues']:
                detail.insert('end', '• ' + issue + '\n')
            for key in ('missing_references', 'external_references'):
                for item in row.get('reference_audit', {}).get(key, []):
                    detail.insert('end', f"{item['name']}　{item['path']}\n")
                    for candidate in item.get('same_name_candidates', []):
                        detail.insert('end', f'  同名候选：{candidate}\n')
                    for candidate in item.get('standard_library_candidates', []):
                        detail.insert('end', f'  标准件库候选：{candidate}\n')
            for note in row.get('notes', []):
                detail.insert('end', f"{note['layout']} / 实体 {note['handle']} / {note['position_mm']}　{note['text']}\n")
        if plan and plan['source_assembly'] == selected_source:
            detail.insert('end', '\n副本重链方案（同名候选需人工核对）\n')
            for item in plan['candidates'].values():
                detail.insert('end', f"{item['old_path']} → {item['path']}\n")
            for item in plan['unresolved']:
                detail.insert('end', f"{item['path']}：{item['reason']}\n")
        if result and result['source_assembly'] == selected_source:
            detail.insert('end', f"\n副本：{result['copy_assembly']}\n")
            for item in result['remaining_references']:
                detail.insert('end', f"仍待处理：{item['old_path']} → {item['reason']}\n")
            for name in result.get('duplicate_model_names', []):
                detail.insert('end', f"副本中有多份同名模型：{name}\n")
        detail.configure(state='disabled')

    def scan():
        nonlocal report
        path, support = order.get().strip(), converted.get().strip()
        check, library = check_native.get(), standard_library.get()
        executable = cad_program.get().strip()
        if not path:
            messagebox.showerror('请选择订单文件夹', '先选择需要预检的目录。', parent=window)
            return
        report = None
        relink.update(plan=None, result=None)
        tree.delete(*tree.get_children())
        sync()
        start.configure(state='disabled')
        save.configure(state='disabled')
        status.set('正在只读检查订单文件…')

        def worker():
            try:
                report = inspect_order(path, support, check_native=check, standard_directory=library, sw_exe=executable)
                report['selected_standard_library'] = library
                queue.put((report, None))
            except Exception as error:
                queue.put((None, error))

        def poll():
            nonlocal report
            try:
                report, error = queue.get_nowait()
            except Empty:
                window.after(100, poll)
                return
            start.configure(state='normal')
            if error:
                status.set('预检失败，查看提示。')
                journal.exception('order_preflight_failed', error)
                messagebox.showerror('预检失败', str(error), parent=window)
                return
            categories = {'sheet':'钣金', 'tube':'方管', 'turned':'车件', 'roller':'滚筒',
                          'weldment':'焊件', 'assembly':'总装'}
            for index, row in enumerate(report['files']):
                tree.insert('', 'end', iid=str(index), values=(row['relative'],
                    categories.get(row['category_hint'], row['format'].upper()), '；'.join(row['issues'])))
            status.set(f"共 {len(report['files'])} 个文件，{report['review_count']} 个待核对。")
            journal.record('order_preflight_complete', order=report['order_folder'],
                           review_count=report['review_count'], counts=report['format_counts'])
            save.configure(state='normal')

        Thread(target=worker, daemon=True).start()
        window.after(100, poll)

    def save_report():
        from pathlib import Path
        path = filedialog.asksaveasfilename(parent=window, defaultextension='.json',
                                            initialfile='整单预检.json', filetypes=[('预检报告', '*.json')])
        if path:
            try:
                with Path(path).open('x', encoding='utf-8') as stream:
                    json.dump(report, stream, ensure_ascii=False, indent=2)
            except OSError as error:
                messagebox.showerror('保存失败', str(error), parent=window)

    start = ttk.Button(body, text='开始预检', command=scan)
    start.grid(row=2, column=0, sticky='w')
    view = ttk.Button(actions, text='查看选中 DXF', state='disabled',
                      command=lambda: open_dxf(current()['preview_dxf']))
    view.pack(side='left')
    from pathlib import Path
    folder = ttk.Button(actions, text='打开所在文件夹', state='disabled',
                        command=lambda: os.startfile(str(Path(current()['path']).parent)))
    folder.pack(side='left', padx=8)
    ttk.Checkbutton(actions, text='读取 SolidWorks 装配引用', variable=check_native).pack(side='left', padx=8)
    def select_library():
        select_folder(standard_library)
        if standard_library.get():
            check_native.set(True)
            status.set('已选标准件库。开始预检后会列出同名候选。')

    ttk.Button(actions, text='选择标准件库…', command=select_library).pack(side='left', padx=8)
    def choose_executable():
        executable = filedialog.askopenfilename(parent=window, title='选择 SLDWORKS.exe',
                                                filetypes=[('SolidWorks', 'SLDWORKS.exe')])
        if executable:
            cad_program.set(executable)
            check_native.set(True)
            status.set('已选择 SolidWorks，将在独立会话中读取装配引用。')
        return executable

    ttk.Button(actions, text='选择 SolidWorks…', command=choose_executable).pack(side='left', padx=8)
    flow = ttk.Frame(body)
    flow.grid(row=6, column=0, columnspan=3, sticky='ew', pady=(6, 0))

    def run_step(operation, on_success):
        relink['busy'] = True
        start.configure(state='disabled')
        sync()

        def worker():
            try:
                queue.put((operation(), None))
            except Exception as error:
                queue.put((None, error))

        def poll():
            try:
                value, error = queue.get_nowait()
            except Empty:
                window.after(100, poll)
                return
            relink['busy'] = False
            start.configure(state='normal')
            if error:
                status.set('处理失败，请查看提示和副本目录中的记录。')
                journal.exception('order_relink_failed', error)
                messagebox.showerror('副本准备失败', str(error), parent=window)
            else:
                on_success(value)
            sync()

        Thread(target=worker, daemon=True).start()
        window.after(100, poll)

    def prepare_relink():
        from order_relink import propose_order_relink

        selected, source_report = current(), report
        if not selected:
            return
        relink.update(plan=None, result=None)
        status.set('正在锁定原件和候选文件哈希…')

        def accept(plan):
            relink['plan'] = plan
            status.set(f"已列 {len(plan['candidates'])} 个同名候选，{len(plan['unresolved'])} 个待确认路径。请在下方逐项核对。")

        run_step(lambda: propose_order_relink(source_report, selected,
                                             source_report.get('selected_standard_library')), accept)

    def apply_relink():
        from order_relink import run_order_relink

        plan = relink['plan']
        folder = filedialog.askdirectory(parent=window, title='选择订单与标准件库以外的副本存放位置')
        if not folder:
            return
        executable = cad_program.get().strip() or choose_executable()
        if not executable:
            return
        from uuid import uuid4
        destination = Path(folder) / (Path(plan['source_assembly']).stem + '-重链-' + uuid4().hex[:8])
        if not messagebox.askyesno('确认制作重链副本',
                                   f"已核对 {len(plan['candidates'])} 个同名候选。"
                                   f"确认在新目录内重链？\n{destination}",
                                   parent=window):
            return
        relink['result'] = None
        status.set('正在创建装配副本并读回引用路径…')

        def accept(result):
            relink['result'] = result
            ready = result['status'] == 'ready_for_master_review'
            status.set('引用已隔离，可以进入母体映射。仍需复核配置和配合。' if ready
                       else f"副本待复核，尚有 {len(result['remaining_references'])} 条未隔离引用。")
            journal.record('order_relink_complete', order=plan['order_folder'],
                           status=result['status'], result_directory=str(destination))

        run_step(lambda: run_order_relink(plan, destination, executable,
                                         approved_sha256=plan['plan_sha256']), accept)

    def register_master():
        from order_relink import verify_relinked_master

        result = relink['result']
        status.set('正在核对副本模型哈希…')

        def accept(path):
            status.set('副本哈希一致。请在母体映射中扫描并确认配置和尺寸。')
            open_master(path, sw_exe=cad_program.get().strip())

        run_step(lambda: verify_relinked_master(result), accept)

    prepare = ttk.Button(flow, text='1. 核对重链候选', command=prepare_relink, state='disabled')
    prepare.pack(side='left')
    apply = ttk.Button(flow, text='2. 创建重链副本', command=apply_relink, state='disabled')
    apply.pack(side='left', padx=8)
    register = ttk.Button(flow, text='3. 继续母体建档', command=register_master, state='disabled')
    register.pack(side='left')
    save = ttk.Button(actions, text='保存预检清单', state='disabled', command=save_report)
    save.pack(side='right')
    tree.bind('<<TreeviewSelect>>', sync)
    return window
