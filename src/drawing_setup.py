"""Small drawing setup dialog; no CAD launch until explicitly requested."""
import json
import os
from pathlib import Path
import subprocess
import sys
import uuid


def load_drawing_details(path, model):
    """A mismatched detail plan fails before launching the CAD worker."""
    import hashlib
    from ql5050px.drawing_details import validate_details
    model=Path(model).resolve();path=Path(path).resolve()
    if model.suffix.lower()!='.sldprt':raise ValueError('尺寸与标题栏方案目前只支持独立零件。')
    if not path.is_file() or path.stat().st_size>256*1024:raise ValueError('请选择不超过 256 KB 的出图方案 JSON。')
    try:details=json.loads(path.read_text(encoding='utf-8-sig'))
    except (UnicodeError,json.JSONDecodeError) as error:raise ValueError('出图方案不是有效的 UTF-8 JSON。') from error
    return validate_details(details,hashlib.sha256(model.read_bytes()).hexdigest())


def drawing_defaults(stored=None,context=None,*,output_parent=None):
    """Reuse existing paths only; each launch always receives a fresh output."""
    stored=stored if isinstance(stored,dict) else {}
    context=context if isinstance(context,dict) else {}
    result=dict(models='',assembly='',sw_exe='')
    for key,suffixes in (('assembly',{'.sldasm','.sldprt'}),('sw_exe',{'.exe'})):
        for values in (context,stored):
            value=values.get(key)
            if not isinstance(value,str) or not value.strip():continue
            path=Path(value).expanduser()
            if path.is_file() and path.suffix.lower() in suffixes and (key!='sw_exe' or path.name.lower()=='sldworks.exe'):
                result[key]=str(path.resolve());break
    if result['assembly']:
        assembly=Path(result['assembly']);result['models']=str(assembly.parent)
        value=stored.get('models')
        if isinstance(value,str) and value and Path(value).is_dir() and assembly.is_relative_to(Path(value).resolve()):
            result['models']=str(Path(value).resolve())
    parent=output_parent
    if parent is None:
        from workbench_state import default_output_root
        value=stored.get('output_parent')
        parent=Path(value) if isinstance(value,str) and value and Path(value).is_dir() else default_output_root('出图测试')
    result['output']=str(Path(parent)/('drawing-'+uuid.uuid4().hex[:12]))
    return result


def save_drawing_preset(path, *, name, revision, sheet, denominator, template, bom):
    from cad_checkpoint import digest_file
    from drawing_review import atomic_json
    from ql5050px.drawing_trial import validate_trial_case

    case = validate_trial_case({'sheet': sheet, 'denominator': denominator})
    if not name.strip() or not revision.strip():
        raise ValueError('请填写出图模板名称和版次。')
    resources = {}
    for role, value, suffix in (('template', template, '.drwdot'), ('bom', bom, '.sldbomtbt')):
        file = Path(value).expanduser().resolve(strict=True)
        if not file.is_file() or file.suffix.casefold() != suffix:
            raise ValueError(f'请选择 {suffix} 文件。')
        resources[role] = {'path': str(file), 'sha256': digest_file(file)}
    record = {'schema_version': 1, 'kind': 'drawing_preset', 'name': name.strip(),
              'revision': revision.strip(), **case, **resources}
    atomic_json(path, record, exclusive=True)


def read_drawing_preset(path):
    from cad_checkpoint import digest_file
    from project_delivery import read_json
    from ql5050px.drawing_trial import validate_trial_case

    record = read_json(Path(path).expanduser().resolve(strict=True))
    if (not isinstance(record, dict) or record.get('schema_version') != 1
            or record.get('kind') != 'drawing_preset'
            or any(not isinstance(record.get(key), str) or not record[key].strip() for key in ('name', 'revision'))):
        raise ValueError('无效的出图模板记录。')
    validate_trial_case(record)
    for role, suffix in (('template', '.drwdot'), ('bom', '.sldbomtbt')):
        resource = record.get(role)
        if not isinstance(resource, dict) or not isinstance(resource.get('path'), str):
            raise ValueError(f'出图模板资源记录无效：{role}')
        file = Path(resource['path'])
        if (not file.is_file() or file.suffix.casefold() != suffix
                or digest_file(file) != resource.get('sha256')):
            raise ValueError(f'模板资源已移动或改变，请保存新版本：{file}')
    return record


