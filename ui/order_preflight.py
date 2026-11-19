"""Order preflight window. File reads run independently of the CAD queue."""
import json
import os
from queue import Empty, Queue
from threading import Thread


def open_order_preflight(parent, open_dxf, journal):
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
    status = tk.StringVar(value='选择订单文件夹。若 DWG 已转换，可同时选择 DXF 副本所在文件夹。')
    report = None
    queue = Queue()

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
        detail.configure(state='disabled')

    def scan():
        nonlocal report
        path, support = order.get().strip(), converted.get().strip()
        check, library = check_native.get(), standard_library.get()
        if not path:
            messagebox.showerror('请选择订单文件夹', '先选择需要预检的目录。', parent=window)
            return
        report = None
        tree.delete(*tree.get_children())
        sync()
        start.configure(state='disabled')
        save.configure(state='disabled')
        status.set('正在只读检查订单文件…')

        def worker():
            try:
                queue.put((inspect_order(path, support, check_native=check, standard_directory=library), None))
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
    save = ttk.Button(actions, text='保存预检清单', state='disabled', command=save_report)
    save.pack(side='right')
    tree.bind('<<TreeviewSelect>>', sync)
    return window
