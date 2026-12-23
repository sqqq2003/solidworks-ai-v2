"""Explicit operator line-role review; never opens SolidWorks or starts CAD."""
from pathlib import Path
import math
import queue
import threading
import uuid

ROLES={'待核对':'unreviewed','折弯':'bend','反刀折弯':'reverse_bend','焊接 / 打码':'mark','尺寸 / 参考线':'annotation'}
LABELS={value:label for label,value in ROLES.items()}
COLORS={'unreviewed':'#c13737','bend':'#146ab0','reverse_bend':'#8648a3','mark':'#148069','annotation':'#6b747d'}
ROOT=Path(__file__).resolve().parents[1]


class LineRoleWindow:
    def __init__(self,parent,on_apply=None,*,source='',profile='1',on_overview=None,record_dir=None):
        import tkinter as tk
        from tkinter import ttk
        from app_logging import get_journal
        self.tk=tk;self.on_apply=on_apply;self.on_overview=on_overview;self.journal=get_journal()
        self.record_dir=Path(record_dir) if record_dir else ROOT/'runtime/line-reviews'
        self.analysis=None;self.snapshot=None;self.roles={};self.saved_path=None;self.saved_sha=None;self.saved_confirmed=False
        self.busy=False;self.closed=False;self.version=0;self.events=queue.Queue()
        self.context_window=None
        self.frame_window=None
        self.zoom=1.0;self.pan=(0.0,0.0);self.drag_anchor=None;self.hole_indices=();self.selected_profile=None
        self.window=tk.Toplevel(parent);self.window.title('逐线用途核对');self.window.geometry('980x720');self.window.minsize(850,650)
        self.window.protocol('WM_DELETE_WINDOW',self.close);self.window.bind('<Destroy>',self._destroyed,add='+')
        self.source=tk.StringVar(value=source);self.profile=tk.StringVar(value=str(profile));self.identity=tk.StringVar()
        self.approved=tk.BooleanVar(value=False);self.role_choice=tk.StringVar(value='待核对')
        self.status=tk.StringVar(value='读取DXF后逐条核对。保存审核不代表执行CAD或生产验收。')
        self.progress=tk.StringVar(value='尚未读取图纸')
        self.detail=tk.StringVar(value='点击图中的线或孔查看详情；只有候选线可在下方修改用途。')
        controls=ttk.Frame(self.window,padding=12);controls.pack(fill='x')
        ttk.Label(controls,text='DXF 工作副本').grid(row=0,column=0,sticky='w')
        ttk.Entry(controls,textvariable=self.source).grid(row=0,column=1,sticky='ew',padx=6)
        ttk.Button(controls,text='选择',command=self.choose_source).grid(row=0,column=2)
        ttk.Label(controls,text='外轮廓编号').grid(row=1,column=0,sticky='w',pady=6)
        ttk.Entry(controls,textvariable=self.profile,width=10).grid(row=1,column=1,sticky='w',padx=6)
        self.load_button=ttk.Button(controls,text='读取候选线（只读）',command=self.load);self.load_button.grid(row=1,column=2)
        controls.columnconfigure(1,weight=1)
        ttk.Label(controls,text='点击图上候选线可修改用途，点击孔查看尺寸；滚轮缩放，右键拖动。坐标相对轮廓左下角，单位mm。').grid(row=2,column=0,columnspan=3,sticky='w')
        toolbar=ttk.Frame(controls);toolbar.grid(row=3,column=0,columnspan=3,sticky='ew',pady=(6,0))
        ttk.Button(toolbar,text='适应窗口',command=self.fit_view).pack(side='left')
        self.next_button=ttk.Button(toolbar,text='下一条待核对',command=self.next_unreviewed);self.next_button.pack(side='left',padx=6)
        ttk.Button(toolbar,text='对照生成后的下料图',command=self.open_frame_review).pack(side='right')
        ttk.Label(toolbar,textvariable=self.progress).pack(side='left',padx=6)
        legend=ttk.Frame(controls);legend.grid(row=4,column=0,columnspan=3,sticky='w',pady=4)
        for label,color in [('外轮廓','#344454'),('候选孔','#b66a00'),*[(LABELS[key],value) for key,value in COLORS.items()]]:
            ttk.Label(legend,text='● '+label,foreground=color).pack(side='left',padx=(0,10))
        footer=ttk.Frame(self.window,padding=12);footer.pack(side='bottom',fill='x')
        editor=ttk.Frame(footer);editor.pack(fill='x')
        ttk.Combobox(editor,textvariable=self.role_choice,values=list(ROLES),state='readonly',width=18).pack(side='left')
        self.role_button=ttk.Button(editor,text='应用到选中线',command=self.assign);self.role_button.pack(side='left',padx=6)
        self.context_button=ttk.Button(editor,text='文字依据',command=self.show_context);self.context_button.pack(side='left')
        if on_overview:ttk.Button(editor,text='查看完整图纸概览',command=lambda:on_overview(self.source.get())).pack(side='right')
        reviewer=ttk.Frame(footer);reviewer.pack(fill='x',pady=7)
        ttk.Label(reviewer,text='审核人').pack(side='left');ttk.Entry(reviewer,textvariable=self.identity,width=24).pack(side='left',padx=6)
        ttk.Checkbutton(reviewer,text='已逐条核对列表用途，确认没有待核对项',variable=self.approved,command=self._buttons).pack(side='left')
        actions=ttk.Frame(footer);actions.pack(fill='x')
        ttk.Button(actions,text='载入记录',command=self.load_record).pack(side='left',padx=(0,6))
        self.draft_button=ttk.Button(actions,text='保存草稿（不生效）',command=lambda:self.save(False));self.draft_button.pack(side='left')
        self.confirm_button=ttk.Button(actions,text='保存确认审核并用于当前任务',command=lambda:self.save(True));self.confirm_button.pack(side='left',padx=7)
        self.apply_button=ttk.Button(actions,text='应用已保存审核',command=self.apply_saved);self.apply_button.pack(side='right')
        self.status_label=ttk.Label(footer,textvariable=self.status,wraplength=930);self.status_label.pack(anchor='w',pady=8)
        ttk.Label(footer,text='焊接/打码仅排除折弯，不生成焊缝。反刀用途可记录，方向基准未验证时仍阻止原生执行。').pack(anchor='w')
        self.detail_label=ttk.Label(footer,textvariable=self.detail,wraplength=920,justify='left');self.detail_label.pack(anchor='w',pady=(6,0))
        body=ttk.Frame(self.window,padding=(12,0));body.pack(fill='both',expand=True)
        self.canvas=tk.Canvas(body,bg='#fcfcfc',height=200,highlightthickness=1,highlightbackground='#ccd4d9');self.canvas.grid(row=0,column=0,sticky='nsew')
        self.tree=ttk.Treeview(body,columns=('line','start','end','length','role'),show='headings',height=5,selectmode='extended')
        for key,label,width in [('line','编号',70),('start','起点（相对）mm',180),('end','终点（相对）mm',180),('length','长度 mm',100),('role','已记录用途',160)]:
            self.tree.heading(key,text=label);self.tree.column(key,width=width,stretch=True)
        self.tree.grid(row=1,column=0,sticky='nsew',pady=(6,0));scroll=ttk.Scrollbar(body,command=self.tree.yview);scroll.grid(row=1,column=1,sticky='ns');self.tree.configure(yscrollcommand=scroll.set)
        body.columnconfigure(0,weight=1);body.rowconfigure(0,weight=2,minsize=80);body.rowconfigure(1,weight=1,minsize=80)
        self.tree.bind('<<TreeviewSelect>>',self.select_line);self.canvas.bind('<Configure>',lambda event:self.draw() if not self.closed else None)
        self.canvas.bind('<Button-1>',self.pick_geometry)
        self.canvas.bind('<MouseWheel>',self.zoom_view)
        self.canvas.bind('<Button-4>',lambda event:self.zoom_view(event,1.2))
        self.canvas.bind('<Button-5>',lambda event:self.zoom_view(event,1/1.2))
        self.canvas.bind('<ButtonPress-3>',self.start_pan)
        self.canvas.bind('<B3-Motion>',self.move_pan)
        self.canvas.bind('<ButtonRelease-3>',lambda event:setattr(self,'drag_anchor',None))
        for variable in (self.source,self.profile):variable.trace_add('write',self.invalidate)
        self.identity.trace_add('write',self._roles_changed)
        self.window.bind('<Configure>',self.resize_labels,add='+')
        self._buttons();self._poll_id=self.window.after(80,self._poll)

    def resize_labels(self,event):
        if event.widget is self.window:
            for label in (self.status_label,self.detail_label):label.configure(wraplength=max(600,event.width-30))

    def open_frame_review(self):
        from ui.sheet_direction_review import SheetFrameReviewWindow
        previous=self.frame_window
        if previous is not None and previous.window.winfo_exists():
            previous.window.deiconify();previous.window.lift();return previous
        self.frame_window=SheetFrameReviewWindow(self.window,source=self.source.get(),profile=self.profile.get())
        return self.frame_window

    def choose_source(self):
        from tkinter import filedialog
        path=filedialog.askopenfilename(parent=self.window,filetypes=[('DXF工作副本','*.dxf')])
        if path:self.source.set(path)

    def invalidate(self,*_):
        self.close_context()
        if self.frame_window is not None:
            self.frame_window.close()
            self.frame_window=None
        self.version+=1;self.analysis=None;self.snapshot=None;self.roles={};self.saved_path=None;self.saved_confirmed=False
        self.saved_sha=None;self.hole_indices=();self.selected_profile=None;self.zoom=1.0;self.pan=(0.0,0.0);self.drag_anchor=None
        self.progress.set('尚未读取图纸');self.detail.set('输入已变化，请重新读取；旧选择与尺寸不再有效。')
        self.approved.set(False);self.tree.delete(*self.tree.get_children());self.canvas.delete('all');self._buttons()
        self.status.set('输入已变化，原审核已清除，请重新读取候选线。')

    def _roles_changed(self,*_):
        self.approved.set(False);self.saved_path=None;self.saved_sha=None;self.saved_confirmed=False;self._buttons()

    def _buttons(self):
        ready=self.analysis is not None and not self.busy
        self.load_button.configure(state='disabled' if self.busy else 'normal')
        self.role_button.configure(state='normal' if ready and self.tree.selection() else 'disabled');self.draft_button.configure(state='normal' if ready else 'disabled')
        self.context_button.configure(state='normal' if ready and len(self.tree.selection())==1 else 'disabled')
        confirm=ready and bool(self.roles) and all(role!='unreviewed' for role in self.roles.values()) and self.identity.get().strip() and self.approved.get()
        self.confirm_button.configure(state='normal' if confirm else 'disabled')
        self.apply_button.configure(state='normal' if ready and self.saved_path and self.saved_confirmed else 'disabled')
        pending=sum(role=='unreviewed' for role in self.roles.values())
        self.next_button.configure(state='normal' if ready and pending else 'disabled')
        if self.analysis is not None:
            self.progress.set(f'候选孔 {len(self.hole_indices)} 个 · 用途已核对 {len(self.roles)-pending}/{len(self.roles)} 条 · 待核对 {pending} 条')

    def load(self):
        if self.busy:return
        from tkinter import messagebox
        try:index=int(self.profile.get())-1;source=self.source.get()
        except ValueError:messagebox.showerror('外轮廓编号无效','请输入从1开始的整数编号。',parent=self.window);return
        self.invalidate();version=self.version;self.busy=True;self._buttons();self.status.set('正在只读解析候选线，不启动CAD。')
        def worker():
            try:
                from line_role_review import read_line_role_snapshot
                analysis,snapshot=read_line_role_snapshot(source,index);self.events.put((version,analysis,snapshot,None))
            except Exception as error:self.events.put((version,None,None,error))
        threading.Thread(target=worker,daemon=True).start()

    def _poll(self):
        if self.closed:return
        try:
            while True:
                version,analysis,snapshot,error=self.events.get_nowait();self.busy=False
                if version!=self.version:self.status.set('输入已变，请重新读取。');self._buttons();continue
                if error:
                    self.journal.exception('line_review_load_failed',error);self.status.set('读取未通过：'+str(error));self._buttons();continue
                from cad_analyzer import primitive_bounds
                self.analysis=analysis;self.snapshot=snapshot;self.bounds=primitive_bounds(analysis.profiles[snapshot['profile_index']])
                from profile_selection import contained_hole_indices
                self.hole_indices=tuple(contained_hole_indices(analysis.profiles,snapshot['profile_index']))
                x0,y0,_,_=self.bounds;self.roles={line['bend_index']:'unreviewed' for line in snapshot['lines']}
                for line in snapshot['lines']:
                    start,end=line['start'],line['end'];index=line['bend_index']
                    self.tree.insert('','end',iid=str(index),values=(f'L{index+1}',f'{start[0]-x0:.3f}, {start[1]-y0:.3f}',f'{end[0]-x0:.3f}, {end[1]-y0:.3f}',f'{math.dist(start,end):.3f}','待核对'))
                self.status.set(f"已读取 {len(self.roles)} 条候选线，全部保持待核对；尚未确认或执行CAD。源单位：{analysis.units_name}")
                if not self.roles:self.status.set('此轮廓没有候选折弯线，无需逐线用途审核；请返回普通平板流程继续核对。')
                self.journal.record('line_review_loaded',source_sha256=snapshot['source_sha256'],profile=snapshot['profile_index'],line_count=len(self.roles));self.draw();self._buttons()
        except queue.Empty:pass
        self._poll_id=self.window.after(80,self._poll)

    def select_line(self,*_):
        selected=self.tree.selection()
        if selected:self.selected_profile=None
        if len(selected)==1 and self.analysis is not None:
            index=int(selected[0]);self.role_choice.set(LABELS[self.roles[index]])
            line=next(row for row in self.snapshot['lines'] if row['bend_index']==index)
            primitive=self.analysis.bend_lines[index]
            self.detail.set(f'L{index+1} · {LABELS[self.roles[index]]} · 长度 {math.dist(line["start"],line["end"]):.3f} mm · 图层 {primitive.layer}\n'
                            '这是识别出的候选线，用途尚需对照原图；点击“文字依据”查看附近注记，距离近不代表注记属于这条线。')
        elif len(selected)>1:self.detail.set(f'已选择 {len(selected)} 条候选线；“应用到选中线”会同时修改这些线的用途。')
        self.draw();self._buttons()

    def next_unreviewed(self):
        if self.analysis is None or self.busy:return
        keys=list(self.roles);selected=self.tree.selection()
        start=keys.index(int(selected[-1]))+1 if selected else 0
        for index in keys[start:]+keys[:start]:
            if self.roles[index]=='unreviewed':
                self.tree.selection_set(str(index));self.tree.see(str(index));self.select_line();return
        self.status.set('所有候选线已填写用途；请对照原图复核并具名确认。')

    def fit_view(self):
        self.zoom=1.0;self.pan=(0.0,0.0);self.draw()

    def zoom_view(self,event,factor=None):
        if self.analysis is None:return
        if factor is None:
            if not event.delta:return
            factor=1.2 if event.delta>0 else 1/1.2
        target=max(0.5,min(30.0,self.zoom*factor));ratio=target/self.zoom
        cx=self.canvas.winfo_width()/2;cy=self.canvas.winfo_height()/2
        self.pan=(event.x-cx-(event.x-cx-self.pan[0])*ratio,event.y-cy-(event.y-cy-self.pan[1])*ratio)
        self.zoom=target;self.draw();return 'break'

    def start_pan(self,event):
        if self.analysis is not None:self.drag_anchor=(event.x,event.y)

    def move_pan(self,event):
        if self.drag_anchor is None:return
        self.pan=(self.pan[0]+event.x-self.drag_anchor[0],self.pan[1]+event.y-self.drag_anchor[1])
        self.drag_anchor=(event.x,event.y);self.draw()

    def pick_geometry(self,event):
        if self.analysis is None or self.busy:return
        self.selected_profile=None
        hits={tag for item in self.canvas.find_overlapping(event.x-5,event.y-5,event.x+5,event.y+5)
              for tag in self.canvas.gettags(item) if tag.startswith(('line:','hole:','outline:'))}
        lines={int(tag.split(':')[1]) for tag in hits if tag.startswith('line:')}
        if len(lines)>1:
            self.tree.selection_remove(*self.tree.selection())
            self.detail.set('这里有多条相邻或相交候选线，请放大后点选，或从列表准确选择；尚未修改任何用途。');self.draw();self._buttons();return
        if lines:
            index=next(iter(lines));self.tree.selection_set(str(index));self.tree.see(str(index));self.select_line();return
        holes={int(tag.split(':')[1]) for tag in hits if tag.startswith('hole:')}
        if len(holes)>1:
            self.tree.selection_remove(*self.tree.selection());self.detail.set('这里有多个候选孔，请放大后准确选择。');self._buttons();self.draw();return
        if holes:
            from cad_analyzer import primitive_bounds
            index=next(iter(holes));self.selected_profile=index;p=self.analysis.profiles[index];x0,y0,x1,y1=primitive_bounds(p)
            self.tree.selection_remove(*self.tree.selection());self._buttons();self.draw()
            if p.circle_center is not None and p.circle_radius is not None:
                x,y=p.circle_center;geometry=f'圆孔直径 {2*p.circle_radius:.3f} mm，孔心（{x-self.bounds[0]:.3f}, {y-self.bounds[1]:.3f}）mm'
            else:geometry=f'孔轮廓包围尺寸 {x1-x0:.3f} × {y1-y0:.3f} mm'
            self.detail.set(f'候选孔 P{index+1} · {geometry} · 图层 {p.layer}\n'
                            '依据：闭合轮廓位于所选外轮廓内；坐标仅相对图纸轮廓左下角。这里不确认模型方向、孔位映射或加工验收。');return
        if any(tag.startswith('outline:') for tag in hits):
            self.selected_profile=self.snapshot['profile_index']
            self.tree.selection_remove(*self.tree.selection());self._buttons();self.draw()
            x0,y0,x1,y1=self.bounds
            self.detail.set(f'外轮廓 P{self.snapshot["profile_index"]+1} · 图纸包围尺寸 {x1-x0:.3f} × {y1-y0:.3f} mm\n'
                            '只读尺寸参考，不代表已确认生产尺寸；轮廓与孔的拓扑纠错尚不能在这里编辑。')

    def close_context(self):
        if self.context_window is not None:
            try:self.context_window.destroy()
            except self.tk.TclError:pass
            self.context_window=None

    def show_context(self):
        if self.analysis is None or self.busy:return None
        selected=self.tree.selection()
        if len(selected)!=1:self.status.set('请先选中一条候选线，再查看文字依据。');return None
        from tkinter import ttk,messagebox
        from tkinter.scrolledtext import ScrolledText
        from line_note_context import build_line_note_context,format_line_note_context
        try:context=build_line_note_context(self.analysis,self.snapshot,int(selected[0]))
        except (OSError,ValueError) as error:
            messagebox.showerror('文字依据不能读取',str(error),parent=self.window);return None
        self.close_context()
        window=self.tk.Toplevel(self.window);self.context_window=window
        window.title(f"文字依据 — 轮廓#{context['profile_index']+1} / L{context['bend_index']+1}")
        window.geometry('920x700');window.minsize(760,560)
        ttk.Label(window,text='只读定位参考：文字距离不等于引线关联，不会自动分配用途。',padding=10).pack(fill='x')
        canvas=self.tk.Canvas(window,bg='#fcfcfc',height=240,highlightthickness=0);canvas.pack(fill='x',padx=10)
        text=ScrolledText(window,wrap='word',height=14,font=('Microsoft YaHei UI',10));text.pack(fill='both',expand=True,padx=10,pady=10)
        text.insert('1.0',format_line_note_context(context));text.configure(state='disabled')
        ttk.Button(window,text='返回逐线核对',command=self.close_context).pack(pady=(0,10))
        from profile_selection import contained_hole_indices
        from cad_analyzer import primitive_bounds
        profiles=[self.analysis.profiles[i] for i in [self.snapshot['profile_index'],*contained_hole_indices(self.analysis.profiles,self.snapshot['profile_index'])]]
        bounds=primitive_bounds(profiles[0]);notes=[(i,n) for i,n in enumerate(context['nearest_notes'],1) if i in context['plot_note_numbers']]
        x0=min([bounds[0]]+[n['position_mm'][0] for _,n in notes]);x1=max([bounds[2]]+[n['position_mm'][0] for _,n in notes])
        y0=min([bounds[1]]+[n['position_mm'][1] for _,n in notes]);y1=max([bounds[3]]+[n['position_mm'][1] for _,n in notes])
        def paint(event=None):
            canvas.delete('all');scale=min(max(1,canvas.winfo_width()-80)/max(1,x1-x0),max(1,canvas.winfo_height()-50)/max(1,y1-y0))
            def xy(point):return 30+(point[0]-x0)*scale,25+(y1-point[1])*scale
            for profile in profiles:
                if profile.kind=='CIRCLE':
                    x,y=xy(profile.circle_center);r=profile.circle_radius*scale;canvas.create_oval(x-r,y-r,x+r,y+r,outline='#8b969e')
                else:
                    points=[xy(p) for p in profile.points]
                    if points:canvas.create_line(*[v for p in points+[points[0]] for v in p],fill='#8b969e')
            a,b=xy(context['line_start_mm']),xy(context['line_end_mm']);canvas.create_line(*a,*b,fill='#c13737',width=3)
            canvas.create_text((a[0]+b[0])/2,(a[1]+b[1])/2-10,text=f"L{context['bend_index']+1}",fill='#c13737')
            for number,note in notes:
                x,y=xy(note['position_mm']);canvas.create_oval(x-3,y-3,x+3,y+3,outline='#146ab0');canvas.create_text(x+6,y,text=f'N{number}',anchor='w',fill='#146ab0')
        canvas.bind('<Configure>',paint);paint()
        self.journal.record('line_note_context_viewed',source_sha256=context['source_sha256'],profile=context['profile_index'],bend_index=context['bend_index'],scope_confirmed=False)
        return window

    def assign(self):
        if self.analysis is None or self.busy:return
        selected=self.tree.selection()
        if not selected:self.status.set('请先从列表选择需要核对的线。');return
        role=ROLES[self.role_choice.get()]
        for item in selected:
            index=int(item);self.roles[index]=role;values=list(self.tree.item(item,'values'));values[-1]=LABELS[role];self.tree.item(item,values=values)
        self._roles_changed();self.select_line();self.status.set('用途已更新；修改后需要重新核对并确认。')

    def draw(self):
        self.canvas.delete('all')
        if self.analysis is None:return
        x0,y0,x1,y1=self.bounds;scale=self.zoom*min(max(1,self.canvas.winfo_width()-60)/max(1e-9,x1-x0),max(1,self.canvas.winfo_height()-50)/max(1e-9,y1-y0))
        def xy(point):return (self.canvas.winfo_width()/2+self.pan[0]+(point[0]-(x0+x1)/2)*scale,
                              self.canvas.winfo_height()/2+self.pan[1]+((y0+y1)/2-point[1])*scale)
        for index in [self.snapshot['profile_index'],*self.hole_indices]:
            p=self.analysis.profiles[index]
            is_hole=index!=self.snapshot['profile_index'];color='#b66a00' if is_hole else '#344454'
            width=4 if index==self.selected_profile else 2
            tags=(f'hole:{index}' if is_hole else f'outline:{index}',)
            if p.kind=='CIRCLE':
                x,y=xy(p.circle_center);radius=p.circle_radius*scale;self.canvas.create_oval(x-radius,y-radius,x+radius,y+radius,outline=color,width=width,tags=tags)
                if is_hole:self.canvas.create_text(x,y-radius-9,text=f'P{index+1}',fill=color,tags=tags)
            else:
                points=[xy(point) for point in p.points]
                if points:self.canvas.create_line(*[v for point in points+[points[0]] for v in point],fill=color,width=width,tags=tags)
        selected=set(self.tree.selection())
        for line in self.snapshot['lines']:
            index=line['bend_index'];a,b=xy(line['start']),xy(line['end']);color=COLORS[self.roles[index]]
            tags=(f'line:{index}',)
            if str(index) in selected:self.canvas.create_line(*a,*b,fill='#ffdc76',width=8)
            self.canvas.create_line(*a,*b,fill=color,width=3 if str(index) in selected else 2,tags=tags)
            self.canvas.create_text((a[0]+b[0])/2,(a[1]+b[1])/2-10,text=f'L{index+1}',fill=color,tags=tags)

    def load_record(self,path=None):
        from tkinter import filedialog,messagebox
        if self.analysis is None or self.busy:
            self.status.set('请先读取当前DXF及外轮廓，再载入对应记录。');return False
        if path is None:path=filedialog.askopenfilename(parent=self.window,filetypes=[('逐线审核记录','*.json')])
        if not path:return False
        try:
            from line_role_review import load_line_role_review,resolve_line_role_review
            from sheet_metal_pipeline import file_hash
            path=Path(path).resolve(strict=True);sha=file_hash(path)
            record=load_line_role_review(path,expected_file_sha256=sha)
            resolve_line_role_review(self.analysis,self.snapshot['profile_index'],record,require_confirmed=False)
            self.identity.set('');self.approved.set(False)
            self.roles={line['bend_index']:line['role'] for line in record['lines']}
            for index,role in self.roles.items():
                values=list(self.tree.item(str(index),'values'));values[-1]=LABELS[role];self.tree.item(str(index),values=values)
            self.saved_path=path;self.saved_sha=sha;self.saved_confirmed=record['confirmed']
            self.draw();self._buttons()
            self.status.set(('已载入有效审核，原审核人：'+record['confirmed_by']+'；可手动应用，尚未执行CAD。') if record['confirmed'] else '已载入草稿，仍需完成所有用途并具名确认；尚未应用。')
            self.journal.record('line_review_imported',path=str(path),confirmed=record['confirmed'],review_sha256=record['review_sha256'])
            return True
        except (OSError,ValueError) as error:messagebox.showerror('记录不能载入',str(error),parent=self.window);return False

    def save(self,confirmed):
        from tkinter import messagebox
        if self.analysis is None or self.busy:return False
        if confirmed and (not self.roles or not self.approved.get() or not self.identity.get().strip() or 'unreviewed' in self.roles.values()):
            self.status.set('请逐条核对所有线，填写审核人并勾选确认。');return False
        try:
            from line_role_review import save_line_role_record
            from sheet_metal_pipeline import file_hash
            path=self.record_dir/(f"lines-P{self.snapshot['profile_index']+1}-"+uuid.uuid4().hex[:12]+'.json')
            record=save_line_role_record(self.analysis,self.snapshot,self.roles,path,confirmed=confirmed,confirmed_by=self.identity.get())
            self.saved_path=path;self.saved_sha=file_hash(path);self.saved_confirmed=confirmed
            self.journal.record('line_review_saved',path=str(path),confirmed=confirmed,review_sha256=record['review_sha256'])
            self.status.set(('确认审核' if confirmed else '草稿')+'已保存：'+str(path));self._buttons()
            if confirmed and self.on_apply is not None:return self.apply_saved()
            return True
        except (OSError,ValueError) as error:
            self.journal.exception('line_review_save_failed',error);messagebox.showerror('审核未保存',str(error),parent=self.window);return False

    def apply_saved(self):
        from tkinter import messagebox
        if not self.saved_path or not self.saved_confirmed or self.on_apply is None:return False
        try:
            from line_role_review import load_line_role_review,resolve_line_role_review
            record=load_line_role_review(self.saved_path,expected_file_sha256=self.saved_sha)
            resolve_line_role_review(self.analysis,self.snapshot['profile_index'],record)
            data={'source':str(self.analysis.path),'profile':self.snapshot['profile_index']+1,'path':str(self.saved_path),'record':record}
            if self.on_apply(data) is False:
                self.status.set('审核已保存；主窗口仍在运行任务，尚未应用。结束后可点“应用已保存审核”。');return False
            self.status.set('审核已应用到主窗口；仍需核对板厚、折弯参数并确认任务，尚未执行CAD。');return True
        except (OSError,ValueError) as error:messagebox.showerror('审核不能应用',str(error),parent=self.window);return False

    def _destroyed(self,event):
        if event.widget is self.window:self.close(destroy=False)

    def close(self,destroy=True):
        if self.closed:return
        self.close_context()
        if self.frame_window is not None:self.frame_window.close()
        self.closed=True;self.version+=1
        try:self.window.after_cancel(self._poll_id)
        except (self.tk.TclError,AttributeError):pass
        if destroy:self.window.destroy()
