"""Read-only plate preview and reviewed submission to the shared desktop queue."""
from datetime import datetime
from pathlib import Path
import queue
import threading
import uuid

POLICIES={'保持四边孔边距':'preserve_edge_margins','保持孔距（左下边距不变）':'fixed_pitch'}


class PlateVariantWindow:
    def __init__(self,parent,on_queue,context=None,on_line_review=None):
        import tkinter as tk
        from tkinter import ttk
        self.tk=tk;self.on_queue=on_queue;context=context or {}
        from app_logging import get_journal
        self.journal=get_journal()
        self.request=None;self.preview_bounds=None;self.part_assessment=None;self.part_rows=[];self.busy=False;self.closed=False;self.version=0;self.events=queue.Queue()
        self.window=tk.Toplevel(parent);self.window.title('平板长宽改型');self.window.geometry('850x740');self.window.minsize(760,680)
        self.window.protocol('WM_DELETE_WINDOW',self.close)
        self.window.bind('<Destroy>',self._destroyed,add='+')
        from ui.workbench_context import default_output_root
        self.values={key:tk.StringVar(value=value) for key,value in {
            'source':context.get('source',''),'profile':'1','thickness':context.get('thickness',''),
            'width':'','height':'','policy':next(iter(POLICIES)),'sw_exe':context.get('sw_exe',''),
            'parent':str(default_output_root())}.items()}
        self.units_confirmed=tk.BooleanVar(value=False);self.confirmed=tk.BooleanVar(value=False)
        self.status=tk.StringVar(value='选择无折弯矩形板DXF，填写目标尺寸后先预览。')
        footer=ttk.Frame(self.window,padding=(16,8));footer.pack(side='bottom',fill='x')
        holder=ttk.Frame(self.window);holder.pack(fill='both',expand=True)
        self.scroll_canvas=tk.Canvas(holder,highlightthickness=0)
        scrollbar=ttk.Scrollbar(holder,orient='vertical',command=self.scroll_canvas.yview)
        scrollbar.pack(side='right',fill='y');self.scroll_canvas.pack(side='left',fill='both',expand=True)
        self.scroll_canvas.configure(yscrollcommand=scrollbar.set)
        body=ttk.Frame(self.scroll_canvas,padding=16)
        item=self.scroll_canvas.create_window((0,0),window=body,anchor='nw')
        body.bind('<Configure>',lambda event:self.scroll_canvas.configure(scrollregion=self.scroll_canvas.bbox('all')))
        self.scroll_canvas.bind('<Configure>',lambda event:self.scroll_canvas.itemconfigure(item,width=event.width))
        self.window.bind('<MouseWheel>',lambda event:self.scroll_canvas.yview_scroll(-int(event.delta/120),'units') if event.widget.winfo_class()!='TCombobox' else None,add='+')
        ttk.Label(body,text='平板长宽改型',font=('Microsoft YaHei UI',17)).pack(anchor='w')
        ttk.Label(body,text='支持无折弯矩形板的双向圆孔阵列或沿X单排孔；单排孔只改长度、板宽不变。',wraplength=780).pack(anchor='w',pady=(3,12))
        self._path(body,'源图 DXF','source','dxf')
        candidates=ttk.Frame(body);candidates.pack(fill='x',pady=4)
        self.discover_button=ttk.Button(candidates,text='识别图中零件',command=self.discover);self.discover_button.pack(side='left')
        self.part_choice=tk.StringVar()
        self.part_box=ttk.Combobox(candidates,textvariable=self.part_choice,state='readonly');self.part_box.pack(side='left',fill='x',expand=True,padx=(8,0))
        self.part_box.bind('<<ComboboxSelected>>',self.select_part)
        if on_line_review is not None:
            ttk.Button(candidates,text='逐线用途核对',command=lambda:on_line_review(self.values['source'].get(),self.values['profile'].get())).pack(side='right',padx=(6,0))
        fields=ttk.Frame(body);fields.pack(fill='x',pady=8)
        for col,(key,label) in enumerate([('profile','外轮廓序号'),('thickness','板厚 mm'),('width','目标长 X · mm'),('height','目标宽 Y · mm')]):
            ttk.Label(fields,text=label).grid(row=0,column=col,padx=(0,14),sticky='w')
            ttk.Entry(fields,textvariable=self.values[key],width=14).grid(row=1,column=col,padx=(0,14),sticky='ew')
            fields.columnconfigure(col,weight=1)
        ttk.Combobox(body,textvariable=self.values['policy'],values=list(POLICIES),state='readonly').pack(fill='x')
        ttk.Checkbutton(body,text='仅当源图没有单位时：我已核对其坐标单位为 mm',variable=self.units_confirmed).pack(anchor='w',pady=6)
        self.preview_button=ttk.Button(body,text='预览改型（不启动 SolidWorks）',command=self.preview);self.preview_button.pack(anchor='w')
        from desktop_ui import WHITE,LINE
        self.canvas=tk.Canvas(body,height=205,bg=WHITE,highlightthickness=1,highlightbackground=LINE);self.canvas.pack(fill='x',pady=8)
        self.canvas.bind('<Configure>',lambda event:self._draw() if not self.closed and self.request is not None else None)
        self.summary=tk.StringVar(value='尚未预览')
        ttk.Label(footer,textvariable=self.summary,wraplength=780).pack(anchor='w')
        self._path(body,'SolidWorks 程序','sw_exe','exe')
        self._path(body,'结果父目录','parent','directory')
        ttk.Label(body,text='结果会自动放入新的“平板改型-时间”子目录，保留原图和基准模型。',wraplength=780).pack(anchor='w',pady=4)
        ttk.Checkbutton(footer,text='已核对尺寸、孔距规则及预览，只生成新的改型副本',variable=self.confirmed,command=self._buttons).pack(anchor='w',pady=6)
        actions=ttk.Frame(footer);actions.pack(fill='x')
        self.queue_button=ttk.Button(actions,text='加入任务队列',command=self.enqueue,state='disabled');self.queue_button.pack(side='left')
        ttk.Button(actions,text='返回修改参数',command=lambda:self.scroll_canvas.yview_moveto(0)).pack(side='right')
        ttk.Label(footer,textvariable=self.status,wraplength=780).pack(anchor='w',pady=8)
        ttk.Label(footer,text='模型与DXF读回不等于生产验收，材料、图号和公差仍需核对。',wraplength=780).pack(anchor='w')
        for key in ('profile','thickness','width','height','policy'):
            self.values[key].trace_add('write',self.invalidate)
        self.values['source'].trace_add('write',self.source_changed)
        self.units_confirmed.trace_add('write',self.invalidate)
        for key in ('sw_exe','parent'):self.values[key].trace_add('write',self._environment_changed)
        self._poll_id=self.window.after(80,self._poll)

    def _path(self,parent,label,key,kind):
        from tkinter import ttk
        row=ttk.Frame(parent);row.pack(fill='x',pady=4)
        ttk.Label(row,text=label,width=17).pack(side='left')
        ttk.Entry(row,textvariable=self.values[key]).pack(side='left',fill='x',expand=True)
        ttk.Button(row,text='选择',command=lambda:self.choose(key,kind)).pack(side='left',padx=(8,0))

    def choose(self,key,kind):
        from tkinter import filedialog
        if kind=='directory':path=filedialog.askdirectory(parent=self.window)
        else:path=filedialog.askopenfilename(parent=self.window,filetypes=[('DXF图纸','*.dxf')] if kind=='dxf' else [('SolidWorks','SLDWORKS.exe')])
        if path:self.values[key].set(path)

    def source_changed(self,*_):
        self.part_assessment=None;self.part_rows=[];self.part_choice.set('');self.part_box.configure(values=())
        self.invalidate()

    def discover(self):
        if self.busy:return
        source=Path(self.values['source'].get()).expanduser()
        if not source.is_file() or source.suffix.lower()!='.dxf':
            self.status.set('请先选择已有DXF图纸。');return
        self.invalidate();version=self.version;self.busy=True;self._buttons();self.status.set('正在只读识别零件及适用性，不启动CAD。')
        def worker():
            try:
                from cad_analyzer import analyze_dxf
                from plate_candidates import assess_plate_candidates
                result=assess_plate_candidates(analyze_dxf(source))
                self.events.put((version,{'_part_assessment':result},None,None))
            except Exception as error:self.events.put((version,None,None,error))
        threading.Thread(target=worker,daemon=True).start()

    def select_part(self,*_):
        index=self.part_box.current()
        if not 0<=index<len(self.part_rows):return
        part=self.part_rows[index];self.values['profile'].set(str(part['profile']))
        hint=part['thickness_hint']
        thickness=f"；图中文字板厚提示 {hint['value_mm']:g} mm（请自行核对填写）" if hint['value_mm'] is not None else '；板厚待填写'
        self.status.set(('几何适用，可填写目标尺寸并预览。' if part['geometry_supported'] else '当前入口不适用：'+'；'.join(part['reasons']))+thickness)

    def invalidate(self,*args):
        if args and args[0]==str(self.values['profile']):
            index=self.part_box.current()
            if index>=0 and self.values['profile'].get()!=str(self.part_rows[index]['profile']):self.part_choice.set('')
        self.version+=1;self.request=None;self.confirmed.set(False);self.canvas.delete('all')
        self.summary.set('参数已改变，请重新预览。');self.status.set('参数已改变，旧审核已清除，请重新预览。');self._buttons()

    def _environment_changed(self,*_):
        self.confirmed.set(False);self._buttons()

    def _buttons(self):
        self.preview_button.configure(state='disabled' if self.busy else 'normal')
        self.discover_button.configure(state='disabled' if self.busy else 'normal')
        self.queue_button.configure(state='normal' if self.request is not None and self.confirmed.get() and not self.busy else 'disabled')

    def preview(self):
        if self.busy:return
        from tkinter import messagebox
        try:
            values={key:var.get() for key,var in self.values.items()}
            if self.part_assessment is not None:
                from sheet_metal_pipeline import file_hash
                try:current_hash=file_hash(Path(values['source']).expanduser())
                except OSError:
                    self.source_changed();raise ValueError('图纸无法读取，请检查文件后重新识别。')
                if current_hash!=self.part_assessment['source_sha256']:
                    self.source_changed();raise ValueError('图纸已变化，请重新识别零件。')
            if any(not values[key].strip() for key in ('profile','thickness','width','height')):raise ValueError('请填写外轮廓序号、板厚和目标长宽。')
            try:profile=int(values['profile']);thickness=float(values['thickness']);width=float(values['width']);height=float(values['height'])
            except ValueError:raise ValueError('外轮廓序号须为整数，板厚和目标长宽须为有效数字。')
            policy=POLICIES[values['policy']];source=Path(values['source']).expanduser()
            if source.suffix.lower()!='.dxf' or not source.is_file():raise ValueError('请选择已有DXF图纸；此预览不会调用CAD转换DWG。')
        except (OSError,ValueError,KeyError) as error:
            messagebox.showerror('请检查改型参数',str(error),parent=self.window);return
        self.invalidate();version=self.version;units=self.units_confirmed.get();self.busy=True;self.status.set('正在读取图纸并计算孔位，不启动 SolidWorks。');self._buttons()
        def worker():
            try:
                from cad_analyzer import analyze_dxf,primitive_bounds
                from plate_variant import prepare_plate_variant
                analysis=analyze_dxf(source)
                request=prepare_plate_variant(analysis,profile-1,thickness,width,height,policy,units_confirmed=units)
                self.events.put((version,request,primitive_bounds(analysis.profiles[profile-1]),None))
            except Exception as error:self.events.put((version,None,None,error))
        threading.Thread(target=worker,daemon=True).start()

    def _poll(self):
        if self.closed:return
        try:
            while True:
                version,request,bounds,error=self.events.get_nowait();self.busy=False
                if version!=self.version:self.status.set('输入已变化，请重新预览。');self._buttons();continue
                if error is not None:
                    self.journal.exception('plate_preview_failed',error)
                    self.status.set('预览未通过：'+str(error));self._buttons();continue
                if '_part_assessment' in request:
                    self.part_assessment=request['_part_assessment'];self.part_rows=self.part_assessment['parts']
                    labels=[f"#{p['profile']} · {p['size_mm'][0]:g}×{p['size_mm'][1]:g} · "+('可参数改型' if p['geometry_supported'] else '需普通平板流程' if p['ordinary_flat_candidate'] else '含折弯/待核对') for p in self.part_rows]
                    self.part_box.configure(values=labels)
                    supported=sum(p['geometry_supported'] for p in self.part_rows)
                    self.status.set(f"识别到 {len(self.part_rows)} 个零件候选，{supported} 个适用当前改型入口；另有 {len(self.part_assessment['excluded'])} 个含字轮廓待核对。请选择零件查看原因。")
                    self.journal.record('plate_candidates_ready',source_sha256=self.part_assessment['source_sha256'],count=len(self.part_rows),supported=supported)
                    self._buttons();continue
                self.request=request;self.preview_bounds=bounds
                self.journal.record('plate_preview_ready',source_sha256=request['source_sha256'],policy=request['policy'],target_size_mm=request['target_size_mm'])
                pattern=request['solution'];parameters=pattern['parameters']
                pitch_text=f"单排孔距 {parameters['pitch_mm']:g} mm" if 'pitch_mm' in parameters else f"孔距 {parameters['pitch_xy_mm'][0]:g} × {parameters['pitch_xy_mm'][1]:g} mm"
                width,height=request['target_size_mm'];x0,y0,_,_=bounds
                centers=pattern['centers_xy_mm']
                left=min(c[0] for c in centers)-x0;right=x0+width-max(c[0] for c in centers)
                bottom=min(c[1] for c in centers)-y0;top=y0+height-max(c[1] for c in centers)
                self.summary.set(f"目标 {width:g} × {height:g} mm；板厚 {request['thickness_mm']:g} mm；孔数 {pattern['instance_count']}；孔径 Φ{2*pattern['radius_mm']:g} mm。\n"
                    f"{pitch_text}；孔心边距 左{left:g} / 右{right:g} / 下{bottom:g} / 上{top:g} mm。")
                self._draw();self.scroll_canvas.update_idletasks();self.scroll_canvas.yview_moveto(1)
                self.status.set('预览完成，核对后勾选确认，再加入队列。未启动 SolidWorks。');self._buttons()
        except queue.Empty:pass
        self._poll_id=self.window.after(80,self._poll)

    def _draw(self):
        self.canvas.delete('all');width,height=self.request['target_size_mm']
        scale=min(max(1,self.canvas.winfo_width()-70)/width,max(1,self.canvas.winfo_height()-40)/height)
        from desktop_ui import INK,ACCENT
        x,y=35,20;self.canvas.create_rectangle(x,y,x+width*scale,y+height*scale,outline=INK)
        x0,y0,_,_=self.preview_bounds;radius=self.request['solution']['radius_mm']*scale
        for px,py in self.request['solution']['centers_xy_mm']:
            cx=x+(px-x0)*scale;cy=y+(height-(py-y0))*scale
            self.canvas.create_oval(cx-radius,cy-radius,cx+radius,cy+radius,outline=ACCENT)

    def enqueue(self):
        if self.request is None or not self.confirmed.get() or self.busy:return False
        from tkinter import messagebox
        try:
            from project_workbench import confirm_job,build_command
            from sheet_metal_pipeline import file_hash,code_hash
            try:
                current_source=file_hash(Path(self.values['source'].get()));current_code=code_hash()
            except OSError:
                self.invalidate();self.status.set('图纸或建模代码无法读取，旧审核已清除，请检查文件后重新预览。')
                raise ValueError(self.status.get())
            if (current_source!=self.request['source_sha256'] or
                    current_code!=self.request['source_plan']['code_sha256']):
                self.invalidate();self.status.set('图纸或建模代码已变化，旧审核已清除，请重新预览。')
                raise ValueError(self.status.get())
            parent=Path(self.values['parent'].get()).expanduser()
            if not parent.is_dir():raise ValueError('请选择已有的结果父目录')
            output=parent/('平板改型-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:6])
            job=confirm_job({'kind':'plate_variant','action':'generate','name':'平板长宽改型 · '+Path(self.values['source'].get()).name,
                'source':self.values['source'].get(),'sw_exe':self.values['sw_exe'].get(),'output':str(output),'plate_request':self.request})
            build_command(job)
            if self.on_queue(job) is False:
                self.confirmed.set(False);self.status.set('未加入队列：主窗口仍在运行任务，请结束后重新勾选确认。');self._buttons();return False
            self.confirmed.set(False);self.status.set('已加入任务队列；在主窗口任务队列点击开始运行。');self._buttons();return True
        except (ValueError,OSError) as error:
            messagebox.showerror('暂不能加入队列',str(error),parent=self.window);return False

    def _destroyed(self,event):
        if event.widget is self.window:self.close(destroy=False)

    def close(self,destroy=True):
        if self.closed:return
        self.closed=True;self.version+=1
        try:self.window.after_cancel(self._poll_id)
        except (self.tk.TclError,AttributeError):pass
        if destroy:self.window.destroy()
