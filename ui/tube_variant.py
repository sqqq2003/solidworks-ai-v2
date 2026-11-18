"""Parametric tube form: preview first, then submit to the serial workbench queue."""
from dataclasses import asdict, is_dataclass
from datetime import datetime
import math
from pathlib import Path
import uuid

FIELDS=(('outer_width_mm','截面宽 mm'),('outer_height_mm','截面高 mm'),
        ('wall_thickness_mm','壁厚 mm'),('length_mm','总长 mm'),
        ('miter_start_deg','始端斜切 °'),('miter_end_deg','末端斜切 °'),
        ('count','孔数（无孔留空）'),('pitch_mm','孔距 mm'),
        ('diameter_mm','孔径 mm'),('seed_x_mm','首孔距始端 mm'),('offset_mm','孔横向偏移 mm'))


def cad_tube_to_parametric_spec(candidate):
    """Convert a discovered SquareTubeSpec (or plan dict) into a parametric tube spec dict.

    Only no-hole tubes or uniform axial linear circle-hole arrays (>=2 holes on the same
    face/offset/diameter/wall-penetration) are converted. Single-hole, non-uniform pitch,
    or slot/multi-row tubes are explicitly refused rather than silently dropping holes.
    """
    raw=asdict(candidate) if is_dataclass(candidate) else (dict(candidate) if isinstance(candidate,dict) else None)
    if not isinstance(raw,dict):
        raise ValueError('方管识别结果格式无效，无法转入参数化入口')
    spec={
        'outer_width_mm':float(raw['outer_width_mm']),
        'outer_height_mm':float(raw['outer_height_mm']),
        'wall_thickness_mm':float(raw['wall_thickness_mm']),
        'length_mm':float(raw['length_mm']),
        'miter_start_deg':float(raw.get('miter_start_deg',0.0) or 0.0),
        'miter_end_deg':float(raw.get('miter_end_deg',0.0) or 0.0),
    }
    if isinstance(raw.get('hole_pattern'),dict):
        hp=dict(raw['hole_pattern'])
        spec['hole_pattern']=hp
    else:
        holes=list(raw.get('holes') or ())
        if not holes and int(raw.get('hole_count',0) or 0)>0:
            raise ValueError('当前仅含孔数量摘要而缺少孔位明细，请从 DXF 图纸或计划结果带入')
        if not holes:
            spec['hole_pattern']=None
        else:
            if len(holes)<2:
                raise ValueError('单孔方管不属于线性孔阵列，不能自动转入孔阵列参数化入口')
            norm_holes=[asdict(h) if is_dataclass(h) else dict(h) for h in holes]
            if any(h.get('shape','circle')!='circle' for h in norm_holes):
                raise ValueError('含槽孔或异形孔的方管不能转入圆孔线性阵列参数化入口')
            h0=norm_holes[0]
            face=str(h0.get('face','top'))
            both=bool(h0.get('through_both_walls',True))
            dia=float(h0['diameter_mm'])
            off=float(h0.get('offset_mm',0.0) or 0.0)
            for h in norm_holes[1:]:
                if (str(h.get('face','top'))!=face or bool(h.get('through_both_walls',True)) is not both
                        or not math.isclose(float(h['diameter_mm']),dia,abs_tol=1e-3)
                        or not math.isclose(float(h.get('offset_mm',0.0) or 0.0),off,abs_tol=1e-3)):
                    raise ValueError('孔面、孔径、偏移或贯穿壁数不一致，不能合并为单一线性孔阵列')
            xs=sorted(float(h['x_mm']) for h in norm_holes)
            pitch=(xs[-1]-xs[0])/(len(xs)-1)
            if pitch<=0 or any(not math.isclose(x,xs[0]+i*pitch,abs_tol=0.05) for i,x in enumerate(xs)):
                raise ValueError('孔距不均匀，不能自动合并为等距线性孔阵列')
            spec['hole_pattern']={
                'seed_x_mm':round(xs[0],6),
                'diameter_mm':round(dia,6),
                'count':len(xs),
                'pitch_mm':round(pitch,6),
                'offset_mm':round(off,6),
                'face':face,
                'through_both_walls':both,
                'policy':'preserve_end_margins',
            }
    from tube_workflow import parse_spec
    parse_spec(spec)
    return spec


def discover_cad_tube_parametric_spec(source_path,variant=0):
    """Read-only DXF square tube discovery converted to a parametric tube spec."""
    path=Path(source_path).expanduser().resolve(strict=True)
    if path.suffix.casefold()!='.dxf':
        raise ValueError('请先将图纸转换为 DXF，再从 DXF 识别带入方管参数')
    from cad_analyzer import analyze_dxf
    from square_tube_part import discover_square_tubes
    specs=discover_square_tubes(analyze_dxf(path))
    if not specs:
        raise ValueError('图纸中未识别到方管候选规格')
    idx=int(variant or 0)
    if not 0<=idx<len(specs):
        raise ValueError(f'方管规格索引超出范围（0..{len(specs)-1}）：{idx}')
    return cad_tube_to_parametric_spec(specs[idx]),specs[idx].label


