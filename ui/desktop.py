"""A focused Tk desktop; widgets are created only by Workbench/run."""
from pathlib import Path
import json
import math
import os
import queue
import threading
import tkinter as _tk
import sys

# 启用 Windows 高分屏 (High-DPI) 原生清晰渲染，彻底告别 125%/150%/200% 缩放下的字体/线条模糊发虚
if sys.platform == 'win32':
    try:
        import ctypes
        try:
            ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
        except Exception:
            try:
                ctypes.windll.shcore.SetProcessDpiAwareness(2)
            except Exception:
                try:
                    ctypes.windll.shcore.SetProcessDpiAwareness(1)
                except Exception:
                    ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass

ROOT=Path(__file__).resolve().parents[1]
# The presentation package also supports direct imports from the project root.
if str(ROOT/'src') not in sys.path:sys.path.insert(0,str(ROOT/'src'))
from desktop_jobs import MODES, ACTIONS, QL_ACTIONS, STATUS_LABELS, build_desktop_job

# 视觉语言：暖米白 / 近黑墨绿底，灰阶分层，1px 细线，单一墨绿强调色。
# 两套 token 与画布设计稿的 Light / Dark 模式一一对应；只影响呈现层。
_THEMES={
    'light':{
        'BG':'#F7F5EF','SURFACE':'#FFFFFF','SURFACE2':'#F1EFE8','SURFACE3':'#E9E7DF',
        'LINE':'#E2DFD6','LINE_STRONG':'#CFCBC0',
        'INK':'#1C211E','INK2':'#5B645E','INK3':'#646D66',
        'ACCENT':'#2F6E5F','ACCENT_SOFT':'#E5F0EB',
        'BTN_BG':'#1C211E','BTN_INK':'#FFFFFF','BTN_HOVER':'#333B36','BTN_PRESSED':'#000000',
        'NAV':'#F1EFE8','NAV_ACTIVE':'#EDEBE3',
        'OK':'#4B8265','OK_SOFT':'#E6EFE8','WARN':'#8F6A27','WARN_SOFT':'#F3EBDA',
        'DANGER':'#A85A50','DANGER_SOFT':'#F5E7E4',
        'CANVAS_BG':'#FFFFFF','CANVAS_LINE':'#1C211E'},
    'dark':{
        'BG':'#0A0C0B','SURFACE':'#141715','SURFACE2':'#1B1F1C','SURFACE3':'#252A26',
        'LINE':'#2A302B','LINE_STRONG':'#3A423B',
        'INK':'#F2F5F1','INK2':'#A6B0A8','INK3':'#8A948B',
        'ACCENT':'#7FD8B8','ACCENT_SOFT':'#17302A',
        'BTN_BG':'#F2F5F1','BTN_INK':'#0A0C0B','BTN_HOVER':'#DCE3DC','BTN_PRESSED':'#C7D1C9',
        'NAV':'#1B1F1C','NAV_ACTIVE':'#222722',
        'OK':'#8CCFA4','OK_SOFT':'#16281E','WARN':'#D9B26A','WARN_SOFT':'#2A2316',
        'DANGER':'#DF8E84','DANGER_SOFT':'#2A1A18',
        'CANVAS_BG':'#141715','CANVAS_LINE':'#A6B0A8'}}

_ACTIVE_THEME='light'
_THEME_PREFS=Path.home()/'.solidworks_ai_ui_theme'

def initial_theme():
    """环境变量优先，其次记住上次在应用里选的主题。"""
    name=str(os.environ.get('SW_AI_THEME') or '').strip().lower()
    if name in _THEMES:return name
    try:
        saved=_THEME_PREFS.read_text(encoding='utf-8').strip().lower()
        if saved in _THEMES:return saved
    except OSError:pass
    return 'light'

def remember_theme(name):
    try:_THEME_PREFS.write_text(name,encoding='utf-8')
    except OSError:pass

def apply_theme(name='light'):
    """切换整套色值。控件创建前调用；运行时由 Workbench.set_theme 重染已存在的控件。"""
    global _ACTIVE_THEME
    name=str(name).strip().lower()
    if name not in _THEMES:name='light'
    tokens=_THEMES[name];_ACTIVE_THEME=name
    scope=globals();scope.update(tokens)
    # 旧常量名保留为别名，避免呈现层之外的代码被牵动。
    scope['WHITE']=tokens['SURFACE'];scope['MUTED']=tokens['INK2']
    scope['BLUE']=tokens['ACCENT'];scope['BLUE_SOFT']=tokens['ACCENT_SOFT'];scope['BLUE_HOVER']=tokens['BTN_HOVER']
    scope['MINT']=tokens['ACCENT'];scope['MINT_SOFT']=tokens['ACCENT_SOFT'];scope['LILAC']=tokens['SURFACE2']
    return tokens

def theme_color_map(old,new):
    """旧主题色值 → 新主题色值，用于遍历重染已创建的控件与 Canvas 图元。"""
    a,b=_THEMES[old],_THEMES[new];mapping={}
    for key,value in a.items():mapping.setdefault(value,b[key])
    return mapping

def _round_rect_points(x1,y1,x2,y2,radius):
    """用离散圆弧点拼一个精确的圆角矩形；单个 polygon，四角无接缝。"""
    r=max(0,min(radius,(x2-x1)/2,(y2-y1)/2))
    if r<=0:return [x1,y1,x2,y1,x2,y2,x1,y2]
    points=[]
    for cx,cy,start in ((x2-r,y1+r,-90),(x2-r,y2-r,0),(x1+r,y2-r,90),(x1+r,y1+r,180)):
        for step in range(0,91,10):
            angle=math.radians(start+step)
            points.extend((cx+r*math.cos(angle),cy+r*math.sin(angle)))
    return points


class PillButton(_tk.Button):
    """Tk 原生 Button 画不出圆角；这里保留完整的 Button 语义
    （text / command / state / invoke / cget / 键盘焦点），只在其上叠一层自绘 Canvas
    负责 pill 形状与文字。业务绑定和回归测试读到的仍是同一个 tk.Button 实例。"""
    _REDRAW_KEYS=frozenset(('bg','background','fg','foreground','text','font','anchor',
        'justify','padx','pady','state','highlightbackground','disabledforeground',
        'activebackground','activeforeground','width','height','wraplength'))

    def __init__(self,master,**kw):
        super().__init__(master,**kw)
        self._sw_radius=None;self._sw_border=None;self._sw_pressed=False
        self._sw_marker=False;self._sw_quiet=False
        try:parent_bg=master.cget('bg')
        except Exception:parent_bg='#FFFFFF'
        surface=_tk.Canvas(self,bg=parent_bg,highlightthickness=0,bd=0,takefocus=0)
        # 外扩 1px 盖住 Button 自身的边框带，否则四角会露出直角底色。
        surface.place(x=-1,y=-1,relwidth=1,relheight=1,width=2,height=2)
        self._sw_surface=surface
        # Canvas 收到鼠标事件时，同时执行 Button 上绑定的 hover / press / release 回调。
        surface.bindtags((str(surface),str(self),str(self.winfo_toplevel()),'all'))
        surface.bind('<ButtonPress-1>',self._surface_press)
        surface.bind('<ButtonRelease-1>',self._surface_release)
        self.bind('<Configure>',lambda event:self._schedule_redraw(),add='+')
        # 键盘 Tab 到按钮时画出焦点环，否则键盘用户看不到当前位置。
        self.bind('<FocusIn>',lambda event:self._schedule_redraw(),add='+')
        self.bind('<FocusOut>',lambda event:self._schedule_redraw(),add='+')
        self._schedule_redraw()

    def configure(self,cnf=None,**kw):
        result=super().configure(cnf,**kw)
        merged=dict(cnf) if isinstance(cnf,dict) else {}
        merged.update(kw)
        if merged and self._REDRAW_KEYS.intersection(merged):self._schedule_redraw()
        return result
    config=configure

    def _surface_press(self,event):
        self._sw_pressed=True

    def _surface_release(self,event):
        pressed=self._sw_pressed;self._sw_pressed=False
        if pressed and str(self.cget('state'))!='disabled':self.invoke()

    def _schedule_redraw(self):
        # 同步重绘：一次只重建两个 Canvas 图元，也避免 after_idle 在窗口销毁后残留 Tcl 回调。
        try:self._redraw()
        except Exception:pass

    def _redraw(self):
        surface=self._sw_surface
        width,height=surface.winfo_width(),surface.winfo_height()
        if width<2 or height<2:return
        state=str(self.cget('state'));quiet=bool(getattr(self,'_sw_quiet',False))
        if state=='disabled':
            # 普通按钮：第三级灰阶底 + 二级文字色。导航类（quiet）保持原底色、只降文字对比，
            # 避免任务运行时整列导航变成一排灰块。
            fill,ink=(str(self.cget('bg')),INK3) if quiet else (SURFACE3,INK2)
        else:
            fill=str(self.cget('bg'));ink=str(self.cget('fg'))
        border=fill if state=='disabled' else str(self._sw_border or fill)
        try:focused=state!='disabled' and self.focus_get() is self
        except Exception:focused=False
        radius=self._sw_radius
        if radius is None:radius=height/2 if height<=56 else 14
        inset=2 if focused else 1
        surface.delete('all')
        surface.create_polygon(_round_rect_points(inset,inset,width-inset,height-inset,radius),
                               fill=fill,outline=ACCENT if focused else border,width=2 if focused else 1)
        if getattr(self,'_sw_marker',False):
            # 当前所在的导航项：左侧一根圆角墨绿竖条，质感更精细
            surface.create_polygon(_round_rect_points(4,height*0.25,8,height*0.75,2),fill=ACCENT,outline='')
        anchor=str(self.cget('anchor'));left=anchor.startswith('w')
        drop=1 if getattr(self,'_sw_pressed',False) else 0
        surface.create_text(round(14 if left else width/2),round(height/2+drop),
            text=str(self.cget('text')),fill=ink,font=self.cget('font'),
            justify=self.cget('justify'),anchor='w' if left else 'center')


apply_theme(initial_theme())


def _describe_hole_check(status,reason=None):
    if status=='matched':return '\n孔槽已在外轮廓唯一方向下核对。'
    if status=='legacy_unverified':return '\n旧版或无轮廓孔槽证据，仅核对基本下料尺寸与闭合检查（较低验证范围）。'
    if status=='frame_review_required':
        if reason=='outer_frame_ambiguous':return '\n对称外轮廓存在多个方向，孔槽位置与方向仍待人工确认。'
        if reason in {'curved_outer_unsupported','curved_or_complex_outer_frame_not_supported'}:
            return '\n含曲边或复杂外轮廓，孔槽位置与方向仍待人工确认。'
        return '\n外轮廓方向或形状仍待人工确认，孔槽未自动通过。'
    if status in {'unsupported_hole_type','review_required'}:return '\n存在未支持孔型或需复核特征，孔槽仍待人工确认。'
    if status in {'not_recorded','not_requested',None,''}:return '\n未执行孔槽自动核对，孔槽位置与尺寸仍待人工确认。'
    return '\n孔槽核对状态待人工复核（未自动通过）。'


def discover_result_entries(row, report_path=None):
    """UX 3：统一收集任务实际产出的文件入口；存在则可点击，未生成的保持禁用（绝不虚构产物）。"""
    if not isinstance(row, dict):
        return None
    if row.get('status') in {'analyzed', 'planned'} and not row.get('artifact') and not row.get('output_dir'):
        return None
    entries = {
        'model': None,
        'flat_dxf': None,
        'spec_note': None,
        'pdf_or_bom': None,
        'inspection_record': None,
    }
    art_path = (row.get('artifact') or {}).get('path')
    if art_path and Path(art_path).is_file():
        entries['model'] = str(Path(art_path).resolve())
    if 'batch_model_paths' in row:
        entries['model'] = next((path for path in row['batch_model_paths'] if Path(path).is_file()),None)
    out_dir = row.get('output_dir')
    if out_dir and Path(out_dir).is_dir():
        folder = Path(out_dir).resolve()
        if entries['model'] is None and 'batch_model_paths' not in row:
            models = sorted(folder.rglob('*.SLDPRT')) + sorted(folder.rglob('*.sldprt'))
            if models:
                entries['model'] = str(models[0].resolve())
        for cand in list(folder.glob('*下料*.dxf')) + list(folder.glob('cutting.DXF')) + list(folder.rglob('*展开*.dxf')) + list(folder.glob('*.DXF')):
            if cand.is_file() and '参考' not in cand.name and 'source' not in cand.name.casefold():
                entries['flat_dxf'] = str(cand.resolve())
                break
        for cand in (list(folder.glob('方管下料与工艺说明.txt')) + list(folder.glob('改型尺寸与接口核对说明.txt'))
                     + list(folder.rglob('*尺寸与工艺说明*.txt')) + list(folder.rglob('*.txt'))):
            if cand.is_file():
                entries['spec_note'] = str(cand.resolve())
                break
        for cand in list(folder.rglob('*.pdf')) + list(folder.rglob('*.PDF')) + list(folder.rglob('*BOM*.csv')):
            if cand.is_file():
                entries['pdf_or_bom'] = str(cand.resolve())
                break
        for cand in (folder / 'delivery-manifest.json', folder / 'manifest.json', folder / 'part-delivery-manifest.json', folder / 'batch_drawing_manifest.json', folder / 'tube-model.json', folder / 'roller-turned-model.json'):
            if cand.is_file():
                entries['inspection_record'] = str(cand.resolve())
                break
    if entries['inspection_record'] is None and report_path and Path(report_path).is_file():
        entries['inspection_record'] = str(Path(report_path).resolve())
    return entries


def explain_task_result(row):
    """Summarize failures without turning an incomplete result into a pass."""
    status=row.get('status','review_required')
    title=STATUS_LABELS.get(status,status)+' · '+str(row.get('name',row.get('kind','任务')))
    if 'batch_delivery_verified' in row:
        selected=row.get('batch_selected_parts',row.get('batch_delivery_verified_parts',0))
        models_ok=row.get('batch_models_completed',row.get('batch_delivery_verified_parts',0))
        docs_ok=row.get('batch_delivery_verified_parts',0)
        hole_ok=row.get('hole_checks_matched',0)
        hole_pending=row.get('hole_checks_pending',0)
        failed_total=row.get('batch_models_failed',0)+row.get('batch_delivery_incomplete_parts',0)
        not_run_total=max(row.get('batch_models_not_run',0),row.get('batch_delivery_not_run_parts',0))
        return (title+'\n模型完成：'+str(models_ok)+'/'+str(selected)+' 件；资料完整：'+str(docs_ok)+' 件。'
                +'\n孔槽匹配：'+str(hole_ok)+' 件；待确认：'+str(hole_pending)+' 件；失败：'+str(failed_total)+' 件；未运行：'+str(not_run_total)+' 件。'
                +'\n结果目录：'+str(row.get('output_dir',''))+'\n每件包含下料DXF、适用的折弯参考及尺寸/工艺说明；仍需工程验收。')
    if 'batch_model_paths' in row:
        count=len(row['batch_model_paths'])
        selected=row['batch_selected_parts']
        skipped=row['batch_excluded_parts']
        summary=f'\n已生成 {count}/{selected} 件已选零件。'
        if skipped:summary+=f'另有 {skipped} 件未选择。'
        return title+summary
    if row.get('kind')=='plate_variant' and status=='reopen_geometry_verified':
        return title+'\n已核对保存重开、原生方程和实际孔位。\n结果目录：'+str(row.get('output_dir',''))+'\n目录含模型、下料DXF及尺寸说明；仍需工程验收。'
    if row.get('kind')=='tube_parametric' and status=='reopen_geometry_verified':
        return title+'\n已核对保存重开、方管截面、斜切、孔阵列与草图约束。\n结果目录：'+str(row.get('output_dir',''))+'\n下次改型请选择目录内 tube-model.json；材料、公差与制造验收仍待核对。'
    if row.get('kind')=='roller_turned_parametric' and status=='reopen_geometry_verified':
        return title+'\n已核对保存重开包络、配置及锁死配合接口。\n结果目录：'+str(row.get('output_dir',''))+'\n目录含模型副本、roller-turned-model.json 及改型尺寸与接口核对说明；仍需工程验收。'
    if status=='reopen_sheet_parameters_verified':
        bundle=('\n下料资料目录：'+str(row.get('output_dir',''))+'\n已导出下料DXF、适用的折弯参考和工艺说明。'+_describe_hole_check(row.get('hole_check_status','not_recorded'),row.get('hole_check_reason'))) if row.get('sheet_delivery_verified') is True else ''
        return title+'\n已核对保存重开、板厚及适用的折弯半径、角度、位置和扣除参数。\n输出文件：'+str((row.get('artifact') or {}).get('path',''))+bundle+'\n完整尺寸链、孔槽及机械验收仍待核对，未批准生产。'
    if status in {'reopen_dimensions_verified','reopened_rebuilt'}:
        done=next((event for event in row.get('events',[]) if isinstance(event,dict) and event.get('event')=='done'),{})
        reopen=done.get('reopen') or {}
        dims=reopen.get('dimensions_mm') or []
        dims_line=('\n重开实测包络：'+' × '.join(f'{float(v):.2f}' for v in dims)+' mm') if dims else ''
        tube_line=''
        if row.get('kind')=='tube' and done.get('section'):
            vol=done.get('measured_volume_mm3')
            tube_line='\n方管截面：'+str(done.get('section'))+(f'；实测体积：{float(vol):.1f} mm³' if isinstance(vol,(int,float)) else '')
        bundle=('\n零件资料包目录：'+str(row.get('output_dir',''))+'\n已输出版本与配置绑定的模型副本、来源图纸副本及工艺说明。') if row.get('part_delivery_verified') is True else ''
        return (title+'\n输出文件：'+str((row.get('artifact') or {}).get('path',done.get('path','')))
                +dims_line+tube_line+bundle
                +'\n已核对保存重开与实体包络；包络核对不代表完整几何或生产验收，未批准生产。')
    if status=='analyzed':
        analysis=next((event for event in row.get('events',[]) if isinstance(event,dict) and event.get('event')=='analysis'),None)
        if analysis:
            warnings=analysis.get('warnings') or []
            if analysis.get('kind') in {'turned','tube'} and isinstance(analysis.get('parts'),list):
                parts=analysis['parts']
                brief='；'.join(
                    f"#{p.get('index',0)} {p.get('label','')}({p.get('section') or ('L='+str(p.get('length_mm','?'))+'mm')})"
                    for p in parts[:5]
                )
                return (title+f'\n识别候选规格：{len(parts)} 项'+(f'（{brief}）' if brief else '')
                        +('\n提醒：'+'；'.join(map(str,warnings)) if warnings else '')
                        +'\n请核对规格索引与关键尺寸，尚未生成或验收 SolidWorks 模型。')
            roller_extra=''
            if isinstance(analysis.get('roller_variants'),list) and analysis['roller_variants']:
                roller_extra=f"；候选滚筒规格：{len(analysis['roller_variants'])}"
            detector_block=''
            if isinstance(analysis.get('detectors'),dict):
                from part_detector_status import format_detector_lines
                detector_block='\n识别器分项状态：\n'+'\n'.join(format_detector_lines(analysis['detectors']))
            return (title+'\n候选轮廓：'+str(analysis.get('profile_count','未知'))+
                    '；候选折弯线：'+str(analysis.get('bend_line_count','未知'))+roller_extra+
                    detector_block+
                    ('\n提醒：'+'；'.join(map(str,warnings)) if warnings else '')+
                    '\n候选线条需逐项核对，尚未生成或验收 SolidWorks 模型。')
    if status=='planned':
        plan_ev=next((event for event in row.get('events',[]) if isinstance(event,dict) and event.get('event')=='plan'),None)
        if plan_ev:
            pending=plan_ev.get('pending') or []
            plan_obj=plan_ev.get('plan') if isinstance(plan_ev.get('plan'),dict) else {}
            extra=''
            if plan_ev.get('kind')=='tube' and plan_obj.get('length_mm'):
                extra=f"\n截面：{plan_obj.get('outer_width_mm')}×{plan_obj.get('outer_height_mm')}×{plan_obj.get('wall_thickness_mm')} mm；总长：{plan_obj.get('length_mm'):g} mm"
            elif plan_ev.get('kind')=='roller' and plan_obj.get('overall_length_mm'):
                extra=f"\n滚筒类型：{plan_obj.get('roller_type','')}；总长：{plan_obj.get('overall_length_mm'):g} mm；筒径：{plan_obj.get('outer_diameter_mm'):g} mm"
            return (title+extra
                    +('\n待确认项：'+'、'.join(map(str,pending)) if pending else '\n关键计划参数已齐备，请人工复核确认后再执行原生生成。')
                    +'\n当前仅生成特征计划，尚未执行 SolidWorks 建模。')
    if status in {'review_required','generated_unverified','degraded'}:
        artifact=row.get('artifact') or {}
        done=next((event for event in row.get('events',[]) if isinstance(event,dict) and event.get('event')=='done'),{})
        path=artifact.get('path')
        if path:
            result=title+'\n输出文件：'+str(path)
            if 'reopen' in done and done['reopen'] is None:
                result+='\n重开验证尚未完成；请检查运行详情，不能作为生产验收。'
            else:
                result+='\n仍需核对模型和工程要求，不能作为生产验收。'
            return result
    if status not in {'failed','timed_out'}:
        return title
    events=row.get('events') or []
    messages=[str(e.get('message','')) for e in events if isinstance(e,dict) and e.get('event')=='error']
    detail=str(row.get('error') or (messages[-1] if messages else ''))
    diagnostic=detail+' '+str(row.get('stderr') or '')
    if 'Contour search limit reached' in diagnostic:
        return title+'\n图纸中的线条较复杂，暂时无法完整识别轮廓。可先查看图纸概览，确认图层和标注，再准备单个零件的图纸。'
    if status=='timed_out':
        return title+'\n任务等待超时。后台进程可能仍在运行，请先查看运行记录，不要重复启动。'
    if detail:
        return title+'\n原因：'+detail[:350]+'\n可在“运行详情”中查看完整记录。'
    return title+'\n请打开“运行详情”查看原因。'