def detect_drawing_resources(executable,*,sheets=('A2',),preset=None):
    executable=Path(executable).expanduser().resolve()
    if not executable.is_file() or executable.name.casefold()!='sldworks.exe':
        raise ValueError('请选择此电脑已安装的 SLDWORKS.exe。')
    if not sheets or any(sheet not in {'A2','A3'} for sheet in sheets):raise ValueError('请选择 A2 或 A3 图幅。')
    if preset:
        selected = read_drawing_preset(preset)
        if set(sheets) != {selected['sheet']}:
            raise ValueError('所选图幅与出图模板记录不一致。')
        return {selected['sheet']: selected['template']['path']}, selected['bom']['path']
    templates={}
    program_data=Path(os.environ.get('PROGRAMDATA','C:/ProgramData'))/'SOLIDWORKS'
    preferred=None
    try:
        import win32api
        major=win32api.GetFileVersionInfo(str(executable),'\\')['FileVersionMS']>>16
        preferred=program_data/('SOLIDWORKS '+str(major+1992))/'templates'
    except ImportError:pass
    except OSError:pass
    for sheet in sheets:
        filename='gb_'+sheet.lower()+'.drwdot'
        exact=preferred/filename if preferred else None
        choices=list(program_data.glob('SOLIDWORKS */templates/'+filename)) if program_data.exists() else []
        if exact is not None and exact.is_file():chosen=exact
        elif len(choices)==1:chosen=choices[0]
        else:raise ValueError('未找到唯一且匹配本机版本的 '+sheet+' 图框，请配置对应模板。')
        templates[sheet]=str(chosen)
    bom=[executable.parent/'lang'/lang/'bom-standard.sldbomtbt' for lang in ('chinese-simplified','english')]
    if not templates or not any(p.is_file() for p in bom):
        raise ValueError('未找到 A2 图框或 BOM 模板，请先在 SolidWorks 中配置标准模板。')
    return templates,str(next(p for p in bom if p.is_file()))