class TubeVariantWindow:
    def __init__(self,parent,on_queue,*,sw_exe=''):
        import tkinter as tk
        from tkinter import ttk
        self.tk=tk;self.on_queue=on_queue;self.request=None;self.closed=False;self.baseline=None
        self.window=tk.Toplevel(parent);self.window.title('方管参数化');self.window.geometry('860x730');self.window.minsize(780,650)
        self.window.protocol('WM_DELETE_WINDOW',self.close)
        self.window.bind('<Destroy>',lambda event:setattr(self,'closed',True) if event.widget is self.window else None,add='+')
        body=ttk.Frame(self.window,padding=16);body.pack(fill='both',expand=True)
        ttk.Label(body,text='方管参数化',font=('Microsoft YaHei UI',17)).pack(anchor='w')
        ttk.Label(body,text='新建可编辑方管，或读取本入口的绑定记录继续改型；原模型保留。').pack(anchor='w',pady=(4,12))
        self.mode=tk.StringVar(value='新建方管');self.receipt=tk.StringVar()
        row=ttk.Frame(body);row.pack(fill='x')
        ttk.Combobox(row,textvariable=self.mode,values=['新建方管','修改已有参数化方管'],state='readonly',width=24).pack(side='left')
        ttk.Button(row,text='选择模型绑定记录',command=self.choose_receipt).pack(side='left',padx=8)
        ttk.Button(row,text='从DXF识别带入',command=self.choose_cad_dxf).pack(side='left')
        ttk.Label(body,textvariable=self.receipt,wraplength=800).pack(anchor='w',pady=4)
        self.values={key:tk.StringVar(value='0' if key in ('miter_start_deg','miter_end_deg','offset_mm') else '') for key,_ in FIELDS}
        grid=ttk.Frame(body);grid.pack(fill='x',pady=8);self.entries={}
        for i,(key,label) in enumerate(FIELDS):
            r,c=divmod(i,3)
            cell=ttk.Frame(grid);cell.grid(row=r,column=c,sticky='ew',padx=(0,14),pady=3);grid.columnconfigure(c,weight=1)
            ttk.Label(cell,text=label).pack(anchor='w')
            entry=ttk.Entry(cell,textvariable=self.values[key]);entry.pack(fill='x');self.entries[key]=entry
        options=ttk.Frame(body);options.pack(fill='x',pady=4)
        self.face=tk.StringVar(value='top');self.policy=tk.StringVar(value='保持两端孔心边距');self.both=tk.BooleanVar(value=True)
        ttk.Label(options,text='孔面').pack(side='left')
        self.face_box=ttk.Combobox(options,textvariable=self.face,values=['top','side'],state='readonly',width=7);self.face_box.pack(side='left',padx=6)
        self.policy_box=ttk.Combobox(options,textvariable=self.policy,values=['保持两端孔心边距','固定孔距'],state='readonly',width=22);self.policy_box.pack(side='left',padx=6)
        self.both_check=ttk.Checkbutton(options,text='贯穿两壁',variable=self.both);self.both_check.pack(side='left')
        ttk.Label(body,text='top：截面宽方向的上表面；side：截面高方向的侧面。改型保留孔面、孔径、首孔位置及斜切朝向。',wraplength=800).pack(anchor='w',pady=4)
        self.sw_exe=tk.StringVar(value=sw_exe);self.parent_path=tk.StringVar(value=str(Path.home()/'Desktop'/'text'))
        for label,var,is_dir in [('SolidWorks 程序',self.sw_exe,False),('结果父目录',self.parent_path,True)]:
            row=ttk.Frame(body);row.pack(fill='x',pady=3)
            ttk.Label(row,text=label,width=19).pack(side='left');ttk.Entry(row,textvariable=var).pack(side='left',fill='x',expand=True)
            ttk.Button(row,text='选择',command=lambda v=var,d=is_dir:self.choose_path(v,d)).pack(side='left',padx=6)
        ttk.Button(body,text='预览参数与孔位（不启动 CAD）',command=self.preview).pack(anchor='w',pady=8)
        self.summary=tk.StringVar(value='填写尺寸，预览后确认加入任务队列。')
        ttk.Label(body,textvariable=self.summary,wraplength=800,justify='left').pack(fill='x',pady=6)
        self.confirmed=tk.BooleanVar(value=False)
        ttk.Checkbutton(body,text='已核对尺寸和联动规则，仅生成新的模型副本',variable=self.confirmed,command=self.buttons).pack(anchor='w')
        self.queue_button=ttk.Button(body,text='加入任务队列',command=self.enqueue,state='disabled');self.queue_button.pack(anchor='w',pady=8)
        self.status=tk.StringVar(value='参数化建模核验与生产验收分开；不自动填写材料、图号或公差。')
        ttk.Label(body,textvariable=self.status,wraplength=800).pack(anchor='w')
        for var in (*self.values.values(),self.face,self.policy,self.both,self.sw_exe,self.parent_path):var.trace_add('write',self.invalidate)
        self.mode.trace_add('write',self.mode_changed)
        self.mode_changed()

    def choose_path(self,var,is_dir):
        from tkinter import filedialog
        path=filedialog.askdirectory(parent=self.window) if is_dir else filedialog.askopenfilename(parent=self.window,filetypes=[('SolidWorks','SLDWORKS.exe')])
        if path:var.set(path)

    def mode_changed(self,*_):
        self.invalidate()
        modify=self.mode.get()!='新建方管'
        hp=(self.baseline or {}).get('hole_pattern')
        if modify and self.baseline is not None:
            for key in ('diameter_mm','seed_x_mm','offset_mm'):
                self.values[key].set(str(hp[key]) if hp else '')
            self.face.set(hp['face'] if hp else 'top')
            self.both.set(hp['through_both_walls'] if hp else True)
            self.policy.set('固定孔距' if hp and hp['policy']=='fixed_pitch' else '保持两端孔心边距')
            if hp is None:
                self.values['count'].set('');self.values['pitch_mm'].set('')
            elif hp['policy']=='preserve_end_margins':
                self.values['pitch_mm'].set(str(hp['pitch_mm']))
        for key in ('diameter_mm','seed_x_mm','offset_mm'):
            self.entries[key].configure(state='disabled' if modify else 'normal')
        self.face_box.configure(state='disabled' if modify else 'readonly')
        self.policy_box.configure(state='disabled' if modify else 'readonly')
        self.both_check.configure(state='disabled' if modify else 'normal')
        self.entries['count'].configure(state='disabled' if modify and not hp else 'normal')
        self.entries['pitch_mm'].configure(state='disabled' if modify and (not hp or self.policy.get()=='保持两端孔心边距') else 'normal')

    def invalidate(self,*_):
        self.request=None;self.confirmed.set(False);self.buttons()
        self.summary.set('输入已变化，请重新预览。')
        self.status.set('旧审核已清除，重新预览后才能加入队列。')

    def buttons(self):
        self.queue_button.configure(state='normal' if self.request is not None and self.confirmed.get() else 'disabled')

    def choose_receipt(self):
        from tkinter import filedialog
        path=filedialog.askopenfilename(parent=self.window,title='选择结果目录内 tube-model.json',filetypes=[('方管绑定记录','*.json')])
        if not path:return
        self.invalidate();self.receipt.set('');self.baseline=None
        try:
            from tube_workflow import read_model_receipt
            record,_=read_model_receipt(path);base=record['binding']['baseline_spec']
            self.receipt.set(path);self.baseline=base
            for key,var in self.values.items():var.set(str(base.get(key,'')))
            hp=base.get('hole_pattern')
            if hp:
                for key in ('count','pitch_mm','diameter_mm','seed_x_mm','offset_mm'):self.values[key].set(str(hp[key]))
                self.face.set(hp['face']);self.both.set(hp['through_both_walls'])
                self.policy.set('保持两端孔心边距' if hp['policy']=='preserve_end_margins' else '固定孔距')
            self.mode.set('修改已有参数化方管');self.status.set('已读取基线，填写目标尺寸后预览。')
        except Exception as exc:self.error(exc)

    def load_cad_spec(self,candidate,*,source_label=''):
        self.invalidate();self.receipt.set('');self.baseline=None
        spec=cad_tube_to_parametric_spec(candidate)
        self.mode.set('新建方管')
        for key in ('outer_width_mm','outer_height_mm','wall_thickness_mm','length_mm','miter_start_deg','miter_end_deg'):
            self.values[key].set(f"{spec[key]:g}")
        hp=spec.get('hole_pattern')
        if hp:
            for key in ('count','pitch_mm','diameter_mm','seed_x_mm','offset_mm'):
                self.values[key].set(f"{hp[key]:g}" if isinstance(hp[key],float) else str(hp[key]))
            self.face.set(hp['face']);self.both.set(bool(hp['through_both_walls']))
            self.policy.set('固定孔距' if hp.get('policy')=='fixed_pitch' else '保持两端孔心边距')
        else:
            for key in ('count','pitch_mm','diameter_mm','seed_x_mm'):
                self.values[key].set('')
            self.values['offset_mm'].set('0')
        if source_label:
            self.receipt.set('已从图纸识别带入：'+str(source_label))
        self.preview()
        self.confirmed.set(False);self.buttons()
        self.status.set('已从图纸识别带入方管参数，请核对预览后勾选确认。')
        return spec

    def choose_cad_dxf(self):
        from tkinter import filedialog
        path=filedialog.askopenfilename(parent=self.window,title='选择方管 DXF 图纸',filetypes=[('DXF 图纸','*.dxf')])
        if not path:return
        try:
            spec,label=discover_cad_tube_parametric_spec(path,variant=0)
            self.load_cad_spec(spec,source_label=f"{Path(path).name} ({label})")
        except Exception as exc:self.error(exc)

    def preview(self):
        self.invalidate()
        try:
            from tube_workflow import prepare_request
            values={k:v.get().strip() for k,v in self.values.items()}
            dimensions={k:float(values[k]) for k in ('outer_width_mm','outer_height_mm','wall_thickness_mm','length_mm','miter_start_deg','miter_end_deg')}
            if self.mode.get()=='新建方管':
                hp=None
                if values['count']:
                    hp={k:float(values[k]) for k in ('pitch_mm','diameter_mm','seed_x_mm','offset_mm')}
                    hp.update(count=int(values['count']),face=self.face.get(),through_both_walls=self.both.get(),
                              policy='preserve_end_margins' if self.policy.get()=='保持两端孔心边距' else 'fixed_pitch')
                elif any(values[k] for k in ('pitch_mm','diameter_mm','seed_x_mm')):raise ValueError('填写孔参数时也需要孔数；无孔请清空孔参数')
                request=prepare_request(spec=dict(dimensions,hole_pattern=hp))
            else:
                if not self.receipt.get():raise ValueError('请先选择本入口生成的模型绑定记录')
                hp=(self.baseline or {}).get('hole_pattern')
                if hp and not values['count']:raise ValueError('请填写目标孔数；当前改型不支持删除孔阵列')
                if hp and self.policy.get()=='固定孔距' and not values['pitch_mm']:
                    raise ValueError('请填写目标孔距，不能留空沿用旧值')
                if values['count']:dimensions['hole_count']=int(values['count'])
                if self.policy.get()=='固定孔距' and values['pitch_mm']:dimensions['hole_pitch_mm']=float(values['pitch_mm'])
                request=prepare_request(receipt_path=self.receipt.get(),changes=dimensions)
            from square_tube_parametric import expand_parametric_tube_spec
            from tube_workflow import parse_spec
            target=request['spec'];expanded=expand_parametric_tube_spec(parse_spec(target))
            base=request.get('baseline_spec')
            brief=lambda v:f"{v['outer_width_mm']:g}×{v['outer_height_mm']:g}×{v['wall_thickness_mm']:g}，L{v['length_mm']:g} mm"
            hp=target.get('hole_pattern');holes='无孔' if hp is None else f"{hp['count']} 孔，孔距 {hp['pitch_mm']:g} mm；首孔 {expanded.holes[0].x_mm:g}，末孔 {expanded.holes[-1].x_mm:g} mm"
            self.summary.set(('原值 '+brief(base)+' → ' if base else '')+'目标 '+brief(target)+'\n'+holes+f"；两端斜切 {target['miter_start_deg']:g}° / {target['miter_end_deg']:g}°")
            self.request=request;self.status.set('预览完成，请核对后勾选确认。');self.buttons()
        except Exception as exc:self.error(exc)

    def enqueue(self):
        if self.request is None or not self.confirmed.get():return False
        try:
            from project_workbench import confirm_job,build_command
            parent=Path(self.parent_path.get()).expanduser().resolve(strict=True)
            if not parent.is_dir():raise ValueError('结果父目录必须是已有文件夹')
            output=parent/('方管参数化-'+datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+uuid.uuid4().hex[:4])
            job=confirm_job({'kind':'tube_parametric','action':'generate','name':'方管参数化',
                'tube_request':self.request,'sw_exe':self.sw_exe.get(),'output':str(output)})
            build_command(job)
            if self.on_queue(job):
                self.confirmed.set(False);self.buttons();self.status.set('已加入任务队列；返回主窗口开始运行。');return True
        except Exception as exc:self.invalidate();self.error(exc)
        return False

    def error(self,exc):
        from app_logging import get_journal
        get_journal().exception('tube_form_failed',exc)
        self.status.set('未通过：'+str(exc))

    def close(self):
        self.closed=True;self.window.destroy()