class Workbench:
    def __init__(self, root):
        import tkinter as tk
        from tkinter import ttk, font
        self.tk=tk;self.ttk=ttk;self.root=root
        from app_logging import get_journal,install_tk_hook
        self.journal=get_journal();install_tk_hook(root)
        self.state={'busy':False,'jobs':[]};self.messages=queue.Queue();self.stop=threading.Event()
        self.values={k:tk.StringVar(value=v) for k,v in {
            'kind':'sheet','source':'','output':'','sw_exe':'','machine':'QL-5050PX','ql_action':'plan',
            'profile':'1','variant':'0','thickness':'','radius':'','angle':'','k_factor':'',
            'uniform_scale':'','line_role_review':'',
            'length':'1800','width':'900','height':'1500'}.items()}
        self.confirmed=tk.BooleanVar();self.flip=tk.BooleanVar();self.inferred=tk.BooleanVar();self.preserve_circle_holes=tk.BooleanVar();self.flat_only=tk.BooleanVar()
        self.sheet_delivery=tk.BooleanVar(value=False)
        self.part_delivery=tk.BooleanVar(value=False)
        self.sheet_preview_events=queue.Queue();self.sheet_preview_token=0;self.sheet_preview_running=False
        self.last_sheet_resize_preview=None
        self.progress_events=queue.Queue()
        self.batch_line_review_binding=None
        self.native_open=False;self.advanced_open=False;self.detail_open=False
        self.report_text='';self.inputs=[];self.nav_buttons={};self.row_ids=[];self.parameter_entries={}
        self.pages={};self.active_page_key='home'
        from ui.workbench_context import WorkbenchContext
        self.ctx=WorkbenchContext(sw_var=self.values['sw_exe'],navigator=self.switch_page,journal=self.journal,root=ROOT)
        self.ctx.detect_and_load_defaults()
        self.running_rows=[];self.running_jobs=[];self.queue_running=False;self.last_request=None
        self.settings_open=False;self.chat_cards=[];self.tool_panels=[];self.composer_focused=False
        self.ai_session=None;self.ai_connections={};self.ai_local_review=False;self.ai_busy=False;self.ai_generation=0
        self.workspace_store=None;self.saved_messages=[];self.restored_history=[]
        self.ai_events=queue.Queue();self.ai_cancel=threading.Event();self.ai_pending_card=None;self.ai_last_submitted=''
        self.ai_status=tk.StringVar(value='本地审核')
        self.action=tk.StringVar(value='生成计划');self.ql_action=tk.StringVar(value='参数计划')
        self.status=tk.StringVar(value='就绪');self.queue_count=tk.StringVar(value='0 项待运行')
        self.summary=tk.StringVar(value='添加任务后，可在这里查看进度和结果。')
        if sys.platform == 'win32':
            try:
                import ctypes
                hdc = ctypes.windll.user32.GetDC(0)
                dpi = ctypes.windll.gdi32.GetDeviceCaps(hdc, 88)
                ctypes.windll.user32.ReleaseDC(0, hdc)
                if dpi and dpi > 0:
                    root.tk.call('tk', 'scaling', dpi / 72.0)
            except Exception:
                pass
        self._empty_icon = tk.PhotoImage(width=16, height=16)
        try:
            root.iconphoto(True, self._empty_icon)
        except Exception:
            pass
        root.title('SolidWorks AI');root.geometry('1120x780');root.minsize(800,590);root.configure(bg=BG)
        families=set(font.families(root))
        self.family=next((f for f in ('Microsoft YaHei UI','Microsoft YaHei','PingFang SC','Noto Sans CJK SC','Segoe UI') if f in families),font.nametofont('TkDefaultFont').actual('family'))
        self.display_family=next((f for f in ('Microsoft YaHei UI','Microsoft YaHei','Segoe UI Semibold','Segoe UI','PingFang SC') if f in families),self.family)
        self.utility_family=next((f for f in ('Cascadia Code','Consolas','Segoe UI','Microsoft YaHei UI') if f in families),self.family)
        for _fn in ('TkDefaultFont','TkTextFont','TkMenuFont','TkHeadingFont','TkTooltipFont','TkCaptionFont','TkSmallCaptionFont','TkIconFont'):
            try:font.nametofont(_fn).configure(family=self.family,size=10)
            except Exception:pass
        self.theme=_ACTIVE_THEME
        self._apply_option_defaults()
        self.style=ttk.Style(root);self.style.theme_use('clam')
        self._apply_ttk_styles()
        self._layout()
        for var in self.values.values():var.trace_add('write',self._invalidate)
        self.flip.trace_add('write',self._invalidate);self.inferred.trace_add('write',self._invalidate)
        self.preserve_circle_holes.trace_add('write',self._invalidate)
        self.sheet_delivery.trace_add('write',self._invalidate)
        self.part_delivery.trace_add('write',self._invalidate)
        self.flat_only.trace_add('write',self._flat_mode_changed)
        self.action.trace_add('write',self._action_changed)
        self.status.trace_add('write',self._status_tone);self._status_tone()
        self.values['sw_exe'].trace_add('write',self._on_sw_exe_changed)
        self._sync_sw_badge()
        self.switch_mode('sheet')
        self._highlight_nav('home')
        for event in ('<MouseWheel>','<Button-4>','<Button-5>'):root.bind_all(event,self.scroll_content,add='+')
        root.protocol('WM_DELETE_WINDOW',self.close)
        self.poll_id=root.after(120,self.poll)

    def _apply_option_defaults(self):
        """option database 只影响此后新建的控件；切换主题时重新登记一次。"""
        self.root.option_add('*Font',(self.family,10));self.root.option_add('*TCombobox*Listbox.font',(self.family,10))
        self.root.option_add('*Text.background',SURFACE);self.root.option_add('*Text.foreground',INK)
        self.root.option_add('*Text.selectBackground',ACCENT_SOFT);self.root.option_add('*Text.selectForeground',INK)

    def _apply_ttk_styles(self):
        """ttk 的样式存在 Tcl 里，不随 Python 常量变化；主题切换必须重配。"""
        style=self.style
        # clam 的根样式自带一套浅色 3D 边框默认值；不覆盖会让深色下的下拉框出现刺眼白边。
        style.configure('.',font=(self.family,10),background=SURFACE,foreground=INK,
                        lightcolor=LINE,darkcolor=LINE,bordercolor=LINE_STRONG,troughcolor=BG,
                        selectbackground=ACCENT_SOFT,selectforeground=INK,insertcolor=INK)
        style.configure('TEntry',fieldbackground=SURFACE,background=SURFACE,bordercolor=LINE_STRONG,
                        lightcolor=LINE,darkcolor=LINE,padding=(12,10))
        style.map('TEntry',bordercolor=[('focus',ACCENT)],fieldbackground=[('disabled',SURFACE2)])
        style.configure('TCombobox',fieldbackground=SURFACE,background=SURFACE,bordercolor=LINE_STRONG,
                        lightcolor=LINE,darkcolor=LINE,arrowcolor=INK2,padding=(12,9),arrowsize=12)
        style.map('TCombobox',fieldbackground=[('readonly',SURFACE)],selectbackground=[('readonly',SURFACE)],selectforeground=[('readonly',INK)],bordercolor=[('focus',ACCENT)])
        style.configure('TCheckbutton',background=SURFACE,foreground=INK2,padding=5)
        style.map('TCheckbutton',background=[('active',SURFACE)],foreground=[('active',INK)])
        style.configure('Treeview',rowheight=44,background=SURFACE,fieldbackground=SURFACE,borderwidth=0,
                        bordercolor=LINE,lightcolor=LINE,darkcolor=LINE,relief='flat',font=(self.family,10))
        style.configure('Treeview.Heading',font=(self.family,9,'bold'),background=SURFACE2,foreground=INK3,relief='flat',padding=(14,12))
        style.map('Treeview',background=[('selected',ACCENT_SOFT)],foreground=[('selected',INK)])
        style.configure('Vertical.TScrollbar',background=LINE_STRONG,troughcolor=BG,borderwidth=0,arrowsize=10)
        style.map('Vertical.TScrollbar',background=[('active',INK3)])
        style.configure('Horizontal.TProgressbar',background=ACCENT,troughcolor=ACCENT_SOFT,borderwidth=0,thickness=3)

    _COLOR_OPTIONS=('background','foreground','activebackground','activeforeground',
        'disabledforeground','highlightbackground','highlightcolor','selectbackground',
        'selectforeground','insertbackground','troughcolor','bordercolor','lightcolor','darkcolor')

    def _retint(self,mapping):
        """按旧色值 → 新色值重染整棵控件树（含弹窗、Canvas 图元、按钮四态缓存）。"""
        tk=self.tk
        def walk(widget):
            yield widget
            for child in widget.winfo_children():
                yield from walk(child)
        for widget in walk(self.root):
            for option in self._COLOR_OPTIONS:
                try:value=str(widget.cget(option))
                except (tk.TclError,AttributeError,ValueError):continue
                if value in mapping:
                    try:widget.configure(**{option:mapping[value]})
                    except (tk.TclError,AttributeError,ValueError):pass
            if isinstance(widget,tk.Canvas):
                for item in widget.find_all():
                    for option in ('fill','outline','activefill','activeoutline'):
                        try:value=str(widget.itemcget(item,option))
                        except (tk.TclError,AttributeError,ValueError):continue
                        if value in mapping:
                            try:widget.itemconfigure(item,**{option:mapping[value]})
                            except (tk.TclError,AttributeError,ValueError):pass
            if hasattr(widget,'idle_bg'):
                for attribute in ('idle_bg','hover_bg','pressed_bg'):
                    value=getattr(widget,attribute,None)
                    if isinstance(value,str) and value in mapping:setattr(widget,attribute,mapping[value])
                border=getattr(widget,'_sw_border',None)
                if isinstance(border,str) and border in mapping:widget._sw_border=mapping[border]
                widget._schedule_redraw()

    def _fix_primary_ink(self):
        """浅色下 BTN_INK 与 SURFACE 同为纯白，色值反查会把主按钮文字当成底色。
        切到深色后按 token 精确纠正，保证白色 pill 上仍是近黑文字。"""
        if BTN_INK==SURFACE:return
        def walk(widget):
            yield widget
            for child in widget.winfo_children():
                yield from walk(child)
        for widget in walk(self.root):
            if isinstance(widget,PillButton):
                for option in ('foreground','activeforeground'):
                    try:
                        if str(widget.cget(option))==SURFACE:widget.configure(**{option:BTN_INK})
                    except (self.tk.TclError,ValueError):pass

    def toggle_theme(self):
        self.set_theme('light' if self.theme=='dark' else 'dark')

    def set_theme(self,name):
        """运行时切换主题：不销毁任何控件，输入内容、任务队列与会话状态全部保留。"""
        name=str(name).strip().lower()
        if name not in _THEMES or name==self.theme:return
        mapping=theme_color_map(self.theme,name)
        apply_theme(name);self.theme=name
        self._apply_option_defaults();self._apply_ttk_styles()
        self._retint(mapping);self._fix_primary_ink()
        if hasattr(self,'table'):
            self.table.tag_configure('failed',foreground=DANGER);self.table.tag_configure('review',foreground=WARN)
        for p_key,page in list(getattr(self,'pages',{}).items()):
            if p_key!='home' and hasattr(page,'apply_theme'):
                try:page.apply_theme(_THEMES[name])
                except Exception:pass
        self._highlight_nav(getattr(self,'active_page_key','home'))
        self._sync_sw_badge()
        self._status_tone();remember_theme(name)

    def label(self,parent,text,*,size=10,color=None,bg=None,bold=False,**kw):
        # 默认值在调用时解析，主题才能切换（Python 默认参数会在定义时冻结旧色值）。
        color=color or INK;bg=bg or SURFACE
        return self.tk.Label(parent,text=text,bg=bg,fg=color,font=(self.family,size,'bold' if bold else 'normal'),**kw)

    def button(self,parent,text,command,*,primary=False,dark=False):
        """反相高对比主按钮 / 1px 幽灵按钮 / 无边框导航项；四态用明度递进区分。"""
        if primary:
            bg,foreground=BTN_BG,BTN_INK
            hover,pressed=BTN_HOVER,BTN_PRESSED
            border=bg
        elif dark:
            bg,foreground=NAV,INK2
            hover,pressed=NAV_ACTIVE,SURFACE3
            border=NAV
        else:
            # Tk 的 highlight 环在 Windows 上不总是可见，用一级灰阶底色保证幽灵按钮有点击区域。
            bg,foreground=SURFACE2,INK2
            hover,pressed=SURFACE3,LINE
            border=LINE_STRONG
        button=PillButton(parent,text=text,command=command,bg=bg,fg=foreground,
            activebackground=hover,activeforeground=foreground,
            relief='flat',bd=0,highlightthickness=0,
            highlightcolor=ACCENT,highlightbackground=border,
            padx=17,pady=8,cursor='hand2',font=(self.family,10),
            disabledforeground=INK3,takefocus=True)
        button._sw_radius=9 if dark else None;button._sw_quiet=bool(dark)
        self._button_palette(button,bg,foreground,hover,pressed,border)
        button.inside=False
        def enabled():return str(button.cget('state'))!='disabled'
        def enter(event):
            button.inside=True
            if enabled():button.configure(bg=button.hover_bg)
        def leave(event):
            button.inside=False
            button.configure(bg=button.idle_bg)
        def press(event):
            if enabled():button.configure(bg=button.pressed_bg)
        def release(event):
            if enabled():button.configure(bg=button.hover_bg if button.inside else button.idle_bg)
        button.bind('<Enter>',enter);button.bind('<Leave>',leave)
        button.bind('<ButtonPress-1>',press);button.bind('<ButtonRelease-1>',release)
        return button

    def _button_palette(self,button,bg,foreground,hover=None,pressed=None,border=None):
        button.idle_bg=bg;button.hover_bg=hover or SURFACE2;button.pressed_bg=pressed or SURFACE3
        button.configure(bg=bg,fg=foreground,highlightbackground=border or bg,
            activebackground=button.hover_bg,activeforeground=foreground,
            disabledforeground=INK3)
        if hasattr(button,'_sw_surface'):
            button._sw_border=border or bg
            button._schedule_redraw()

    def _bubble_wrap(self,feed_width):
        """消息正文换行宽度：随窗口变化，但最宽 720px，保证阅读行长。"""
        return max(180,min(feed_width-145,675))

    def _copy_menu(self,event,text):
        """右键消息 → 复制全文（Label 本身不可选中）。菜单只建一次，主题切换时随控件树重染。"""
        menu=getattr(self,'_copy_menu_widget',None)
        if menu is None:
            menu=self.tk.Menu(self.root,tearoff=0,bg=SURFACE,fg=INK,activebackground=ACCENT_SOFT,activeforeground=INK,bd=0)
            menu.add_command(label='复制这条消息');self._copy_menu_widget=menu
        def copy():
            self.root.clipboard_clear();self.root.clipboard_append(text);self.status.set('已复制到剪贴板')
        menu.entryconfigure(0,command=copy)
        try:menu.tk_popup(event.x_root,event.y_root)
        finally:menu.grab_release()

    def _copy_text(self,text):
        self.root.clipboard_clear();self.root.clipboard_append(text);self.status.set('已复制到剪贴板')

    def _apply_prompt(self,text):
        if self.state['busy']:return
        self._composer_focus()
        self.composer.delete('1.0','end')
        self.composer.insert('1.0',text)
        self.composer.configure(fg=INK)
        self.placeholder_visible=False
        self.composer.focus_set()

    def _start_thinking_animation(self):
        self._thinking_step=0
        self._stop_thinking_animation()
        self._animate_thinking()

    def _animate_thinking(self):
        if not getattr(self,'ai_busy',False) or getattr(self,'ai_pending_card',None) is None:
            return
        frames=['正在思考 ···','正在思考 •··','正在思考 ·•·','正在思考 ··•']
        self._thinking_step=(getattr(self,'_thinking_step',0)+1)%len(frames)
        label=getattr(self,'_ai_pending_label',None)
        if label is not None and label.winfo_exists():
            try:label.configure(text=frames[self._thinking_step])
            except (self.tk.TclError,AttributeError):pass
        self._thinking_timer=self.root.after(300,self._animate_thinking)

    def _stop_thinking_animation(self):
        timer=getattr(self,'_thinking_timer',None)
        if timer is not None:
            try:self.root.after_cancel(timer)
            except self.tk.TclError:pass
            self._thinking_timer=None

    def _ai_chip_text(self):
        text=str(self.ai_status.get() or '本地审核')
        return '模型 · '+(text if len(text)<=26 else text[:25]+'…')

    def _sync_ai_chip(self,*_):
        chip=getattr(self,'ai_chip',None)
        if chip is not None:chip.configure(text=self._ai_chip_text())

    def _status_tone(self,*_):
        """状态点：红=失败/无法，墨绿=进行中，绿=已完成，黄=等你核对，灰=其他。只影响呈现。"""
        dot=getattr(self,'status_dot',None)
        if dot is None:return
        text=str(self.status.get())
        if any(word in text for word in ('失败','无法','暂未','暂时','未完成','错误')):color=DANGER
        elif self.state['busy'] or self.ai_busy or text.startswith(('运行中','正在')):color=ACCENT
        elif '请' in text.replace('请求','') or '尚未' in text:color=WARN
        elif text=='就绪' or '完成' in text or text.startswith('已') or '已返回' in text:color=OK
        else:color=INK3
        try:dot.itemconfigure(self._status_dot_item,fill=color)
        except self.tk.TclError:pass

    def _fit_workspace(self,width):
        self.description.configure(wraplength=max(180,width-48))
        for card in self.chat_cards:
            for widget in card.winfo_children():
                if isinstance(widget,self.tk.Label):widget.configure(wraplength=self._bubble_wrap(width))
        self._resize_composer()

    def _open_tool(self,command):
        if self.state['busy']:
            self.status.set('正在处理当前文件，请稍候')
            return
        return command()

    def _popup_menu(self,button,menu):
        try:menu.tk_popup(button.winfo_rootx(),button.winfo_rooty()+button.winfo_height())
        finally:menu.grab_release()

    def _on_sw_exe_changed(self,*_):
        exe=self.values['sw_exe'].get().strip()
        if exe:
            self.ctx.sw_exe=exe
            self.ctx.save_preferences()
        self._sync_sw_badge()

    def _sync_sw_badge(self):
        badge=getattr(self,'sw_badge_label',None)
        if badge is None or not badge.winfo_exists():return
        ready,text=self.ctx.sw_status_summary()
        badge.configure(text=('● ' if ready else '○ ')+text,fg=OK if ready else INK3)

    def _highlight_nav(self,active_key):
        seen=set()
        target=self.nav_buttons.get(active_key)
        for key,button in self.nav_buttons.items():
            if id(button) in seen:continue
            seen.add(id(button))
            on=button is target
            button._sw_marker=on
            self._button_palette(button,ACCENT_SOFT if on else NAV,
                                 ACCENT if on else INK2,
                                 ACCENT_SOFT if on else NAV_ACTIVE,
                                 ACCENT_SOFT if on else SURFACE3,
                                 ACCENT_SOFT if on else NAV)
            button.configure(font=(self.family,9,'bold' if on else 'normal'))

    def switch_page(self,key,payload=None):
        page_key=str(key or 'home')
        if page_key=='existing_part_resize':page_key='resize'
        elif page_key=='ql5050px':page_key='resize'
        elif page_key=='unified':page_key='delivery'
        if page_key!='home' and self.settings_open:
            self.toggle_settings()
        if page_key not in self.pages:
            from ui.pages import OrderPreflightPage,SheetPipelinePage,ModelResizePage,DrawingDeliveryPage
            tokens=_THEMES[self.theme]
            if page_key=='order':
                self.pages[page_key]=OrderPreflightPage(self.page_container,self.ctx,tokens,callbacks={
                    'open_dxf_overview':self.open_dxf_overview,
                    'open_master':self.open_assembly_mapping_binder})
            elif page_key=='sheet':
                self.pages[page_key]=SheetPipelinePage(self.page_container,self.ctx,tokens,callbacks={
                    'open_dxf_overview':self.open_dxf_overview,
                    'open_batch_line_review':self.open_batch_line_review,
                    'get_batch_line_binding':lambda:self.batch_line_review_binding,
                    'start_jobs':self._start_from_page})
            elif page_key=='resize':
                self.pages[page_key]=ModelResizePage(self.page_container,self.ctx,tokens,callbacks={
                    'open_assembly_binder':self.open_assembly_mapping_binder,
                    'open_resize_workbench':self.open_resize_workbench})
            elif page_key=='delivery':
                self.pages[page_key]=DrawingDeliveryPage(self.page_container,self.ctx,tokens,callbacks={
                    'open_legacy_delivery':self.open_delivery})
            else:
                page_key='home'
        for k,p in list(self.pages.items()):
            if k!=page_key:
                try:p.pack_forget()
                except Exception:pass
        target=self.pages[page_key]
        if not target.winfo_ismapped():
            target.pack(fill='both',expand=True)
        self.active_page_key=page_key
        titles={'home':'首页 · 快捷拖入与对话','order':'① 订单预检与重链','sheet':'② 图纸转 3D 钣金产线',
                'resize':'③ 模型改型与核验','delivery':'④ 一键出图与车间交付'}
        if hasattr(self,'breadcrumb'):
            self.breadcrumb.configure(text=titles.get(page_key,'SolidWorks AI'))
        nav_map={'home':'home','order':'order','sheet':'sheet','resize':'existing_part_resize','delivery':'unified'}
        self._highlight_nav(nav_map.get(page_key,'home'))
        if payload and hasattr(target,'accept_handoff'):
            target.accept_handoff(payload)
        return target

    def _start_from_page(self,jobs):
        self.switch_page('home')
        self.start(jobs)

    def _layout(self):
        tk,ttk=self.tk,self.ttk
        nav=tk.Frame(self.root,bg=NAV,width=184);nav.pack(side='left',fill='y');nav.pack_propagate(False)
        brand=tk.Frame(nav,bg=NAV);brand.pack(fill='x',padx=14,pady=(12,8))
        tk.Label(brand,text='SolidWorks AI',bg=NAV,fg=INK,font=(self.display_family,12,'bold')).pack(anchor='w')
        self.sw_badge_label=self.label(brand,'○ 未配置 SW',size=8,bg=NAV,color=INK3,cursor='hand2')
        self.sw_badge_label.pack(anchor='w',pady=(2,0))
        self.sw_badge_label.bind('<Button-1>',lambda _e:self.show_environment())

        def nav_btn(text,command,keys=()):
            button=self.button(nav,text,command,dark=True)
            button.configure(anchor='w',padx=12,pady=4,font=(self.family,9))
            button.pack(fill='x',padx=10,pady=2)
            for k in keys:self.nav_buttons[k]=button
            return button

        nav_btn('首页 · 快捷拖入',lambda:self.switch_page('home'),('home',))
        nav_btn('① 订单预检',lambda:self.switch_page('order'),('order',))
        nav_btn('② 图纸转 3D',lambda:self.switch_page('sheet'),('sheet',))
        nav_btn('③ 模型改型',lambda:self.switch_page('resize'),('existing_part_resize','ql5050px'))
        nav_btn('④ 出图与交付',lambda:self.switch_page('delivery'),('unified',))
        tk.Frame(nav,bg=LINE,height=1).pack(fill='x',padx=14,pady=6)
        nav_btn('参数化建模',self.open_parametric_modeling,('parametric',))
        nav_btn('高级核验',self.open_resize_workbench,('resize_workbench',))
        nav_btn('设置',self.show_environment)
        nav_btn('运行记录',self.show_logs)

        nav_spacing=[(widget,widget.pack_info()['pady'],
                      widget.cget('pady') if isinstance(widget,tk.Button) else None)
                     for widget in nav.winfo_children()]
        nav_compact=[None]
        def fit_navigation(event):
            compact=event.height<760
            if nav_compact[0] is compact:return
            nav_compact[0]=compact
            for widget,padding,button_padding in nav_spacing:
                raw=padding if isinstance(padding,(tuple,list)) else self.root.tk.splitlist(str(padding))
                values=[int(float(value)) for value in raw]
                widget.pack_configure(pady=tuple(max(1,round(value*.5)) if value else 0 for value in values)
                                      if compact else padding)
                if button_padding is not None:widget.configure(pady=2 if compact else button_padding)
        nav.bind('<Configure>',fit_navigation)

        shell=tk.Frame(self.root,bg=BG);shell.pack(side='left',fill='both',expand=True)
        bar=tk.Frame(shell,bg=BG,padx=20,pady=8);bar.pack(fill='x')
        self.breadcrumb=self.label(bar,'首页 · 快捷拖入与对话',size=11,bold=True,bg=BG)
        self.breadcrumb.pack(side='left')
        self.context=tk.StringVar(value='')
        self.context_label=tk.Label(bar,textvariable=self.context,bg=BG,fg=MUTED,font=(self.family,9),anchor='w',width=1)
        self.context_label.pack(side='left',padx=(12,6),fill='x',expand=True)
        tools_menu=tk.Menu(bar,tearoff=False)
        menu_button=self.button(bar,'工具 ▾',lambda:self._popup_menu(menu_button,tools_menu))
        menu_button.pack(side='right')
        self.button(bar,'历史',self.open_chat_history).pack(side='right',padx=6)
        self.new_task_button=self.button(bar,'新对话',self.new_task)
        self.new_task_button.pack(side='right',padx=(0,6))
        self.ai_status.trace_add('write',self._sync_ai_chip)
        tools_menu.add_command(label='模型连接',command=self.configure_ai)
        tools_menu.add_command(label='将图纸加入对话',command=lambda:self.choose('source'))
        tools_menu.add_separator()
        for group,commands in (
            ('建模与改型',(
                ('手动建模参数',self.toggle_settings),('钣金建模',lambda:self.quick_task('sheet')),
                ('滚筒建模',lambda:self.quick_task('roller')),('车件建模',lambda:self.quick_task('turned')),
                ('方管建模',lambda:self.quick_task('tube')),('整机改型',lambda:self.quick_task('ql5050px')),
                ('统一项目',lambda:self.quick_task('unified')),('参数化建模',self.open_parametric_modeling),
                ('原件改型',lambda:self.switch_page('resize',{'mode':'part'})),
            )),
            ('核对与交付',(
                ('整单预检',lambda:self.switch_page('order')),('图纸概览',self.open_dxf_overview),
                ('钣金批量预检',lambda:self.switch_page('sheet')),('改型闭环核验',self.open_resize_workbench),
                ('尺寸试改预检',self.native_review),('三视图 / BOM',lambda:self.switch_page('delivery')),
                ('项目交付 / 验收',self.open_delivery),
            )),
        ):
            submenu=tk.Menu(tools_menu,tearoff=False)
            for label,command in commands:
                submenu.add_command(label=label,command=lambda fn=command: self._open_tool(fn))
            tools_menu.add_cascade(label=group,menu=submenu)
        tools_menu.add_separator()
        for label,command in (('切换浅色或深色',self.toggle_theme),('设置',self.show_environment),
                              ('运行记录',self.show_logs),('运行详情',self.toggle_details)):
            tools_menu.add_command(label=label,command=command)

        workspace=tk.Frame(shell,bg=BG);workspace.pack(fill='both',expand=True)
        self.settings=tk.Frame(workspace,bg=WHITE,width=330,highlightbackground=LINE,highlightthickness=1)
        self.settings.pack_propagate(False)
        self._settings_layout(self.settings)
        self.page_container=tk.Frame(workspace,bg=BG);self.page_container.pack(side='left',fill='both',expand=True)
        center=tk.Frame(self.page_container,bg=BG);center.pack(fill='both',expand=True)
        self.home_page=center;self.pages['home']=center
        center.columnconfigure(0,weight=1);center.rowconfigure(0,weight=1)
        feed=tk.Frame(center,bg=BG);feed.grid(row=0,column=0,sticky='nsew')
        self.feed_canvas=tk.Canvas(feed,bg=BG,highlightthickness=0)
        self.feed_canvas.pack(side='left',fill='both',expand=True)
        scrollbar=ttk.Scrollbar(feed,orient='vertical',command=self.feed_canvas.yview)
        scrollbar.pack(side='right',fill='y')
        self.feed_canvas.configure(yscrollcommand=scrollbar.set)
        self.conversation=tk.Frame(self.feed_canvas,bg=BG,padx=4,pady=12)
        feed_window=self.feed_canvas.create_window((0,0),window=self.conversation,anchor='nw')
        self.welcome=tk.Frame(self.conversation,bg=BG)
        self.welcome.pack(fill='x',pady=(68,20))
        self.title=self.label(self.welcome,'今天想做什么？',size=27,bold=True,bg=BG)
        self.title.pack()
        self.description=self.label(self.welcome,'拖入图纸或 SolidWorks 模型，也可以直接描述你的设计需求。',
                                    color=MUTED,bg=BG,wraplength=620,justify='center')
        self.description.pack(pady=(12,0))
        flow_row=tk.Frame(self.welcome,bg=BG)
        flow_row.pack(pady=(18,0))
        for pill_text,pkey in (('① 订单预检 →','order'),('② 图纸转 3D →','sheet'),('③ 模型改型 →','resize'),('④ 出图与交付 →','delivery')):
            b=self.button(flow_row,pill_text,lambda k=pkey:self.switch_page(k))
            b.configure(padx=12,pady=6,font=(self.family,9))
            b.pack(side='left',padx=4)
        composer_wrap=tk.Frame(center,bg=BG,pady=8);composer_wrap.grid(row=1,column=0,sticky='ew')
        self.composer_panel=tk.Frame(composer_wrap,bg=SURFACE,highlightbackground=LINE_STRONG,highlightthickness=1,padx=14,pady=9)
        self.composer_panel.pack(fill='x',padx=20)
        self.attachment=tk.StringVar(value='')
        self.attachment_row=tk.Frame(self.composer_panel,bg=SURFACE)
        self.attachment_label=self.label(self.attachment_row,'',textvariable=self.attachment,bg=SURFACE,color=INK2,
                                         anchor='w',size=9)
        self.attachment_label.pack(side='left')
        remove=self.button(self.attachment_row,'移除',lambda:self.values['source'].set(''))
        remove.configure(padx=7,pady=2)
        remove.pack(side='left',padx=(6,0))
        self.composer=tk.Text(self.composer_panel,height=2,width=1,wrap='word',relief='flat',bd=0,highlightthickness=0,
              bg=SURFACE,fg=INK,insertbackground=ACCENT,font=(self.family,11),padx=2,pady=5,undo=True,
              spacing1=1,spacing2=1,spacing3=2)
        self.composer.pack(fill='x')
        self.placeholder='说说你的需求，或把文件拖到这里'
        self.composer.insert('1.0',self.placeholder);self.composer.configure(fg=MUTED);self.placeholder_visible=True
        self.composer.edit_modified(False)
        self.composer.bind('<FocusIn>',self._composer_focus);self.composer.bind('<FocusOut>',self._composer_blur)
        self.composer.bind('<Key>',self._composer_key)
        self.composer.bind('<<Modified>>',self._composer_changed)
        self.composer.bind('<Return>',self._send_on_return)
        self.composer.bind('<Shift-Return>',lambda e:None)
        self.composer.bind('<Control-Return>',self._send_on_return)
        self.composer.bind('<Command-Return>',self._send_on_return)
        tools=tk.Frame(self.composer_panel,bg=SURFACE);tools.pack(fill='x',pady=(4,0))
        self.send_button=self.button(tools,'发送 ↑',self.send_instruction,primary=True)
        self.send_button.configure(padx=14,pady=5);self.send_button.pack(side='right')
        self.generate_button=self.button(tools,'＋ 文件',self.choose_generation_files)
        self.generate_button.configure(padx=12,pady=5);self.generate_button.pack(side='left')
        self.ai_chip=self.label(tools,self._ai_chip_text(),size=9,color=MUTED,bg=SURFACE)
        self.ai_chip.pack(side='left',padx=(10,0))
        state_line=tk.Frame(composer_wrap,bg=BG);state_line.pack(fill='x',padx=20,pady=(5,0))
        self.status_dot=tk.Canvas(state_line,width=7,height=7,bg=BG,highlightthickness=0)
        self.status_dot.pack(side='left',padx=(0,6));self._status_dot_item=self.status_dot.create_oval(0,0,6,6,fill=OK,outline='')
        self.label(state_line,'',textvariable=self.status,bg=BG,color=MUTED,size=9,anchor='w').pack(side='left')
        self.label(state_line,'Enter 发送 · Shift+Enter 换行',bg=BG,color=MUTED,size=9).pack(side='right')
        self.progress=ttk.Progressbar(center,mode='indeterminate')
        self.detail_window=None;self.log_widget=None
        self._queue_layout()
        self._sync_buttons()

        def resize_feed(event):
            width=max(1,min(780,event.width-48))
            pad=max(12,(event.width-width)//2)
            self.feed_canvas.coords(feed_window,pad,0)
            self.feed_canvas.itemconfigure(feed_window,width=width)
            self.composer_panel.pack_configure(padx=pad)
            state_line.pack_configure(padx=pad)
            self._fit_workspace(width)
        self.feed_canvas.bind('<Configure>',resize_feed)
        self.conversation.bind('<Configure>',lambda e:self.feed_canvas.configure(scrollregion=self.feed_canvas.bbox('all')))
        from ui.file_drop import enable_file_drop
        try:
            self.file_drop = enable_file_drop(self.root,
                (self.welcome,self.title,self.description,self.feed_canvas,self.composer_panel,self.composer,self.generate_button),
                self.accept_generation_files)
        except (OSError,self.tk.TclError) as error:
            self.journal.exception('file_drop_unavailable',error)
            self.file_drop=None
        if self.file_drop is None:
            self.description.configure(text='用「＋ 文件」选择图纸或模型，也可以直接描述你的设计需求。')

    def _settings_layout(self,parent):
        tk,ttk=self.tk,self.ttk
        heading=tk.Frame(parent,bg=WHITE,padx=18,pady=16);heading.pack(fill='x')
        self.label(heading,'本次任务参数',size=12,bold=True).pack(side='left')
        self.button(heading,'×',self.toggle_settings).pack(side='right')
        self.canvas=tk.Canvas(parent,bg=WHITE,highlightthickness=0)
        self.canvas.pack(side='left',fill='both',expand=True)
        scrollbar=ttk.Scrollbar(parent,orient='vertical',command=self.canvas.yview);scrollbar.pack(side='right',fill='y')
        self.canvas.configure(yscrollcommand=scrollbar.set)
        self.form=tk.Frame(self.canvas,bg=WHITE,padx=16,pady=14);self.form.columnconfigure(0,weight=1)
        window=self.canvas.create_window((0,0),window=self.form,anchor='nw')
        self.canvas.bind('<Configure>',lambda e:self.canvas.itemconfigure(window,width=e.width))
        self.form.bind('<Configure>',lambda e:self.canvas.configure(scrollregion=self.canvas.bbox('all')))
        self.form_title=self.label(self.form,'项目交付',size=11,bold=True);self.form_title.grid(row=0,column=0,sticky='w',pady=(0,14))
        self.part_selector=ttk.Combobox(self.form,values=('钣金零件','滚筒零件','车削零件','方管零件','目标包络'),state='readonly')
        self.part_selector.grid(row=1,column=0,sticky='ew',pady=(0,12))
        self.part_selector.bind('<<ComboboxSelected>>',lambda e:self.switch_mode({'钣金零件':'sheet','滚筒零件':'roller','车削零件':'turned','方管零件':'tube','目标包络':'parametric'}[self.part_selector.get()]))
        self.files=tk.Frame(self.form,bg=WHITE);self.files.grid(row=2,column=0,sticky='ew');self.files.columnconfigure(0,weight=1)
        self.source_label=self.path_row(self.files,0,'source','项目配置 · JSON')
        self.output_label=self.path_row(self.files,1,'output','新输出目录')
        self.package_hint=self.label(self.form,'结果存入新目录，原始文件保持不变。',size=9,color=MUTED,wraplength=280,justify='left')
        self.package_hint.grid(row=3,column=0,sticky='w',pady=(8,14))
        self.action_frame=tk.Frame(self.form,bg=WHITE);self.action_frame.grid(row=4,column=0,sticky='ew',pady=(0,16))
        self.label(self.action_frame,'处理方式',size=9,color=MUTED).pack(anchor='w',pady=(0,6))
        self.action_box=ttk.Combobox(self.action_frame,textvariable=self.action,values=tuple(ACTIONS),state='readonly',width=25)
        self.ql_box=ttk.Combobox(self.action_frame,textvariable=self.ql_action,values=tuple(QL_ACTIONS),state='readonly',width=25)
        self.ql_box.bind('<<ComboboxSelected>>',lambda e:self.values['ql_action'].set(QL_ACTIONS[self.ql_action.get()]))
        self.inputs.extend([(self.action_box,'readonly'),(self.ql_box,'readonly')])
        self.sheet_frame=tk.Frame(self.form,bg=WHITE);self.sheet_frame.grid(row=5,column=0,sticky='ew',pady=(0,16))
        self.flat_check=ttk.Checkbutton(self.sheet_frame,text='平板，无折弯（后端将再次核对）',variable=self.flat_only)
        self.flat_check.grid(row=0,column=0,columnspan=2,sticky='w',pady=(0,8));self.inputs.append((self.flat_check,'normal'))
        self.line_review_status=tk.StringVar(value='逐线审核：未绑定')
        review_button=self.button(self.sheet_frame,'逐线用途核对',self.open_line_role_review);review_button.grid(row=3,column=0,columnspan=2,sticky='ew',pady=5);self.inputs.append((review_button,'normal'))
        self.label(self.sheet_frame,'',size=9,wraplength=260,textvariable=self.line_review_status).grid(row=4,column=0,columnspan=2,sticky='w')
        sheet_parameters=tk.Frame(self.sheet_frame,bg=WHITE)
        sheet_parameters.grid(row=1,column=0,columnspan=2,sticky='ew')
        self.numeric_row(sheet_parameters,[('thickness','板厚 · mm'),('radius','内半径 · mm'),('angle','折弯角度 · °'),('k_factor','K 因子（留空用本厂扣除表）'),('uniform_scale','外形等比例倍数（留空不变）')])
        ttk.Checkbutton(self.sheet_frame,text='保持孔槽规格（圆孔及长圆槽）',variable=self.preserve_circle_holes).grid(row=2,column=0,columnspan=2,sticky='w',pady=(8,0))
        delivery_check=ttk.Checkbutton(self.sheet_frame,text='同时导出下料DXF与工艺说明',variable=self.sheet_delivery)
        delivery_check.grid(row=5,column=0,columnspan=2,sticky='w',pady=(8,0));self.inputs.append((delivery_check,'normal'))
        self.sheet_preview_button=self.button(self.sheet_frame,'预览改型尺寸（不启动CAD）',self.preview_sheet_dimensions)
        self.sheet_preview_button.grid(row=6,column=0,columnspan=2,sticky='ew',pady=(10,0))
        self.sheet_diff_button=self.button(self.sheet_frame,'查看原值/目标值对比表',self.show_sheet_resize_diff)
        self.sheet_diff_button.configure(state='disabled')
        self.sheet_diff_button.grid(row=7,column=0,columnspan=2,sticky='ew',pady=(6,0))
        self.sheet_preview_status=tk.StringVar(value='填写轮廓编号、板厚和倍数后，可先预览改型尺寸。')
        self.sheet_preview_label=self.label(self.sheet_frame,'',size=9,wraplength=265,justify='left',textvariable=self.sheet_preview_status)
        self.sheet_preview_label.grid(row=8,column=0,columnspan=2,sticky='w',pady=(6,0))
        self.machine_frame=tk.Frame(self.form,bg=WHITE);self.machine_frame.grid(row=6,column=0,sticky='ew',pady=(0,16));self.machine_frame.columnconfigure(0,weight=1)
        model=ttk.Combobox(self.machine_frame,textvariable=self.values['machine'],values=('QL-5050PX','GT-ZX'),state='readonly',width=23)
        model.grid(row=0,column=0,sticky='ew',pady=(0,12));self.inputs.append((model,'readonly'))
        dimensions=tk.Frame(self.machine_frame,bg=WHITE);dimensions.grid(row=1,column=0,sticky='ew')
        self.numeric_row(dimensions,[('length','目标长度 · mm'),('width','目标宽度 · mm'),('height','目标高度 · mm')])
        self.extra_line=tk.Frame(self.form,bg=WHITE);self.extra_line.grid(row=7,column=0,sticky='ew')
        self.advanced_toggle=self.button(self.extra_line,'高级选项  +',self.toggle_advanced);self.advanced_toggle.pack(anchor='w',pady=3)
        self.native_toggle=self.button(self.extra_line,'SolidWorks 设置  +',self.toggle_native);self.native_toggle.pack(anchor='w',pady=3)
        self.advanced=tk.Frame(self.form,bg=WHITE);self.advanced.grid(row=8,column=0,sticky='ew',pady=(10,0))
        self.index_frame=tk.Frame(self.advanced,bg=WHITE);self.index_frame.pack(fill='x')
        self.profile_fields=tk.Frame(self.index_frame,bg=WHITE);self.numeric_row(self.profile_fields,[('profile','轮廓编号 · 从 1 开始')])
        self.variant_fields=tk.Frame(self.index_frame,bg=WHITE);self.numeric_row(self.variant_fields,[('variant','规格索引 · 从 0 开始')])
        self.inferred_check=ttk.Checkbutton(self.advanced,text='允许通用默认尺寸（非 OEM 实测）',variable=self.inferred)
        self.native=tk.Frame(self.form,bg=WHITE);self.native.grid(row=9,column=0,sticky='ew',pady=(12,0));self.native.columnconfigure(0,weight=1)
        self.path_row(self.native,0,'sw_exe','SolidWorks 程序')
        self.flip_check=ttk.Checkbutton(self.native,text='反向折弯',variable=self.flip);self.flip_check.grid(row=1,column=0,sticky='w',pady=6)
        self.part_delivery_check=ttk.Checkbutton(self.native,text='同时导出单件工艺说明与校验清单',variable=self.part_delivery)
        self.part_delivery_check.grid(row=1,column=0,sticky='w',pady=6);self.inputs.append((self.part_delivery_check,'normal'))
        ttk.Checkbutton(self.native,text='已核对图纸、索引、尺寸和方向',variable=self.confirmed).grid(row=2,column=0,sticky='w')
        self.label(self.native,'修改输入会取消确认。',size=9,color=MUTED).grid(row=3,column=0,sticky='w',pady=5)
        controls=tk.Frame(parent,bg=SURFACE,padx=18,pady=14)
        controls.pack(side='bottom',fill='x',before=self.canvas)
        self.settings_controls=controls
        # 分隔线提示上方表单是可滚动区，避免半露的字段看起来像被裁坏。
        tk.Frame(controls,bg=LINE,height=1).pack(fill='x',pady=(0,12))
        self.label(controls,'参数仅用于本次任务，请逐项核对。',size=9,color=MUTED).pack(anchor='w',pady=(0,10))
        self.run_current_button=self.button(controls,'开始处理',self.run_current,primary=True)
        self.run_current_button.pack(fill='x')
        self.add_button=self.button(self.advanced,'存入批处理',self.append)
        self.add_button.pack(anchor='w',pady=(6,0))
        self.queue_button=self.button(self.advanced,'批处理记录',self.show_queue)
        self.queue_button.pack(anchor='w',pady=(6,0))
        self.native_button=self.button(controls,'尺寸试改预检',self.native_review)

    def _queue_layout(self):
        tk,ttk=self.tk,self.ttk
        self.queue_window=tk.Toplevel(self.root);self.queue_window.title('任务队列');self.queue_window.geometry('960x540');self.queue_window.configure(bg=WHITE)
        self.queue_window.protocol('WM_DELETE_WINDOW',self.queue_window.withdraw)
        top=tk.Frame(self.queue_window,bg=WHITE,padx=20,pady=18);top.pack(fill='x')
        self.label(top,'任务队列',size=17,bold=True).pack(side='left')
        self.tk.Label(top,textvariable=self.queue_count,bg=WHITE,fg=MUTED).pack(side='left',padx=12)
        self.clear_button=self.button(top,'清空',self.clear);self.clear_button.pack(side='right')
        body=tk.Frame(self.queue_window,bg=WHITE,padx=20);body.pack(fill='both',expand=True)
        self.table=ttk.Treeview(body,columns=('task','file','state'),show='headings',height=7,selectmode='browse')
        for key,label,width in [('task','任务',150),('file','文件 / 项目',460),('state','状态',170)]:
            self.table.heading(key,text=label,anchor='w');self.table.column(key,width=width,anchor='w',stretch=(key=='file'))
        self.table.pack(side='left',fill='both',expand=True);scroll=ttk.Scrollbar(body,command=self.table.yview);scroll.pack(side='right',fill='y');self.table.configure(yscrollcommand=scroll.set)
        self.empty=self.label(body,'暂无任务',color=MUTED);self.empty.place(relx=.5,rely=.5,anchor='center')
        self.table.tag_configure('failed',foreground=DANGER);self.table.tag_configure('review',foreground=WARN)
        bottom=tk.Frame(self.queue_window,bg=WHITE,padx=20,pady=18);bottom.pack(fill='x')
        self.tk.Label(bottom,textvariable=self.summary,bg=WHITE,fg=MUTED).pack(side='left')
        self.start_button=self.button(bottom,'运行队列',self.start,primary=True);self.start_button.pack(side='right')
        self.stop_button=self.button(bottom,'当前任务后停止',self.stop_after_current);self.stop_button.pack(side='right',padx=8)
        self.queue_window.withdraw()

    def path_row(self,parent,row,key,title):
        group=self.tk.Frame(parent,bg=WHITE);group.grid(row=row,column=0,sticky='ew',pady=(0,12));group.columnconfigure(0,weight=1)
        label=self.label(group,title,size=9,color=MUTED);label.grid(row=0,column=0,columnspan=2,sticky='w',pady=(0,5))
        entry=self.ttk.Entry(group,textvariable=self.values[key],width=17);entry.grid(row=1,column=0,sticky='ew')
        button=self.button(group,'…',lambda:self.choose(key));button.configure(padx=10);button.grid(row=1,column=1,padx=(6,0))
        self.inputs.extend([(entry,'normal'),(button,'normal')]);return label

    def numeric_row(self,parent,fields):
        for column in (0,1):parent.columnconfigure(column,weight=1,uniform='fields')
        for i,(key,title) in enumerate(fields):
            row,column=divmod(i,2);span=2 if i==len(fields)-1 and len(fields)%2 else 1
            self.label(parent,title,size=9,color=MUTED,wraplength=270 if span==2 else 130,justify='left').grid(
                row=row*2,column=column,columnspan=span,sticky='w',padx=(0,8),pady=(8,5))
            entry=self.ttk.Entry(parent,textvariable=self.values[key],width=1)
            entry.grid(row=row*2+1,column=column,columnspan=span,sticky='ew',padx=(0,8));self.inputs.append((entry,'normal'))
            self.parameter_entries[key]=entry

    def _flat_mode_changed(self,*_):
        self._invalidate();self._sync_buttons()

    def _invalidate(self,*args):
        self.sheet_preview_token+=1
        self.last_sheet_resize_preview=None
        if hasattr(self,'sheet_diff_button'):self.sheet_diff_button.configure(state='disabled')
        if hasattr(self,'sheet_preview_status'):self.sheet_preview_status.set('参数已变化，请重新预览改型尺寸。')
        if args and args[0] in {str(self.values['source']),str(self.values['profile'])} and self.values['line_role_review'].get():
            self.values['line_role_review'].set('')
        if hasattr(self,'line_review_status'):
            path=self.values['line_role_review'].get();self.line_review_status.set('逐线审核：'+(Path(path).name if path else '未绑定'))
        self.confirmed.set(False)
        if hasattr(self,'attachment'):
            name=Path(self.values['source'].get()).name
            self.attachment.set(name if len(name)<28 else name[:25]+'…')
            self.context.set(name)
            if name and not self.attachment_row.winfo_manager():
                self.attachment_row.pack(fill='x',before=self.composer,pady=(0,4))
            elif not name:self.attachment_row.pack_forget()

    def switch_mode(self,kind):
        if self.state['busy']:return
        self.values['kind'].set(kind);self.form_title.configure(text=MODES[kind][0])
        self.part_selector.grid_remove() if kind=='ql5050px' else self.part_selector.grid()
        if kind!='ql5050px':self.part_selector.set({'sheet':'钣金零件','roller':'滚筒零件','turned':'车削零件','tube':'方管零件','parametric':'目标包络'}[kind])
        geometry=kind in {'sheet','roller','turned','tube'}
        self.source_label.configure(text='图纸工作副本' if geometry else '项目配置 · JSON')
        self.output_label.configure(text='新零件 · SLDPRT' if geometry else '新输出目录')
        self.files.grid_remove() if kind=='parametric' else self.files.grid()
        self.package_hint.grid_remove() if kind=='parametric' else self.package_hint.grid()
        self.machine_frame.grid() if kind=='parametric' else self.machine_frame.grid_remove()
        self.action_frame.grid() if geometry or kind=='ql5050px' else self.action_frame.grid_remove()
        self.action_box.pack_forget();self.ql_box.pack_forget()
        if geometry:self.action_box.pack(side='left')
        elif kind=='ql5050px':self.ql_box.pack(side='left')
        self.extra_line.grid() if geometry else self.extra_line.grid_remove()
        self.profile_fields.pack_forget();self.variant_fields.pack_forget();self.inferred_check.pack_forget()
        if kind=='sheet':self.profile_fields.pack(fill='x')
        if kind in {'roller','turned','tube'}:self.variant_fields.pack(fill='x')
        if kind=='roller':self.inferred_check.pack(anchor='w',pady=(10,0))
        self.flip_check.grid() if kind=='sheet' else self.flip_check.grid_remove()
        self.part_delivery_check.grid() if kind in {'roller','turned','tube'} else self.part_delivery_check.grid_remove()
        self._refresh_options();self.canvas.yview_moveto(0)

    def _action_changed(self,*_):
        self.confirmed.set(False)
        if self.action.get()=='原生生成':
            self.native_open=True
            if not self.settings_open:self.toggle_settings()
        self._refresh_options()

    def _refresh_options(self):
        kind=self.values['kind'].get();geometry=kind in {'sheet','roller','turned','tube'}
        self.sheet_frame.grid() if kind=='sheet' and self.action.get()!='识别图纸' else self.sheet_frame.grid_remove()
        self.native.grid() if geometry and self.native_open else self.native.grid_remove()
        self.advanced.grid() if geometry and self.advanced_open else self.advanced.grid_remove()
        self.native_toggle.configure(text='SolidWorks 设置  −' if self.native_open else 'SolidWorks 设置  +')
        self.advanced_toggle.configure(text='高级选项  −' if self.advanced_open else '高级选项  +')

    def scroll_content(self,event):
        widget=event.widget;target=None
        # Windows may deliver MouseWheel to the focused composer even while
        # the pointer is over the parameter form. Follow the pointer instead.
        if hasattr(event,'x_root') and hasattr(event,'y_root'):
            hovered=self.root.winfo_containing(event.x_root,event.y_root)
            if hovered is not None:widget=hovered
        while widget is not None:
            if widget in (self.form,self.canvas):target=self.canvas;break
            if widget in (self.conversation,self.feed_canvas):target=self.feed_canvas;break
            widget=getattr(widget,'master',None)
        if target is None:return
        delta=getattr(event,'delta',0)
        direction=-1 if getattr(event,'num',None)==4 or delta>0 else 1
        target.yview_scroll(direction*3,'units')
        return 'break'

    def toggle_native(self):
        self.native_open=not self.native_open;self._refresh_options()
    def toggle_advanced(self):
        self.advanced_open=not self.advanced_open;self._refresh_options()

    def choose(self,key):
        from tkinter import filedialog
        kind=self.values['kind'].get()
        if key=='output' and kind in {'unified','ql5050px'}:
            parent=filedialog.askdirectory(parent=self.root,title='选择父目录，结果将保存到新的子目录')
            path=str(Path(parent)/('project-output' if kind=='unified' else 'ql-output')) if parent else ''
        elif key=='output':path=filedialog.asksaveasfilename(parent=self.root,defaultextension='.SLDPRT',filetypes=[('SolidWorks 零件','*.SLDPRT')])
        else:
            pattern='*.exe' if key=='sw_exe' else '*.json' if kind in {'unified','ql5050px'} else '*.dxf *.dwg'
            path=filedialog.askopenfilename(parent=self.root,filetypes=[('输入文件',pattern),('所有文件','*.*')])
        if path:
            self.values[key].set(path);self.journal.record('input_selected',field=key,path=path,kind=kind)

    def _job_from_current_form(self):
        return build_desktop_job({k:v.get() for k,v in self.values.items()},ACTIONS.get(self.action.get(),'plan'),
            confirmed=self.confirmed.get(),flip=self.flip.get(),allow_inferred=self.inferred.get(),
            preserve_circle_holes=self.preserve_circle_holes.get(),
            flat_only=self.flat_only.get() and self.values['kind'].get()=='sheet',
            sheet_delivery=self.sheet_delivery.get(),part_delivery=self.part_delivery.get())

    def append(self):
        if self.state['busy']:return False
        from tkinter import messagebox
        try:
            job=self._job_from_current_form()
            if not self.state['jobs']:
                for item in self.table.get_children():self.table.delete(item)
                self.row_ids=[]
            self.state['jobs'].append(job)
            self.journal.record('job_queued',job=job)
            source=job.get('config',job.get('source','目标包络'))
            item=self.table.insert('', 'end',values=(MODES[job['kind']][0],Path(source).name,'待运行'))
            self.row_ids.append(item);self.empty.place_forget();self.summary.set('任务已加入队列，准备好后点击运行。')
            self.queue_count.set(f"{len(self.state['jobs'])} 项待运行");self.status.set('就绪');self._sync_buttons()
            self.add_message('任务已加入队列',MODES[job['kind']][0]+' · '+Path(source).name+'\n准备好后，在任务队列中运行。')
            return True
        except (OSError,ValueError,KeyError) as exc:
            self.journal.exception('job_validation_failed',exc)
            missing=next((key for key,label in {'thickness':'板厚','radius':'内半径','angle':'折弯角度','k_factor':'K 因子'}.items()
                          if str(exc)=='请填写本次任务的'+label),None)
            if missing:
                if not self.settings_open:self.toggle_settings()
                self.status.set(str(exc)+' · 已展开任务设置')
            messagebox.showerror('请检查任务信息',str(exc),parent=self.root)
            if missing:self.parameter_entries[missing].focus_set()
            return False

    def run_current(self):
        from tkinter import messagebox
        if self.state['busy']:return
        try:
            self.start([self._job_from_current_form()])
        except (OSError,ValueError,KeyError) as error:
            self.journal.exception('job_validation_failed',error)
            missing=next((key for key,label in {'thickness':'板厚','radius':'内半径','angle':'折弯角度'}.items()
                          if str(error)=='请填写本次任务的'+label),None)
            if missing and not self.settings_open:self.toggle_settings()
            messagebox.showerror('请检查文件和参数',str(error),parent=self.root)
            if missing:self.parameter_entries[missing].focus_set()

    def _sync_buttons(self):
        busy=self.state['busy'];has_jobs=bool(self.state['jobs'])
        self.sheet_preview_button.configure(state='disabled' if busy or self.sheet_preview_running else 'normal')
        self.queue_button.configure(text=f'批处理记录 · {len(self.state["jobs"])}' if has_jobs else '批处理记录')
        self.generate_button.configure(state='disabled' if busy else 'normal')
        self.new_task_button.configure(state='disabled' if busy else 'normal')
        self._sync_send_button()
        self.add_button.configure(state='disabled' if busy else 'normal')
        self.run_current_button.configure(state='disabled' if busy else 'normal')
        self.start_button.configure(state='normal' if has_jobs and not busy else 'disabled')
        self.clear_button.configure(state='disabled' if busy or not self.table.get_children() else 'normal')
        self.stop_button.configure(state='normal' if busy else 'disabled')
        self.native_button.configure(state='disabled' if busy else 'normal')
        for widget,normal in self.inputs:widget.configure(state='disabled' if busy else normal)
        flat=self.flat_only.get() and self.values['kind'].get()=='sheet'
        for key in ('radius','angle','k_factor'):
            self.parameter_entries[key].configure(state='disabled' if busy or flat else 'normal')
        self.flip_check.configure(state='disabled' if busy or flat else 'normal')

    def start(self, jobs=None):
        from_queue=jobs is None
        jobs=list(self.state['jobs'] if from_queue else jobs)
        if self.state['busy'] or not jobs:return
        from project_workbench import run_batch,write_report
        self.running_jobs=jobs
        self.running_rows=list(self.row_ids) if from_queue else []
        self.queue_running=from_queue
        self.state['busy']=True;self.stop.clear();self._sync_buttons()
        self.journal.record('queue_started' if from_queue else 'generation_started',jobs=len(jobs))
        self.add_message('正在处理',f'{len(jobs)} 份输入，完成后在这里打开结果。')
        self.status.set(f'正在处理 · 0/{len(jobs)}');self.summary.set('正在生成，可在结果区查看进度。')
        self.progress.place(relx=0,rely=0,relwidth=1,height=2);self.progress.start(12)
        for item in self.running_rows:self.table.set(item,'state','待处理')
        def on_progress(idx,total,phase,payload):
            self.progress_events.put((idx,total,phase,payload))
        def worker():
            try:
                report=run_batch(jobs,stop_requested=self.stop.is_set,on_progress=on_progress)
                path=write_report(report,ROOT/'runtime/project-reports');self.messages.put((report,str(path)))
            except Exception as exc:self.messages.put(({'status':'failed','error':str(exc)},None))
        threading.Thread(target=worker,daemon=True).start()

    def stop_after_current(self):
        self.journal.record('queue_stop_requested')
        self.stop.set();self.summary.set('已请求停止；等待当前任务结束，未运行条目将保持未执行且不强制关闭 SolidWorks。')

    def poll(self):
        self._poll_ai()
        self._poll_sheet_preview()
        try:
            while True:
                idx,total,phase,payload=self.progress_events.get_nowait()
                if 1<=idx<=len(self.running_jobs):
                    row_item=self.running_rows[idx-1] if self.queue_running else None
                    if phase=='starting':
                        name=Path(payload.get('source',payload.get('config',payload.get('kind','任务')))).name if isinstance(payload,dict) else '任务'
                        if row_item:self.table.set(row_item,'state',f'运行中 ({idx}/{total})')
                        self.status.set(f'运行中 ({idx}/{total}) · {name}')
                        self.summary.set(f'当前阶段：第 {idx}/{total} 项执行中（已完成 {idx-1} 项，待执行 {total-idx} 项）。')
                    elif phase in {'finished','skipped'} and isinstance(payload,dict):
                        st=payload.get('status','review_required')
                        if row_item:self.table.set(row_item,'state',STATUS_LABELS.get(st,st))
                        self.status.set(f'已完成 {idx}/{total} · 下一阶段准备中' if idx<total else f'收尾核验 ({total}/{total})')
        except queue.Empty:pass
        if getattr(self,'poll_id',None):
            try:self.root.after_cancel(self.poll_id)
            except self.tk.TclError:pass
        try:
            while True:
                report,path=self.messages.get_nowait()
                self.journal.record('queue_finished' if self.queue_running else 'generation_finished',
                                    status=report.get('status'),report=path,error=report.get('error'))
                self.report_text+=json.dumps(report,ensure_ascii=False,indent=2)+'\n\n'
                rows=report.get('results',[])
                if self.queue_running:
                    for item,row in zip(self.running_rows,rows):
                        state=row.get('status','review_required');self.table.set(item,'state',STATUS_LABELS.get(state,state))
                        self.table.item(item,tags=('failed' if state in {'failed','timed_out'} else 'review' if state in {'review_required','pending_mapping'} else '',))
                    if not rows:
                        for item in self.running_rows:self.table.set(item,'state',STATUS_LABELS.get(report.get('status'),'待复核'))
                    self.state['jobs'].clear();self.queue_running=False;self.running_rows=[]
                    self.queue_count.set(f'{len(rows)} 项结果')
                self.state['busy']=False;self.progress.stop();self.progress.place_forget()
                translated=STATUS_LABELS.get(report.get('status'),report.get('status','待复核'))
                analysis_only=bool(rows) and all(row.get('status')=='analyzed' for row in rows) and not report.get('error')
                if analysis_only:translated='识别完成 · 未生成模型'
                not_run_cnt=sum(1 for r in rows if r.get('status')=='not_run')
                timed_out_cnt=sum(1 for r in rows if r.get('status')=='timed_out')
                if timed_out_cnt:
                    summary_msg=f'存在 {timed_out_cnt} 项等待超时、{not_run_cnt} 项未运行；请先在「设置 → 环境」核实后台标记后再继续。'
                elif not_run_cnt:
                    summary_msg=f'队列已停止：已完成 {len(rows)-not_run_cnt}/{len(rows)} 项，剩余 {not_run_cnt} 项保持未运行。'
                elif analysis_only:
                    summary_msg='下一步：查看图纸概览，核对轮廓后填写建模参数。'
                elif not report.get('error'):
                    summary_msg='处理结束，请查看结果并做工程复核。'
                else:
                    summary_msg='任务未完成，请查看运行详情。'
                self.status.set(translated);self.summary.set(summary_msg)
                content=('\n\n'.join(explain_task_result(row) for row in rows)
                         if len(rows)<=1 else f'已处理 {len(rows)} 份输入，结果见下方。')
                overview_source=None
                for job,row in zip(self.running_jobs,rows):
                    source=job.get('source','')
                    if row.get('status')=='failed' and source and Path(source).suffix.casefold()=='.dxf':
                        overview_source=source;break
                next_task=None
                tube_handoff=None
                rt_handoff=None
                if analysis_only and len(rows)==1 and self.running_jobs:
                    job=self.running_jobs[0];source=job.get('source','');kind=job.get('kind')
                    if source and kind in {'sheet','roller','turned','tube'}:
                        next_task=(kind,source)
                        if Path(source).suffix.casefold()=='.dxf':overview_source=source
                        if kind=='tube':
                            tube_handoff={'source':source,'variant':job.get('variant',0)}
                        elif kind in {'roller','turned'} and Path(source).suffix.casefold()=='.dxf':
                            rt_handoff={'source':source,'part_kind':kind,'variant':job.get('variant',0)}
                elif len(rows)==1 and rows[0].get('kind')=='tube' and rows[0].get('status')=='planned':
                    plan_ev=next((ev for ev in rows[0].get('events',[]) if isinstance(ev,dict) and ev.get('event')=='plan'),None)
                    src=(self.running_jobs[0].get('source','') if self.running_jobs else '')
                    if plan_ev and isinstance(plan_ev.get('plan'),dict):
                        tube_handoff={'source':src,'plan_spec':plan_ev['plan']}
                frame_review=None
                if len(rows)==1 and rows[0].get('hole_check_status')=='frame_review_required':
                    src=(self.running_jobs[0].get('source','') if self.running_jobs else '')
                    prof=(self.running_jobs[0].get('profile',1) if self.running_jobs else 1)
                    entries_tmp=discover_result_entries(rows[0],report_path=path)
                    flat_dxf=(entries_tmp or {}).get('flat_dxf')
                    if flat_dxf:
                        frame_review={'source':src,'cutting':flat_dxf,'profile':prof}
                self.running_jobs=[]
                output_dir=rows[0].get('output_dir') if len(rows)==1 and ((rows[0].get('kind') in {'plate_variant','tube_parametric','roller_turned_parametric'} and rows[0].get('cad_verified') is True) or rows[0].get('sheet_delivery_verified') is True or rows[0].get('part_delivery_verified') is True or rows[0].get('batch_delivery_verified') is True) else None
                if len(rows)==1 and rows[0].get('output_dir') and Path(rows[0]['output_dir']).is_dir():
                    output_dir=rows[0]['output_dir']
                model_path=(rows[0].get('artifact') or {}).get('path') if len(rows)==1 else None
                result_entries=discover_result_entries(rows[0],report_path=path) if len(rows)==1 else None
                self.add_message('执行结果 · '+translated,content or str(report.get('error','请在运行详情中查看完整记录。')),overview_source=overview_source,next_task=next_task,output_dir=output_dir,model_path=model_path,result_entries=result_entries,tube_handoff=tube_handoff,rt_handoff=rt_handoff,frame_review=frame_review)
                if len(rows)>1:
                    for row in rows:
                        entries=discover_result_entries(row,report_path=path)
                        folder=row.get('output_dir')
                        title=row.get('name') or '生成结果'
                        self.add_message(title,explain_task_result(row),result_entries=entries,
                                         output_dir=folder if folder and Path(folder).is_dir() else None)
                if path:self.report_text+='报告位置：'+path+'\n'
                self._update_log();self._sync_buttons()
        except queue.Empty:pass
        if self.state['busy']:
            self._sync_buttons()
        self.poll_id=self.root.after(120,self.poll)

    def clear(self):
        if self.state['busy']:return
        self.state['jobs'].clear();self.row_ids=[]
        for item in self.table.get_children():self.table.delete(item)
        self.empty.place(relx=.5,rely=.60,anchor='center');self.queue_count.set('0 项待运行');self.summary.set('添加任务后，可在这里查看进度和结果。');self._sync_buttons()

    def toggle_settings(self):
        self.settings_open=not self.settings_open
        if self.settings_open:self.settings.pack(side='right',fill='y',before=self.settings.master.winfo_children()[-1])
        else:self.settings.pack_forget()

    def show_queue(self):
        self.queue_window.deiconify();self.queue_window.lift()

    def quick_task(self,kind):
        if getattr(self,'active_page_key','home')!='home':
            self.switch_page('home')
        self.switch_mode(kind)
        if not self.settings_open:self.toggle_settings()
        self.composer.focus_set()

    def new_task(self):
        if self.state['busy']:return
        if getattr(self,'active_page_key','home')!='home':
            self.switch_page('home')
        if self.workspace_store is not None:
            try:
                if not self._save_workspace():return
                self.workspace_store.archive()
            except Exception as exc:self.status.set('对话归档失败，已保留当前对话');return
        self.flat_only.set(False)
        self.ai_cancel.set();self.ai_generation+=1;self.ai_busy=False
        self.sheet_delivery.set(False)
        self.part_delivery.set(False)
        self._stop_thinking_animation()
        if self.ai_session is not None:
            from ai_assistant import AssistantSession
            self.ai_session=AssistantSession(self.ai_session.config)
        for card in self.chat_cards:card.destroy()
        self.chat_cards=[];self.saved_messages=[];self.restored_history=[];self.ai_pending_card=None;self.last_request=None
        for key in ('source','output','thickness','radius','angle','k_factor'):self.values[key].set('')
        self.composer.delete('1.0','end');self.placeholder_visible=False;self._composer_blur()
        self.welcome.pack(fill='x',pady=(68,20));self.feed_canvas.yview_moveto(0);self.status.set('就绪');self._save_workspace()

    def _send_on_return(self,_event=None):
        from ui.windows_ime import is_composing
        if self.ai_busy or is_composing(self.composer.winfo_id()):
            return 'break'
        return self.send_instruction()

    def _sync_send_button(self):
        has_text=not self.placeholder_visible and bool(self.composer.get('1.0','end-1c').strip())
        self.send_button.configure(
            state='normal' if not self.state['busy'] and (has_text or self.ai_busy) else 'disabled',
            text='停止 ■' if self.ai_busy else '发送 ↑')

    def _composer_changed(self,_event=None):
        if not self.composer.edit_modified():return
        self.composer.edit_modified(False)
        self._resize_composer()
        self._sync_send_button()

    def _resize_composer(self):
        lines=self.composer.count('1.0','end-1c','displaylines')
        height=max(2,min(6,1+(lines[0] if lines else 0)))
        if int(self.composer.cget('height'))!=height:self.composer.configure(height=height)

    def _composer_focus(self,event=None):
        self.composer_panel.configure(highlightbackground=ACCENT)
        self.composer_focused=True
        if self.placeholder_visible:
            self.composer.delete('1.0','end');self.composer.configure(fg=INK);self.placeholder_visible=False

    def _composer_blur(self,event=None):
        self.composer_panel.configure(highlightbackground=LINE_STRONG)
        if event is not None:self.composer_focused=False
        if self.composer.get('1.0','end').strip():return
        # 发送后输入框可能仍持有焦点；此时插回占位符会让下一次输入混入占位文本。
        if getattr(self,'composer_focused',False):return
        self.composer.insert('1.0',self.placeholder);self.composer.configure(fg=MUTED);self.placeholder_visible=True

    def _composer_key(self,event=None):
        if self.placeholder_visible:
            self.composer.delete('1.0','end');self.composer.configure(fg=INK);self.placeholder_visible=False

    def prepare_model_settings(self,kind,source,expected_sha256=None):
        if self.state['busy']:return
        if expected_sha256 is not None:
            import hashlib
            from tkinter import messagebox
            try:
                if hashlib.sha256(Path(source).read_bytes()).hexdigest()!=expected_sha256:raise ValueError('图纸已经变化，请重新分析。')
            except (OSError,ValueError) as exc:
                messagebox.showerror('无法打开任务',str(exc),parent=self.root);return
        self.quick_task(kind);self.values['source'].set(source);self.action.set('生成计划')
        self.status.set('请填写本次建模参数 · 尚未生成模型')

    def add_message(self,title,body,*,request=None,overview_source=None,next_task=None,output_dir=None,model_path=None,result_entries=None,tube_handoff=None,rt_handoff=None,frame_review=None):
        stick_to_end=self.feed_canvas.yview()[-1]>=.98 or title=='你'
        self.welcome.pack_forget()
        mine=title=='你'
        background=ACCENT_SOFT if mine else BG
        card=self.tk.Frame(self.conversation,bg=background,padx=14,pady=10,highlightthickness=0)
        card.pack(anchor='e' if mine else 'w',pady=(0,13),padx=(62,3) if mine else (3,26))
        self.chat_cards.append(card)
        title_label=self.label(card,title,size=9,bold=True,color=ACCENT,bg=background)
        if not mine:title_label.pack(anchor='w',pady=(0,5))
        width=self._bubble_wrap(self.feed_canvas.winfo_width())
        body_label=self.label(card,body,size=10,bg=background,justify='left',anchor='w',wraplength=width,cursor='xterm')
        body_label.pack(anchor='w',fill='x',pady=(2,0))
        for widget in (card,body_label,title_label):
            for sequence in ('<Button-3>','<Button-2>'):widget.bind(sequence,lambda event,text=body:self._copy_menu(event,text))
        if request is not None:
            if request.get('parsed',{}).get('part_kind')=='roller':
                self.button(card,'选择滚筒模型',lambda:self.select_roller_model(request),primary=True).pack(anchor='w',pady=(12,0))
            self.button(card,'保存审核请求',lambda:self.save_request(request)).pack(anchor='w',pady=(8,0))
        if overview_source:self.button(card,'查看这张图的概览',lambda:self.open_dxf_overview(overview_source)).pack(anchor='w',pady=(12,0))
        if output_dir:self.button(card,'打开结果文件夹',lambda:self.open_result_folder(output_dir)).pack(anchor='w',pady=(8,0))
        if model_path:
            self.button(card,'打开模型所在文件夹',lambda:self.locate_result_model(model_path)).pack(anchor='w',pady=(8,0))
            self.button(card,'复制模型路径',lambda:self._copy_text(str(model_path))).pack(anchor='w',pady=(8,0))
        if isinstance(result_entries,dict):
            entry_bar=self.tk.Frame(card,bg=background)
            entry_bar.pack(anchor='w',fill='x',pady=(10,0))
            for key_id,btn_label in (
                ('model','打开模型'),
                ('flat_dxf','下料 DXF'),
                ('spec_note','尺寸说明'),
                ('pdf_or_bom','PDF / BOM'),
                ('inspection_record','检查记录'),
            ):
                target_file=result_entries.get(key_id)
                if not target_file:continue
                btn=self.button(entry_bar,btn_label,lambda p=target_file:self.open_result_file(p))
                btn.configure(padx=11,pady=5,font=(self.family,9),state='normal' if target_file else 'disabled')
                btn.pack(side='left',padx=(0,6))
        if next_task:self.button(card,'填写建模参数',lambda:self.prepare_model_settings(*next_task),primary=True).pack(anchor='w',pady=(8,0))
        if isinstance(tube_handoff,dict):
            self.button(card,'转入方管参数化',lambda h=dict(tube_handoff):self.handoff_tube_to_parametric(**h)).pack(anchor='w',pady=(8,0))
        if isinstance(rt_handoff,dict):
            self.button(card,'转入滚筒/车件定长改型',lambda h=dict(rt_handoff):self.handoff_roller_turned_to_parametric(**h)).pack(anchor='w',pady=(8,0))
        if isinstance(frame_review,dict):
            self.button(card,'核对对称件孔位方向',lambda f=dict(frame_review):self.open_sheet_frame_review(**f)).pack(anchor='w',pady=(8,0))
        self.root.update_idletasks()
        if stick_to_end:self.feed_canvas.yview_moveto(1)
        if body=='正在思考，请稍候…':
            self._ai_pending_label=body_label
        else:
            self.saved_messages.append({'title':title,'body':body});self._save_workspace()
        return card

    def open_result_file(self,path):
        from tkinter import messagebox
        if not path:return
        try:
            target=Path(path).expanduser().resolve(strict=True)
            if not target.is_file():raise ValueError('目标文件不存在或已被移动。')
            if sys.platform=='win32':os.startfile(str(target))
            else:
                import subprocess
                subprocess.Popen(['open' if sys.platform=='darwin' else 'xdg-open',str(target)],shell=False)
            self.journal.record('result_file_opened',path=str(target))
        except (OSError,ValueError) as error:messagebox.showerror('无法打开结果文件',str(error),parent=self.root)

    def locate_result_model(self,path):
        from tkinter import messagebox
        try:
            model=Path(path).expanduser().resolve(strict=True)
            if not model.is_file():raise ValueError('模型文件已移动或不存在，请查看运行记录中的原路径。')
            self.open_result_folder(model.parent)
        except (OSError,ValueError) as error:messagebox.showerror('无法定位模型',str(error),parent=self.root)

    def open_result_folder(self,path):
        from tkinter import messagebox
        try:
            folder=Path(path).expanduser().resolve(strict=True)
            if not folder.is_dir():raise ValueError('结果目录不存在，请查看运行记录。')
            if sys.platform=='win32':os.startfile(str(folder))
            else:
                import subprocess
                subprocess.Popen(['open' if sys.platform=='darwin' else 'xdg-open',str(folder)],shell=False)
            self.journal.record('result_folder_opened',path=str(folder))
        except (OSError,ValueError) as error:messagebox.showerror('无法打开结果目录',str(error),parent=self.root)

    def send_instruction(self):
        if self.ai_busy:
            self.ai_cancel.set();self.status.set('已请求停止，等待当前 API 调用结束。');return 'break'
        if self.state['busy'] or self.placeholder_visible:return 'break'
        text=self.composer.get('1.0','end').strip()
        if not text:return 'break'
        from design_instruction import parse_existing_part_resize
        delta = parse_existing_part_resize(text)
        if delta is not None:
            window = self.open_existing_part_resize()
            if not window.set_length_change(delta):
                self.status.set('原件改型正在运行，请完成后重发。')
                return 'break'
            self.add_message('你',text)
            self.add_message('原件改型草案','请在原件改型窗口选择模型并读取总长。预览后会按本次指令填入目标长度，供你确认。')
            self.journal.record('existing_part_resize_draft', delta_mm=delta)
            self.composer.delete('1.0','end')
            self._composer_blur()
            return 'break'
        if self.ai_session is not None or not self.ai_local_review:
            self._start_ai(text);return 'break'
        from design_instruction import instruction_request
        from tkinter import messagebox
        try:request=instruction_request({'text':text})
        except (ValueError,KeyError,TypeError) as exc:
            messagebox.showerror('无法生成审核请求',str(exc),parent=self.root);return 'break'
        self.add_message('你',text)
        parsed=request['parsed'];self.last_request=request
        if parsed['part_kind']!='roller' or parsed['target_overall_mm'] is None:
            summary='当前快捷指令支持滚筒总长改型，请写明总长（mm）和需要保持不变的接口。其他任务可在任务设置中选择配置文件。'
        else:
            # Keep the pending DXF task intact; its sheet controls do not
            # belong to this separate existing-model review request.
            if self.settings_open:self.toggle_settings()
            names={'shaft_diameter':'轴径','shaft_end_installation_interfaces':'两端安装结构'}
            protected='、'.join(names[k] for k in parsed['protected_requirements'])
            summary=f'目标总长：{parsed["target_overall_mm"]:g} mm\n'+('保持不变：'+protected+'\n' if protected else '待补充：需要保持不变的接口。\n')
            summary+='下一步：点击“选择滚筒模型”，将来源模型与本次改型要求一起保存，供尺寸绑定核对。\n原图任务已保留；尚未执行模型修改。'
        self.add_message('方案待审核',summary,request=request)
        self.composer.delete('1.0','end');self._composer_blur();self.status.set('审核请求已生成 · 未执行模型修改')
        return 'break'

    def configure_ai(self):
        from ai_assistant import AIConfig,AssistantSession,AssistantError
        from ai_assistant.protocols import LABELS,BASES
        from ai_assistant.client import scoped_api_key
        from tkinter import messagebox
        win=self.tk.Toplevel(self.root);win.title('AI 连接');win.geometry('610x720');win.configure(bg=WHITE)
        win.columnconfigure(0,weight=1)
        self.label(win,'连接模型服务',size=18,bold=True).grid(row=0,column=0,sticky='w',padx=24,pady=(20,8))
        self.label(win,'选择 API 协议与服务地址。只发送对话文字，不自动上传 CAD 附件。',size=9,color=MUTED,wraplength=560,justify='left').grid(row=1,column=0,sticky='w',padx=24,pady=(0,12))
        try:env=AIConfig.from_env();env.normalized_base()
        except AssistantError:env=AIConfig(model='',api_key='')
        current=self.ai_session.config if self.ai_session else env
        model=self.tk.StringVar(value=current.model);key=self.tk.StringVar()
        protocol=self.tk.StringVar(value=LABELS[current.protocol]);base=self.tk.StringVar(value=current.normalized_base())
        use_tools=self.tk.BooleanVar(value=current.enable_tools);token_field=self.tk.StringVar(value=current.token_parameter)
        presets={'自定义 / 当前配置':None,
            'OpenAI':('responses',BASES['responses']),
            'DeepSeek':('chat_completions','https://api.deepseek.com'),
            'AMD Radeon Cloud':('chat_completions','https://developer.amd.com.cn/radeon/api/v1'),
            '阿里云百炼（北京）':('chat_completions','https://dashscope.aliyuncs.com/compatible-mode/v1'),
            'Magpie · 本机':('responses','http://127.0.0.1:3425/v1'),
            '通用 OpenAI 兼容服务':('chat_completions','https://your-provider.example/v1'),
            'Claude / Anthropic':('anthropic',BASES['anthropic']),
            'Gemini / Google':('gemini',BASES['gemini']),
            'Ollama · 本机':('chat_completions','http://localhost:11434/v1'),
            'LM Studio · 本机':('chat_completions','http://localhost:1234/v1')}
        preset=self.tk.StringVar(value='自定义 / 当前配置')
        for name in self.ai_connections:presets['本次连接 · '+name]=None
        def caption(row,text):self.label(win,text,size=9,color=MUTED).grid(row=row,column=0,sticky='w',padx=24,pady=(5,4))
        caption(2,'服务预设')
        picker=self.ttk.Combobox(win,textvariable=preset,values=tuple(presets),state='readonly');picker.grid(row=3,column=0,sticky='ew',padx=24)
        caption(4,'接口协议')
        protocol_picker=self.ttk.Combobox(win,textvariable=protocol,values=tuple(LABELS.values()),state='readonly');protocol_picker.grid(row=5,column=0,sticky='ew',padx=24)
        caption(6,'API 基础地址 · 例如 https://服务域名/v1')
        self.ttk.Entry(win,textvariable=base).grid(row=7,column=0,sticky='ew',padx=24)
        caption(8,'模型名称 · 使用服务商或本机提供的实际名称')
        self.ttk.Entry(win,textvariable=model).grid(row=9,column=0,sticky='ew',padx=24)
        caption(10,'API 密钥 · 不跨服务沿用，本机回环服务可留空')
        self.ttk.Entry(win,textvariable=key,show='*').grid(row=11,column=0,sticky='ew',padx=24)
        self.ttk.Checkbutton(win,text='启用受控工具（模型不支持时可关闭，仅对话）',variable=use_tools).grid(row=12,column=0,sticky='w',padx=24,pady=(10,4))
        extra=self.tk.Frame(win,bg=WHITE);extra.grid(row=13,column=0,sticky='ew',padx=24)
        self.label(extra,'兼容接口的输出额度字段',size=9,color=MUTED).pack(side='left')
        self.ttk.Combobox(extra,textvariable=token_field,values=('max_tokens','max_completion_tokens'),state='readonly',width=22).pack(side='right')
        self.label(win,'连接可在本次运行内切换，密钥仅保存在内存中。切换后开始新对话；首次发送时验证连接。',size=9,color=MUTED,wraplength=560,justify='left').grid(row=14,column=0,sticky='w',padx=24,pady=12)
        actions=self.tk.Frame(win,bg=WHITE);actions.grid(row=15,column=0,sticky='ew',padx=24,pady=6)
        def choose_preset(event=None):
            name=preset.get().removeprefix('本次连接 · ')
            if preset.get().startswith('本次连接 · ') and name in self.ai_connections:
                saved=self.ai_connections[name].config
                protocol.set(LABELS[saved.protocol]);base.set(saved.normalized_base());model.set(saved.model);key.set('')
                use_tools.set(saved.enable_tools);token_field.set(saved.token_parameter);return
            value=presets[preset.get()]
            if value:
                protocol.set(LABELS[value[0]]);base.set(value[1]);model.set('');key.set('')
        picker.bind('<<ComboboxSelected>>',choose_preset)
        def activate():
            if self.ai_busy:messagebox.showinfo('正在回复','请等待当前回复结束后再切换连接。',parent=win);return
            try:
                selected=next(k for k,v in LABELS.items() if v==protocol.get())
                magpie=None
                if preset.get()=='Magpie · 本机' and selected=='responses' and base.get().strip().rstrip('/')=='http://127.0.0.1:3425/v1' and not key.get().strip():
                    from ai_assistant.magpie import load_magpie_config
                    magpie=load_magpie_config(model=model.get().strip() or None)
                    model.set(magpie.model)
                probe=AIConfig(model=model.get().strip(),api_key='',protocol=selected,base_url=base.get().strip(),enable_tools=use_tools.get(),token_parameter=token_field.get())
                chosen=self.ai_connections.get(preset.get().removeprefix('本次连接 · ')) if preset.get().startswith('本次连接 · ') else None
                candidates=[chosen.config if chosen else None,magpie,self.ai_session.config if self.ai_session else None,env]
                saved=scoped_api_key(probe,key.get(),tuple(candidates+[item.config for item in self.ai_connections.values()]))
                config=AIConfig(model=probe.model,api_key=saved,protocol=selected,base_url=probe.base_url,
                                enable_tools=probe.enable_tools,token_parameter=probe.token_parameter)
                session=AssistantSession(config)
            except (AssistantError,StopIteration) as exc:
                messagebox.showerror('配置未完成',str(exc) or '请选择有效协议。',parent=win);return
            key.set('');self.ai_local_review=False;self.ai_session=session;self.ai_connections[config.normalized_base()+' · '+config.model]=session;self.ai_generation+=1;self.ai_status.set('本机模型' if config.is_local() else '在线模型')
            self.status.set('模型服务已配置 · 首次对话验证连接');win.destroy()
        def local():
            if self.ai_busy:messagebox.showinfo('正在回复','请先停止或等待当前回复。',parent=win);return
            key.set('');self.ai_local_review=True;self.ai_session=None;self.ai_generation+=1;self.ai_status.set('本地审核');self.status.set('已切换到本地审核');win.destroy()
        self.button(actions,'使用本地审核',local).pack(side='left')
        self.button(actions,'启用连接',activate,primary=True).pack(side='right')

    def _start_ai(self,text):
        self.ai_cancel=threading.Event();self.ai_generation+=1;token=self.ai_generation
        session=self.ai_session;cancel=self.ai_cancel
        selected_drawing=self.values['source'].get().strip()
        context={'kind':self.values['kind'].get(),'action':self.action.get(),'selected_file':Path(selected_drawing).name if selected_drawing else '',
                 'parameters':{k:self.values[k].get() for k in ('length','width','height','thickness','radius','angle','k_factor') if self.values[k].get().strip()},
                 'operator_confirmed':bool(self.confirmed.get()),
                 'recent_results':[{'kind':x.get('kind'),'status':x.get('status')} for x in self.running_rows[-5:] if isinstance(x,dict)]}
        self.ai_last_submitted=text
        self.ai_busy=True;self.add_message('你',text);self.ai_pending_card=self.add_message('设计助手','正在思考，请稍候…');self._start_thinking_animation();self.status.set('正在请求模型服务…')
        self.composer.delete('1.0','end');self._composer_blur();self._sync_buttons()
        def worker():
            from ai_assistant import AssistantError,AssistantSession
            try:
                active=session
                if active is None:
                    from ai_assistant.magpie import load_magpie_config
                    active=AssistantSession(load_magpie_config())
                    active.history=list(self.restored_history)
                active.selected_drawing=selected_drawing
                active.workbench_context=context
                report=active.chat(text,cancel=cancel)
                from ai_assistant.magpie import selection_note
                report['connection_note']=selection_note(active.config) if hasattr(active.config,'normalized_base') else ''
                self.ai_events.put((token,report,None,active))
            except AssistantError as exc:self.ai_events.put((token,None,str(exc),None))
            except Exception:self.ai_events.put((token,None,'AI 回复未完成，请检查 Magpie 是否已启动并配置可用模型。',None))
        threading.Thread(target=worker,daemon=True).start()

    def _poll_ai(self):
        try:
            while True:
                event=self.ai_events.get_nowait()
                token,report,error=event[:3];active=event[3] if len(event)>3 else None
                if token!=self.ai_generation:continue
                if active is not None and error is None:
                    self.ai_session=active;self.ai_status.set('Magpie · '+active.config.model if active.config.is_local() else '在线模型 · '+active.config.model)
                self.ai_busy=False
                self._stop_thinking_animation()
                if self.ai_pending_card is not None:
                    self.ai_pending_card.destroy()
                    if self.ai_pending_card in self.chat_cards:self.chat_cards.remove(self.ai_pending_card)
                    self.ai_pending_card=None
                if error:
                    self.add_message('AI 回复未完成',error+'\n问题已保留在输入框，可修改后重新发送。')
                    if self.placeholder_visible or not self.composer.get('1.0','end').strip():
                        self.composer.delete('1.0','end');self.composer.insert('1.0',self.ai_last_submitted)
                        self.composer.configure(fg=INK);self.placeholder_visible=False
                    self.status.set('回复未完成 · 检查连接后可重新发送')
                else:
                    if report.get('connection_note') and report['connection_note']!=getattr(self,'last_connection_note',''):
                        self.last_connection_note=report['connection_note'];self.add_message('模型连接',report['connection_note'])
                    self.add_message('设计助手',report['text'])
                    for request in report.get('review_requests',[]):
                        self.last_request=request;self.add_message('可保存的审核请求','请核对目标尺寸与保护接口，保存请求不会执行模型修改。',request=request)
                    for draft in report.get('draft_tasks',[]):
                        source=active.selected_drawing if active else ''
                        if source:self.add_message('待填写的任务','已准备图纸任务。点击后检查参数，再由你启动；尚未生成模型。',next_task=(draft['kind'],source,draft['source_sha256']))
                    self.report_text+=json.dumps(report,ensure_ascii=False,indent=2)+'\n\n';self._update_log()
                    self.status.set('回复未完整 · 可缩小问题后重试' if report.get('incomplete') else 'AI 建议已返回 · 未执行模型修改')
                self._sync_buttons();self._save_workspace()
        except queue.Empty:pass


    def select_roller_model(self,request):
        from tkinter import filedialog,messagebox
        from copy import deepcopy
        from cad_checkpoint import digest_file
        path=filedialog.askopenfilename(parent=self.root,title='选择滚筒来源模型（只读）',
            filetypes=[('SolidWorks 模型','*.sldprt *.sldasm')])
        if not path:return
        try:
            model=Path(path).resolve(strict=True)
            if not model.is_file() or model.suffix.lower() not in {'.sldprt','.sldasm'}:
                raise ValueError('请选择真实的 SolidWorks 零件或装配模型。')
            bound=deepcopy(request)
            bound.update(source_model={'path':str(model),'sha256':digest_file(model)},
                status='pending_native_dimension_mapping',native_write_allowed=False,cad_executed=False)
            self.save_request(bound)
        except (OSError,ValueError) as error:
            messagebox.showerror('未绑定滚筒模型',str(error),parent=self.root)

    def save_request(self,request):
        from tkinter import filedialog,messagebox
        path=filedialog.asksaveasfilename(parent=self.root,defaultextension='.json',initialfile='design-review-request.json',filetypes=[('审核请求','*.json')])
        if not path:return
        try:
            with Path(path).open('x',encoding='utf-8') as stream:json.dump(request,stream,ensure_ascii=False,indent=2,allow_nan=False)
            self.status.set('审核请求已保存')
        except (OSError,ValueError) as exc:messagebox.showerror('未保存审核请求',str(exc),parent=self.root)

    def toggle_details(self):
        if self.detail_window and self.detail_window.winfo_exists():self.detail_window.lift();return
        self.detail_window=self.tk.Toplevel(self.root);self.detail_window.title('运行详情');self.detail_window.geometry('900x570')
        self.log_widget=self.tk.Text(self.detail_window,bg=SURFACE2,fg=INK,relief='flat',padx=20,pady=16,wrap='word',font=(self.family,10))
        self.log_widget.pack(fill='both',expand=True);self._update_log()

    def _update_log(self):
        if self.log_widget is not None and self.log_widget.winfo_exists():
            self.log_widget.configure(state='normal');self.log_widget.delete('1.0','end');self.log_widget.insert('end',self.report_text or '暂无运行记录。');self.log_widget.configure(state='disabled')

    def show_environment(self):
        from project_workbench import doctor,preflight_environment_diagnostics
        from capability_registry import build_capability_report,load_records,format_capability_report
        from tkinter import messagebox
        win=self.tk.Toplevel(self.root);win.title('环境与版本');win.geometry('860x640');win.configure(bg=WHITE)
        self.label(win,'环境与能力状态',size=18,bold=True).pack(anchor='w',padx=24,pady=(20,6))
        self.label(win,'环境可用不代表模型或制造验收通过；启动前自动诊断关键依赖、模板与后台恢复状态。',color=MUTED).pack(anchor='w',padx=24,pady=(0,10))
        bar=self.tk.Frame(win,bg=WHITE);bar.pack(fill='x',padx=24,pady=(0,12))
        text=self.tk.Text(win,relief='flat',bg=SURFACE2,fg=INK,padx=20,pady=16,wrap='word')
        text.pack(fill='both',expand=True,padx=24,pady=(0,22))
        def render():
            records,load_error=load_records(ROOT)
            report=build_capability_report(root=ROOT,source_path=self.values['source'].get(),
                                           sw_exe=self.values['sw_exe'].get(),records=records)
            self.journal.record('capability_status_viewed',source_sha256=report['selected_input']['sha256'],
                                solidworks_file_version=report['solidworks'].get('version'),
                                capabilities=len(report['capabilities']),index_error=load_error)
            environment=doctor()
            diag=preflight_environment_diagnostics(ROOT,sw_exe=self.values['sw_exe'].get(),output_dir=self.values['output'].get())
            tpl=diag['templates']
            pm=diag['pending_native_worker']
            diag_lines=[
                '',
                '--- 前置环境自检 ---',
                f"Python / 平台：{environment.get('platform')} / Python {environment.get('python')}",
                f"核心依赖：ezdxf={'可用' if environment.get('ezdxf_available') else '缺失'}，pywin32={'可用' if environment.get('pywin32_available') else '缺失'}，Tk={'可用' if environment.get('tkinter_available') else '缺失'}",
                f"本机探测到的 SolidWorks：{('、'.join(diag['discovered_solidworks'])) if diag['discovered_solidworks'] else '未发现标准路径'}",
                f"DWG 转换通道：LibreDWG={'已安装 ('+diag['dwg_converter']['dwg2dxf_path']+')' if diag['dwg_converter']['dwg2dxf_path'] else '未安装'}；SolidWorks DWG 导入={'可用' if diag['dwg_converter']['sw_dwg_import_available'] else '需先指定 SLDWORKS.exe'}",
                f"A2/A3 图框与 BOM 模板：{'已就绪' if tpl['ready'] else ('待配置：'+str(tpl['reason']))}",
                f"Magpie / AI 连接：{'已检测到 ('+str(diag['magpie']['model'])+')' if diag['magpie']['configured'] else str(diag['magpie']['reason'])}",
                f"输出/运行目录写权限：{'可写' if diag['output_permission']['writable'] else '无写权限'}（{diag['output_permission']['checked_dir']}）",
                f"超时后台恢复标记 (native.pending.json)：{'存在（PID='+str(pm['pid'])+'，进程仍在运行='+str(pm['worker_alive'])+'）' if pm['present'] else '正常（无遗留超时标记）'}",
            ]
            text.configure(state='normal');text.delete('1.0','end')
            text.insert('end',format_capability_report(report,load_error=load_error)+'\n'+'\n'.join(diag_lines))
            text.configure(state='disabled')
            return diag
        current_diag=[render()]
        def fill_detected_sw():
            found=current_diag[0]['discovered_solidworks']
            if not found:
                messagebox.showwarning('未探测到 SolidWorks','未在标准目录探测到 SLDWORKS.exe，请在参数面板手动选择。',parent=win);return
            self.values['sw_exe'].set(found[0])
            current_diag[0]=render()
            messagebox.showinfo('已填入路径',f'已填入本机 SolidWorks 程序：\n{found[0]}\n（未自动启动 CAD，任务仍需人工确认）',parent=win)
        self.button(bar,'自动填入本机 SolidWorks',fill_detected_sw).pack(side='left',padx=(0,8))
        self.button(bar,'检查/恢复超时后台标记',lambda:(self.resolve_pending_worker_ui(parent=win),current_diag.__setitem__(0,render()))).pack(side='left',padx=(0,8))
        self.button(bar,'配置 AI 连接',self.configure_ai).pack(side='left',padx=(0,8))
        self.button(bar,'修复跨电脑模型引用',self.relocate_models).pack(side='left')

    def resolve_pending_worker_ui(self,parent=None):
        from tkinter import messagebox,simpledialog
        from project_workbench import inspect_native_pending_marker,resolve_native_pending_marker
        target=parent or self.root
        info=inspect_native_pending_marker(ROOT)
        if not info['present']:
            messagebox.showinfo('无需恢复','当前没有遗留的 native.pending.json 超时恢复标记。',parent=target)
            return
        if info['worker_alive']:
            messagebox.showwarning(
                '旧任务仍在运行',
                f"检测到后台进程 PID {info['pid']} 仍在运行。\n按照安全纪律，旧任务未结束前禁止重发或清除标记，也不会强杀 SolidWorks；请等待其自然退出后再恢复。",
                parent=target,
            )
            return
        note=simpledialog.askstring(
            '确认恢复超时标记',
            f"后台进程 PID {info['pid']} 已退出。\n请填写人工核实说明（确认无未保存 SolidWorks 冲突，恢复后不会自动执行未确认任务）：",
            initialvalue='已核实旧后台进程退出且未知会话未受影响',
            parent=target,
        )
        if not note:return
        try:
            res=resolve_native_pending_marker(note,root=ROOT)
            self.status.set('已解除超时后台标记 · 待人工确认新任务')
            messagebox.showinfo('已恢复',f"已归档并清除超时标记：\n{res.get('archive_path')}\n可重新核对并确认后续任务。",parent=target)
        except Exception as exc:
            messagebox.showerror('恢复未完成',str(exc),parent=target)

    def show_logs(self):
        from tkinter import filedialog,messagebox
        from app_logging import WorkJournal
        win=self.tk.Toplevel(self.root);win.title('运行记录');win.geometry('950x620')
        top=self.tk.Frame(win,bg=WHITE,padx=18,pady=14);top.pack(fill='x')
        self.label(top,'运行记录',size=16,bold=True).pack(side='left')
        text=self.tk.Text(win,wrap='word',padx=18,pady=12,relief='flat');text.pack(fill='both',expand=True)
        def refresh():
            text.delete('1.0','end')
            if not isinstance(self.journal,WorkJournal):text.insert('end','日志尚未启用。');return
            names={'session_started':'程序启动','code_identified':'程序版本','input_selected':'选择输入',
                   'capability_status_viewed':'查看能力状态',
                   'dimension_change_started':'尺寸修改前记录',
                   'dimension_change_readback':'尺寸写入后读回',
                   'dimension_change_failed':'尺寸修改失败',
                   'dimension_change_batch_failed':'尺寸修改批次失败',
                   'dimension_change_reopened':'保存重开尺寸读回',
                   'dimension_change_reopen_failed':'重开尺寸读回失败',
                   'part_reopen_geometry':'重开后的实体与包络',
                   'geometry_snapshot_captured':'几何快照已读取',
                   'geometry_snapshot_failed':'几何快照读取失败',
                   'roller_geometry_comparison':'滚筒几何对照',
                   'job_queued':'任务入队','job_started':'任务开始','job_finished':'任务结束','job_failed':'任务失败',
                   'job_validation_failed':'参数检查失败','job_timed_out':'任务等待超时','queue_started':'队列开始',
                   'queue_finished':'队列结束','queue_stop_requested':'请求停止排队','worker_started':'后台进程启动',
                   'native_worker_recovered':'超时标记人工恢复',
                   'drawing_started':'出图开始','drawing_finished':'出图结束','native_drawing_failed':'实机出图失败',
                   'native_drawing_checkpoint':'实机出图进度','ui_callback_exception':'界面异常',
                   'unhandled_exception':'未处理异常','worker_unhandled_exception':'后台异常','cli_analysis':'识别完成',
                   'cli_error':'识别/建模错误','cli_progress':'执行进度','cli_done':'生成完成','session_finished':'程序退出',
                   'diagnostics_exported':'日志已导出','doctor_completed':'环境检查完成'}
            names.update({'package_identified':'测试包版本','reference_relocation_started':'引用修复开始',
                          'reference_updated':'引用已更新','reference_relocation_failed':'引用修复失败',
                          'reference_relocation_finished':'引用修复结束'})
            for row in self.journal.events():text.insert('end',row['time']+'  '+row['level']+'  '+names.get(row['event'],row['event'])+'\n'+json.dumps(row['details'],ensure_ascii=False)+'\n\n')
            text.see('end')
        def export():
            path=filedialog.asksaveasfilename(parent=win,defaultextension='.zip',initialfile='SolidWorksAI-诊断日志.zip')
            if not path:return
            try:self.journal.export(path,root=ROOT);messagebox.showinfo('已导出','故障诊断包已生成（含任务编号、软件版本、环境诊断、异常阶段与脱敏日志；默认不含 API 密钥及客户 CAD 文件）。',parent=win)
            except (OSError,ValueError) as error:messagebox.showerror('导出失败',str(error),parent=win)
        self.button(top,'导出诊断包',export).pack(side='right');self.button(top,'刷新',refresh).pack(side='right',padx=8);refresh()

    def relocate_models(self):
        from tkinter import filedialog,messagebox
        import subprocess,sys,uuid
        package=filedialog.askdirectory(parent=self.root,title='选择含 portable-models.json 的模型测试包')
        if not package:return
        if not (Path(package)/'portable-models.json').is_file():
            messagebox.showerror('未选择模型测试包','此目录没有模型包清单。',parent=self.root);return
        executable=filedialog.askopenfilename(parent=self.root,title='选择本机 SLDWORKS.exe',filetypes=[('SolidWorks','SLDWORKS.exe')])
        if not executable:return
        folder=ROOT/'runtime';folder.mkdir(exist_ok=True);log=folder/('relocate-'+uuid.uuid4().hex+'.log')
        with log.open('x',encoding='utf-8') as stream:
            subprocess.Popen([sys.executable,'-X','utf8',str(ROOT/'work/relocate_model_package.py'),'--package',package,'--sw-exe',executable],cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT)
        self.add_message('正在修复测试包引用','请先关闭已有 SolidWorks。只更新模型测试包，完成结果写入包内 relocation-result.json。\n日志：'+str(log))

    def preview_sheet_dimensions(self):
        if self.state['busy'] or self.sheet_preview_running:return
        self.confirmed.set(False)
        self.sheet_preview_token+=1;token=self.sheet_preview_token
        snapshot={k:self.values[k].get() for k in ('source','profile','thickness','uniform_scale')}
        preserve=self.preserve_circle_holes.get()
        self.sheet_preview_running=True;self._sync_buttons()
        self.sheet_preview_status.set('正在读取图纸并检查缩放规则…')
        def worker():
            try:
                from sheet_resize_preview import preview_sheet_resize
                result=preview_sheet_resize(snapshot,preserve);error=None
            except Exception as exc:result=None;error=str(exc)
            self.sheet_preview_events.put((token,result,error))
        threading.Thread(target=worker,daemon=True,name='sheet-dimension-preview').start()

    def _poll_sheet_preview(self):
        import hashlib
        try:
            while True:
                token,result,error=self.sheet_preview_events.get_nowait()
                self.sheet_preview_running=False;self._sync_buttons()
                if token!=self.sheet_preview_token:continue
                if result is not None:
                    try:
                        if hashlib.sha256(Path(result['source']).read_bytes()).hexdigest()!=result['source_sha256']:
                            error='图纸已变化，请重新预览';result=None
                    except OSError as exc:error=str(exc);result=None
                if error:
                    self.last_sheet_resize_preview=None
                    if hasattr(self,'sheet_diff_button'):self.sheet_diff_button.configure(state='disabled')
                    self.sheet_preview_status.set('无法预览：'+error)
                    self.journal.record('sheet_dimension_preview_failed',error=error)
                elif result is not None:
                    self.last_sheet_resize_preview=result
                    if hasattr(self,'sheet_diff_button'):self.sheet_diff_button.configure(state='normal')
                    self.sheet_preview_status.set(result['description'])
                    self.journal.record('sheet_dimension_preview',**result)
                # Keep the whole preview visible in the scrollable parameter
                # form instead of leaving the explanation behind fixed controls.
                self.root.update_idletasks()
                bottom=self.sheet_frame.winfo_y()+self.sheet_preview_label.winfo_y()+self.sheet_preview_label.winfo_height()+8
                if bottom>self.canvas.canvasy(0)+self.canvas.winfo_height():
                    self.canvas.yview_moveto(max(0,(bottom-self.canvas.winfo_height())/max(1,self.form.winfo_height())))
                elif self.sheet_frame.winfo_y()+self.sheet_preview_label.winfo_y()<self.canvas.canvasy(0):
                    self.canvas.yview_moveto((self.sheet_frame.winfo_y()+self.sheet_preview_label.winfo_y())/max(1,self.form.winfo_height()))
        except queue.Empty:pass

    def show_sheet_resize_diff(self):
        """UX 2：并列展示原值 / 目标值 / 联动规则对比表，并显示绑定的源图与参数哈希。"""
        preview=getattr(self,'last_sheet_resize_preview',None)
        if not isinstance(preview,dict):return
        win=self.tk.Toplevel(self.root);win.title('参数改动并列预览');win.geometry('820x420');win.configure(bg=WHITE)
        self.label(win,'钣金改型参数对比（原值 vs 目标值 vs 联动规则）',size=15,bold=True).pack(anchor='w',padx=20,pady=(16,6))
        meta=(f"来源图纸 SHA256：{preview.get('source_sha256','')[:16]}…   |   "
              f"预览参数摘要：{preview.get('preview_digest','')[:16]}…   |   轮廓 #{preview.get('profile')}")
        self.label(win,meta,size=9,color=MUTED).pack(anchor='w',padx=20,pady=(0,10))
        tree=self.ttk.Treeview(win,columns=('item','orig','target','rule'),show='headings',height=6)
        for col,title,w in (('item','核对项',150),('orig','原值',180),('target','目标值',180),('rule','联动规则',270)):
            tree.heading(col,text=title,anchor='w');tree.column(col,width=w,anchor='w',stretch=(col=='rule'))
        for row in preview.get('diff_rows') or []:
            tree.insert('','end',values=(row.get('item',''),row.get('original',''),row.get('target',''),row.get('rule','')))
        tree.pack(fill='both',expand=True,padx=20,pady=(0,12))
        self.label(win,'确认执行后将严格校验来源图纸 SHA256 与本次确认参数摘要，板厚绝不随平面比例改变。',size=9,color=MUTED).pack(anchor='w',padx=20,pady=(0,16))

    def native_review(self):
        from ql5050px.repair_panel import RepairPanel
        win=self.tk.Toplevel(self.root);win.title('尺寸试改预检');win.geometry('960x620')
        panel=RepairPanel(win,ROOT);panel.frame.pack(fill='both',expand=True);self.tool_panels.append(panel)
        win.protocol('WM_DELETE_WINDOW',lambda:win.destroy() if not panel.busy else panel.status.set('请等待当前预检结束。'))

    def open_parametric_modeling(self):
        from parametric_modeling_ui import open_parametric_modeling
        return open_parametric_modeling(
            self.root,
            self.add_message,
            on_plate_variant=self.open_plate_variant,
            on_tube_variant=self.open_tube_variant,
            on_roller_turned_variant=self.open_roller_turned_variant,
            on_assembly_binder=self.open_assembly_mapping_binder,
        )

    def open_assembly_mapping_binder(self, assembly="", *, sw_exe=None):
        from ui.assembly_mapping_binder import AssemblyMappingBinderWindow
        previous=getattr(self,'assembly_binder_window',None)
        if previous is not None and not previous.closed and (not assembly or previous.assembly_path.get() == assembly):
            if sw_exe:
                previous.sw_exe.set(sw_exe)
            previous.window.deiconify();previous.window.lift()
            return previous
        self.assembly_binder_window=AssemblyMappingBinderWindow(self.root,
            sw_exe=sw_exe or self.values['sw_exe'].get(), assembly=assembly)
        return self.assembly_binder_window

    def open_sheet_frame_review(self,source='',cutting='',profile=1):
        from ui.sheet_direction_review import SheetFrameReviewWindow
        win=SheetFrameReviewWindow(self.root,source=str(source or ''),profile=str(profile or 1))
        if cutting:
            win.cutting.set(str(cutting))
        return win

    def open_existing_part_resize(self):
        from ui.existing_part_resize import open_existing_part_resize
        previous=getattr(self,'existing_part_resize_window',None)
        if previous is not None and previous.winfo_exists():
            previous.deiconify()
            previous.lift()
            return previous
        self.existing_part_resize_window=open_existing_part_resize(
            self.root,self.values['sw_exe'].get(),self.journal)
        return self.existing_part_resize_window

    def open_tube_variant(self,cad_spec=None,source_label=''):
        from ui.tube_variant import TubeVariantWindow
        previous=getattr(self,'tube_variant_window',None)
        if previous is not None and not previous.closed:
            previous.window.deiconify();previous.window.lift()
            if cad_spec is not None:
                previous.load_cad_spec(cad_spec,source_label=source_label)
            return previous
        self.tube_variant_window=TubeVariantWindow(self.root,self._queue_tube_variant,sw_exe=self.values['sw_exe'].get())
        if cad_spec is not None:
            self.tube_variant_window.load_cad_spec(cad_spec,source_label=source_label)
        return self.tube_variant_window

    def handoff_tube_to_parametric(self,source='',variant=0,plan_spec=None):
        from tkinter import messagebox
        from ui.tube_variant import cad_tube_to_parametric_spec,discover_cad_tube_parametric_spec
        try:
            if isinstance(plan_spec,dict):
                spec=cad_tube_to_parametric_spec(plan_spec)
                label=f"{Path(source).name if source else '方管计划'} ({plan_spec.get('label','候选')})"
            else:
                spec,part_label=discover_cad_tube_parametric_spec(source,variant=variant)
                label=f"{Path(source).name} ({part_label})"
            return self.open_tube_variant(cad_spec=spec,source_label=label)
        except Exception as exc:
            messagebox.showerror('无法转入方管参数化',str(exc),parent=self.root)
            return None

    def _queue_tube_variant(self,job):
        if self.state['busy']:
            self.status.set('当前任务仍在运行，请结束后再加入方管任务。');return False
        from project_workbench import build_command
        build_command(job)
        if not self.state['jobs']:
            for item in self.table.get_children():self.table.delete(item)
            self.row_ids=[]
        self.state['jobs'].append(job)
        self.row_ids.append(self.table.insert('','end',values=('方管参数化',job.get('name','方管'),'待运行')))
        self.empty.place_forget();self.queue_count.set(f"{len(self.state['jobs'])} 项待运行")
        self.journal.record('job_queued',job=job);self._sync_buttons()
        self.add_message('方管任务已加入队列','在任务队列开始运行；模型和绑定记录保存在：'+job['output'])
        return True

    def open_roller_turned_variant(self,source='',part_kind='roller',variant=0):
        from ui.roller_turned_variant import RollerTurnedVariantWindow
        previous=getattr(self,'roller_turned_window',None)
        if previous is not None and not previous.closed:
            previous.window.deiconify();previous.window.lift()
            if source:
                previous.load_cad_source(source,part_kind=part_kind,variant_index=variant)
            return previous
        self.roller_turned_window=RollerTurnedVariantWindow(self.root,self._queue_roller_turned_variant,sw_exe=self.values['sw_exe'].get())
        if source:
            self.roller_turned_window.load_cad_source(source,part_kind=part_kind,variant_index=variant)
        return self.roller_turned_window

    def handoff_roller_turned_to_parametric(self,source='',part_kind='roller',variant=0):
        from tkinter import messagebox
        try:
            return self.open_roller_turned_variant(source=source,part_kind=part_kind,variant=variant)
        except Exception as exc:
            messagebox.showerror('无法转入滚筒/车件改型',str(exc),parent=self.root)
            return None

    def _queue_roller_turned_variant(self,job):
        if self.state['busy']:
            self.status.set('当前任务仍在运行，请结束后再加入改型任务。');return False
        from project_workbench import build_command
        build_command(job)
        if not self.state['jobs']:
            for item in self.table.get_children():self.table.delete(item)
            self.row_ids=[]
        self.state['jobs'].append(job)
        self.row_ids.append(self.table.insert('','end',values=('滚筒/车件改长',job.get('name','改型'),'待运行')))
        self.empty.place_forget();self.queue_count.set(f"{len(self.state['jobs'])} 项待运行")
        self.journal.record('job_queued',job=job);self._sync_buttons()
        self.add_message('滚筒/车件改型任务已加入队列','在任务队列开始运行；模型、接口核对说明与回执保存在：'+job['output'])
        return True

    def open_line_role_review(self,source=None,profile=None):
        from ui.line_roles import LineRoleWindow
        return LineRoleWindow(self.root,self._apply_line_role_review,
            source=source if source is not None else self.values['source'].get(),
            profile=profile if profile is not None else self.values['profile'].get(),on_overview=self.open_dxf_overview)

    def _apply_line_role_review(self,data):
        if self.state['busy']:return False
        self.switch_mode('sheet');self.values['source'].set(data['source']);self.values['profile'].set(str(data['profile']))
        self.values['line_role_review'].set(data['path'])
        self.flat_only.set(not any(line['role'] in {'bend','reverse_bend'} for line in data['record']['lines']))
        self.confirmed.set(False)
        if not self.settings_open:self.toggle_settings()
        self.add_message('逐线用途审核已绑定','外轮廓 #'+str(data['profile'])+'；请继续核对板厚、折弯参数和方向，再确认当前任务。审核记录：'+data['path'])
        return True

    def open_plate_variant(self):
        from plate_variant_ui import PlateVariantWindow
        previous=getattr(self,'plate_variant_window',None)
        if previous is not None and not previous.closed:
            previous.window.deiconify();previous.window.lift();return previous
        self.plate_variant_window=PlateVariantWindow(self.root,self._queue_plate_variant,{key:self.values[key].get() for key in ('source','thickness','sw_exe')},on_line_review=self.open_line_role_review)
        return self.plate_variant_window

    def _queue_plate_variant(self,job):
        if self.state['busy']:
            self.status.set('当前任务仍在运行，请结束后再加入改型任务。');return False
        from project_workbench import build_command
        build_command(job)
        if not self.state['jobs']:
            for item in self.table.get_children():self.table.delete(item)
            self.row_ids=[]
        self.state['jobs'].append(job)
        self.row_ids.append(self.table.insert('','end',values=('平板长宽改型',Path(job['source']).name,'待运行')))
        self.empty.place_forget();self.queue_count.set(f"{len(self.state['jobs'])} 项待运行")
        self.journal.record('job_queued',job=job);self._sync_buttons()
        self.add_message('平板改型已加入队列','核对后的参数已绑定图纸；在任务队列开始运行。结果目录：'+job['output'])
        return True

    def open_drawing(self):
        from drawing_setup import open_drawing_setup
        open_drawing_setup(self.root,ROOT,self.add_message,context={
            'assembly':self.values['source'].get(),'sw_exe':self.values['sw_exe'].get()})

    def open_order_preflight(self):
        from ui.order_preflight import open_order_preflight
        previous = getattr(self, 'order_preflight_window', None)
        if previous is not None and previous.winfo_exists():
            previous.lift()
            return previous
        self.order_preflight_window = open_order_preflight(
            self.root, self.open_dxf_overview, self.journal,
            open_master=self.open_assembly_mapping_binder, sw_exe=self.values['sw_exe'].get())
        return self.order_preflight_window

    def open_resize_workbench(self):
        from ui.resize_workbench import open_resize_workbench
        previous = getattr(self, 'resize_workbench_window', None)
        if previous is not None and previous.winfo_exists():
            previous.lift()
            return previous
        self.resize_workbench_window = open_resize_workbench(self.root, journal=self.journal)
        return self.resize_workbench_window

    def open_sheet_batch_review(self):
        if self.state['busy']:return
        from tkinter import filedialog
        source=filedialog.askopenfilename(parent=self.root,title='选择已转换的钣金 DXF 工作副本',filetypes=[('DXF 图纸','*.dxf')])
        if not source:return
        win=self.tk.Toplevel(self.root);win.title('钣金批量预检');win.geometry('1120x720');win.configure(bg=WHITE)
        split=self.tk.Frame(win,bg=WHITE);split.pack(fill='both',expand=True,padx=16,pady=(12,6))
        left_pane=self.tk.Frame(split,bg=WHITE);left_pane.pack(side='left',fill='both',expand=True)
        cols=('no','label','kind','size','qty','thickness','pending')
        checklist=self.ttk.Treeview(left_pane,columns=cols,show='headings',height=9,selectmode='browse')
        for k,h,w in (
            ('no','编号',52),('label','候选件',95),('kind','判定类型',85),
            ('size','外形(mm)',95),('qty','数量及来源',110),('thickness','板厚及来源',135),('pending','待确认项',150)
        ):
            checklist.heading(k,text=h,anchor='w');checklist.column(k,width=w,anchor='w',stretch=(k in {'thickness','pending'}))
        checklist.pack(side='left',fill='both',expand=True)
        chk_scroll=self.ttk.Scrollbar(left_pane,orient='vertical',command=checklist.yview);chk_scroll.pack(side='right',fill='y')
        checklist.configure(yscrollcommand=chk_scroll.set)
        preview_canvas=self.tk.Canvas(split,width=380,bg=CANVAS_BG,highlightbackground=LINE,highlightthickness=1)
        preview_canvas.pack(side='right',fill='both',expand=False,padx=(12,0))
        # 保持 win 的直接子控件 tk.Text，兼容现有预检摘要与只读契约测试
        widget=self.tk.Text(win,height=9,wrap='word',padx=16,pady=10);widget.pack(fill='x',padx=16,pady=(0,6))
        widget.insert('end','正在检查候选轮廓…');widget.configure(state='disabled')
        results=queue.Queue()
        view_state={'report':None,'selected_profile':None,'transform':None,'item_by_profile':{}}
        def _draw_linked_canvas():
            preview_canvas.delete('all')
            rep=view_state['report']
            if not rep or not rep.get('candidates'):
                preview_canvas.create_text(16,16,anchor='nw',text='未识别到可预览的闭合轮廓。',fill=INK3);return
            cands=rep['candidates']
            all_pts=[pt for c in cands for pt in (c.get('contour_points') or [])]
            if not all_pts:
                for c in cands:
                    b=c.get('bounds_mm')
                    if b and len(b)==4:all_pts.extend([(b[0],b[1]),(b[2],b[3])])
            if not all_pts:return
            x0=min(p[0] for p in all_pts);x1=max(p[0] for p in all_pts)
            y0=min(p[1] for p in all_pts);y1=max(p[1] for p in all_pts)
            cw=max(preview_canvas.winfo_width(),360);ch=max(preview_canvas.winfo_height(),260)
            scale=min(max(cw-36,1)/max(x1-x0,1e-6),max(ch-36,1)/max(y1-y0,1e-6))
            view_state['transform']=(x0,y0,scale,ch)
            def to_px(wx,wy):return (18+(wx-x0)*scale,ch-18-(wy-y0)*scale)
            sel_prof=view_state['selected_profile']
            for c in cands:
                prof=c.get('profile')
                is_sel=(prof==sel_prof)
                is_frame=bool(c.get('text_frame'))
                pts=c.get('contour_points') or []
                if len(pts)>=2:
                    flat_coords=[coord for wx,wy in pts for coord in to_px(wx,wy)]
                    preview_canvas.create_line(
                        *flat_coords,
                        fill=ACCENT if is_sel else (INK3 if is_frame else CANVAS_LINE),
                        width=3 if is_sel else 1,
                        dash=(3,3) if is_frame and not is_sel else (),
                    )
                for seg in c.get('bend_segments') or []:
                    sx1,sy1=to_px(*seg[0]);sx2,sy2=to_px(*seg[1])
                    preview_canvas.create_line(sx1,sy1,sx2,sy2,fill=WARN if is_sel else ACCENT,width=2 if is_sel else 1,dash=(5,3))
                b=c.get('bounds_mm')
                if b and len(b)==4:
                    lx,ly=to_px(b[0],b[3])
                    preview_canvas.create_text(lx+2,ly-8,anchor='sw',text=str(c.get('part_no') or f'#{prof}'),
                        fill=ACCENT if is_sel else INK2,font=(self.family,8,'bold' if is_sel else 'normal'))
                if is_sel:
                    for txt in c.get('nearby_texts') or []:
                        tx,ty=to_px(txt['x'],txt['y'])
                        preview_canvas.create_oval(tx-4,ty-4,tx+4,ty+4,outline=WARN,width=2)
                        preview_canvas.create_text(tx+6,ty,anchor='w',text=str(txt.get('text',''))[:18],fill=WARN,font=(self.family,8,'bold'))
        def _on_tree_select(_event=None):
            sel=checklist.selection()
            if not sel or not view_state['report']:return
            chosen_item=sel[0]
            for prof,iid in view_state['item_by_profile'].items():
                if iid==chosen_item:
                    view_state['selected_profile']=prof;break
            _draw_linked_canvas()
        def _on_canvas_click(event):
            rep=view_state['report'];tr=view_state['transform']
            if not rep or not tr:return
            x0,y0,scale,ch=tr
            wx=x0+(event.x-18)/max(scale,1e-9)
            wy=y0+(ch-18-event.y)/max(scale,1e-9)
            best_prof=None;best_area=float('inf')
            for c in rep.get('candidates') or []:
                b=c.get('bounds_mm')
                if b and len(b)==4 and (b[0]-3)<=wx<=(b[2]+3) and (b[1]-3)<=wy<=(b[3]+3):
                    area=max((b[2]-b[0])*(b[3]-b[1]),1.0)
                    if area<best_area:best_area=area;best_prof=c.get('profile')
            if best_prof is not None and best_prof in view_state['item_by_profile']:
                iid=view_state['item_by_profile'][best_prof]
                checklist.selection_set(iid);checklist.see(iid);view_state['selected_profile']=best_prof
                _draw_linked_canvas()
        checklist.bind('<<TreeviewSelect>>',_on_tree_select)
        preview_canvas.bind('<Button-1>',_on_canvas_click)
        preview_canvas.bind('<Configure>',lambda _e:_draw_linked_canvas())
        def inspect():
            try:
                from sheet_batch_review import inspect_sheet_batch,format_batch_review
                report=inspect_sheet_batch(source);self.journal.record('sheet_batch_review',source=source,sha256=report['source_sha256'],candidates=len(report['candidates']))
                results.put(('ok',report,format_batch_review(report)))
            except Exception as exc:
                self.journal.exception('sheet_batch_review_failed',exc,source=source);results.put(('error',None,'批量预检失败：'+str(exc)))
        def poll_result():
            if not win.winfo_exists():return
            try:status,report,body=results.get_nowait()
            except queue.Empty:win.after(150,poll_result);return
            widget.configure(state='normal');widget.delete('1.0','end');widget.insert('end',body);widget.configure(state='disabled')
            if status=='ok' and report:
                view_state['report']=report
                for c in report.get('candidates') or []:
                    prof=c['profile']
                    kind_str='文字框(排除)' if c['text_frame'] else ('折弯钣金' if c['candidate_bend_count'] else '平板件')
                    qty_str=f"{c['quantity']} ({c['quantity_source'] or '默认1'})"
                    thk_str=(f"t={c['thickness_mm']:g} ({c['thickness_source'] or '图面'})" if c['thickness_mm'] is not None else '待填默认板厚')
                    if c.get('thickness_conflict'):thk_str='冲突:'+(' / '.join(c.get('thickness_sources') or []))
                    pend_str='；'.join(c.get('pending_items') or []) or '已齐备（待人工确认）'
                    iid=checklist.insert('','end',values=(c.get('part_no') or f'#{prof}',c['label'],kind_str,c['size_hint'],qty_str,thk_str,pend_str))
                    view_state['item_by_profile'][prof]=iid
                first_real=next((c['profile'] for c in report.get('candidates',[]) if not c.get('text_frame')),None)
                if first_real in view_state['item_by_profile']:
                    checklist.selection_set(view_state['item_by_profile'][first_real])
                    view_state['selected_profile']=first_real
                _draw_linked_canvas()
            if status=='ok' and report and not report['production_approved']:
                # 预检只是只读检查；给出「开始导出」入口，让用户确认后再走串行生成。
                bar=self.tk.Frame(win,bg=WHITE);bar.pack(fill='x',padx=16,pady=8)
                self.label(bar,'点选左侧清单或右侧轮廓可双向联动核对文字来源；预检未放行生产。',color=MUTED).pack(side='left')
                self.button(bar,'开始导出…',lambda:self.start_sheet_batch_export(source,win)).pack(side='right')
                self.button(bar,'逐件线用途核对…',lambda:self.open_batch_line_review(source,win)).pack(side='right',padx=8)
        threading.Thread(target=inspect,daemon=True).start();win.after(150,poll_result)

    def open_batch_line_review(self,source,parent=None,*,on_applied=None):
        from ui.batch_line_roles import BatchLineRoleWindow
        binding=self.batch_line_review_binding
        entries=binding['entries'] if binding and binding['source']==str(Path(source).resolve()) else []
        def apply(data):
            if self.state['busy'] and on_applied is None:return False
            self.batch_line_review_binding=data;self.confirmed.set(False)
            self.journal.record('batch_line_reviews_bound',**data)
            self.add_message('批量逐件审核已绑定',Path(source).name+f" · {len(data['entries'])} 件；仍需选择导出件并核对工艺。")
            if on_applied is not None:on_applied()
            return True
        return BatchLineRoleWindow(parent or self.root,source,apply,entries)

    def choose_generation_files(self):
        from tkinter import filedialog
        if self.state['busy']:
            return
        paths=filedialog.askopenfilenames(parent=self.root,title='选择图纸或 SolidWorks 模型',
            filetypes=[('图纸和模型','*.dxf *.dwg *.sldprt *.sldasm'),('所有文件','*.*')])
        if paths:self.accept_generation_files(paths)

    def accept_generation_files(self, files):
        from tkinter import filedialog,messagebox
        from ui.direct_generation import generation_inputs,installed_solidworks
        if self.state['busy']:
            self.status.set('正在处理当前文件，请稍候再添加')
            return
        try:
            kind,paths=generation_inputs(files)
        except (OSError,ValueError) as error:
            messagebox.showerror('无法打开文件',str(error),parent=self.root)
            return
        exe=self.values['sw_exe'].get().strip()
        if not exe or not Path(exe).is_file() or Path(exe).name.casefold()!='sldworks.exe':
            exe=installed_solidworks() or filedialog.askopenfilename(parent=self.root,title='首次使用，选择 SLDWORKS.exe',
                                                                      filetypes=[('SolidWorks','SLDWORKS.exe')])
            if not exe:return
            self.values['sw_exe'].set(exe)
        if kind=='drawing':
            from drawing_setup import open_drawing_setup
            try:
                open_drawing_setup(self.root,ROOT,self.add_message,context={
                    'assembly':str(paths[0]),'model_paths':[str(path) for path in paths],
                    'sw_exe':exe,'quick':True})
            except (OSError,ValueError) as error:
                messagebox.showerror('无法准备出图',str(error),parent=self.root)
            return
        self._prepare_direct_sheets(paths,exe)

    def _read_sheet_batch(self, source, binding):
        import hashlib
        from cad_analyzer import analyze_cad_file
        from batch_line_reviews import load_batch_line_reviews
        from batch_export import discover_sheet_parts

        checksum=hashlib.sha256(Path(source).read_bytes()).hexdigest()
        analysis=analyze_cad_file(source)
        entries=binding['entries'] if binding and binding['source']==str(Path(source).resolve()) else []
        jobs=discover_sheet_parts(analysis,line_role_reviews=load_batch_line_reviews(analysis,entries))
        return checksum,entries,jobs

    def _prepare_direct_sheets(self, paths, executable, parent=None):
        from tkinter import messagebox
        if self.state['busy']:return
        binding=self.batch_line_review_binding
        event=queue.Queue()
        self.state['busy']=True
        self.status.set(f'正在识别 {len(paths)} 份图纸')
        self._sync_buttons()

        def read():
            rows=[]
            for path in paths:
                try:
                    rows.append((str(path),self._read_sheet_batch(str(path),binding),None))
                except Exception as error:
                    rows.append((str(path),None,error))
            event.put(rows)

        def finish():
            try:
                rows=event.get_nowait()
            except queue.Empty:
                self.root.after(100,finish)
                return
            jobs=[]
            try:
                for source,prepared,error in rows:
                    if error is not None:
                        self.journal.exception('sheet_batch_export_analyze_failed',error,source=source)
                        messagebox.showerror('无法识别 '+Path(source).name,str(error),parent=self.root)
                        continue
                    job=self._confirm_sheet_batch(source,executable,prepared,parent_win=parent,direct=True)
                    if job:jobs.append(job)
            finally:
                self.state['busy']=False
                self._sync_buttons()
                self.status.set('就绪')
            if jobs:
                if parent is not None and parent.winfo_exists():parent.destroy()
                self.start(jobs)

        threading.Thread(target=read,daemon=True).start()
        self.root.after(100,finish)

    def _confirm_sheet_batch(self,source,sw_exe,prepared,*,parent_win=None,direct=False):
        import hashlib
        import uuid
        from tkinter import messagebox
        from project_workbench import confirm_job
        from export_dialog import ask_export_all_options,list_part_rows

        parent=parent_win or self.root
        initial_dir=(str(Path.home()/'Desktop'/'text'/'图纸转模型'/
                         f'{Path(source).stem}-{uuid.uuid4().hex[:8]}') if direct else str(Path(source).parent))
        review_applied=False

        def review_lines(dialog):
            def applied():
                nonlocal review_applied
                review_applied=True
                reviewer.window.after_idle(reviewer.close)

            try:
                reviewer=self.open_batch_line_review(source,dialog,on_applied=applied)
                reviewer.window.transient(dialog)
                reviewer.window.grab_set()
                dialog.wait_window(reviewer.window)
                return review_applied
            except (OSError, ValueError) as error:
                messagebox.showerror('无法打开线条核对',str(error),parent=dialog)
                return False
            finally:
                if dialog.winfo_exists():dialog.grab_set()

        while True:
            source_sha,entries,jobs=prepared
            real=[job for job in jobs if not job.text_frame]
            if not real:
                messagebox.showinfo('没有零件','这张图里没有可导出的钣金零件（候选均为疑似文字框）。',parent=parent)
                return
            review_applied=False
            options=ask_export_all_options(
                parent,
                part_count=len(real),
                bent_count=sum(1 for j in real if j.bend_indices),
                labeled_count=sum(1 for j in real if j.thickness_mm is not None),
                initial_dir=initial_dir,
                thickness='' if direct else self.values['thickness'].get().strip(),
                radius='1' if direct else self.values['radius'].get().strip(),
                angle='90' if direct else self.values['angle'].get().strip(),
                parts=list_part_rows(real),
                quick=direct,
                on_review=review_lines if direct else None,
            )
            if not review_applied:break
            try:
                prepared=self._read_sheet_batch(source,self.batch_line_review_binding)
            except (OSError, ValueError) as error:
                self.journal.exception('sheet_batch_export_analyze_failed',error,source=source)
                messagebox.showerror('无法更新零件清单',str(error),parent=parent)
                return
        if options is None:
            return
        if options.select_hidden:
            messagebox.showerror('清单待核对','请分批核对未显示的零件，不能自动导出隐藏项。',parent=parent_win or self.root);return
        if not options.selected_labels:
            messagebox.showinfo('未选择零件','没有勾选零件，本次不创建导出任务。',parent=parent_win or self.root);return
        try:
            if hashlib.sha256(Path(source).read_bytes()).hexdigest()!=source_sha:raise ValueError('图纸在选择期间发生变化，请重新预检')
            from batch_export import selected_sheet_jobs
            from batch_export import batch_process_plan,require_batch_process_ready
            selected=selected_sheet_jobs(jobs,options.selected_labels)
            selected_profiles={job.profile_index+1 for job in selected}
            selected_entries=[entry for entry in entries if entry['profile'] in selected_profiles]
            process_plan=batch_process_plan(selected,options.thickness_mm,options.radius_mm,options.angle_degrees)
            require_batch_process_ready(process_plan)
            table_hashes={row['factory_selection']['table_file_sha256'] for row in process_plan if row['factory_selection']}
            if len(table_hashes)>1:raise ValueError('扣除表在预检期间变化，请重新检查')
            job=confirm_job({
                'kind':'sheet','action':'batch','name':Path(source).name,
                'source':source,'sw_exe':sw_exe,
                'output_dir':str(options.output_dir),
                'thickness':options.thickness_mm,
                'radius':options.radius_mm,
                'angle':options.angle_degrees,
                'selected_labels':list(options.selected_labels),
                'factory_bend_table_sha256':next(iter(table_hashes),None),
                **({'sheet_delivery':True} if options.sheet_delivery else {}),
                **({'batch_line_reviews':selected_entries} if selected_entries else {}),
            })
            if job['source_sha256']!=source_sha:raise ValueError('图纸在确认期间发生变化，请重新预检')
            self.journal.record('sheet_batch_process_preview',parts=process_plan)
            return job
        except Exception as exc:
            self.journal.exception('sheet_batch_export_confirm_failed',exc)
            messagebox.showerror('参数错误',str(exc),parent=parent_win or self.root)
            return

    def start_sheet_batch_export(self, source, parent_win=None):
        from tkinter import messagebox

        sw_exe=self.values['sw_exe'].get().strip()
        if not sw_exe:
            messagebox.showwarning('缺少 SolidWorks','请先选择 SLDWORKS.exe。',parent=parent_win or self.root)
            return
        if parent_win is not None:
            self._prepare_direct_sheets((Path(source),),sw_exe,parent_win)
            return
        try:
            prepared=self._read_sheet_batch(source,self.batch_line_review_binding)
        except Exception as error:
            self.journal.exception('sheet_batch_export_analyze_failed',error,source=source)
            messagebox.showerror('识别失败',str(error),parent=self.root)
            return
        job=self._confirm_sheet_batch(source,sw_exe,prepared)
        if job is None:return
        if not self.state['jobs']:
            for item in self.table.get_children():self.table.delete(item)
            self.row_ids=[]
        self.state['jobs'].append(job)
        item=self.table.insert('','end',values=(MODES['sheet'][0],Path(source).name+'（批量）','待运行'))
        self.row_ids.append(item)
        self.queue_count.set(f"{len(self.state['jobs'])} 项待运行");self.status.set('就绪');self._sync_buttons()
        self.journal.record('sheet_batch_export_queued',source=source,output_dir=str(job['output_dir']))
        self.add_message('已存入批处理','钣金生成 · '+Path(source).name
                         + ('\n逐件生成后导出下料 DXF、折弯参考和尺寸说明。' if job.get('sheet_delivery') else ''))

    def start_dxf_review(self):
        if self.state['busy']:return
        from tkinter import filedialog
        path=filedialog.askopenfilename(parent=self.root,title='选择要检查的 DXF 图纸',filetypes=[('DXF 图纸','*.dxf')])
        if not path:return
        self.switch_mode('sheet');self.action.set('识别图纸');self.values['source'].set(path)
        self.journal.record('input_selected',field='source',path=path,kind='sheet')
        self.open_dxf_overview(path)

    def open_dxf_overview(self,path=None):
        from tkinter import filedialog
        if path is None:
            path=filedialog.askopenfilename(parent=self.root,title='选择需要查看的 DXF 图纸',
                                            filetypes=[('DXF 图纸','*.dxf')])
        if not path:return
        win=self.tk.Toplevel(self.root);win.title('DXF 图纸概览');win.geometry('850x620')
        top=self.tk.Frame(win,bg=WHITE);top.pack(fill='x',padx=18,pady=12)
        self.label(top,'只读检查 · 未执行建模',color=MUTED).pack(side='left')
        text=self.tk.Text(win,wrap='word',padx=16,pady=12,relief='flat')
        text.pack(fill='both',expand=True);text.insert('end','正在读取…');text.configure(state='disabled')
        results=queue.Queue()
        def inspect():
            try:
                from dxf_overview import inspect_dxf,format_overview,preview_geometry
                result=inspect_dxf(path)
                try:preview=preview_geometry(path,result['sha256']);preview_error=None
                except Exception as exc:preview=None;preview_error=str(exc)
                self.journal.record('dxf_overview_completed',source=path,source_sha256=result['sha256'],
                                    mismatch_count=result['dimension_mismatch_count'])
                results.put(('ok',(format_overview(result),preview,preview_error)))
            except Exception as exc:
                self.journal.exception('dxf_overview_failed',exc,source=path)
                results.put(('error',str(exc)))
        def poll_result():
            if not win.winfo_exists():return
            try:status,body=results.get_nowait()
            except queue.Empty:
                win.after(150,poll_result);return
            text.configure(state='normal');text.delete('1.0','end')
            if status=='ok':
                body,preview,preview_error=body
                if preview is not None:
                    self.button(top,'查看图形',lambda:self.show_dxf_preview(preview)).pack(side='right')
                elif preview_error:body+='\n图形预览不可用：'+preview_error
            text.insert('end',body if status=='ok' else '图纸概览失败：'+body)
            text.configure(state='disabled')
        threading.Thread(target=inspect,daemon=True).start()
        win.after(150,poll_result)

    def show_dxf_preview(self,preview):
        tk=self.tk
        win=tk.Toplevel(self.root);win.title('DXF 图形预览');win.geometry('1040x680');win.configure(bg=WHITE)
        self.label(win,'仅供查看：线条近似显示，文字、标注、块及部分实体可能未显示；不能用于尺寸或制造判断。',
                   color=MUTED,wraplength=980,justify='left').pack(anchor='w',padx=14,pady=10)
        body=tk.Frame(win,bg=WHITE);body.pack(fill='both',expand=True,padx=14,pady=(0,14))
        panel=tk.Frame(body,bg=WHITE,width=210);panel.pack(side='left',fill='y');panel.pack_propagate(False)
        self.label(panel,'显示图层',bold=True).pack(anchor='w',pady=(0,8))
        listing=tk.Listbox(panel,selectmode='extended',exportselection=False)
        listing.pack(fill='both',expand=True)
        names=sorted({row['layer'] for row in preview['paths']})
        for name in names:listing.insert('end',name)
        listing.selection_set(0,'end')
        canvas=tk.Canvas(body,bg=CANVAS_BG,highlightbackground=LINE,highlightthickness=1)
        canvas.pack(side='right',fill='both',expand=True,padx=(12,0))
        def draw():
            canvas.delete('all')
            selected={names[i] for i in listing.curselection()}
            paths=[row['points'] for row in preview['paths'] if row['layer'] in selected]
            if not paths:
                canvas.create_text(20,20,anchor='nw',text='所选图层没有可预览的线条。');return
            points=[p for row in paths for p in row]
            x0=min(p[0] for p in points);x1=max(p[0] for p in points)
            y0=min(p[1] for p in points);y1=max(p[1] for p in points)
            width=max(canvas.winfo_width(),2);height=max(canvas.winfo_height(),2)
            scale=min(max(width-40,1)/max(x1-x0,1e-9),max(height-40,1)/max(y1-y0,1e-9))
            for row in paths:
                coords=[]
                for x,y in row:coords.extend((20+(x-x0)*scale,height-20-(y-y0)*scale))
                canvas.create_line(*coords,fill=CANVAS_LINE)
        def show_all():listing.selection_set(0,'end');draw()
        self.button(panel,'显示所选图层',draw).pack(fill='x',pady=(10,4))
        self.button(panel,'显示全部',show_all).pack(fill='x')
        if preview['truncated']:
            self.label(panel,'图形过多，仅显示部分线条。',color=MUTED,wraplength=190).pack(anchor='w',pady=10)
        canvas.bind('<Configure>',lambda event:draw())

    def open_delivery(self):
        from delivery_panel import open_delivery
        open_delivery(self.root)

    def open_chat_history(self):
        from tkinter import messagebox
        if self.workspace_store is None:return
        try:rows=self.workspace_store.conversations()
        except Exception:messagebox.showerror('历史对话','历史数据库暂不可读，记录已保留。',parent=self.root);return
        win=self.tk.Toplevel(self.root);win.title('历史对话');win.geometry('650x420')
        listing=self.tk.Listbox(win,font=(self.family,11));listing.pack(fill='both',expand=True,padx=16,pady=16)
        for row in rows:listing.insert('end',row['saved_at']+'  '+row['title'])
        def restore():
            if self.state['busy'] or self.ai_busy:messagebox.showinfo('任务进行中','请等待当前任务结束后切换对话。',parent=win);return
            chosen=listing.curselection()
            if not chosen:return
            store=self.workspace_store
            try:
                if not self._save_workspace():return
                store.archive()
            except Exception:messagebox.showerror('切换失败','无法归档当前对话，记录已保留。',parent=win);return
            self.restore_workspace(store,rows[chosen[0]]['id']);self._save_workspace();win.destroy()
        self.button(win,'打开所选对话',restore,primary=True).pack(pady=(0,16))

    def _save_workspace(self):
        if self.workspace_store is None:return
        try:
            self.workspace_store.save({'messages':self.saved_messages,
                'values':{k:v.get() for k,v in self.values.items()},
                'history':self.ai_session.history if self.ai_session else self.restored_history,
                'draft':'' if self.placeholder_visible else self.composer.get('1.0','end').strip()})
            return True
        except Exception as exc:
            self.journal.record('workspace_save_failed',error_type=type(exc).__name__);self.status.set('记录暂未保存，请保留当前窗口并检查日志');return False

    def restore_workspace(self,store,session_id=None):
        self.sheet_delivery.set(False)
        self.part_delivery.set(False)
        self.workspace_store=None
        self.flat_only.set(False)
        try:
            state=store.load(session_id)
            for card in self.chat_cards:card.destroy()
            self.chat_cards=[];self.saved_messages=[];self.last_request=None
            saved_sw=self.values['sw_exe'].get().strip()
            for key,value in state.get('values',{}).items():
                if key in self.values and isinstance(value,str):
                    if key=='sw_exe' and not value.strip() and saved_sw:
                        continue
                    self.values[key].set(value)
            if not self.values['sw_exe'].get().strip():
                self.ctx.detect_and_load_defaults()
            self._sync_sw_badge()
            self.confirmed.set(False)
            for row in state.get('messages',[]):self.add_message(row['title'],row['body'])
            self.restored_history=state.get('history',[])
            if self.ai_session:self.ai_session.history=list(self.restored_history)
            if state.get('draft'):
                self.composer.delete('1.0','end');self.composer.insert('1.0',state['draft']);self.placeholder_visible=False;self.composer.configure(fg=INK)
            if state:self.status.set('已恢复对话与任务草稿 · 请重新核对参数后执行')
        except Exception as exc:self.status.set('历史记录暂时无法恢复；请查看运行日志');self.journal.record('workspace_restore_failed',error_type=type(exc).__name__)
        self.workspace_store=store

    def close(self):
        from tkinter import messagebox
        page_busy=any(getattr(p,'is_busy',lambda:False)() for p in getattr(self,'pages',{}).values())
        if self.state['busy'] or page_busy or any(panel.busy for panel in self.tool_panels):
            self.stop.set();messagebox.showinfo('等待当前任务结束','已停止后续排队。请等待当前任务结束再关闭，不会强制结束 CAD 进程。',parent=self.root)
        else:
            self._save_workspace()
            self.ctx.save_preferences()
            self._stop_thinking_animation()
            self.ai_cancel.set();self.ai_generation+=1
            self.root.after_cancel(self.poll_id);self.root.destroy()


def run(initial_config=None):
    import tkinter as tk
    from workbench_state import DesktopInstance,WorkspaceStore,source_version
    instance=DesktopInstance()
    if os.name=='nt' and not instance.acquire():return
    apply_theme(initial_theme())
    root=None
    try:
        root=tk.Tk();view=Workbench(root)
        view.restore_workspace(WorkspaceStore())
        if initial_config is not None:
            from ai_assistant import AssistantSession
            view.ai_session=AssistantSession(initial_config);view.ai_session.history=list(view.restored_history)
            view.ai_status.set('Magpie · '+initial_config.model)
        def autosave():
            view._save_workspace();root.after(3000,autosave)
        root.after(3000,autosave)
        last_signal=None
        def focus_request():
            nonlocal last_signal
            try:
                signal=instance.signal.read_text(encoding='ascii') if instance.signal.exists() else None
                if signal!=last_signal and signal is not None:root.deiconify();root.lift();root.focus_force()
                last_signal=signal
            except OSError:pass
            root.after(350,focus_request)
        focus_request();root.mainloop()
    finally:instance.release()