def open_batch_drawing_monitor(parent, project_root, output_dir, log_path, *, models_root, sw_exe, on_message=None, process=None, drawing_preset=None):
    """T-DRW-07.B1 / T-UI-07.B1：在界面实时展示一键批量出图进度、逐件结果、实际出图清单，并支持用户确认后按新图幅/比例重试未放下条目。"""
    import tkinter as tk
    from tkinter import ttk, messagebox

    root = Path(project_root)
    out_dir = Path(output_dir).resolve()
    log_file = Path(log_path).resolve()
    win = tk.Toplevel(parent)
    win.title('批量出图进度与结果')
    win.geometry('960x580')
    body = ttk.Frame(win, padding=18)
    body.pack(fill='both', expand=True)

    status_var = tk.StringVar(value=f'正在执行一键批量出图… 输出目录：{out_dir}')
    ttk.Label(body, textvariable=status_var, font=('Microsoft YaHei UI', 11, 'bold')).pack(anchor='w', pady=(0, 8))

    cols = ('id', 'spec', 'status', 'output_or_error', 'suggestion')
    tree = ttk.Treeview(body, columns=cols, show='headings', height=8)
    for key, heading, width in (
        ('id', '条目编号', 140),
        ('spec', '图幅 / 比例', 100),
        ('status', '状态', 95),
        ('output_or_error', '实际出图文件 / 失败原因', 360),
        ('suggestion', '处理建议', 210),
    ):
        tree.heading(key, text=heading, anchor='w')
        tree.column(key, width=width, anchor='w', stretch=(key == 'output_or_error'))
    tree.pack(fill='x', pady=(0, 10))

    ttk.Label(body, text='实际出图清单与运行摘录：').pack(anchor='w')
    summary_box = tk.Text(body, height=9, wrap='word', padx=10, pady=8)
    summary_box.pack(fill='both', expand=True, pady=(4, 10))
    summary_box.insert('end', '等待 SolidWorks 会话启动与出图进度回传…')
    summary_box.configure(state='disabled')

    state = {'manifest': None, 'done': False}
    bar = ttk.Frame(body)
    bar.pack(fill='x')

    def _open_folder():
        target = out_dir if out_dir.is_dir() else out_dir.parent
        if sys.platform == 'win32' and target.is_dir():
            os.startfile(str(target))

    def _retry_oversized():
        manifest = state.get('manifest')
        if not isinstance(manifest, dict):
            return
        oversized = [
            r for r in (manifest.get('items') or [])
            if isinstance(r, dict) and r.get('failure_category') == 'layout_does_not_fit' and r.get('fit_alternatives')
        ]
        if not oversized:
            messagebox.showinfo('无可调比例项', '当前没有因图幅放不下而待调整的条目。', parent=win)
            return
        try:
            preset_sheet = read_drawing_preset(drawing_preset)['sheet'] if drawing_preset else None
        except (OSError, ValueError) as error:
            messagebox.showerror('模板无法使用', str(error), parent=win)
            return
        plan_lines = []
        confirmed_map = {}
        requires_other_preset = []
        for item in oversized:
            alt = next((choice for choice in item['fit_alternatives']
                        if preset_sheet is None or choice['sheet'] == preset_sheet), None)
            if alt is None:
                requires_other_preset.append(item['id'])
                continue
            old_scale = f"1:{item['scale'][1]}" if isinstance(item.get('scale'), list) and len(item['scale']) == 2 else '?'
            plan_lines.append(f"• {item['id']}：{item.get('sheet')} {old_scale}  →  {alt['sheet']} {alt['scale']}")
            confirmed_map[item['id']] = {
                'sheet': alt['sheet'],
                'denominator': int(alt['denominator']),
                'user_confirmed': True,
            }
        unavailable = ('以下条目需选用其他图幅的工厂模板，再从出图设置提交：'
                       + '、'.join(requires_other_preset)) if requires_other_preset else ''
        if not confirmed_map:
            messagebox.showinfo('需要其他图幅的模板', unavailable, parent=win)
            return
        ok = messagebox.askyesno(
            '确认调整图幅/比例并重试',
            '以下条目因图幅放不下未出图（缺引用等其他失败项不会自动重试）：\n\n'
            + '\n'.join(plan_lines)
            + (f'\n\n{unavailable}' if unavailable else '')
            + '\n\n是否确认按上述图幅与比例，新建输出目录仅重试这些条目？',
            parent=win,
        )
        if not ok:
            return
        try:
            from batch_drawing_export import build_retry_items_for_oversized
            launch_retry(build_retry_items_for_oversized(manifest, confirmed_map))
        except (OSError, ValueError) as error:
            messagebox.showerror('无法启动重试', str(error), parent=win)

    def launch_retry(items):
        needed_sheets = tuple(sorted({item['sheet'] for item in items}))
        detect_drawing_resources(sw_exe, sheets=needed_sheets, preset=drawing_preset)
        retry_out = out_dir.parent / (out_dir.name + '-retry-' + uuid.uuid4().hex[:6])
        launch_dir = root / 'runtime/drawing-launches'
        launch_dir.mkdir(parents=True, exist_ok=True)
        token = uuid.uuid4().hex
        request = launch_dir / f'{token}.retry-items.json'
        request.write_text(json.dumps({'items': items, 'retry_of': str(out_dir)}, ensure_ascii=False, indent=2), encoding='utf-8')
        retry_log = launch_dir / f'{token}.retry.batch.log'
        from runtime_env_selector import resolve_cli_python, subprocess_hidden_kwargs
        command = [resolve_cli_python(sys.executable), '-X', 'utf8', str(root / 'work/project.py'), 'batch-drawings',
                   '--manifest', str(request), '--models-root', str(models_root),
                   '--out', str(retry_out), '--sw-exe', str(sw_exe)]
        if drawing_preset:
            command.extend(['--drawing-preset', str(drawing_preset)])
        with retry_log.open('x', encoding='utf-8') as stream:
            proc = subprocess.Popen(command, cwd=root, stdout=stream, stderr=subprocess.STDOUT, **subprocess_hidden_kwargs())
        if on_message:
            on_message('已启动选中条目补跑', f'本次补跑 {len(items)} 件，输出目录：{retry_out}')
        open_batch_drawing_monitor(parent, root, retry_out, retry_log, models_root=models_root,
                                   sw_exe=sw_exe, on_message=on_message, process=proc, drawing_preset=drawing_preset)

    def retry_selected():
        from batch_drawing_export import build_retry_drawing_items
        selected = [str(tree.item(item, 'values')[0]) for item in tree.selection()]
        try:
            items = build_retry_drawing_items(state['manifest'], selected)
            if messagebox.askyesno('补跑选中条目',
                                   f'确认选中的 {len(items)} 项已修正，并在新目录补跑？', parent=win):
                launch_retry(items)
        except (OSError, ValueError) as error:
            messagebox.showerror('无法补跑', str(error), parent=win)

    retry_btn = ttk.Button(bar, text='确认调整图幅/比例并重试超幅项…', command=_retry_oversized, state='disabled')
    retry_btn.pack(side='right', padx=(8, 0))
    selected_btn = ttk.Button(bar, text='补跑选中未完成项…', command=retry_selected, state='disabled')
    selected_btn.pack(side='left')
    open_btn = ttk.Button(bar, text='打开输出目录', command=_open_folder)
    open_btn.pack(side='right')

    def _render_rows(items, actual_drawings=None, finished=False, extra_note=''):
        for child in tree.get_children():
            tree.delete(child)
        for row in items:
            sc = row.get('scale') or [1, '?']
            spec = f"{row.get('sheet', '?')} · 1:{sc[1]}"
            st = row.get('status', 'running')
            st_label = {'passed': '已完成', 'failed': '未完成', 'needs_review': '待复核', 'running': '出图中'}.get(st, st)
            if st in {'passed', 'needs_review'}:
                detail = Path(str(row.get('pdf') or row.get('slddrw') or '')).name
                if (row.get('bom') or {}).get('bom_csv'):
                    detail += ' + ' + Path(row['bom']['bom_csv']).name
                advice = '；'.join(row.get('review_issues') or ()) if st == 'needs_review' else '待工程目视复核'
            else:
                cat = row.get('failure_category') or ''
                detail = str(row.get('error') or '')[:120]
                if cat == 'layout_does_not_fit':
                    alts = row.get('fit_alternatives') or []
                    advice = ('建议确认改为 ' + f"{alts[0]['sheet']} {alts[0]['scale']}") if alts else '请调大图幅或缩小比例'
                elif cat == 'missing_reference':
                    advice = '缺被引用零件，请先补齐引用'
                else:
                    advice = '请查看错误原因修正'
            tree.insert('', 'end', values=(row.get('id', ''), spec, st_label, detail, advice))

        lines = []
        if actual_drawings is not None:
            lines.append(f'实际生成工程图清单（共 {len(actual_drawings)} 件）：')
            if actual_drawings:
                for d in actual_drawings:
                    bom_part = f" | BOM: {Path(d['bom_csv']).name}" if d.get('bom_csv') else ''
                    lines.append(f"  - [{d['id']}] ({d['sheet']} {d['scale']}) PDF: {d['pdf']}{bom_part}")
            else:
                lines.append('  （暂无已完成的工程图文件）')
        if extra_note:
            lines.extend(['', extra_note])
        if lines:
            summary_box.configure(state='normal')
            summary_box.delete('1.0', 'end')
            summary_box.insert('end', '\n'.join(lines))
            summary_box.configure(state='disabled')
        if finished:
            has_oversized = any(
                r.get('failure_category') == 'layout_does_not_fit' and r.get('fit_alternatives')
                for r in items
            )
            retry_btn.configure(state='normal' if has_oversized else 'disabled')
            selected_btn.configure(state='normal' if any(
                row.get('request') and row.get('status') in {'failed', 'needs_review'}
                and row.get('failure_category') != 'layout_does_not_fit' for row in items
            ) else 'disabled')

    def _poll():
        if not win.winfo_exists() or state['done']:
            return
        manifest_file = out_dir / 'batch_drawing_manifest.json'
        progress_file = out_dir / 'batch_drawing_progress.json'
        if manifest_file.is_file():
            try:
                manifest = json.loads(manifest_file.read_text(encoding='utf-8'))
                state['manifest'] = manifest
                state['done'] = True
                status_var.set(
                    f"批量出图结束：成功 {manifest.get('passed_count', 0)}/{manifest.get('total', 0)} 件，"
                    f"失败 {manifest.get('failed_count', 0)} 件，待复核 {manifest.get('review_count', 0)} 件"
                )
                _render_rows(
                    manifest.get('items') or [],
                    actual_drawings=manifest.get('actual_drawings') or [],
                    finished=True,
                    extra_note=f"结果清单：{manifest_file}",
                )
                if on_message:
                    on_message(
                        f"批量出图结果 · 成功 {manifest.get('passed_count', 0)}/{manifest.get('total', 0)}",
                        f"输出目录：{out_dir}\n已完成：{manifest.get('passed_count', 0)} 件；未完成：{manifest.get('failed_count', 0)} 件。\n可在批量出图结果窗口查看实际出图清单及原因。",
                    )
                return
            except Exception:
                pass
        if progress_file.is_file():
            try:
                prog = json.loads(progress_file.read_text(encoding='utf-8'))
                cur = prog.get('current_id') or ''
                status_var.set(
                    f"出图进行中：已完成 {prog.get('completed', 0)}/{prog.get('total', 0)} 件"
                    + (f" · 当前：{cur}" if cur else '')
                )
                _render_rows(prog.get('items') or [], finished=False)
            except Exception:
                pass
        if process is not None and process.poll() is not None and not manifest_file.is_file():
            state['done'] = True
            log_tail = ''
            try:
                if log_file.is_file():
                    log_tail = log_file.read_text(encoding='utf-8', errors='replace')[-800:]
            except OSError:
                pass
            status_var.set(f'批量出图进程已退出（退出码 {process.returncode}），未生成清单')
            summary_box.configure(state='normal')
            summary_box.delete('1.0', 'end')
            summary_box.insert('end', f'进程提前结束，日志摘录：\n{log_tail or "无输出"}')
            summary_box.configure(state='disabled')
            return
        win.after(400, _poll)

    win.after(250, _poll)
    return win


