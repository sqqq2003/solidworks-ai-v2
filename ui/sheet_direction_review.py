"""Read-only DXF comparison and explicit operator frame review; no CAD writes."""
from pathlib import Path
import queue
import threading
import uuid

AXIS_LABELS={
    'xy':'X→右，Y→上（不翻转）','-xy':'X→左，Y→上（左右翻转）',
    'x-y':'X→右，Y→下（上下翻转）','-x-y':'X→左，Y→下（旋转180°）',
    'yx':'Y→右，X→上（交换坐标轴）','-yx':'Y→左，X→上',
    'y-x':'Y→右，X→下','-y-x':'Y→左，X→下',
}
CHOICES={key+' · '+label:key for key,label in AXIS_LABELS.items()}


class SheetFrameReviewWindow:
    def __init__(self,parent,*,source='',profile='1',record_dir=None):
        import tkinter as tk
        from tkinter import ttk
        self.tk=tk;self.closed=False;self.busy=False;self.version=0
        self.events=queue.Queue();self.preview=None;self.saved_path=None
        self.record_dir=Path(record_dir) if record_dir else Path(__file__).resolve().parents[1]/'runtime/frame-reviews'
        self.window=tk.Toplevel(parent);self.window.title('下料图孔位与方向核对');self.window.geometry('1080x820');self.window.minsize(900,720)
        self.window.protocol('WM_DELETE_WINDOW',self.close);self.window.bind('<Destroy>',self._destroyed,add='+')
        self.source=tk.StringVar(value=source);self.cutting=tk.StringVar();self.profile=tk.StringVar(value=str(profile))
        self.axis=tk.StringVar();self.scale=tk.StringVar();self.preserve=tk.BooleanVar(value=False);self.tolerance=tk.StringVar(value='0.02')
        self.identity=tk.StringVar();self.evidence=tk.StringVar();self.approved=tk.BooleanVar(value=False)
        self.status=tk.StringVar(value='选择两份 DXF 和明确的方向；本窗口只读核对，不启动 SolidWorks。')
        top=ttk.Frame(self.window,padding=10);top.pack(fill='x');top.columnconfigure(1,weight=1)
        for row,(label,var) in enumerate((('原始 DXF',self.source),('导出下料 DXF',self.cutting))):
            ttk.Label(top,text=label).grid(row=row,column=0,sticky='w',pady=3)
            ttk.Entry(top,textvariable=var).grid(row=row,column=1,sticky='ew',padx=8)
            ttk.Button(top,text='选择',command=lambda v=var:self.choose(v)).grid(row=row,column=2)
        options=ttk.Frame(top);options.grid(row=2,column=0,columnspan=3,sticky='ew',pady=5)
        for label,var,width in (('外轮廓编号',self.profile,5),('缩放倍数（不改留空）',self.scale,7),('对照阈值 mm',self.tolerance,6)):
            ttk.Label(options,text=label).pack(side='left',padx=(0,4));ttk.Entry(options,textvariable=var,width=width).pack(side='left',padx=(0,10))
        ttk.Checkbutton(options,text='缩放时保持孔槽尺寸',variable=self.preserve).pack(side='left')
        ttk.Label(top,text='原图坐标 → 下料图方向').grid(row=3,column=0,sticky='w')
        ttk.Combobox(top,textvariable=self.axis,values=list(CHOICES),state='readonly',width=47).grid(row=3,column=1,sticky='w',padx=8)
        self.run_button=ttk.Button(top,text='只读对照',command=self.load);self.run_button.grid(row=3,column=2)
        ttk.Label(top,text='方向需依据原图基准/导出设置确认，不能尝试哪个方向让孔位“通过”就选哪个。阈值不等同工程公差。',wraplength=1000).grid(row=4,column=0,columnspan=3,sticky='w',pady=5)
        bottom=ttk.Frame(self.window,padding=10);bottom.pack(side='bottom',fill='x');bottom.columnconfigure(1,weight=1)
        for row,(label,var) in enumerate((('审核人',self.identity),('方向依据（基准边/导出设置等）',self.evidence))):
            ttk.Label(bottom,text=label).grid(row=row,column=0,sticky='w',pady=3)
            ttk.Entry(bottom,textvariable=var).grid(row=row,column=1,sticky='ew',padx=6)
        ttk.Checkbutton(bottom,text='已独立核对坐标方向，并复核本次差值表；不代表生产批准',variable=self.approved,command=self.buttons).grid(row=2,column=0,columnspan=2,sticky='w',pady=5)
        self.save_button=ttk.Button(bottom,text='保存独立审核记录',command=self.save);self.save_button.grid(row=3,column=0,sticky='w')
        ttk.Label(bottom,textvariable=self.status,wraplength=970).grid(row=4,column=0,columnspan=2,sticky='w',pady=7)
        ttk.Label(bottom,text='蓝色空心：按声明方向映射的原图孔；橙色十字：导出孔。叠合仅辅助检查，不自动确认方向。',wraplength=970).grid(row=5,column=0,columnspan=2,sticky='w')
        body=ttk.Frame(self.window,padding=(10,0));body.pack(fill='both',expand=True)
        self.canvas=tk.Canvas(body,bg='#fcfcfc',height=190,highlightthickness=1,highlightbackground='#cccccc');self.canvas.pack(fill='both',expand=True)
        cols=('source','actual','kind','expected','observed','delta','result')
        self.table=ttk.Treeview(body,columns=cols,show='headings',height=7)
        for key,title,width in zip(cols,('原图孔','导出孔','类型','期望孔心/宽×长 mm','实测孔心/宽×长 mm','ΔX / ΔY / Δ宽 / Δ长 mm','结果'),(65,65,75,220,220,210,110)):
            self.table.heading(key,text=title);self.table.column(key,width=width,minwidth=50,stretch=True)
        self.table.pack(fill='both',expand=True)
        scroll=ttk.Scrollbar(body,orient='vertical',command=self.table.yview);scroll.pack(side='right',fill='y');self.table.configure(yscrollcommand=scroll.set)
        self.canvas.bind('<Configure>',lambda event:self.draw())
        for var in (self.source,self.cutting,self.profile,self.axis,self.scale,self.preserve,self.tolerance):var.trace_add('write',self.invalidate)
        for var in (self.identity,self.evidence):var.trace_add('write',self.invalidate_approval)
        self.buttons();self._poll_id=self.window.after(80,self.poll)

    def choose(self,var):
        from tkinter import filedialog
        path=filedialog.askopenfilename(parent=self.window,filetypes=[('DXF','*.dxf')])
        if path:var.set(path)

    def invalidate_approval(self,*_):
        self.approved.set(False);self.saved_path=None;self.buttons()

    def invalidate(self,*_):
        self.version+=1;self.preview=None;self.invalidate_approval()
        self.table.delete(*self.table.get_children());self.canvas.delete('all')
        self.status.set('参数已变化，旧对照和确认已失效，请重新对照。')

    def buttons(self):
        self.run_button.configure(state='disabled' if self.busy else 'normal')
        ready=self.preview is not None and not self.busy and self.approved.get() and self.identity.get().strip() and self.evidence.get().strip()
        self.save_button.configure(state='normal' if ready else 'disabled')

    def load(self):
        if self.busy or self.closed:return
        try:
            if self.axis.get() not in CHOICES:raise ValueError('请明确选择原图到下料图的坐标方向。')
            request=(self.source.get(),self.cutting.get(),int(self.profile.get()))
            options=dict(axis_map=CHOICES[self.axis.get()],scale=float(self.scale.get()) if self.scale.get().strip() else None,
                         preserve_holes=self.preserve.get(),tolerance_mm=float(self.tolerance.get()))
        except (ValueError,TypeError) as error:
            self.invalidate();self.status.set('无法开始：'+str(error));return
        self.invalidate();version=self.version;self.busy=True;self.buttons();self.status.set('正在只读核对文件、外轮廓和孔槽，请稍候。')
        def worker():
            try:
                from sheet_direction_review import preview_frame_review
                result=preview_frame_review(*request,**options);self.events.put((version,result,None))
            except Exception as error:self.events.put((version,None,error))
        threading.Thread(target=worker,daemon=True).start()

    def poll(self):
        if self.closed:return
        try:
            while True:
                version,result,error=self.events.get_nowait();self.busy=False
                if version!=self.version:self.status.set('输入已变化，旧结果已丢弃；请重新对照。')
                elif error:self.status.set('对照未完成：'+str(error))
                else:
                    self.preview=result;self.render()
                    comparison=result['comparison']
                    self.status.set(('孔槽与声明方向一致；仍需独立确认方向。' if comparison.get('geometry_matches_declared_frame') else '检测到孔槽差异，不能作为通过结果。')+' 保存记录不修改原交付清单，也不批准生产。')
                self.buttons()
        except queue.Empty:pass
        self._poll_id=self.window.after(80,self.poll)

    @staticmethod
    def feature_text(item):
        if item is None:return '—'
        x,y=item['center'];return f'({x:.3f}, {y:.3f}) / {item["width_mm"]:.3f}×{item["length_mm"]:.3f}'

    def render(self):
        self.table.delete(*self.table.get_children())
        comparison=self.preview['comparison'];actual={row['profile']:row for row in comparison.get('actual',[])}
        for row in self.preview.get('dimensions',[]):
            name={'width':'外形宽度','height':'外形高度'}.get(row['name'],row['name'])
            self.table.insert('','end',values=('—','—',name,f'{row["expected_mm"]:.3f}',f'{row["actual_mm"]:.3f}',f'{row["deviation_mm"]:+.3f}','匹配' if row['within_tolerance'] else '尺寸超差'))
        matches={row['source_profile']:row['cutting_profile'] for row in comparison.get('matches',[])};used=set()
        for expected in comparison.get('expected',[]):
            observed=actual.get(matches.get(expected['profile']));delta='—'
            if observed:
                used.add(observed['profile']);delta=' / '.join(f'{v:+.3f}' for v in (observed['center'][0]-expected['center'][0],observed['center'][1]-expected['center'][1],observed['width_mm']-expected['width_mm'],observed['length_mm']-expected['length_mm']))
            self.table.insert('','end',values=(expected['profile'],observed['profile'] if observed else '—',expected['kind'],self.feature_text(expected),self.feature_text(observed),delta,'匹配' if observed else '缺失/差异/歧义'))
        for index,observed in actual.items():
            if index not in used:self.table.insert('','end',values=('—',index,observed['kind'],'—',self.feature_text(observed),'—','未匹配导出孔'))
        self.draw()

    def draw(self):
        if self.closed:return
        self.canvas.delete('all')
        if self.preview is None:return
        comparison=self.preview['comparison'];groups=(comparison.get('expected',[]),comparison.get('actual',[]))
        points=[row['center'] for group in groups for row in group]
        if not points:return
        x0=min(p[0] for p in points);x1=max(p[0] for p in points);y0=min(p[1] for p in points);y1=max(p[1] for p in points)
        w=self.canvas.winfo_width();h=self.canvas.winfo_height();scale=min(max(1,w-60)/max(1,x1-x0),max(1,h-45)/max(1,y1-y0))
        for number,group in enumerate(groups):
            for row in group:
                x=w/2+(row['center'][0]-(x0+x1)/2)*scale;y=h/2- (row['center'][1]-(y0+y1)/2)*scale
                if number==0:self.canvas.create_oval(x-5,y-5,x+5,y+5,outline='#146ab0',width=2)
                else:
                    self.canvas.create_line(x-4,y-4,x+4,y+4,fill='#bd6b00',width=2);self.canvas.create_line(x-4,y+4,x+4,y-4,fill='#bd6b00',width=2)
        self.canvas.create_text(8,8,anchor='nw',text='孔心分布示意（非外形/孔径比例图）',fill='#555555')

    def save(self):
        if self.busy or self.preview is None or not self.approved.get() or not self.identity.get().strip() or not self.evidence.get().strip():
            self.status.set('请先完成对照，填写审核人和独立方向依据，并勾选复核。');return False
        try:
            from sheet_direction_review import confirm_frame_review,save_frame_review
            record=confirm_frame_review(self.preview,confirmed_by=self.identity.get().strip(),evidence_note=self.evidence.get().strip())
            path=self.record_dir/('frame-'+uuid.uuid4().hex+'.json')
            save_frame_review(record,path);self.saved_path=path
            self.status.set('独立审核记录已保存：'+str(path)+'；未修改原交付清单或生产批准。');return True
        except Exception as error:
            self.preview=None;self.invalidate_approval();self.table.delete(*self.table.get_children());self.canvas.delete('all')
            self.status.set('审核未保存，请重新对照：'+str(error));return False

    def _destroyed(self,event):
        if event.widget is self.window:self.close(destroy=False)

    def close(self,destroy=True):
        if self.closed:return
        self.closed=True;self.version+=1;self.preview=None
        try:self.window.after_cancel(self._poll_id)
        except (AttributeError,self.tk.TclError):pass
        if destroy:self.window.destroy()