def open_drawing_setup(parent,project_root,on_message,*,context=None):
    import tkinter as tk
    from tkinter import ttk,filedialog,messagebox
    from user_settings import load_settings,save_settings
    stored=load_settings().get('drawing');stored=stored if isinstance(stored,dict) else {}
    context = context or {}
    quick = bool(context.get('quick'))
    defaults=drawing_defaults(stored,context)
    input_models=[Path(value).resolve() for value in context.get('model_paths', ())]
    if quick and (not input_models or len({path.parent for path in input_models}) != 1):
        raise ValueError('一起出图的模型请选择同一文件夹内的文件。')
    if quick:defaults['models']=str(input_models[0].parent)
    root=Path(project_root);win=tk.Toplevel(parent);win.title('三视图 / BOM')
    win.geometry('710x340' if quick else '860x600')
    if quick:
        win.transient(parent)
        win.grab_set()
    body=ttk.Frame(win,padding=22);body.pack(fill='both',expand=True)
    ttk.Label(body,text='从零件或总装工作副本生成测试图纸',font=('Microsoft YaHei UI',15)).pack(anchor='w',pady=(0,12))
    fields={key:tk.StringVar(value=defaults[key]) for key in ('assembly','models','output','sw_exe')}
    fields['details_file']=tk.StringVar(value='')
    fields['preset']=tk.StringVar(value=stored.get('preset') or '')
    extra_models=[str(path) for path in input_models]
    multi_info=tk.StringVar(value=(str(len(input_models))+' 件' if len(input_models)>1 else
                                  input_models[0].name if input_models else ''))
    labels={'models':'模型工作副本目录','assembly':'零件或总装文件','output':'新建输出目录','sw_exe':'SolidWorks 程序','details_file':'尺寸 / 标题栏方案（可选）','preset':'工厂出图模板（可选）'}
    form=ttk.Frame(body);form.pack(fill='x');form.columnconfigure(1,weight=1)
    def choose(key):
        if key in ('models','output'):
            value=filedialog.askdirectory(parent=win)
            if value and key=='output':value=str(Path(value)/('drawing-'+uuid.uuid4().hex[:8]))
        elif key in {'details_file', 'preset'}:
            value=filedialog.askopenfilename(parent=win,filetypes=[('出图记录','*.json')])
            if key=='preset' and value:
                try:
                    preset=read_drawing_preset(value)
                except (OSError, ValueError) as error:
                    messagebox.showerror('模板无法使用',str(error),parent=win)
                    return
                paper.set(preset['sheet'])
                ratio.set(f"1:{preset['denominator']}")
        else:value=filedialog.askopenfilename(parent=win,filetypes=[('SolidWorks 模型','*.sldasm *.sldprt')] if key=='assembly' else [('SolidWorks','SLDWORKS.exe')])
        if value:
            fields[key].set(value)
            if key=='assembly':
                extra_models.clear();multi_info.set('')
                fields['models'].set(str(Path(value).resolve().parent));fields['details_file'].set('')
    def choose_multiple_models():
        chosen=filedialog.askopenfilenames(parent=win,title='选择要一键批量出图的多个零件/装配工作副本',filetypes=[('SolidWorks 模型','*.sldasm *.sldprt')])
        if not chosen:return
        extra_models[:]=[str(Path(p).resolve()) for p in chosen]
        fields['assembly'].set(extra_models[0])
        common=os.path.commonpath(extra_models)
        fields['models'].set(str(Path(common if Path(common).is_dir() else Path(extra_models[0]).parent).resolve()))
        fields['details_file'].set('')
        multi_info.set(f'已选批量模型 {len(extra_models)} 件')
    for row,key in enumerate(('output',) if quick else fields):
        ttk.Label(form,text=labels[key]).grid(row=row,column=0,sticky='w',pady=6)
        ttk.Entry(form,textvariable=fields[key]).grid(row=row,column=1,sticky='ew',padx=8)
        ttk.Button(form,text='选择',command=lambda k=key:choose(k)).grid(row=row,column=2)
    paper=tk.StringVar(value=stored.get('sheet') if stored.get('sheet') in ('A2','A3') else 'A2')
    ratio=tk.StringVar(value=stored.get('scale') if stored.get('scale') in ('1:2','1:5','1:10','1:20') else '1:10')
    options=ttk.Frame(body);options.pack(fill='x',pady=8)
    ttk.Label(options,text='图幅').pack(side='left');ttk.Combobox(options,textvariable=paper,values=('A2','A3'),state='readonly',width=8).pack(side='left',padx=8)
    ttk.Label(options,text='比例').pack(side='left');ttk.Combobox(options,textvariable=ratio,values=('1:2','1:5','1:10','1:20'),state='readonly',width=8).pack(side='left',padx=8)
    if not quick:ttk.Button(options,text='选择多件批量清单…',command=choose_multiple_models).pack(side='left',padx=12)
    ttk.Label(options,textvariable=multi_info).pack(side='left')

    def save_preset():
        from tkinter import simpledialog
        template=filedialog.askopenfilename(parent=win,title='选择当前图幅的工厂图框',filetypes=[('SolidWorks 图框','*.drwdot')])
        if not template:return
        bom=filedialog.askopenfilename(parent=win,title='选择工厂 BOM 模板',filetypes=[('SolidWorks BOM','*.sldbomtbt')])
        if not bom:return
        name=simpledialog.askstring('工厂出图模板','模板名称',parent=win)
        if not name:return
        revision=simpledialog.askstring('工厂出图模板','版次',parent=win,initialvalue='01')
        if not revision:return
        target=filedialog.asksaveasfilename(parent=win,defaultextension='.json',filetypes=[('模板记录','*.json')])
        if not target:return
        try:
            save_drawing_preset(target,name=name,revision=revision,sheet=paper.get(),
                                denominator=int(ratio.get().split(':')[1]),template=template,bom=bom)
            fields['preset'].set(target)
        except (OSError, ValueError) as error:
            messagebox.showerror('无法保存出图模板',str(error),parent=win)

    if not quick:
        ttk.Button(options,text='保存工厂图框与 BOM…',command=save_preset).pack(side='right')
    elif fields['preset'].get():
        try:
            preset=read_drawing_preset(fields['preset'].get())
            paper.set(preset['sheet'])
            ratio.set(f"1:{preset['denominator']}")
        except (OSError,ValueError) as error:
            fields['preset'].set('')
            messagebox.showwarning('工厂模板暂不可用',str(error),parent=win)
    ttk.Label(body,text='模型目录与新输出目录自动填写，程序路径可沿用上次设置。\n单件：三视图 + PDF；装配：另含顶层 BOM。保持所选比例，不自动缩小。\n当前为测试出图，尚未完成生产验收。原件只读；生成后需复核。').pack(anchor='w',pady=12)
    def start():
        try:
            values={k:v.get().strip() for k,v in fields.items()}
            if any(not values[k] for k in ('assembly','models','output','sw_exe')):raise ValueError('请先选择模型、输出目录和 SolidWorks。')
            models=Path(values['models']).resolve();assembly=Path(values['assembly']).resolve();output=Path(values['output']).resolve()
            if not assembly.is_file() or not assembly.is_relative_to(models):raise ValueError('总装必须位于所选工作副本目录内。')
            if output.exists():raise ValueError('输出目录已存在，请选择一个新目录。')
            from src.ql5050px.drawing_trial import validate_trial_case
            case=validate_trial_case({'sheet':paper.get(),'denominator':int(ratio.get().split(':')[1])})
            templates,bom=detect_drawing_resources(values['sw_exe'],sheets=(paper.get(),),preset=values['preset'])
            details=load_drawing_details(values['details_file'],assembly) if values['details_file'] else None
            folder=root/'runtime/drawing-launches';folder.mkdir(parents=True,exist_ok=True);token=uuid.uuid4().hex
            request=folder/(token+'.json')
            payload=dict(models=str(models),assembly=str(assembly),output=str(output),sw_exe=values['sw_exe'],templates=templates,bom_template=bom,explicit_partial_model_test=True,cases=[case])
            if details is not None:payload.update(drawing_details=details,correlate_model_dimensions_pdf=True)
            request.write_text(json.dumps(payload,ensure_ascii=False,indent=2),encoding='utf-8')
            from runtime_env_selector import resolve_cli_python, subprocess_hidden_kwargs
            with (folder/(token+'.log')).open('x',encoding='utf-8') as stream:
                subprocess.Popen([resolve_cli_python(sys.executable),'-X','utf8',str(root/'drawing_trial_app.py'),'--request',str(request)],cwd=root,stdout=stream,stderr=subprocess.STDOUT,**subprocess_hidden_kwargs())
            settings=load_settings();settings['drawing']={**values,'output_parent':str(output.parent),'sheet':paper.get(),'scale':ratio.get()}
            save_settings(settings)
            on_message('出图准备完成','请在出图窗口核对总装、比例和测试确认，然后执行。')
            win.destroy()
        except (OSError,ValueError) as error:messagebox.showerror('请检查出图设置',str(error),parent=win)
    def start_batch():
        try:
            values={k:v.get().strip() for k,v in fields.items()}
            if any(not values[k] for k in ('assembly','models','output','sw_exe')):raise ValueError('请先选择模型、输出目录和 SolidWorks。')
            models=Path(values['models']).resolve();output=Path(values['output']).resolve()
            target_list=[Path(p).resolve() for p in extra_models] if extra_models else [Path(values['assembly']).resolve()]
            for target_m in target_list:
                if not target_m.is_file() or not target_m.is_relative_to(models):
                    raise ValueError(f'目标模型必须位于所选工作副本目录内：{target_m}')
            if output.exists():raise ValueError('输出目录已存在，请选择一个新目录。')
            detect_drawing_resources(values['sw_exe'],sheets=(paper.get(),),preset=values['preset'])
            if values['details_file']:
                if len(target_list)!=1:raise ValueError('尺寸方案 JSON 仅用于单件出图。')
                load_drawing_details(values['details_file'],target_list[0])
            folder=root/'runtime/drawing-launches';folder.mkdir(parents=True,exist_ok=True);token=uuid.uuid4().hex
            log_path=folder/(token+'.batch.log')
            from runtime_env_selector import resolve_cli_python, subprocess_hidden_kwargs
            cmd=[resolve_cli_python(sys.executable),'-X','utf8',str(root/'work/project.py'),'batch-drawings',
                 '--models-root',str(models),'--out',str(output),
                 '--sw-exe',values['sw_exe'],'--sheet',paper.get(),'--scale',ratio.get()]
            for target_m in target_list:
                cmd.extend(['--model',str(target_m)])
            if values['preset']:cmd.extend(['--drawing-preset', str(Path(values['preset']).resolve())])
            if values['details_file']:cmd.extend(['--details-file',str(Path(values['details_file']).resolve())])
            with log_path.open('x',encoding='utf-8') as stream:
                proc=subprocess.Popen(cmd,cwd=root,stdout=stream,stderr=subprocess.STDOUT,**subprocess_hidden_kwargs())
            settings=load_settings();settings['drawing']={**values,'output_parent':str(output.parent),'sheet':paper.get(),'scale':ratio.get()}
            save_settings(settings)
            on_message('批量出图已启动',f'已在独立受控会话启动一键出图（共 {len(target_list)} 件，含 PDF 重开核验与 BOM CSV）。\n输出目录：{output}\n运行日志：{log_path}\n已打开实时进度与逐件结果窗口；生成后仍需工程复核。')
            open_batch_drawing_monitor(parent,root,output,log_path,models_root=models,sw_exe=values['sw_exe'],on_message=on_message,process=proc,
                                       drawing_preset=values['preset'] or None)
            win.destroy()
        except (OSError,ValueError) as error:messagebox.showerror('请检查出图设置',str(error),parent=win)
    actions=ttk.Frame(body);actions.pack(fill='x')
    if not quick:ttk.Button(actions,text='进入出图核对',command=start).pack(side='right')
    ttk.Button(actions,text='生成三视图 / BOM' if quick else '一键批量出图（PDF+BOM）',
               command=start_batch).pack(side='right',padx=8)
