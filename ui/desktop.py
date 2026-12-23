"""A focused Tk desktop; widgets are created only by Workbench/run."""
from pathlib import Path
import json
import math
import os
import queue
import re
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

WORKSPACE_LABELS = {
    'home': '首页', 'order': '订单预检', 'sheet': '图纸转3D',
    'resize': '模型改型', 'delivery': '出图交付', 'craft': '工艺参数',
}

ROOT=Path(__file__).resolve().parents[1]
# The presentation package also supports direct imports from the project root.
if str(ROOT/'src') not in sys.path:sys.path.insert(0,str(ROOT/'src'))
from desktop_jobs import (MODES, ACTIONS, QL_ACTIONS, STATUS_LABELS, build_desktop_job,
                          read_sheet_batch, confirm_sheet_batch, retryable_sheet_labels, confirm_sheet_retry)

# 视觉语言：统一由 ui.workbench_context.THEME_PALETTES 作为唯一真相来源，消除双份色表漂移。
from ui.workbench_context import THEME_PALETTES as _THEMES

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

from ui.pill_button import PillButton, round_rect_points as _round_rect_points


apply_theme(initial_theme())


from ui.desktop_result_helpers import (
    _describe_hole_check,
    discover_result_entries,
    explain_task_result,
    extract_full_error_detail,
    summarize_row_failure,
)


def _parse_valid_geometry(geom_str, screen_w, screen_h):
    """校验保存的窗口几何字符串 WxH+X+Y 是否在当前屏幕安全范围内。"""
    m = re.match(r'^(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)$', str(geom_str or '').strip())
    if not m:
        return None
    w, h, x, y = int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4))
    if w < 800 or h < 590:
        return None
    if screen_w > 0 and (w > screen_w + 40 or x < -20 or x > screen_w - 200):
        return None
    if screen_h > 0 and (h > screen_h + 40 or y < 0 or y > screen_h - 160):
        return None
    return f'{w}x{h}{x:+d}{y:+d}'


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
        self.report_text='';self.inputs=[];self.nav_buttons={};self._rail_buttons={};self.row_ids=[];self.parameter_entries={}
        self.pages={};self.active_page_key='home'
        from ui.workbench_context import WorkbenchContext
        self.ctx=WorkbenchContext(sw_var=self.values['sw_exe'],navigator=self.switch_page,journal=self.journal,root=ROOT)
        self.ctx.workbench=self
        self.ctx.detect_and_load_defaults()
        def _schedule_history_refresh():
            try:
                if hasattr(self,'root') and self.root.winfo_exists():
                    self.root.after(0,self.refresh_task_history)
            except Exception:
                pass
        if hasattr(self.ctx,'add_task_listener'):
            self.ctx.add_task_listener(_schedule_history_refresh)
        self.running_rows=[];self.running_jobs=[];self.queue_running=False;self.last_request=None
        self.recent_task_summaries=[]
        self.settings_open=False;self.ai_drawer_open=False;self._last_started_page='home'
        self._extra_file_drops=[];self.chat_cards=[];self.tool_panels=[];self.composer_focused=False
        self.ai_session=None;self.ai_connections={};self.ai_local_review=False;self.ai_busy=False;self.ai_generation=0
        self.workspace_store=None;self.saved_messages=[];self.saved_drawer_messages=[];self.restored_history=[]
        self.ai_events=queue.Queue();self.ai_cancel=threading.Event();self.ai_pending_card=None;self.ai_last_submitted=''
        self.ai_status=tk.StringVar(value='本地审核')
        self.action=tk.StringVar(value='生成计划');self.ql_action=tk.StringVar(value='参数计划')
        self.status=tk.StringVar(value='就绪');self.queue_count=tk.StringVar(value='0 项待运行')
        self.live_elapsed_var=tk.StringVar(value='')
        self._live_started_ts=None
        self._sw_badge_last_probe=0.0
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
        self._app_icon = None
        try:
            from ui.apple_ui import HAS_PIL, ImageTk, render_app_window_icon_image
            if HAS_PIL and ImageTk is not None:
                _icon_img = render_app_window_icon_image(32)
                if _icon_img is not None:
                    self._app_icon = ImageTk.PhotoImage(_icon_img, master=root)
        except Exception:
            self._app_icon = None
        if self._app_icon is None:
            self._app_icon = tk.PhotoImage(width=16, height=16)
            self._app_icon.put('#007AFF', to=(0, 0, 16, 16))
        self._empty_icon = self._app_icon
        try:
            root.iconphoto(True, self._app_icon)
        except Exception:
            pass
        root.title('SolidWorks AI');root.geometry('1120x780');root.minsize(800,590);root.configure(bg=BG)
        if not os.environ.get('PYTEST_CURRENT_TEST'):
            _saved_g = _parse_valid_geometry(
                getattr(self.ctx, 'window_geometry', ''),
                int(root.winfo_screenwidth() or 0),
                int(root.winfo_screenheight() or 0),
            )
            if _saved_g:
                try:root.geometry(_saved_g)
                except Exception:pass
            if getattr(self.ctx, 'window_zoomed', False):
                def _apply_zoomed():
                    try:
                        if root.winfo_exists():
                            root.state('zoomed')
                    except Exception:
                        pass
                root.after(0, _apply_zoomed)
        families=set(font.families(root))
        self.family=next((f for f in ('Microsoft YaHei UI','Microsoft YaHei','PingFang SC','Noto Sans CJK SC','Segoe UI') if f in families),font.nametofont('TkDefaultFont').actual('family'))
        self.display_family=next((f for f in ('Microsoft YaHei UI','Segoe UI Variable Display','Microsoft YaHei','Segoe UI Semibold','Segoe UI','PingFang SC') if f in families),self.family)
        self.utility_family=next((f for f in ('Cascadia Mono','Cascadia Code','Consolas','Segoe UI','Microsoft YaHei UI') if f in families),self.family)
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
        # 键盘快捷键：Ctrl+1~6 切页，Ctrl+, 设置，Escape 关闭抽屉
        for idx,page_key in enumerate(('home','order','sheet','resize','delivery','craft'),start=1):
            root.bind_all(f'<Control-Key-{idx}>',lambda e,k=page_key:self.switch_page(k))
        root.bind_all('<Control-comma>',lambda e:self.toggle_settings())
        root.bind_all('<Control-k>',lambda e:self.open_command_palette())
        root.bind_all('<Control-K>',lambda e:self.open_command_palette())
        root.bind_all('<Escape>',self._on_escape)
        root.bind('<FocusIn>',self._on_root_focus_in,add='+')
        root.protocol('WM_DELETE_WINDOW',self.close)
        self.poll_id=root.after(120,self.poll)

    def _apply_option_defaults(self):
        """option database 只影响此后新建的控件；切换主题时重新登记一次。"""
        self.root.option_add('*Font',(self.family,10));self.root.option_add('*TCombobox*Listbox.font',(self.family,10))
        self.root.option_add('*Text.background',SURFACE);self.root.option_add('*Text.foreground',INK)
        self.root.option_add('*Text.insertBackground',INK)
        self.root.option_add('*Text.selectBackground',ACCENT_SOFT);self.root.option_add('*Text.selectForeground',INK)

    def _apply_ttk_styles(self):
        """ttk 的样式存在 Tcl 里，不随 Python 常量变化；主题切换必须重配。"""
        style=self.style
        # clam 的根样式自带一套浅色 3D 边框默认值；不覆盖会让深色下的下拉框/页签出现刺眼白边。
        style.configure('.',font=(self.family,10),background=SURFACE,foreground=INK,
                        lightcolor=LINE,darkcolor=LINE,bordercolor=LINE_STRONG,troughcolor=BG,
                        selectbackground=ACCENT_SOFT,selectforeground=INK,insertcolor=INK)
        style.configure('TFrame',background=SURFACE)
        style.configure('TLabelframe',background=SURFACE,bordercolor=LINE_STRONG,lightcolor=LINE,darkcolor=LINE)
        style.configure('TLabelframe.Label',background=SURFACE,foreground=INK2,font=(self.family,9,'bold'))
        style.configure('TButton',font=(self.family,9),background=SURFACE2,foreground=INK,
                        bordercolor=LINE_STRONG,lightcolor=LINE,darkcolor=LINE,padding=(11,5))
        style.map('TButton',background=[('active',ACCENT_SOFT),('disabled',SURFACE3)],
                  foreground=[('active',ACCENT),('disabled',INK3)])
        style.configure('TNotebook',background=SURFACE,bordercolor=LINE,lightcolor=LINE,darkcolor=LINE)
        style.configure('TNotebook.Tab',background=SURFACE2,foreground=INK2,bordercolor=LINE,
                        lightcolor=LINE,darkcolor=LINE,padding=(14,7),font=(self.family,9))
        style.map('TNotebook.Tab',background=[('selected',SURFACE),('active',ACCENT_SOFT)],
                  foreground=[('selected',ACCENT),('active',INK)])
        style.configure('TEntry',fieldbackground=SURFACE,background=SURFACE,bordercolor=LINE_STRONG,
                        lightcolor=LINE,darkcolor=LINE,padding=(9,6))
        style.map('TEntry',bordercolor=[('focus',ACCENT)],fieldbackground=[('focus',SURFACE),('disabled',SURFACE3)])
        style.configure('Num.TEntry',fieldbackground=SURFACE,background=SURFACE,bordercolor=LINE_STRONG,
                        lightcolor=LINE,darkcolor=LINE,padding=(6,5),font=(self.utility_family,10))
        style.map('Num.TEntry',bordercolor=[('focus',ACCENT)],fieldbackground=[('focus',SURFACE),('disabled',SURFACE3)])
        style.configure('Missing.TEntry',fieldbackground=WARN_SOFT,background=SURFACE,foreground=WARN,
                        bordercolor=WARN_BORDER,lightcolor=WARN_BORDER,darkcolor=WARN_BORDER,padding=(6,5),
                        font=(self.utility_family,10))
        style.map('Missing.TEntry',bordercolor=[('focus',WARN_BORDER)],fieldbackground=[('focus',WARN_SOFT)])
        style.configure('TCombobox',fieldbackground=SURFACE2,background=SURFACE,bordercolor=LINE_STRONG,
                        lightcolor=LINE,darkcolor=LINE,arrowcolor=INK2,padding=(9,5),arrowsize=12)
        style.map('TCombobox',fieldbackground=[('readonly',SURFACE2)],selectbackground=[('readonly',SURFACE2)],selectforeground=[('readonly',INK)],bordercolor=[('focus',ACCENT)])
        style.configure('TCheckbutton',background=SURFACE,foreground=INK2,padding=4)
        try:
            style.configure('TCheckbutton',indicatorbackground=SURFACE2,indicatorforeground=BTN_INK,
                            upperbordercolor=LINE_STRONG,lowerbordercolor=LINE_STRONG,focuscolor=SURFACE)
            style.map('TCheckbutton',background=[('active',SURFACE)],foreground=[('active',INK)],
                      indicatorbackground=[('selected',ACCENT),('active',SURFACE3)],
                      indicatorforeground=[('selected',BTN_INK)],
                      upperbordercolor=[('selected',ACCENT),('active',ACCENT)],
                      lowerbordercolor=[('selected',ACCENT),('active',ACCENT)])
        except Exception:
            style.map('TCheckbutton',background=[('active',SURFACE)],foreground=[('active',INK)])
        style.configure('Sub.TCheckbutton',background=SURFACE2,foreground=INK2,padding=4)
        try:
            style.configure('Sub.TCheckbutton',indicatorbackground=SURFACE2,indicatorforeground=BTN_INK,
                            upperbordercolor=LINE_STRONG,lowerbordercolor=LINE_STRONG,focuscolor=SURFACE2)
            style.map('Sub.TCheckbutton',background=[('active',SURFACE2)],foreground=[('active',INK)],
                      indicatorbackground=[('selected',ACCENT),('active',SURFACE3)],
                      indicatorforeground=[('selected',BTN_INK)],
                      upperbordercolor=[('selected',ACCENT),('active',ACCENT)],
                      lowerbordercolor=[('selected',ACCENT),('active',ACCENT)])
        except Exception:
            style.map('Sub.TCheckbutton',background=[('active',SURFACE2)],foreground=[('active',INK)])
        style.configure('Treeview',rowheight=34,background=SURFACE,fieldbackground=SURFACE,borderwidth=0,
                        bordercolor=LINE,lightcolor=LINE,darkcolor=LINE,relief='flat',font=(self.family,9))
        style.configure('Treeview.Heading',font=(self.family,9,'bold'),background=SURFACE2,foreground=INK2,relief='flat',padding=(10,8))
        style.map('Treeview',background=[('selected',ACCENT_SOFT)],foreground=[('selected',INK)])
        # 斑马纹 tag 供 Treeview 使用：奇数行 stripe
        self._stripe_color=STRIPE
        style.configure('Vertical.TScrollbar',background=LINE_STRONG,troughcolor=BG,borderwidth=0,arrowsize=9)
        style.map('Vertical.TScrollbar',background=[('active',INK3)])
        style.configure('Horizontal.TScrollbar',background=LINE_STRONG,troughcolor=BG,borderwidth=0,arrowsize=9)
        style.map('Horizontal.TScrollbar',background=[('active',INK3)])
        style.configure('Horizontal.TProgressbar',background=ACCENT,troughcolor=ACCENT_SOFT,borderwidth=0,thickness=3)

    _COLOR_OPTIONS=('background','foreground','activebackground','activeforeground',
        'disabledforeground','highlightbackground','highlightcolor','selectbackground',
        'selectforeground','insertbackground','troughcolor','bordercolor','lightcolor','darkcolor')

    def _retint(self,mapping):
        """按旧色值 → 新色值重染整棵控件树（合并单次 configure，跳过由 StyledPageBase.apply_theme 管理的子页面）。"""
        tk=self.tk
        managed_page_frames={
            getattr(page,'frame',None)
            for key,page in getattr(self,'pages',{}).items()
            if key!='home' and hasattr(page,'apply_theme')
        }
        managed_page_frames.discard(None)
        def walk(widget):
            if widget in managed_page_frames:
                return
            if getattr(widget,'_sw_is_glass_canvas',False) or widget is getattr(widget.master,'_glass_canvas',None):
                return
            yield widget
            if isinstance(widget,PillButton):
                return
            for child in widget.winfo_children():
                yield from walk(child)
        glass_widgets=[]
        fix_primary=(BTN_INK!=SURFACE)
        for widget in walk(self.root):
            updates={}
            for option in self._COLOR_OPTIONS:
                try:value=str(widget.cget(option))
                except (tk.TclError,AttributeError,ValueError):continue
                if value in mapping:
                    updates[option]=mapping[value]
            is_pill=isinstance(widget,PillButton)
            if hasattr(widget,'idle_bg'):
                for attribute in ('idle_bg','hover_bg','pressed_bg'):
                    value=getattr(widget,attribute,None)
                    if isinstance(value,str) and value in mapping:setattr(widget,attribute,mapping[value])
                border=getattr(widget,'_sw_border',None)
                if isinstance(border,str) and border in mapping:widget._sw_border=mapping[border]
            if is_pill:
                if fix_primary:
                    for opt in ('foreground','activeforeground'):
                        eff=updates.get(opt)
                        if eff is None:
                            try:eff=str(widget.cget(opt))
                            except (tk.TclError,ValueError):eff=''
                        if eff==SURFACE:
                            updates[opt]=BTN_INK
                if hasattr(widget,'_sw_photo_cache'):
                    widget._sw_photo_cache.clear()
                widget._sw_dirty=True
            if updates:
                try:widget.configure(**updates)
                except (tk.TclError,AttributeError,ValueError):
                    for option,val in updates.items():
                        try:widget.configure(**{option:val})
                        except (tk.TclError,AttributeError,ValueError):pass
            if is_pill and getattr(widget,'_sw_dirty',False):
                try:widget._schedule_redraw()
                except Exception:pass
            if isinstance(widget,tk.Canvas):
                for item in widget.find_all():
                    item_updates={}
                    for option in ('fill','outline','activefill','activeoutline'):
                        try:value=str(widget.itemcget(item,option))
                        except (tk.TclError,AttributeError,ValueError):continue
                        if value in mapping:
                            item_updates[option]=mapping[value]
                    if item_updates:
                        try:widget.itemconfigure(item,**item_updates)
                        except (tk.TclError,AttributeError,ValueError):pass
            if hasattr(widget,'_refresh_glass'):
                glass_widgets.append(widget)
        for gw in glass_widgets:
            try:gw._refresh_glass()
            except Exception:pass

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
                updates={}
                for option in ('foreground','activeforeground'):
                    try:
                        if str(widget.cget(option))==SURFACE:updates[option]=BTN_INK
                    except (self.tk.TclError,ValueError):pass
                if updates:
                    try:widget.configure(**updates)
                    except (self.tk.TclError,ValueError):pass

    def toggle_theme(self):
        self.set_theme('light' if self.theme=='dark' else 'dark')

    def _on_escape(self,event=None):
        """Escape 依次关闭：AI 抽屉 → 设置面板 → 什么也不做。"""
        if getattr(self,'ai_drawer_open',False):
            self.toggle_ai_drawer();return 'break'
        if getattr(self,'settings_open',False):
            self.toggle_settings();return 'break'
        return None

    def _refresh_brand_logo(self):
        canvas=getattr(self,'_brand_logo',None)
        if canvas is None or not canvas.winfo_exists():return
        canvas.configure(bg=NAV)
        canvas.delete('all')
        size=28
        drawn=False
        try:
            from ui.apple_ui import HAS_PIL,ImageTk,render_squircle_logo_image
            if HAS_PIL and ImageTk is not None:
                img=render_squircle_logo_image(size,dark_mode=(self.theme=='dark'),parent_bg_hex=NAV)
                if img is not None:
                    photo=ImageTk.PhotoImage(img,master=canvas)
                    canvas._sw_logo_photo=photo
                    canvas.create_image(0,0,anchor='nw',image=photo)
                    drawn=True
        except Exception:
            drawn=False
        if not drawn:
            canvas._sw_logo_photo=None
            canvas.create_polygon(_round_rect_points(1,1,size-1,size-1,8),fill=ACCENT,outline='')
        canvas.create_text(size/2,size/2,text='SW',fill='#FFFFFF',font=(self.display_family,-11,'bold'))

    def set_theme(self,name):
        """运行时切换主题：不销毁任何控件，输入内容、任务队列与会话状态全部保留。"""
        name=str(name).strip().lower()
        if name not in _THEMES or name==self.theme:return
        mapping=theme_color_map(self.theme,name)
        apply_theme(name);self.theme=name
        self._apply_option_defaults();self._apply_ttk_styles()
        self._retint(mapping)
        self._refresh_brand_logo()
        try:
            from ui.apple_ui import apply_dwm_chrome
            apply_dwm_chrome(self.root,name,_THEMES[name])
            if getattr(self,'queue_window',None) is not None and self.queue_window.winfo_exists() and self.queue_window.winfo_ismapped():
                apply_dwm_chrome(self.queue_window,name,_THEMES[name])
        except Exception:pass
        if hasattr(self,'table'):
            self.table.tag_configure('failed',foreground=DANGER);self.table.tag_configure('review',foreground=WARN)
            self._apply_queue_stripes()
        if hasattr(self,'history_tree'):
            self.history_tree.tag_configure('running',foreground=ACCENT)
            self.history_tree.tag_configure('failed',foreground=DANGER)
            self.history_tree.tag_configure('finished',foreground=OK)
            self.history_tree.tag_configure('stripe',background=STRIPE)
            self.refresh_task_history()
        for p_key,page in list(getattr(self,'pages',{}).items()):
            if p_key!='home' and hasattr(page,'apply_theme'):
                try:page.apply_theme(_THEMES[name])
                except Exception:pass
        nav_map={'home':'home','order':'order','sheet':'sheet','resize':'existing_part_resize','delivery':'unified','craft':'craft'}
        self._highlight_nav(nav_map.get(getattr(self,'active_page_key','home'),'home'))
        self._sync_ai_drawer_button()
        self._sync_sw_badge()
        self._update_home_dashboard()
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
        _g=globals()
        button=PillButton(parent,text=text,command=command,bg=bg,fg=foreground,
            activebackground=hover,activeforeground=foreground,
            relief='flat',bd=0,highlightthickness=0,
            highlightcolor=ACCENT,highlightbackground=border,
            padx=17,pady=8,cursor='hand2',font=(self.family,10),
            disabledforeground=INK3,takefocus=True,
            theme_getter=lambda k,g=_g:g[k])
        button._sw_radius=9 if dark else None;button._sw_quiet=bool(dark)
        self._button_palette(button,bg,foreground,hover,pressed,border)
        button.inside=False
        def enabled():
            try:return bool(button.winfo_exists()) and str(button.cget('state'))!='disabled'
            except Exception:return False
        def enter(event):
            button.inside=True
            if enabled():button.configure(bg=button.hover_bg)
        def leave(event):
            button.inside=False
            try:
                if button.winfo_exists():button.configure(bg=button.idle_bg)
            except Exception:pass
        def press(event):
            if enabled():button.configure(bg=button.pressed_bg)
        def release(event):
            if enabled():button.configure(bg=button.hover_bg if button.inside else button.idle_bg)
        button.bind('<Enter>',enter);button.bind('<Leave>',leave)
        button.bind('<ButtonPress-1>',press);button.bind('<ButtonRelease-1>',release)
        return button

    def _button_palette(self,button,bg,foreground,hover=None,pressed=None,border=None,*,font=None):
        button.idle_bg=bg;button.hover_bg=hover or SURFACE2;button.pressed_bg=pressed or SURFACE3
        if hasattr(button,'_sw_surface'):
            button._sw_border=border or bg
        kw=dict(bg=bg,fg=foreground,highlightbackground=border or bg,
            activebackground=button.hover_bg,activeforeground=foreground,
            disabledforeground=INK3)
        if font is not None:
            kw['font']=font
        button.configure(**kw)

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

    def _populate_recent_menu(self):
        menu=getattr(self,'recent_menu',None)
        if menu is None:return
        menu.delete(0,'end')
        kind_badges={'order':'📋 订单','drawing':'🔧 图纸','part':'🔩 单件','assembly':'🧩 总装','delivery_pack':'📦 交付'}
        items=self.ctx.list_recent_items(limit=10) if hasattr(self.ctx,'list_recent_items') else []
        if not items:
            menu.add_command(label='暂无最近打开记录',state='disabled')
            return
        for it in items:
            badge=kind_badges.get(it.get('kind',''),it.get('kind',''))
            lbl=f"{badge} · {it.get('label','')}" + (f"  ({it['opened_at']})" if it.get('opened_at') else '')
            menu.add_command(label=lbl,command=lambda row=dict(it):self.open_recent_item(row))
        menu.add_separator()
        menu.add_command(label='清空最近记录',command=lambda:self.ctx.clear_recent_items())

    def open_recent_item(self,item):
        from tkinter import messagebox
        kind=str((item or {}).get('kind') or '')
        path=str((item or {}).get('path') or '').strip()
        if not path or not Path(path).exists():
            messagebox.showwarning('路径已不存在',f'最近记录对应文件或目录已移动：{path}',parent=self.root)
            return
        if kind=='order':
            self.switch_page('order',{'folder':path})
        elif kind=='drawing':
            self.switch_page('sheet',{'source':path})
        elif kind in {'part','assembly'}:
            self.switch_page('resize',{'source':path})
        elif kind=='delivery_pack':
            dp=self.switch_page('delivery')
            try:dp.load_existing_pack_dir(path)
            except Exception as exc:messagebox.showerror('加载交付目录失败',str(exc),parent=self.root)

    def _on_sw_exe_changed(self,*_):
        exe=self.values['sw_exe'].get().strip()
        if exe:
            self.ctx.sw_exe=exe
            self.ctx.save_preferences()
        self._sync_sw_badge()

    def _on_root_focus_in(self, event=None):
        if event is not None and getattr(event, 'widget', None) is not self.root:
            return
        import time as _time
        now = _time.monotonic()
        if now - float(getattr(self, '_sw_badge_last_probe', 0.0)) < 1.5:
            return
        self._sync_sw_badge()

    def _probe_sw_badge_live(self, exe_path):
        """Non-blocking pure Win32 window probe; avoids conflating real SW with tiny pytest stub files."""
        try:
            st = Path(exe_path).stat()
            if st.st_size <= 1024:
                return None
        except OSError:
            return None
        if os.environ.get('PYTEST_CURRENT_TEST'):
            return None
        try:
            from sw_live_probe import probe_running_solidworks_windows
            return probe_running_solidworks_windows()
        except Exception:
            return None

    def _populate_sw_session_menu(self):
        menu = getattr(self, 'sw_session_menu', None)
        if menu is None:
            return
        menu.delete(0, 'end')
        ready, text = self.ctx.sw_status_summary()
        exe = self.ctx.sw_exe
        live = self._probe_sw_badge_live(exe) if ready else None
        if not ready:
            menu.add_command(label='未配置 SolidWorks 路径', state='disabled')
        elif live and live['count'] > 1:
            menu.add_command(label=f"⚠ 检测到 {live['count']} 个 SolidWorks 窗口", state='disabled')
        elif live and live['count'] == 1 and live['likely_has_open_doc']:
            menu.add_command(label=f"⚠ 已打开：{live['doc_title_hint'][:34]}", state='disabled')
        elif live and live['count'] == 1:
            menu.add_command(label=f"● {text} · 空闲窗口已启动", state='disabled')
        else:
            menu.add_command(label=f"● {text}", state='disabled')
        menu.add_separator()
        menu.add_command(label='切换到 SolidWorks 窗口', command=self._focus_sw_from_menu, state='normal' if (live and live['count'] >= 1) else 'disabled')
        menu.add_command(label='接管当前 SW 激活文档 → 出图/改型', command=self.sync_active_solidworks_doc)
        menu.add_command(label='自动关闭 SW 中已保存文档', command=self._close_clean_sw_docs_from_menu, state='normal' if (live and live['count'] == 1) else 'disabled')
        menu.add_separator()
        menu.add_command(label='环境自检与 SW 路径设置…', command=self.show_environment)

    def _focus_sw_from_menu(self):
        from sw_live_probe import focus_solidworks_window
        if not focus_solidworks_window():
            self.status.set('未找到运行中的 SolidWorks 主窗口')

    def _close_clean_sw_docs_from_menu(self):
        from tkinter import messagebox
        from sw_live_probe import close_clean_solidworks_documents
        res = close_clean_solidworks_documents()
        if res.get('ok'):
            cnt = len(res.get('closed') or ())
            self.status.set(f'已安全关闭 {cnt} 个已保存文档，SolidWorks 现已空闲' if cnt else 'SolidWorks 当前无打开文档')
        else:
            messagebox.showwarning('无法自动关闭文档', str(res.get('reason') or '请手动切换到 SolidWorks 保存并关闭文档。'), parent=self.root)
        self._sync_sw_badge()

    def _sync_sw_badge(self):
        import time as _time
        badge=getattr(self,'sw_badge_label',None)
        frame=getattr(self,'sw_badge_frame',None)
        if badge is None or not badge.winfo_exists():return
        self._sw_badge_last_probe = _time.monotonic()
        ready,text=self.ctx.sw_status_summary()
        if ready:
            short=text[:-4]+' 就绪' if (text.startswith('SW ') and text.endswith(' 已就绪') and text!='SW 已就绪') else text
            year_prefix = short.split(' ')[0] + ' ' + short.split(' ')[1] if short.startswith('SW ') and len(short.split(' ')) >= 2 and short.split(' ')[1].isdigit() else 'SW'
            live = self._probe_sw_badge_live(self.ctx.sw_exe)
            if live and live['count'] > 1:
                badge.configure(text=f'● {year_prefix} 多开',fg=WARN,bg=SURFACE)
            elif live and live['count'] == 1 and live['likely_has_open_doc']:
                badge.configure(text=f'● {year_prefix} 占用',fg=WARN,bg=SURFACE)
            elif live and live['count'] == 1:
                badge.configure(text=f'● {year_prefix} 空闲',fg=OK,bg=SURFACE)
            else:
                badge.configure(text='● '+short,fg=OK,bg=SURFACE)
        else:
            badge.configure(text='○ '+text,fg=INK2,bg=SURFACE)
        if frame is not None and frame.winfo_exists():
            frame.configure(bg=NAV)
            if hasattr(frame,'_refresh_glass'):
                try:frame._refresh_glass()
                except Exception:pass
        self._update_home_sw_status()

    def _shadow_card(self,parent,*,padx=16,pady=12,bg=None):
        """使用 2× 超采样圆角液态玻璃双层柔阴影 Bento 卡片。"""
        from ui.apple_ui import attach_glass_bg
        card_bg=bg or SURFACE
        outer=self.tk.Frame(parent,bg=BG,bd=0,highlightthickness=0)
        attach_glass_bg(
            outer,radius=14,
            fill_getter=lambda:(SURFACE if bg is None else bg),
            border_getter=lambda:LINE,
            parent_bg_getter=lambda:BG,
            dark_getter=lambda:self.theme=='dark',
            shadow=True,top_highlight=True,shadow_pad=4,
        )
        inner=self.tk.Frame(outer,bg=card_bg,highlightthickness=0,bd=0,padx=padx,pady=pady)
        inner.pack(fill='both',expand=True,padx=(8,8),pady=(6,10))
        return outer,inner

    def _seed_recent_tasks(self,reports_dir=None):
        """从 runtime/project-reports 读取最新 3 份报告，填充首页最近任务摘要（最多读 3 个文件）。"""
        folder=Path(reports_dir) if reports_dir is not None else (ROOT/'runtime'/'project-reports')
        if not folder.is_dir():return
        try:
            candidates=sorted(folder.glob('project-report-*.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:3]
        except OSError:
            return
        seeded=[]
        for path in candidates:
            try:
                data=json.loads(path.read_text(encoding='utf-8'))
            except Exception:
                continue
            if not isinstance(data,dict):continue
            entry=self._summarize_report_entry(data)
            if entry is not None:seeded.append(entry)
        self.recent_task_summaries=seeded[:3]

    def _summarize_report_entry(self,report,rows=None,jobs=None):
        rows=list(rows if rows is not None else (report.get('results') or ()))
        status=str(report.get('status') or (rows[0].get('status') if rows else 'review_required'))
        if rows and all(r.get('status')=='analyzed' for r in rows) and not report.get('error'):
            status='analyzed'
        label=STATUS_LABELS.get(status,status)
        if status in {'failed','timed_out'} or report.get('error'):
            tone='danger'
        elif status in {'review_required','generated_unverified','degraded','not_run'}:
            tone='warn'
        else:
            tone='ok'
        names=[str(r.get('name') or Path(str((j or {}).get('source') or '')).name or r.get('kind','任务')) for r,j in zip(rows,(jobs or [None]*len(rows)))]
        if not names and rows:
            names=[str(r.get('name') or r.get('kind','任务')) for r in rows]
        if not names and jobs:
            names=[Path(str(j.get('source',j.get('config',j.get('kind','任务'))))).name for j in jobs]
        title=('、'.join(names[:2])+(f' 等 {len(names)} 项' if len(names)>2 else '')) if names else '批处理任务'
        summary=f'{label} · 共 {len(rows)} 项' if len(rows)>1 else label
        if report.get('error'):
            summary=f"{label}：{str(report['error'])[:38]}"
        out_dir = ''
        src_path = ''
        if rows and isinstance(rows[0], dict):
            cand_out = str(rows[0].get('output_dir') or '').strip()
            if cand_out and Path(cand_out).is_dir():
                out_dir = cand_out
            if not out_dir:
                art_p = str(((rows[0].get('artifact') or {}).get('path')) or '').strip()
                if art_p and Path(art_p).is_file():
                    out_dir = str(Path(art_p).parent)
        if jobs and isinstance(jobs[0], dict):
            cand_src = str(jobs[0].get('source') or jobs[0].get('config') or '').strip()
            if cand_src and Path(cand_src).exists():
                src_path = cand_src
        return {'name':title,'status':status,'label':label,'tone':tone,'summary':summary,'output_dir':out_dir,'source':src_path}

    def _record_recent_task(self,report,rows,jobs=None):
        entry=self._summarize_report_entry(report,rows=rows,jobs=jobs)
        if entry is None:return
        self.recent_task_summaries=[entry]+list(getattr(self,'recent_task_summaries',())[:2])
        self.recent_task_summaries=self.recent_task_summaries[:3]

    def _render_home_recent_tasks(self):
        container=getattr(self,'home_recent_list',None)
        if container is None or not container.winfo_exists():return
        for child in container.winfo_children():
            child.destroy()
        items=list(getattr(self,'recent_task_summaries',()) or ())[:3]
        if not items:
            self.label(container,'暂无最近运行记录 · 拖入图纸或点击下方快捷入口开始',size=8,color=INK3,bg=SURFACE).pack(anchor='w')
        else:
            tone_map={'ok':OK,'warn':WARN,'danger':DANGER}
            for item in items:
                row_f=self.tk.Frame(container,bg=SURFACE)
                row_f.pack(fill='x',pady=1)
                dot_col=tone_map.get(item.get('tone'),INK2)
                raw_name=str(item.get('name','任务'))
                disp_name=raw_name if len(raw_name)<=36 else raw_name[:35]+'…'
                self.label(row_f,'●',size=8,color=dot_col,bg=SURFACE).pack(side='left',padx=(0,5))
                self.label(row_f,disp_name,size=8,bold=True,color=INK,bg=SURFACE).pack(side='left')
                self.label(row_f,' — '+str(item.get('summary','')),size=8,color=INK2,bg=SURFACE).pack(side='left',anchor='w')
                out_dir=str(item.get('output_dir') or '').strip()
                src_path=str(item.get('source') or '').strip()
                if out_dir and Path(out_dir).is_dir():
                    ob=self.button(row_f,'打开目录',lambda p=out_dir:self.open_result_folder(p))
                    ob._sw_radius=8;ob._sw_quiet=True;ob._sw_glass_style='clear'
                    ob.configure(padx=7,pady=1,font=(self.family,8))
                    self._button_palette(ob,SURFACE2,INK2,ACCENT_SOFT,SURFACE3,LINE_STRONG)
                    ob.pack(side='right',padx=(4,0))
                elif src_path and Path(src_path).exists():
                    rb=self.button(row_f,'重开',lambda p=src_path:self.accept_generation_files([p]))
                    rb._sw_radius=8;rb._sw_quiet=True;rb._sw_glass_style='clear'
                    rb.configure(padx=7,pady=1,font=(self.family,8))
                    self._button_palette(rb,SURFACE2,ACCENT,ACCENT_SOFT,SURFACE3,LINE_STRONG)
                    rb.pack(side='right',padx=(4,0))
        bm_bar=getattr(self,'home_recent_bookmarks_bar',None)
        if bm_bar is not None and bm_bar.winfo_exists():
            for child in bm_bar.winfo_children():
                child.destroy()
            bookmarks=self.ctx.list_recent_items(limit=4) if hasattr(self.ctx,'list_recent_items') else []
            if bookmarks:
                self.label(bm_bar,'继续上次：',size=8,color=INK3,bg=SURFACE).pack(side='left',padx=(0,4))
                kind_icon={'order':'订单','drawing':'图纸','part':'单件','assembly':'总装','delivery_pack':'交付'}
                for bm in bookmarks:
                    raw_lbl=str(bm.get('label') or Path(str(bm.get('path') or '')).name)
                    short_lbl=raw_lbl if len(raw_lbl)<=14 else raw_lbl[:13]+'…'
                    tag=kind_icon.get(bm.get('kind',''),'')
                    btn=self.button(bm_bar,f'{tag}·{short_lbl}' if tag else short_lbl,lambda row=dict(bm):self.open_recent_item(row))
                    btn._sw_radius=8;btn._sw_quiet=True;btn._sw_glass_style='clear'
                    btn.configure(padx=7,pady=1,font=(self.family,8))
                    self._button_palette(btn,SURFACE2,INK2,ACCENT_SOFT,SURFACE3,LINE)
                    btn.pack(side='left',padx=(0,4))
                bm_bar.pack(fill='x',pady=(5,0))
            else:
                bm_bar.pack_forget()

    def _update_home_sw_status(self):
        """更新首页 SW 连接状态信息卡。"""
        lbl=getattr(self,'home_sw_status',None)
        if lbl is None or not lbl.winfo_exists():return
        ready,text=self.ctx.sw_status_summary()
        if ready:
            self.home_sw_status.configure(text='● SolidWorks 已就绪',fg=OK)
            live=self._probe_sw_badge_live(self.ctx.sw_exe)
            if live and live['count']>1:
                self.home_sw_detail.configure(text=f"{text} · 检测到 {live['count']} 个窗口，建议先合并或关多余窗口")
            elif live and live['count']==1 and live['likely_has_open_doc']:
                hint=str(live.get('doc_title_hint') or '文档')[:22]
                self.home_sw_detail.configure(text=f"已打开：{hint} · 点击右上角 SW 胶囊可切窗/接管")
            elif live and live['count']==1:
                self.home_sw_detail.configure(text=f"{text} · 空闲窗口已启动，随时可执行批处理")
            else:
                self.home_sw_detail.configure(text=f"{text} · 点击右上角 SW 胶囊可管理会话与切窗")
        else:
            self.home_sw_status.configure(text='○ SolidWorks 未连接',fg=WARN)
            self.home_sw_detail.configure(text='请在 左侧「环境」中配置 SLDWORKS.exe 路径')

    def _update_home_dashboard(self):
        """刷新首页状态卡：SW 连接、当前项目统计、最近 3 条任务摘要。"""
        self._update_home_sw_status()
        stats_lbl=getattr(self,'home_stats_detail',None)
        if stats_lbl is not None and stats_lbl.winfo_exists():
            parts=[]
            order_rep=getattr(self.ctx,'last_order_report',None)
            if isinstance(order_rep,dict):
                total_files=len(order_rep.get('files') or ())
                rev_cnt=order_rep.get('review_count',0)
                parts.append(f'订单预检：{total_files} 文件 / {rev_cnt} 待核')
            else:
                parts.append('订单预检：尚未扫描')
            q_cnt=len(self.state.get('jobs') or ())
            deliv=getattr(self,'pages',{}).get('delivery')
            dm=getattr(deliv,'_draw_manifest',None) if deliv is not None else None
            if isinstance(dm,dict) and (dm.get('items') or dm.get('sheet_parts')):
                items=dm.get('items') or dm.get('sheet_parts') or ()
                ok_cnt=sum(1 for r in items if r.get('status') in {'passed','verified'} or r.get('cad_verified') is True)
                parts.append(f'队列 {q_cnt} 项 · 出图自检 {ok_cnt}/{len(items)} 件')
            else:
                parts.append(f'待运行队列：{q_cnt} 项')
            stats_lbl.configure(text='\n'.join(parts))
        self._render_home_recent_tasks()

    def _sync_ai_drawer_button(self):
        btn=getattr(self,'ai_drawer_btn',None)
        if btn is None or not btn.winfo_exists():return
        on=bool(getattr(self,'ai_drawer_open',False))
        btn._sw_glass_style='primary' if on else 'clear'
        self._button_palette(btn,BTN_BG if on else SURFACE,
                             BTN_INK if on else INK2,
                             BTN_HOVER if on else SURFACE2,
                             BTN_PRESSED if on else SURFACE3,
                             BTN_BG if on else LINE_STRONG)
        btn.configure(font=(self.family,-12,'bold' if on else 'normal'))

    def run_active_page_preview_check(self):
        """顶栏「预览校核」只读分派：仅做预检/识别/视觉复核，绝不直接写入模型。"""
        key=getattr(self,'active_page_key','home')
        page=getattr(self,'pages',{}).get(key)
        if key=='delivery' and page is not None and hasattr(page,'run_visual_review_action'):
            page.run_visual_review_action()
        elif key=='sheet' and page is not None and hasattr(page,'inspect_current'):
            page.inspect_current()
        elif key=='order' and page is not None and hasattr(page,'scan'):
            page.scan()
        elif key=='resize' and page is not None:
            sub=getattr(page,'active_mode','part')
            if sub=='machine' and hasattr(page,'run_widening_preview'):
                page.run_widening_preview()
            elif sub=='batch_part' and hasattr(page,'preview_batch_parts'):
                if getattr(page,'batch_sources',None):
                    page.preview_batch_parts()
                elif hasattr(page,'batch_status_var'):
                    page.batch_status_var.set('请先选择多个 .SLDPRT 零件，再点击「批量读取尺寸预览」或顶栏「预览校核」。')
            elif sub=='verify':
                self.status.set('当前已在 F1–F5 离线核验台，可直接在页内执行核验。')
            elif hasattr(page,'preview_part_dimensions'):
                if hasattr(page,'part_source_var') and page.part_source_var.get().strip():
                    page.preview_part_dimensions()
                elif hasattr(page,'part_info_var'):
                    page.part_info_var.set('请先选择 .SLDPRT 原件，再点击「读取当前尺寸」或顶栏「预览校核」。')
        elif key=='craft':
            self.status.set('工艺参数页仅管理本厂规则，请核对后点击「保存并应用」')
        else:
            self.start_dxf_review()

    def _highlight_nav(self,active_key):
        seen=set()
        target=self.nav_buttons.get(active_key)
        cur_theme=self.theme
        for _key,button in self.nav_buttons.items():
            if id(button) in seen:continue
            seen.add(id(button))
            on=button is target
            if getattr(button,'_sw_nav_state',None)==(on,cur_theme):
                continue
            button._sw_nav_state=(on,cur_theme)
            in_top=bool(getattr(button,'_sw_in_top_bar',False))
            fnt=(self.family,-12 if in_top else 8,'bold' if on else 'normal')
            if in_top:
                button._sw_marker=False
                button._sw_glass_style='segment_active' if on else 'flat'
                self._button_palette(button,NAV_ACTIVE if on else NAV_TRACK,
                                     NAV_INK_ACTIVE if on else NAV_INK,
                                     NAV_ACTIVE if on else NAV_HOVER,
                                     NAV_ACTIVE,
                                     LINE if on else NAV_TRACK,font=fnt)
            else:
                button._sw_marker=on
                button._sw_glass_style='clear' if on else 'flat'
                self._button_palette(button,ACCENT_SOFT if on else SURFACE_ELEVATED,
                                     ACCENT if on else INK2,
                                     ACCENT_SOFT if on else SURFACE2,
                                     SURFACE3,
                                     ACCENT if on else SURFACE_ELEVATED,font=fnt)
        page_key=self.active_page_key
        for r_key,r_btn in getattr(self,'_rail_buttons',{}).items():
            on=(r_key==page_key)
            if getattr(r_btn,'_sw_nav_state',None)==(on,cur_theme):
                continue
            r_btn._sw_nav_state=(on,cur_theme)
            r_btn._sw_marker=on
            r_btn._sw_glass_style='clear' if on else 'flat'
            self._button_palette(r_btn,ACCENT_SOFT if on else SURFACE_ELEVATED,
                                 ACCENT if on else INK2,
                                 ACCENT_SOFT if on else SURFACE2,
                                 SURFACE3,
                                 LINE if on else SURFACE_ELEVATED,
                                 font=(self.family,8,'bold' if on else 'normal'))

    def switch_page(self,key,payload=None):
        page_key=str(key or 'home')
        if page_key=='existing_part_resize':page_key='resize'
        elif page_key=='ql5050px':page_key='resize'
        elif page_key=='unified':page_key='delivery'
        if page_key!='home' and self.settings_open:
            self.toggle_settings()
        if page_key not in self.pages:
            from ui.pages import OrderPreflightPage,SheetPipelinePage,ModelResizePage,DrawingDeliveryPage,CraftSettingsPage
            tokens=_THEMES[self.theme]
            if page_key=='order':
                order_page=OrderPreflightPage(self.page_container,self.ctx,tokens,callbacks={
                    'open_dxf_overview':self.open_dxf_overview,
                    'open_master':self.open_assembly_mapping_binder})
                self.pages[page_key]=order_page
                from ui.file_drop import enable_file_drop
                try:
                    cb=enable_file_drop(self.root,(order_page.frame,order_page.tree),self.accept_generation_files,include_root=False)
                    if cb is not None:self._extra_file_drops.append(cb)
                except (OSError,self.tk.TclError):pass
            elif page_key=='sheet':
                self.pages[page_key]=SheetPipelinePage(self.page_container,self.ctx,tokens,callbacks={
                    'open_dxf_overview':self.open_dxf_overview,
                    'open_batch_line_review':self.open_batch_line_review,
                    'get_batch_line_binding':lambda:self.batch_line_review_binding,
                    'on_selection_changed':self._refresh_ai_drawer_context,
                    'start_jobs':self._start_from_page})
                from ui.file_drop import enable_file_drop
                try:
                    sheet_page=self.pages[page_key]
                    cb=enable_file_drop(self.root,(sheet_page.canvas,sheet_page.frame),self.accept_generation_files,include_root=False)
                    if cb is not None:self._extra_file_drops.append(cb)
                except (OSError,self.tk.TclError):pass
            elif page_key=='resize':
                resize_page=ModelResizePage(self.page_container,self.ctx,tokens,callbacks={
                    'open_assembly_binder':self.open_assembly_mapping_binder,
                    'open_resize_workbench':self.open_resize_workbench})
                self.pages[page_key]=resize_page
                from ui.file_drop import enable_file_drop
                try:
                    cb=enable_file_drop(self.root,(resize_page.frame,),self.accept_generation_files,include_root=False)
                    if cb is not None:self._extra_file_drops.append(cb)
                except (OSError,self.tk.TclError):pass
            elif page_key=='delivery':
                delivery_page=DrawingDeliveryPage(self.page_container,self.ctx,tokens,callbacks={
                    'open_legacy_delivery':self.open_delivery})
                self.pages[page_key]=delivery_page
                from ui.file_drop import enable_file_drop
                try:
                    cb=enable_file_drop(self.root,(delivery_page.frame,),self.accept_generation_files,include_root=False)
                    if cb is not None:self._extra_file_drops.append(cb)
                except (OSError,self.tk.TclError):pass
            elif page_key=='craft':
                self.pages[page_key]=CraftSettingsPage(self.page_container,self.ctx,tokens)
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
        if hasattr(self, 'breadcrumb'):
            self.breadcrumb.configure(text=WORKSPACE_LABELS[page_key])
        nav_map={'home':'home','order':'order','sheet':'sheet','resize':'existing_part_resize','delivery':'unified','craft':'craft'}
        self._highlight_nav(nav_map.get(page_key,'home'))
        if payload and hasattr(target,'accept_handoff'):
            target.accept_handoff(payload)
        if page_key=='home':
            self._update_home_dashboard()
        self._refresh_ai_drawer_context()
        return target

    def _start_from_page(self,jobs):
        self._last_started_page=getattr(self,'active_page_key','home')
        if self._last_started_page=='sheet' and 'sheet' in self.pages:
            self.pages['sheet'].summary_var.set('正在串行生成所选钣金模型，完成后可直接在此打开结果…')
        else:
            self.switch_page('home')
        self.start(jobs)

    def _style_toplevel(self, win, *, bg=None, center=False):
        """统一应用顶层弹窗背景与 Win11 DWM 原生圆角/深浅色标题栏（映射后自动复刷）。"""
        win.configure(bg=bg or BG)
        if center:
            try:
                win.update_idletasks()
                rw = max(self.root.winfo_width(), 600)
                rh = max(self.root.winfo_height(), 400)
                ww = max(win.winfo_reqwidth(), 320)
                wh = max(win.winfo_reqheight(), 200)
                cx = max(20, self.root.winfo_rootx() + (rw - ww) // 2)
                cy = max(20, self.root.winfo_rooty() + (rh - wh) // 2)
                win.geometry(f'+{cx}+{cy}')
            except Exception:
                pass
        def _apply_chrome(_e=None):
            try:
                if win.winfo_exists():
                    from ui.apple_ui import apply_dwm_chrome
                    apply_dwm_chrome(win, self.theme, _THEMES[self.theme])
            except Exception:
                pass
        try:
            win.update_idletasks()
        except Exception:
            pass
        _apply_chrome()
        try:
            done_flag = {'applied': False}
            def _on_map(_e=None):
                if done_flag['applied']:
                    return
                done_flag['applied'] = True
                _apply_chrome()
            win.bind('<Map>', _on_map, add='+')
            win.after(0, _apply_chrome)
        except Exception:
            pass

    def _attach_tooltip(self, widget, text, delay_ms=420):
        """为工具栏/侧栏按钮绑定轻量自适应主题悬浮提示。"""
        state = {'after_id': None, 'win': None}
        def hide(_e=None):
            aid = state.get('after_id')
            if aid is not None:
                try: widget.after_cancel(aid)
                except Exception: pass
                state['after_id'] = None
            w = state.get('win')
            if w is not None:
                try:
                    if w.winfo_exists(): w.destroy()
                except Exception: pass
                state['win'] = None
        def show():
            state['after_id'] = None
            try:
                if not widget.winfo_exists() or not widget.winfo_ismapped():
                    return
                rx = widget.winfo_rootx()
                ry = widget.winfo_rooty() + widget.winfo_height() + 4
                tip = self.tk.Toplevel(widget)
                tip.wm_overrideredirect(True)
                tip.wm_geometry(f'+{rx}+{ry}')
                wrap = self.tk.Frame(tip, bg=SURFACE_ELEVATED, highlightbackground=LINE_STRONG, highlightthickness=1, padx=8, pady=4)
                wrap.pack()
                self.tk.Label(wrap, text=text, bg=SURFACE_ELEVATED, fg=INK, font=(self.family, 8), justify='left').pack()
                state['win'] = tip
            except Exception:
                pass
        def on_enter(_e=None):
            hide()
            try:
                state['after_id'] = widget.after(delay_ms, show)
            except Exception:
                pass
        widget.bind('<Enter>', on_enter, add='+')
        widget.bind('<Leave>', hide, add='+')
        widget.bind('<ButtonPress>', hide, add='+')
        widget.bind('<Destroy>', hide, add='+')

    def _layout(self):
        tk,ttk=self.tk,self.ttk
        from ui.apple_ui import apply_dwm_chrome,attach_glass_bg

        # 1. 顶部 Apple macOS 磨砂工具栏（56px 固定高度 + Liquid Glass 分段胶囊轨道）
        self.top_nav_bar=tk.Frame(self.root,bg=NAV,height=56,padx=12)
        self.top_nav_bar.pack(side='top',fill='x')
        self.top_nav_bar.pack_propagate(False)
        tk.Frame(self.root,bg=LINE,height=1).pack(side='top',fill='x')

        brand=tk.Frame(self.top_nav_bar,bg=NAV)
        brand.pack(side='left',fill='y')
        self._brand_logo=tk.Canvas(brand,width=28,height=28,bg=NAV,highlightthickness=0,bd=0,takefocus=0)
        self._brand_logo.pack(side='left',pady=14)
        self._brand_logo._sw_logo_photo=None
        self._brand_logo.bind('<Destroy>',lambda _e:setattr(self._brand_logo,'_sw_logo_photo',None),add='+')
        self._refresh_brand_logo()
        self._brand_title_label=tk.Label(brand,text='SolidWorks AI',bg=NAV,fg=INK,font=(self.display_family,-13,'bold'))
        self._brand_title_label.pack(side='left',padx=(7,10))
        self.breadcrumb=tk.Label(brand,text=WORKSPACE_LABELS['home'],bg=NAV,fg=NAV_INK,font=(self.family,9),anchor='w')
        self._compact_brand=False
        def _on_top_nav_configure(event):
            w=getattr(event,'width',0)
            if w<=1:
                return
            if w<1080 and not self._compact_brand:
                self._brand_title_label.pack_forget()
                self._compact_brand=True
            elif w>=1100 and self._compact_brand:
                self._brand_title_label.pack(side='left',padx=(7,10))
                self._compact_brand=False
        self.top_nav_bar.bind('<Configure>',_on_top_nav_configure,add='+')

        # 分段导航胶囊轨道
        self.top_nav_track=tk.Frame(self.top_nav_bar,bg=NAV,padx=5,pady=4,highlightthickness=0,bd=0)
        self.top_nav_track.pack(side='left',padx=(4,8),pady=9)
        attach_glass_bg(
            self.top_nav_track,radius=13,
            fill_getter=lambda:NAV_TRACK,
            border_getter=lambda:LINE,
            parent_bg_getter=lambda:NAV,
            dark_getter=lambda:self.theme=='dark',
            shadow=False,top_highlight=False,shadow_pad=0,
        )

        def top_tab(text,command,keys=(),is_last=False):
            btn=self.button(self.top_nav_track,text,command,dark=True)
            btn._sw_in_top_bar=True
            btn._sw_radius=10
            btn._sw_quiet=True
            btn._sw_glass_style='flat'
            btn.configure(anchor='center',padx=8,pady=4,font=(self.family,-12))
            btn.pack(side='left',padx=(0,0 if is_last else 2))
            self._button_palette(btn,NAV_TRACK,NAV_INK,NAV_HOVER,NAV_ACTIVE,NAV_TRACK)
            for k in keys:self.nav_buttons[k]=btn
            return btn

        _top_pages=(('home', ('home',)), ('order', ('order',)), ('sheet', ('sheet',)),
                    ('resize', ('existing_part_resize', 'ql5050px')), ('delivery', ('unified',)), ('craft', ('craft',)))
        for idx, (page, keys) in enumerate(_top_pages):
            tb = top_tab(WORKSPACE_LABELS[page], lambda key=page: self.switch_page(key), keys, is_last=(idx==len(_top_pages)-1))
            self._attach_tooltip(tb, f'切换到「{WORKSPACE_LABELS[page]}」(Ctrl+{idx+1})')

        # 右侧清透玻璃动作胶囊区
        tools_menu=tk.Menu(self.top_nav_bar,tearoff=False)
        menu_button=self.button(self.top_nav_bar,'工具 ▾',lambda:self._popup_menu(menu_button,tools_menu),dark=True)
        menu_button._sw_radius=13;menu_button._sw_quiet=True;menu_button._sw_glass_style='clear'
        menu_button.configure(padx=8,pady=4,font=(self.family,-12))
        self._button_palette(menu_button,SURFACE,INK2,SURFACE2,SURFACE3,LINE_STRONG)
        menu_button.pack(side='right',pady=12)

        self.recent_menu=tk.Menu(self.top_nav_bar,tearoff=False,postcommand=self._populate_recent_menu)
        self.recent_menu_btn=self.button(self.top_nav_bar,'最近 ▾',lambda:self._popup_menu(self.recent_menu_btn,self.recent_menu),dark=True)
        self.recent_menu_btn._sw_radius=13;self.recent_menu_btn._sw_quiet=True;self.recent_menu_btn._sw_glass_style='clear'
        self.recent_menu_btn.configure(padx=8,pady=4,font=(self.family,-12))
        self._button_palette(self.recent_menu_btn,SURFACE,INK2,SURFACE2,SURFACE3,LINE_STRONG)
        self.recent_menu_btn.pack(side='right',padx=(0,4),pady=12)

        self.new_task_button=self.button(self.top_nav_bar,'新对话',self.new_task,dark=True)
        self.new_task_button._sw_radius=13;self.new_task_button._sw_quiet=True;self.new_task_button._sw_glass_style='clear'
        self.new_task_button.configure(padx=8,pady=4,font=(self.family,-12))
        self._button_palette(self.new_task_button,SURFACE,INK2,SURFACE2,SURFACE3,LINE_STRONG)
        self.new_task_button.pack(side='right',padx=(0,4),pady=12)

        self.ai_drawer_btn=self.button(self.top_nav_bar,'AI 助手',self.toggle_ai_drawer,dark=True)
        self.ai_drawer_btn._sw_radius=13;self.ai_drawer_btn._sw_quiet=True;self.ai_drawer_btn._sw_glass_style='clear'
        self.ai_drawer_btn.configure(padx=8,pady=4,font=(self.family,-12))
        self._button_palette(self.ai_drawer_btn,SURFACE,INK2,SURFACE2,SURFACE3,LINE_STRONG)
        self.ai_drawer_btn.pack(side='right',padx=(0,4),pady=12)

        self.preview_check_btn=self.button(self.top_nav_bar,'预览校核',self.run_active_page_preview_check,dark=True)
        self.preview_check_btn._sw_radius=13;self.preview_check_btn._sw_quiet=True;self.preview_check_btn._sw_glass_style='clear'
        self.preview_check_btn.configure(padx=9,pady=4,font=(self.family,-12,'bold'))
        self._button_palette(self.preview_check_btn,ACCENT_SOFT,ACCENT,SURFACE2,SURFACE3,ACCENT)
        self.preview_check_btn.pack(side='right',padx=(0,4),pady=12)

        self.sw_badge_frame=tk.Frame(self.top_nav_bar,bg=NAV,highlightthickness=0,bd=0,padx=10,pady=5)
        self.sw_badge_frame.pack(side='right',padx=(0,6),pady=12)
        attach_glass_bg(
            self.sw_badge_frame,radius=13,
            fill_getter=lambda:SURFACE,
            border_getter=lambda:LINE_STRONG,
            parent_bg_getter=lambda:NAV,
            dark_getter=lambda:self.theme=='dark',
            shadow=False,top_highlight=True,shadow_pad=0,
        )
        self.sw_session_menu=tk.Menu(self.top_nav_bar,tearoff=False,postcommand=self._populate_sw_session_menu)
        self.sw_badge_label=tk.Label(self.sw_badge_frame,text='○ 未配置 SW',bg=SURFACE,fg=INK2,font=(self.family,-11,'bold'),cursor='hand2')
        self.sw_badge_label.pack()
        self.sw_badge_label.bind('<Button-1>',lambda _e:self._popup_menu(self.sw_badge_frame,self.sw_session_menu))
        self._attach_tooltip(self.sw_badge_label,'点击管理 SolidWorks 会话状态（切窗 / 接管文档 / 关已保存文档）')
        self._attach_tooltip(self.preview_check_btn,'对当前页执行只读预检 / 预览校核（不写模型）')
        self._attach_tooltip(self.ai_drawer_btn,'展开或收起右侧 AI 工程助手抽屉 (Esc 关闭)')
        self._attach_tooltip(self.new_task_button,'开始新的对话与任务草稿')
        self._attach_tooltip(self.recent_menu_btn,'快速重开最近处理的订单/图纸/模型')
        self._attach_tooltip(menu_button,'打开全局工程工具箱、主题与设置菜单')

        self.ai_status.trace_add('write',self._sync_ai_chip)
        tools_menu.add_command(label='全局工程工具快搜 (Ctrl+K)…',command=self.open_command_palette)
        self.plugin_toolbox_menu=tk.Menu(tools_menu,tearoff=False,postcommand=self._populate_plugin_toolbox_menu)
        tools_menu.add_cascade(label='专业工程工具箱 (按工序)',menu=self.plugin_toolbox_menu)
        tools_menu.add_command(label='读取 SolidWorks 当前激活文档',command=self.sync_active_solidworks_doc)
        tools_menu.add_command(label='订单项目总档案 (保存 / 续做)…',command=self.open_order_project_hub_dialog)
        tools_menu.add_separator()
        tools_menu.add_command(label='模型连接',command=self.configure_ai)
        tools_menu.add_command(label='历史对话',command=self.open_chat_history)
        tools_menu.add_command(label='打开图纸或模型…', command=self.choose_generation_files)
        tools_menu.add_separator()
        tools_menu.add_command(label='单件建模参数…', command=lambda: self._open_tool(
            lambda: self.quick_task(self.values['kind'].get() if self.values['kind'].get() in
                                    ('sheet', 'roller', 'turned', 'tube') else 'sheet')))
        projects = tk.Menu(tools_menu, tearoff=False)
        for label, kind in (('封箱机项目', 'ql5050px'), ('统一项目交付', 'unified')):
            projects.add_command(label=label, command=lambda k=kind: self._open_tool(lambda: self.quick_task(k)))
        tools_menu.add_cascade(label='按项目配置运行', menu=projects)
        tools_menu.add_command(label='尺寸试改预检', command=lambda: self._open_tool(self.native_review))
        tools_menu.add_command(label='含尺寸与标题栏方案的出图…', command=lambda: self._open_tool(self.open_drawing))
        tools_menu.add_separator()
        tools_menu.add_command(label='切换浅色或深色', command=self.toggle_theme)
        tools_menu.add_command(label='当前运行详情', command=self.toggle_details)

        # 2. 全局持久化底部状态与实时进度栏（28px，全 6 页共享实时进度/停止/任务中心入口）
        tk.Frame(self.root,bg=LINE,height=1).pack(side='bottom',fill='x')
        self.global_status_bar=tk.Frame(self.root,bg=NAV,height=28,padx=12)
        self.global_status_bar.pack(side='bottom',fill='x')
        self.global_status_bar.pack_propagate(False)
        self.status_dot=tk.Canvas(self.global_status_bar,width=7,height=7,bg=NAV,highlightthickness=0)
        self.status_dot.pack(side='left',padx=(0,6));self._status_dot_item=self.status_dot.create_oval(0,0,6,6,fill=OK,outline='')
        self.global_search_btn=self.button(self.global_status_bar,'Ctrl+K 搜工具',self.open_command_palette,dark=True)
        self.global_search_btn._sw_radius=8;self.global_search_btn._sw_quiet=True;self.global_search_btn._sw_glass_style='flat'
        self.global_search_btn.configure(padx=7,pady=1,font=(self.family,8))
        self._button_palette(self.global_search_btn,NAV,INK2,NAV_HOVER,NAV_ACTIVE,NAV)
        self.global_search_btn.pack(side='right',pady=3)
        self.global_queue_btn=self.button(self.global_status_bar,'任务中心',self.show_queue,dark=True)
        self.global_queue_btn._sw_radius=8;self.global_queue_btn._sw_quiet=True;self.global_queue_btn._sw_glass_style='clear'
        self.global_queue_btn.configure(padx=8,pady=1,font=(self.family,8))
        self._button_palette(self.global_queue_btn,SURFACE,INK2,ACCENT_SOFT,SURFACE3,LINE)
        self.global_queue_btn.pack(side='right',padx=(0,6),pady=3)
        self._attach_tooltip(self.global_search_btn,'打开全局工程工具快搜 (Ctrl+K)')
        self._attach_tooltip(self.global_queue_btn,'打开任务队列与跨页面全局任务中心')
        self.live_exec_bar=tk.Frame(self.global_status_bar,bg=NAV)
        self.progress=ttk.Progressbar(self.live_exec_bar,mode='indeterminate',length=150)
        self.progress.pack(side='left',padx=(0,6),pady=1)
        self.live_elapsed_label=self.label(self.live_exec_bar,'',textvariable=self.live_elapsed_var,bg=NAV,color=INK2,size=8)
        self.live_elapsed_label.pack(side='left',padx=(0,6))
        self.live_stop_btn=self.button(self.live_exec_bar,'停止后续',self.stop_after_current,dark=True)
        self.live_stop_btn._sw_radius=8;self.live_stop_btn._sw_quiet=True;self.live_stop_btn._sw_glass_style='clear'
        self.live_stop_btn.configure(padx=7,pady=1,font=(self.family,8))
        self._button_palette(self.live_stop_btn,DANGER_SOFT,DANGER,SURFACE3,SURFACE3,DANGER_BORDER)
        self.live_stop_btn.pack(side='left')
        self.global_status_label=self.label(self.global_status_bar,'',textvariable=self.status,bg=NAV,color=MUTED,size=8,anchor='w')
        self.global_status_label.pack(side='left',fill='x',expand=True)

        # 3. 主工作体（左侧 74px 工程快捷坞 + 中央浅灰画布工作区 + 按需展开右抽屉）
        shell_body=tk.Frame(self.root,bg=BG)
        shell_body.pack(side='top',fill='both',expand=True)

        self.left_rail=tk.Frame(shell_body,bg=SURFACE_ELEVATED,width=74)
        self.left_rail.pack(side='left',fill='y')
        self.left_rail.pack_propagate(False)
        tk.Frame(shell_body,bg=LINE,width=1).pack(side='left',fill='y')

        def rail_group(text):
            tk.Label(self.left_rail,text=text,bg=SURFACE_ELEVATED,fg=INK3,font=(self.family,7,'bold'),anchor='center').pack(fill='x',pady=(8,2))

        def rail_btn(text,command,*,page_key=None,nav_key=None):
            b=self.button(self.left_rail,text,command,dark=True)
            b._sw_radius=10;b._sw_quiet=True;b._sw_in_top_bar=False;b._sw_glass_style='flat'
            b.configure(anchor='center',padx=4,pady=4,font=(self.family,8))
            self._button_palette(b,SURFACE_ELEVATED,INK2,SURFACE2,SURFACE3,SURFACE_ELEVATED)
            b.pack(fill='x',padx=6,pady=2)
            if page_key is not None:self._rail_buttons[page_key]=b
            if nav_key is not None:self.nav_buttons[nav_key]=b
            return b

        rail_group('联动')
        self._attach_tooltip(rail_btn('读 SW',self.sync_active_solidworks_doc),'读取并接管 SolidWorks 当前激活文档')
        self._attach_tooltip(rail_btn('任务',self.show_queue),'打开任务队列与全局任务中心')
        self._attach_tooltip(rail_btn('订单档',self.open_order_project_hub_dialog),'保存或恢复跨日订单项目总档案')
        tk.Frame(self.left_rail,bg=LINE,height=1).pack(fill='x',padx=10,pady=6)
        rail_group('专机')
        self._attach_tooltip(rail_btn('搜工具',self.open_command_palette),'搜索全部工程插件工具 (Ctrl+K)')
        self._attach_tooltip(rail_btn('参数',self.open_parametric_modeling,nav_key='parametric'),'打开参数化建模专机窗口')
        self._attach_tooltip(rail_btn('核验',self.open_resize_workbench,nav_key='resize_workbench'),'打开改型离线核验工作台')
        self.accessory_finder_rail_btn=rail_btn('找配件',self.open_accessory_finder_dialog)
        self._attach_tooltip(self.accessory_finder_rail_btn,'按规格检索外购配件与 3D 模型')
        tk.Frame(self.left_rail,bg=LINE,height=1).pack(fill='x',padx=10,pady=6)
        rail_group('系统')
        self._attach_tooltip(rail_btn('记录',self.show_logs),'查看运行记录并导出脱敏诊断包')
        self._attach_tooltip(rail_btn('环境',self.show_environment),'环境自检、SW 路径与超时恢复')
        self._attach_tooltip(rail_btn('外观',self.toggle_theme),'切换浅色 / 深色外观')

        workspace=tk.Frame(shell_body,bg=BG);workspace.pack(side='left',fill='both',expand=True)
        self.workspace=workspace
        self.ai_drawer_mode='overlay'
        self._applied_drawer_mode=None
        workspace.bind('<Configure>',self._sync_ai_drawer_layout,add='+')
        self._settings_width=320
        self.settings=tk.Frame(workspace,bg=WHITE,width=self._settings_width,highlightbackground=LINE,highlightthickness=1)
        self.settings.pack_propagate(False)
        self._settings_layout(self.settings)
        self.settings_sash=tk.Frame(workspace,bg=LINE,width=5,cursor='sb_h_double_arrow')
        self._bind_settings_sash()
        self.ai_drawer=tk.Frame(workspace,bg=AI_BG,width=340,highlightbackground=AI_BORDER,highlightthickness=1)
        self.ai_drawer.pack_propagate(False)
        self._ai_drawer_layout(self.ai_drawer)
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
        self.conversation=tk.Frame(self.feed_canvas,bg=BG,padx=4,pady=10)
        feed_window=self.feed_canvas.create_window((0,0),window=self.conversation,anchor='nw')
        self.welcome=tk.Frame(self.conversation,bg=BG)
        self.welcome.pack(fill='x',pady=(8,4))
        self.title=self.label(self.welcome,'打开你的图纸',size=20,bold=True,bg=BG,color=INK)
        self.title.pack()
        self.description=self.label(self.welcome,'拖入图纸或模型 → 点选零件 → 改参数 → 确认生成（结果不覆盖原件）',
                                    color=INK2,bg=BG,wraplength=600,justify='center')
        self.description.pack(pady=(4,0))
        hero_btns=tk.Frame(self.welcome,bg=BG)
        hero_btns.pack(pady=(8,0))
        open_drawing=self.button(hero_btns,'选择图纸或模型…',self.choose_generation_files,primary=True)
        open_drawing._sw_glass_style='primary'
        open_drawing.configure(padx=22,pady=7,font=(self.family,10,'bold'))
        open_drawing.pack(side='left')
        sync_sw_home=self.button(hero_btns,'读取 SW 当前文档',self.sync_active_solidworks_doc)
        sync_sw_home._sw_glass_style='clear'
        sync_sw_home.configure(padx=14,pady=7,font=(self.family,9))
        self._button_palette(sync_sw_home,SURFACE,INK2,ACCENT_SOFT,SURFACE3,LINE_STRONG)
        sync_sw_home.pack(side='left',padx=(8,0))

        # 首页信息卡片区（圆角液态玻璃 Bento 卡片）：SW 连接状态 + 项目统计 + 最近 3 条任务摘要
        info_row=tk.Frame(self.welcome,bg=BG)
        info_row.pack(fill='x',pady=(8,0),padx=36)
        info_row.columnconfigure(0,weight=1,uniform='home_cards')
        info_row.columnconfigure(1,weight=1,uniform='home_cards')
        # 左卡：SW 连接状态
        sw_outer,sw_card=self._shadow_card(info_row,padx=12,pady=7)
        sw_outer.grid(row=0,column=0,sticky='nsew',padx=(0,6))
        self.home_sw_status=self.label(sw_card,'',size=9,bold=True,bg=SURFACE)
        self.home_sw_status.pack(anchor='w')
        self.home_sw_detail=self.label(sw_card,'',size=8,color=MUTED,bg=SURFACE,wraplength=280,justify='left')
        self.home_sw_detail.pack(anchor='w',pady=(2,0))
        # 右卡：当前工作区与项目统计
        stats_outer,stats_card=self._shadow_card(info_row,padx=12,pady=7)
        stats_outer.grid(row=0,column=1,sticky='nsew',padx=(6,0))
        self.home_stats_title=self.label(stats_card,'工作区统计',size=9,bold=True,bg=SURFACE)
        self.home_stats_title.pack(anchor='w')
        self.home_stats_detail=self.label(stats_card,'',size=8,color=MUTED,bg=SURFACE,wraplength=280,justify='left')
        self.home_stats_detail.pack(anchor='w',pady=(2,0))
        # 整行卡片：最近任务摘要（最多 3 条）
        recent_outer,recent_card=self._shadow_card(self.welcome,padx=12,pady=7)
        recent_outer.pack(fill='x',pady=(6,0),padx=36)
        self.label(recent_card,'最近任务摘要',size=9,bold=True,bg=SURFACE).pack(anchor='w')
        self.home_recent_list=tk.Frame(recent_card,bg=SURFACE)
        self.home_recent_list.pack(fill='x',pady=(3,0))
        self.home_recent_bookmarks_bar=tk.Frame(recent_card,bg=SURFACE)
        self._seed_recent_tasks()
        self._update_home_dashboard()

        quick_row=tk.Frame(self.welcome,bg=BG)
        quick_row.pack(pady=(7,0))
        for q_key,q_lbl in (('order','① 订单预检'),('sheet','② 图纸转3D'),('resize','③ 模型改型'),('delivery','④ 出图交付')):
            qb=self.button(quick_row,q_lbl,lambda k=q_key:self.switch_page(k))
            qb.configure(padx=12,pady=4,font=(self.family,9))
            self._button_palette(qb,SURFACE,INK2,ACCENT_SOFT,SURFACE3,LINE_STRONG)
            qb.pack(side='left',padx=4)
        self.label(self.welcome,'Ctrl+1~6 切页 · Ctrl+K 搜工具 · Ctrl+Enter 发送 · Esc 关闭面板',
                   size=8,color=INK3,bg=BG).pack(pady=(5,0))
        composer_wrap=tk.Frame(center,bg=BG,pady=5);composer_wrap.grid(row=1,column=0,sticky='ew')
        self.composer_shadow=tk.Frame(composer_wrap,bg=BG,bd=0,highlightthickness=0)
        self.composer_shadow.pack(fill='x',padx=20)
        attach_glass_bg(
            self.composer_shadow,radius=18,
            fill_getter=lambda:SURFACE,
            border_getter=lambda:(ACCENT if getattr(self,'composer_focused',False) else LINE_STRONG),
            parent_bg_getter=lambda:BG,
            dark_getter=lambda:self.theme=='dark',
            shadow=True,top_highlight=True,shadow_pad=4,
        )
        self.composer_panel=tk.Frame(self.composer_shadow,bg=SURFACE,highlightthickness=0,bd=0,padx=12,pady=6)
        self.composer_panel.pack(fill='x',padx=(10,10),pady=(6,8))
        self.attachment=tk.StringVar(value='')
        self.attachment_row=tk.Frame(self.composer_panel,bg=SURFACE)
        self.attachment_label=self.label(self.attachment_row,'',textvariable=self.attachment,bg=SURFACE,color=INK2,
                                         anchor='w',size=9)
        self.attachment_label.pack(side='left')
        remove=self.button(self.attachment_row,'移除',lambda:self.values['source'].set(''))
        remove.configure(padx=7,pady=2)
        remove.pack(side='left',padx=(6,0))
        self.composer=tk.Text(self.composer_panel,height=1,width=1,wrap='word',relief='flat',bd=0,highlightthickness=0,
              bg=SURFACE,fg=INK,insertbackground=ACCENT,font=(self.family,10),padx=2,pady=4,undo=True,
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
        self.generate_button=self.button(tools,'＋ 对话附件',self.attach_to_chat)
        self.generate_button.configure(padx=12,pady=5);self.generate_button.pack(side='left')
        self.ai_chip=self.label(tools,self._ai_chip_text(),size=9,color=MUTED,bg=SURFACE)
        self.ai_chip.pack(side='left',padx=(10,0))
        state_line=tk.Frame(composer_wrap,bg=BG);state_line.pack(fill='x',padx=20,pady=(4,0))
        self.label(state_line,'Enter 发送 · Shift+Enter 换行 · 状态与实时进度见窗口底部',bg=BG,color=MUTED,size=8).pack(side='right')
        self.detail_window=None;self.log_widget=None
        self._queue_layout()
        self._sync_buttons()

        self._last_feed_pad=None
        self._last_feed_width=None
        def resize_feed(event):
            width=max(1,min(780,event.width-48))
            pad=max(12,(event.width-width)//2)
            self.feed_canvas.coords(feed_window,pad,0)
            self.feed_canvas.itemconfigure(feed_window,width=width)
            if pad!=self._last_feed_pad:
                self._last_feed_pad=pad
                self.composer_shadow.pack_configure(padx=pad)
                state_line.pack_configure(padx=pad)
            if width!=self._last_feed_width:
                self._last_feed_width=width
                self._fit_workspace(width)
        self.feed_canvas.bind('<Configure>',resize_feed)
        self.conversation.bind('<Configure>',lambda e:self.feed_canvas.configure(scrollregion=self.feed_canvas.bbox('all')))
        from ui.file_drop import enable_file_drop
        try:
            self.file_drop = enable_file_drop(self.root,
                (self.page_container,self.welcome,self.title,self.description,open_drawing,self.feed_canvas,self.composer_panel,self.composer,self.generate_button),
                self.accept_generation_files)
        except (OSError,self.tk.TclError) as error:
            self.journal.exception('file_drop_unavailable',error)
            self.file_drop=None
        if self.file_drop is None:
            self.description.configure(text='点击「选择图纸或模型」开始，也可以直接描述你的设计需求。')
        apply_dwm_chrome(self.root,self.theme,_THEMES[self.theme])
        if getattr(self,'queue_window',None) is not None:
            apply_dwm_chrome(self.queue_window,self.theme,_THEMES[self.theme])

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
        self.sheet_bend_rule_hint=tk.StringVar(value='留空 K 因子时按本厂扣除表匹配（2/3/4mm R1/90°）')
        self.sheet_bend_rule_label=self.label(sheet_parameters,'',size=8,color=MUTED,wraplength=265,justify='left',textvariable=self.sheet_bend_rule_hint)
        self.sheet_bend_rule_label.grid(row=6,column=0,columnspan=2,sticky='w',pady=(6,0))
        if hasattr(self.ctx,'add_craft_listener'):
            self.ctx.add_craft_listener(self._refresh_settings_bend_hint)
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

    def _queue_layout(self):
        tk,ttk=self.tk,self.ttk
        self.queue_window=tk.Toplevel(self.root);self.queue_window.title('任务队列与全局任务中心');self.queue_window.geometry('980x660');self.queue_window.minsize(800,520)
        self._style_toplevel(self.queue_window,bg=SURFACE)
        self.queue_window.protocol('WM_DELETE_WINDOW',self.queue_window.withdraw)
        top=tk.Frame(self.queue_window,bg=SURFACE,padx=20,pady=12);top.pack(side='top',fill='x')
        self.label(top,'任务队列',size=16,bold=True).pack(side='left')
        self.tk.Label(top,textvariable=self.queue_count,bg=SURFACE,fg=MUTED).pack(side='left',padx=12)
        self.clear_button=self.button(top,'清空',self.clear);self.clear_button.configure(padx=12,pady=4,font=(self.family,9));self.clear_button.pack(side='right')
        # 必须先 pack 底部操作条，确保任意窗口高度下「运行队列」与「停止」按钮永不被裁切！
        bottom=tk.Frame(self.queue_window,bg=SURFACE,padx=20,pady=12);bottom.pack(side='bottom',fill='x')
        tk.Frame(self.queue_window,bg=LINE,height=1).pack(side='bottom',fill='x')
        self.tk.Label(bottom,textvariable=self.summary,bg=SURFACE,fg=MUTED).pack(side='left')
        self.start_button=self.button(bottom,'运行队列',self.start,primary=True);self.start_button.configure(padx=16,pady=6,font=(self.family,9,'bold'));self.start_button.pack(side='right')
        self.stop_button=self.button(bottom,'当前任务后停止',self.stop_after_current);self.stop_button.configure(padx=12,pady=6,font=(self.family,9));self.stop_button.pack(side='right',padx=8)

        body=tk.Frame(self.queue_window,bg=SURFACE,padx=20);body.pack(side='top',fill='both',expand=True)
        self.table=ttk.Treeview(body,columns=('task','file','state'),show='headings',height=5,selectmode='browse')
        for key,label,width in [('task','任务',150),('file','文件 / 项目',460),('state','状态',170)]:
            self.table.heading(key,text=label,anchor='w');self.table.column(key,width=width,anchor='w',stretch=(key=='file'))
        self.table.pack(side='left',fill='both',expand=True);scroll=ttk.Scrollbar(body,command=self.table.yview);scroll.pack(side='right',fill='y');self.table.configure(yscrollcommand=scroll.set)
        self.empty=self.label(body,'暂无任务',color=MUTED);self.empty.place(relx=.5,rely=.5,anchor='center')
        self.table.tag_configure('failed',foreground=DANGER);self.table.tag_configure('review',foreground=WARN)
        self.table.tag_configure('stripe',background=STRIPE)

        # 全局跨页面任务中心（实时 SolidWorks 互斥状态 + 各产线历史记录）
        hist_wrap=tk.Frame(self.queue_window,bg=SURFACE,padx=20,pady=8);hist_wrap.pack(side='top',fill='both',expand=True)
        hist_hdr=tk.Frame(hist_wrap,bg=SURFACE);hist_hdr.pack(fill='x',pady=(2,2))
        btn_clean=self.button(hist_hdr,'清理已完成',self._clear_finished_task_history);btn_clean.configure(padx=10,pady=4,font=(self.family,9));btn_clean.pack(side='right')
        btn_logs=self.button(hist_hdr,'清理过期日志',self._cleanup_runtime_logs);btn_logs.configure(padx=10,pady=4,font=(self.family,9));btn_logs.pack(side='right',padx=(0,6))
        btn_open=self.button(hist_hdr,'打开所选目录',self._open_selected_history_dir);btn_open.configure(padx=10,pady=4,font=(self.family,9));btn_open.pack(side='right',padx=(0,6))
        self.label(hist_hdr,'全局任务中心（跨页面实时与历史）',size=12,bold=True).pack(side='left')
        self.cad_lock_status_var=tk.StringVar(value='○ 空闲 · 无正在执行的 SolidWorks 会话')
        self.tk.Label(hist_wrap,textvariable=self.cad_lock_status_var,bg=SURFACE,fg=MUTED,font=(self.family,8),anchor='w').pack(fill='x',pady=(0,6))
        hist_body=tk.Frame(hist_wrap,bg=SURFACE);hist_body.pack(fill='both',expand=True)
        self.history_tree=ttk.Treeview(hist_body,columns=('time','page','title','status','output'),show='headings',height=5,selectmode='browse')
        for key,label,width in [('time','时间',76),('page','来源页',86),('title','任务摘要',260),('status','状态',96),('output','输出目录',340)]:
            self.history_tree.heading(key,text=label,anchor='w');self.history_tree.column(key,width=width,anchor='w',stretch=(key in {'title','output'}))
        self.history_tree.pack(side='left',fill='both',expand=True)
        h_scroll=ttk.Scrollbar(hist_body,command=self.history_tree.yview);h_scroll.pack(side='right',fill='y')
        self.history_tree.configure(yscrollcommand=h_scroll.set)
        self.history_tree.tag_configure('running',foreground=ACCENT)
        self.history_tree.tag_configure('failed',foreground=DANGER)
        self.history_tree.tag_configure('finished',foreground=OK)
        self.history_tree.tag_configure('stripe',background=STRIPE)
        self.refresh_task_history()
        self.queue_window.withdraw()

    def _apply_queue_stripes(self):
        """为任务队列 Treeview 交替施加 stripe 斑马纹，保留 failed/review 语义色。"""
        if not hasattr(self,'table'):return
        try:
            self.table.tag_configure('stripe',background=STRIPE)
        except Exception:
            return
        for idx,iid in enumerate(self.table.get_children('')):
            raw=self.table.item(iid,'tags') or ()
            tags=[t for t in (raw if isinstance(raw,(list,tuple)) else (raw,)) if t and t!='stripe']
            if idx%2==1:tags.append('stripe')
            self.table.item(iid,tags=tuple(tags))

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
        self._invalidate();self._sync_buttons();self._refresh_settings_bend_hint()

    def _refresh_settings_bend_hint(self,*_):
        lbl=getattr(self,'sheet_bend_rule_label',None)
        var=getattr(self,'sheet_bend_rule_hint',None)
        if lbl is None or var is None:return
        try:
            if not lbl.winfo_exists():return
        except Exception:return
        if self.flat_only.get():
            var.set('平板无折弯模式：不套用折弯扣除 / K 因子。')
            lbl.configure(fg=MUTED);return
        raw_t=self.values['thickness'].get().strip()
        raw_r=self.values['radius'].get().strip()
        raw_a=self.values['angle'].get().strip()
        raw_k=self.values['k_factor'].get().strip()
        if not (raw_t and raw_r and raw_a):
            var.set('留空 K 因子时按本厂扣除表匹配；填写板厚/内R/角度后实时显示命中状态。')
            lbl.configure(fg=MUTED);return
        try:
            t_v,r_v,a_v=float(raw_t),float(raw_r),float(raw_a)
            if not (math.isfinite(t_v) and t_v>0 and math.isfinite(r_v) and r_v>0 and math.isfinite(a_v) and 0<a_v<180):
                raise ValueError('参数范围无效')
        except Exception:
            var.set('请输入有效板厚(>0)、内半径(>0)和折弯角度(0°~180°)。')
            lbl.configure(fg=WARN);return
        if raw_k:
            try:
                from ui.dialogs.sheet_bend_confirm_dialog import safe_convert_bend_parameters
                k_v=float(raw_k)
                conv=safe_convert_bend_parameters(thickness_mm=t_v,radius_mm=r_v,angle_degrees=a_v,k_factor=k_v)
                warns=list(conv.get('physical_warnings') or ())
                if warns:
                    var.set(f'⚠ 显式 K={k_v:g}：{warns[0]}')
                    lbl.configure(fg=DANGER)
                else:
                    var.set(f"显式 K={k_v:g} → BD={conv['bend_deduction_mm']:.2f}mm ({conv['deduction_factor']:.2f}×t) · BA={conv['bend_allowance_mm']:.2f}mm")
                    lbl.configure(fg=ACCENT)
            except Exception as exc:
                var.set(f'K 因子无效：{exc}')
                lbl.configure(fg=DANGER)
            return
        try:
            from factory_bend_rules import inspect_shop_bend_coverage
            cov=inspect_shop_bend_coverage(t_v,r_v,a_v,reverse=bool(self.flip.get()))
            if cov.get('status')=='ready':
                var.set(f"✓ 命中本厂扣除表：BD={cov['deduction_mm']:g}mm · BA={cov['bend_allowance_mm']:.2f}mm · 等效K={cov['equivalent_k']:.3f}")
                lbl.configure(fg=OK)
            else:
                var.set(f"⚠ 本厂扣除表未覆盖 ({t_v:g}mm/R{r_v:g}/{a_v:g}°) — 请填显式 K 因子或在「工艺参数」页确认新规则")
                lbl.configure(fg=WARN)
        except Exception:
            var.set('留空 K 因子时严格按本厂扣除表匹配，未覆盖将拦截确认。')
            lbl.configure(fg=MUTED)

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
        self._refresh_settings_bend_hint()
        if hasattr(self,'attachment'):
            name=Path(self.values['source'].get()).name
            self.attachment.set(name if len(name)<28 else name[:25]+'…')
            if name and not self.attachment_row.winfo_manager():
                self.attachment_row.pack(fill='x',before=self.composer,pady=(0,4))
            elif not name:self.attachment_row.pack_forget()

    def switch_mode(self,kind):
        if self.state['busy']:return
        self.values['kind'].set(kind);self.form_title.configure(text=MODES[kind][0])
        if kind in {'ql5050px', 'unified'}:
            self.part_selector.grid_remove()
        else:
            self.part_selector.grid()
            self.part_selector.set({'sheet':'钣金零件','roller':'滚筒零件','turned':'车削零件',
                                    'tube':'方管零件','parametric':'目标包络'}[kind])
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

    def attach_to_chat(self):
        from tkinter import filedialog
        selected = filedialog.askopenfilename(parent=self.root, title='选择本次对话的图纸或模型',
            filetypes=[('图纸和模型', '*.dxf *.dwg *.sldprt *.sldasm'), ('所有文件', '*.*')])
        if selected:
            self.values['source'].set(selected)
            self.journal.record('chat_attachment_selected', path=selected)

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
            self.row_ids.append(item);self._apply_queue_stripes();self.empty.place_forget();self.summary.set('任务已加入队列，准备好后点击运行。')
            self.queue_count.set(f"{len(self.state['jobs'])} 项待运行");self.status.set('就绪');self._sync_buttons()
            self._update_home_dashboard()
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
        if hasattr(self,'global_queue_btn') and self.global_queue_btn.winfo_exists():
            cnt=len(self.state.get('jobs') or ())
            if busy:
                self.global_queue_btn.configure(text='任务中心 · 运行中')
            elif cnt:
                self.global_queue_btn.configure(text=f'任务中心 · {cnt}')
            else:
                self.global_queue_btn.configure(text='任务中心')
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
        if hasattr(self.ctx,'acquire_cad_lock'):
            ok,reason=self.ctx.acquire_cad_lock(
                'desktop',
                f'工作台任务 ({len(jobs)} 项)',
                is_alive=lambda: bool(self.state.get('busy')),
            )
            if not ok:
                self.status.set(reason);self.summary.set(reason);return False
        import time as _time
        self.state['busy']=True
        self.running_jobs=jobs
        self.running_rows=list(self.row_ids) if from_queue else []
        self.queue_running=from_queue
        self._live_started_ts=_time.monotonic()
        self.live_elapsed_var.set('00:00')
        self.stop.clear();self._sync_buttons()
        try:
            self.journal.record('queue_started' if from_queue else 'generation_started',jobs=len(jobs))
            self.add_message('正在处理',f'{len(jobs)} 份输入，完成后在这里打开结果。')
            self.status.set(f'正在处理 · 0/{len(jobs)}');self.summary.set('正在生成，可在底部进度条查看实时阶段。')
            if hasattr(self,'live_exec_bar') and self.live_exec_bar.winfo_exists():
                self.live_exec_bar.pack(side='right',padx=(0,8),before=self.global_status_label)
            self.progress.configure(mode='indeterminate',value=0);self.progress.start(12)
            if len(jobs)==1 and jobs[0].get('kind')=='sheet' and 'sheet' in self.pages:
                sp=self.pages['sheet']
                if hasattr(sp,'on_generation_started'):
                    sp.on_generation_started(len(jobs[0].get('selected_labels') or ()))
            for item in self.running_rows:self.table.set(item,'state','待处理')
            def on_progress(idx,total,phase,payload):
                self.progress_events.put((idx,total,phase,payload))
            def worker():
                try:
                    report=run_batch(jobs,stop_requested=self.stop.is_set,on_progress=on_progress)
                    path=write_report(report,ROOT/'runtime/project-reports');self.messages.put((report,str(path)))
                except Exception as exc:self.messages.put(({'status':'failed','error':str(exc)},None))
            threading.Thread(target=worker,daemon=True).start()
        except Exception as exc:
            self.state['busy']=False
            self.running_jobs=[];self.running_rows=[];self.queue_running=False
            self._live_started_ts=None;self.live_elapsed_var.set('')
            try:self.progress.stop();self.live_exec_bar.pack_forget()
            except Exception:pass
            if hasattr(self.ctx,'release_cad_lock'):self.ctx.release_cad_lock('desktop')
            self.status.set('启动任务失败');self.summary.set(str(exc))
            self._sync_buttons()
            raise

    def stop_after_current(self):
        self.journal.record('queue_stop_requested')
        self.stop.set();self.summary.set('已请求停止；等待当前任务结束，未运行条目将保持未执行且不强制关闭 SolidWorks。')

    def poll(self):
        self._poll_ai()
        self._poll_sheet_preview()
        if self.state.get('busy') and getattr(self,'_live_started_ts',None) is not None:
            import time as _time
            el=max(0,int(_time.monotonic()-self._live_started_ts))
            self.live_elapsed_var.set(f'{el//60:02d}:{el%60:02d}')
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
                    elif phase=='worker_progress' and isinstance(payload,dict):
                        headline=str(payload.get('headline') or '')
                        if headline:
                            self.status.set(headline)
                            self.summary.set(headline)
                        if row_item and headline:
                            self.table.set(row_item,'state',headline[:32])
                        frac=float(payload.get('fraction') or 0.0)
                        if payload.get('total_parts',0)>0:
                            try:
                                if str(self.progress.cget('mode'))!='determinate':
                                    self.progress.stop()
                                    self.progress.configure(mode='determinate',maximum=100)
                                self.progress.configure(value=max(0,min(100,frac*100.0)))
                            except Exception:pass
                        if self.running_jobs[idx-1].get('kind')=='sheet' and 'sheet' in self.pages:
                            sp=self.pages['sheet']
                            if hasattr(sp,'on_live_generation_progress'):
                                sp.on_live_generation_progress(payload)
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
                    self._apply_queue_stripes()
                    if not rows:
                        for item in self.running_rows:self.table.set(item,'state',STATUS_LABELS.get(report.get('status'),'待复核'))
                    self.state['jobs'].clear();self.queue_running=False;self.running_rows=[]
                    self.queue_count.set(f'{len(rows)} 项结果')
                self.state['busy']=False;self._live_started_ts=None;self.live_elapsed_var.set('')
                try:self.progress.stop();self.progress.configure(mode='indeterminate',value=0);self.live_exec_bar.pack_forget()
                except Exception:pass
                desk_task_id=None
                if hasattr(self.ctx,'active_cad_job'):
                    aj=self.ctx.active_cad_job()
                    if isinstance(aj,dict) and aj.get('owner')=='desktop':desk_task_id=aj.get('task_id')
                if hasattr(self.ctx,'release_cad_lock'):self.ctx.release_cad_lock('desktop')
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
                elif any(r.get('status')=='failed' for r in rows):
                    first_failed=next(r for r in rows if r.get('status')=='failed')
                    summary_msg=summarize_row_failure(first_failed)
                elif report.get('error'):
                    summary_msg=summarize_row_failure({'error':str(report.get('error'))})
                else:
                    summary_msg='处理结束，请查看结果并做工程复核。'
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
                completed_jobs = self.running_jobs
                self.running_jobs=[]
                output_dir=rows[0].get('output_dir') if len(rows)==1 and ((rows[0].get('kind') in {'plate_variant','tube_parametric','roller_turned_parametric'} and rows[0].get('cad_verified') is True) or rows[0].get('sheet_delivery_verified') is True or rows[0].get('part_delivery_verified') is True or rows[0].get('batch_delivery_verified') is True) else None
                if len(rows)==1 and rows[0].get('output_dir') and Path(rows[0]['output_dir']).is_dir():
                    output_dir=rows[0]['output_dir']
                model_path=(rows[0].get('artifact') or {}).get('path') if len(rows)==1 else None
                result_entries=discover_result_entries(rows[0],report_path=path) if len(rows)==1 else None
                err_detail=extract_full_error_detail(rows[0]) if len(rows)==1 else (extract_full_error_detail({'status':report.get('status'),'error':report.get('error')}) if report.get('error') else None)
                card = self.add_message('执行结果 · '+translated,content or str(report.get('error','请在运行详情中查看完整记录。')),overview_source=overview_source,next_task=next_task,output_dir=output_dir,model_path=model_path,result_entries=result_entries,tube_handoff=tube_handoff,rt_handoff=rt_handoff,frame_review=frame_review,full_error_detail=err_detail)
                if len(rows) == 1 and completed_jobs:
                    self._add_sheet_retry(card, completed_jobs[0], rows[0])
                    if 'sheet' in self.pages and completed_jobs[0].get('kind') == 'sheet':
                        sheet_page = self.pages['sheet']
                        retry_list = retryable_sheet_labels(completed_jobs[0], rows[0])
                        retry_cb = (lambda j=completed_jobs[0], r=rows[0], lbs=retry_list: self._confirm_and_retry_sheet(j, r, lbs)) if retry_list else None
                        sheet_page.summary_var.set(summary_msg)
                        sheet_page.show_generation_result(
                            translated,
                            summary_msg,
                            entries=result_entries,
                            output_dir=output_dir,
                            retry_callback=retry_cb,
                            open_file_cb=self.open_result_file,
                            open_folder_cb=self.open_result_folder,
                        )
                if len(rows)>1:
                    for index, row in enumerate(rows):
                        entries=discover_result_entries(row,report_path=path)
                        folder=row.get('output_dir')
                        title=row.get('name') or '生成结果'
                        card = self.add_message(title,explain_task_result(row),result_entries=entries,
                                                output_dir=folder if folder and Path(folder).is_dir() else None,
                                                full_error_detail=extract_full_error_detail(row))
                        if index < len(completed_jobs):
                            self._add_sheet_retry(card, completed_jobs[index], row)
                if path:self.report_text+='报告位置：'+path+'\n'
                self._record_recent_task(report,rows,completed_jobs)
                if hasattr(self.ctx,'record_task_event'):
                    st_val='failed' if (report.get('error') or any(r.get('status') in {'failed','timed_out'} for r in rows)) else ('cancelled' if not_run_cnt else 'finished')
                    self.ctx.record_task_event(
                        'desktop',
                        f'首页工作台任务 ({len(rows)} 项)',
                        st_val,
                        output_dir=str(output_dir or ''),
                        detail=summary_msg,
                        task_id=desk_task_id,
                    )
                self._update_home_dashboard()
                self._notify_task_finished(translated,summary_msg,failed=bool(report.get('error') or any(r.get('status') in {'failed','timed_out'} for r in rows)))
                self._update_log();self._sync_buttons()
        except queue.Empty:pass
        self.poll_id=self.root.after(120,self.poll)

    def clear(self):
        if self.state['busy']:return
        self.state['jobs'].clear();self.row_ids=[]
        for item in self.table.get_children():self.table.delete(item)
        self.empty.place(relx=.5,rely=.60,anchor='center');self.queue_count.set('0 项待运行');self.summary.set('添加任务后，可在这里查看进度和结果。');self._sync_buttons()
        self._update_home_dashboard()

    def _bind_settings_sash(self):
        """绑定右侧任务参数面板分隔条拖拽调宽（260~560 px）。"""
        sash=self.settings_sash
        drag={'x':0,'w':self._settings_width}
        sash.bind('<Enter>',lambda _e:sash.configure(bg=ACCENT))
        sash.bind('<Leave>',lambda _e:sash.configure(bg=LINE))
        def on_press(event):
            drag['x']=event.x_root
            drag['w']=self._settings_width
        def on_drag(event):
            delta=drag['x']-event.x_root
            self.set_settings_width(drag['w']+delta)
        sash.bind('<ButtonPress-1>',on_press)
        sash.bind('<B1-Motion>',on_drag)

    def set_settings_width(self,width):
        """调整右侧任务参数面板宽度并限幅 [260, 560]。"""
        clamped=max(260,min(560,int(width)))
        self._settings_width=clamped
        if hasattr(self,'settings'):
            self.settings.configure(width=clamped)
        if hasattr(self,'package_hint'):
            self.package_hint.configure(wraplength=max(200,clamped-40))
        if hasattr(self,'sheet_preview_label'):
            self.sheet_preview_label.configure(wraplength=max(200,clamped-55))
        return clamped

    def _notify_task_finished(self,title,summary,*,failed=False,force=False):
        """长耗时任务结束提示音与最小化窗口闪烁（测试环境默认静音）。"""
        if not force and (os.environ.get('PYTEST_CURRENT_TEST') or os.environ.get('SW_AI_SILENT_NOTIFY')):
            return False
        if sys.platform=='win32':
            try:
                import winsound
                winsound.MessageBeep(winsound.MB_ICONHAND if failed else winsound.MB_ICONASTERISK)
            except Exception:
                pass
            try:
                if self.root.state()=='iconic' or self.root.focus_displayof() is None:
                    import ctypes
                    ctypes.windll.user32.FlashWindow(self.root.winfo_id(),True)
            except Exception:
                pass
        return True

    def toggle_settings(self):
        self.settings_open=not self.settings_open
        if self.settings_open:
            self.settings.configure(width=self._settings_width)
            self.settings.pack(side='right',fill='y',before=self.page_container)
            self.settings_sash.pack(side='right',fill='y',before=self.page_container)
        else:
            self.settings_sash.pack_forget()
            self.settings.pack_forget()

    def _ai_drawer_layout(self,parent):
        tk,ttk=self.tk,self.ttk
        from ui.apple_ui import attach_glass_bg
        head=tk.Frame(parent,bg=AI_BG,padx=14,pady=12);head.pack(fill='x')
        self.label(head,'AI 工程助手',size=11,bold=True,bg=AI_BG,color=AI_INK).pack(side='left')
        self.label(head,'',textvariable=self.ai_status,size=8,bg=AI_BG,color=AI_MUTED).pack(side='left',padx=(6,0))
        close_btn=self.button(head,'×',self.toggle_ai_drawer,dark=True)
        close_btn._sw_radius=10;close_btn._sw_quiet=True;close_btn._sw_glass_style='clear'
        close_btn.configure(padx=7,pady=2,font=(self.family,9))
        self._button_palette(close_btn,AI_CARD,AI_INK,SURFACE2,SURFACE3,AI_BORDER)
        close_btn.pack(side='right')
        cfg_btn=self.button(head,'配置',self.configure_ai,dark=True)
        cfg_btn._sw_radius=10;cfg_btn._sw_quiet=True;cfg_btn._sw_glass_style='clear'
        cfg_btn.configure(padx=9,pady=2,font=(self.family,8))
        self._button_palette(cfg_btn,AI_CARD,AI_INK,SURFACE2,SURFACE3,AI_BORDER)
        cfg_btn.pack(side='right',padx=(0,6))

        self.ai_context_var=tk.StringVar(value='当前选中：未选择零件或图纸')
        ctx_box=tk.Frame(parent,bg=AI_BG,padx=12,pady=10,highlightthickness=0,bd=0)
        ctx_box.pack(fill='x',padx=12,pady=(0,8))
        attach_glass_bg(ctx_box,radius=12,fill_getter=lambda:AI_CARD,border_getter=lambda:AI_BORDER,
                        parent_bg_getter=lambda:AI_BG,dark_getter=lambda:self.theme=='dark',shadow=True,shadow_pad=2)
        self.label(ctx_box,'✓ 当前工作区已读上下文',size=8,bold=True,bg=AI_CARD,color=ACCENT).pack(anchor='w',pady=(0,3))
        self.label(ctx_box,'',textvariable=self.ai_context_var,size=8,color=AI_INK,bg=AI_CARD,wraplength=290,justify='left').pack(anchor='w',fill='x')

        chip_box=tk.Frame(parent,bg=AI_BG,padx=12,pady=9,highlightthickness=0,bd=0)
        chip_box.pack(fill='x',padx=12,pady=(0,8))
        attach_glass_bg(chip_box,radius=12,fill_getter=lambda:AI_CARD,border_getter=lambda:AI_BORDER,
                        parent_bg_getter=lambda:AI_BG,dark_getter=lambda:self.theme=='dark',shadow=True,shadow_pad=2)
        self.label(chip_box,'快捷填入指令（仅填草稿，不直接写 CAD）',size=8,bold=True,bg=AI_CARD,color=AI_MUTED).pack(anchor='w',pady=(0,5))
        chip_row=tk.Frame(chip_box,bg=AI_CARD);chip_row.pack(fill='x')
        for c_lbl,c_txt in (
            ('解释识别依据','请解释当前选中件的识别依据与待确认项'),
            ('+20 mm 草稿','把当前选中件加长 20 mm'),
            ('核对折弯规则','核对当前板厚对应的本厂 R1/90° 每弯扣除值'),
        ):
            cb=self.button(chip_row,c_lbl,lambda t=c_txt:self._apply_ai_chip_prompt(t),dark=True)
            cb._sw_radius=10;cb._sw_quiet=True;cb._sw_glass_style='clear'
            cb.configure(padx=4,pady=3,font=(self.family,8))
            self._button_palette(cb,ACCENT_SOFT,ACCENT,SURFACE2,SURFACE3,LINE_STRONG)
            cb.pack(side='left',padx=(0,4))

        # 必须先 pack 底部输入框再 pack 中间 expand=True 日志区，否则输入框会被挤出可视区
        foot=tk.Frame(parent,bg=AI_BG,padx=12,pady=10);foot.pack(fill='x',side='bottom')
        self.ai_drawer_input=tk.Text(foot,height=3,wrap='word',bg=AI_CARD,fg=AI_INK,insertbackground=ACCENT,
                                     relief='flat',highlightbackground=AI_BORDER,highlightthickness=1,font=(self.family,9),padx=8,pady=7)
        self.ai_drawer_input.pack(fill='x',pady=(0,6))
        self.ai_drawer_input.bind('<Return>',self._drawer_on_return)
        self.ai_drawer_input.bind('<Shift-Return>',lambda _e:None)
        self.ai_drawer_input.bind('<Control-Return>',self._drawer_on_return)
        self.ai_drawer_input.bind('<Command-Return>',self._drawer_on_return)
        self.ai_drawer_input.bind('<KeyRelease>',lambda _e:self._sync_send_button())
        self.ai_drawer_send_btn=self.button(foot,'发送 ↑',self._send_drawer_ai,primary=True)
        self.ai_drawer_send_btn.pack(fill='x')

        log_wrap=tk.Frame(parent,bg=AI_BG);log_wrap.pack(fill='both',expand=True,padx=12)
        self.ai_drawer_log_wrap=log_wrap

        self._pending_ai_proposals=[]
        self.ai_proposal_diff_var=tk.StringVar(value='')
        self.ai_proposal_frame=tk.Frame(parent,bg=AI_BG,padx=12,pady=10,highlightthickness=0,bd=0)
        attach_glass_bg(self.ai_proposal_frame,radius=12,fill_getter=lambda:AI_CARD,border_getter=lambda:ACCENT,
                        parent_bg_getter=lambda:AI_BG,dark_getter=lambda:self.theme=='dark',shadow=True,shadow_pad=2)
        self.label(self.ai_proposal_frame,'✦ 建议参数回填草稿（需确认，不写 CAD）',size=8,bold=True,bg=AI_CARD,color=ACCENT).pack(anchor='w',pady=(0,4))
        self.label(self.ai_proposal_frame,'',textvariable=self.ai_proposal_diff_var,size=8,bg=AI_CARD,color=AI_INK,wraplength=290,justify='left').pack(anchor='w',fill='x',pady=(0,6))
        prop_btns=tk.Frame(self.ai_proposal_frame,bg=AI_CARD);prop_btns.pack(fill='x')
        self.ai_apply_proposal_btn=self.button(prop_btns,'应用到当前表单（预览态）',self.apply_pending_ai_proposals,primary=True)
        self.ai_apply_proposal_btn.configure(padx=9,pady=3,font=(self.family,8,'bold'))
        self.ai_apply_proposal_btn.pack(side='left')
        self.ai_dismiss_proposal_btn=self.button(prop_btns,'忽略',self.dismiss_ai_proposals,dark=True)
        self.ai_dismiss_proposal_btn._sw_radius=8;self.ai_dismiss_proposal_btn._sw_quiet=True;self.ai_dismiss_proposal_btn._sw_glass_style='clear'
        self.ai_dismiss_proposal_btn.configure(padx=8,pady=3,font=(self.family,8))
        self._button_palette(self.ai_dismiss_proposal_btn,AI_BG,AI_MUTED,SURFACE2,SURFACE3,AI_BORDER)
        self.ai_dismiss_proposal_btn.pack(side='right')

        self.ai_drawer_log=tk.Text(log_wrap,bg=AI_CARD,fg=AI_INK,relief='flat',wrap='word',padx=10,pady=9,
                                   font=(self.family,9),highlightbackground=AI_BORDER,highlightthickness=1,state='disabled')
        self.ai_drawer_log.pack(side='left',fill='both',expand=True)
        dscroll=ttk.Scrollbar(log_wrap,orient='vertical',command=self.ai_drawer_log.yview);dscroll.pack(side='right',fill='y')
        self.ai_drawer_log.configure(yscrollcommand=dscroll.set)

    def _apply_ai_chip_prompt(self,text):
        if self.ai_busy or not hasattr(self,'ai_drawer_input'):return
        self.ai_drawer_input.delete('1.0','end')
        self.ai_drawer_input.insert('1.0',text)
        self.ai_drawer_input.focus_set()
        self._sync_send_button()

    def _sync_ai_drawer_layout(self,_event=None):
        if not getattr(self,'ai_drawer_open',False) or not hasattr(self,'ai_drawer'):
            return
        ws=getattr(self,'workspace',None)
        ws_w=int(ws.winfo_width() or 0) if ws is not None else 0
        root_w=int(self.root.winfo_width() or 0)
        w=max(ws_w,root_w)
        want='docked' if w>=1320 else 'overlay'
        self.ai_drawer_mode=want
        if want==getattr(self,'_applied_drawer_mode',None) and self.ai_drawer.winfo_ismapped():
            if want=='overlay':self.ai_drawer.lift()
            return
        if want=='docked':
            self.ai_drawer.place_forget()
            self.ai_drawer.pack(side='right',fill='y',before=self.page_container)
        else:
            self.ai_drawer.pack_forget()
            self.ai_drawer.place(relx=1.0,rely=0.0,relheight=1.0,width=340,anchor='ne')
            self.ai_drawer.lift()
        self._applied_drawer_mode=want

    def toggle_ai_drawer(self):
        self.ai_drawer_open=not self.ai_drawer_open
        if self.ai_drawer_open:
            if not self.saved_drawer_messages and self.saved_messages:
                for row in self.saved_messages:
                    if isinstance(row,dict) and row.get('title') is not None:
                        self._append_ai_drawer_log(row['title'],row.get('body',''))
            self._refresh_ai_drawer_context()
            self._applied_drawer_mode=None
            self._sync_ai_drawer_layout()
            self._sync_send_button()
        else:
            self._applied_drawer_mode=None
            self.ai_drawer.pack_forget()
            self.ai_drawer.place_forget()
        self._sync_ai_drawer_button()

    def extract_ai_form_proposals(self,text):
        raw=str(text or '').strip()
        if not raw:return []
        active=getattr(self,'active_page_key','home')
        proposals=[]
        seen_fields=set()

        def read_old(target_page,var_name):
            p=getattr(self,'pages',{}).get(target_page)
            v=getattr(p,var_name,None) if p is not None else None
            if v is not None and hasattr(v,'get'):
                cur=str(v.get()).strip()
                return cur if cur else '空'
            return '当前值'

        for block in re.findall(r'```sw_proposal\s*(.*?)\s*```',raw,flags=re.S):
            try:
                parsed=json.loads(block)
            except Exception:
                continue
            items=parsed if isinstance(parsed,list) else [parsed]
            for it in items:
                if not isinstance(it,dict):continue
                field=str(it.get('field') or '').strip()
                new_val=str(it.get('new_value') or '').strip()
                if not field or not new_val or field in seen_fields:continue
                target_page=str(it.get('target_page') or ('sheet' if field=='thickness_var' and active=='sheet' else 'delivery'))
                proposals.append({
                    'field':field,
                    'label':str(it.get('label') or field),
                    'target_page':target_page,
                    'old_value':read_old(target_page,field),
                    'new_value':new_val,
                })
                seen_fields.add(field)

        rules=(
            ('shop_order_var','订单号','delivery',r'(?:订单号|订单编号)\s*(?:改为|改成|设为|为|[:：])\s*([A-Za-z0-9_\-\.]+)'),
            ('shop_rev_var','交付版次','delivery',r'(?:交付版次|版次|版本)\s*(?:改为|改成|设为|为|[:：])\s*([A-Za-z0-9_\-\.]+)'),
            ('sets_qty_var','生产套数','delivery',r'(?:生产套数|套数)\s*(?:改为|改成|设为|为|[:：])\s*(\d+)'),
            ('five_machine_var','机器名称','delivery',r'(?:机器名称|机名)\s*(?:改为|改成|设为|为|[:：])\s*([^\n，,。；;]+)'),
            ('drawing_prefix_var','图号前缀','craft',r'(?:图号前缀)\s*(?:改为|改成|设为|为|[:：])\s*([A-Za-z0-9_\-\.]+)'),
            ('bar_stock_var','定尺型材 (mm)','craft',r'(?:定尺型材|型材定尺)\s*(?:改为|改成|设为|为|[:：])\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?'),
            ('part_target_var','目标总长 (mm)','resize',r'(?:目标总长)\s*(?:改为|改成|设为|为|[:：])\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?'),
        )
        for field,label,target_page,pat in rules:
            if field in seen_fields:continue
            m=re.search(pat,raw)
            if m:
                val=m.group(1).strip()
                if val:
                    proposals.append({
                        'field':field,'label':label,'target_page':target_page,
                        'old_value':read_old(target_page,field),'new_value':val,
                    })
                    seen_fields.add(field)

        thk_m=re.search(r'(?:钣金板厚|板厚)\s*(?:改为|改成|设为|为|[:：])\s*(\d+(?:\.\d+)?)\s*(?:mm|毫米)?',raw,flags=re.I)
        if thk_m:
            t_page='sheet' if active=='sheet' else 'delivery'
            t_field='thickness_var' if t_page=='sheet' else 'five_thickness_var'
            if t_field not in seen_fields:
                proposals.append({
                    'field':t_field,'label':'钣金板厚 (mm)','target_page':t_page,
                    'old_value':read_old(t_page,t_field),'new_value':thk_m.group(1).strip(),
                })
        return proposals

    def show_ai_proposals(self,proposals):
        items=[dict(p) for p in (proposals or ()) if isinstance(p,dict) and p.get('field')]
        self._pending_ai_proposals=items
        if not hasattr(self,'ai_proposal_frame'):return
        if not items:
            self.dismiss_ai_proposals();return
        lines=[f"• {p['label']}：{p.get('old_value','')} → {p['new_value']}" for p in items]
        self.ai_proposal_diff_var.set('\n'.join(lines))
        if not self.ai_proposal_frame.winfo_ismapped():
            self.ai_proposal_frame.pack(fill='x',padx=12,pady=(0,8),before=self.ai_drawer_log_wrap)

    def dismiss_ai_proposals(self):
        self._pending_ai_proposals=[]
        if hasattr(self,'ai_proposal_frame') and self.ai_proposal_frame.winfo_ismapped():
            self.ai_proposal_frame.pack_forget()

    def apply_pending_ai_proposals(self):
        items=list(getattr(self,'_pending_ai_proposals',()) or ())
        if not items:return
        applied_notes=[]
        for p in items:
            t_page=str(p.get('target_page') or 'delivery')
            field=str(p.get('field') or '')
            new_val=str(p.get('new_value') or '')
            page=self.pages.get(t_page)
            if page is None or getattr(self,'active_page_key','home')!=t_page:
                page=self.switch_page(t_page)
            if t_page=='sheet' and field=='thickness_var' and hasattr(page,'set_explicit_thickness'):
                page.set_explicit_thickness(new_val)
            else:
                var=getattr(page,field,None)
                if var is not None and hasattr(var,'set'):
                    var.set(new_val)
                if hasattr(page,'confirmed_var'):
                    try:page.confirmed_var.set(False)
                    except Exception:pass
            applied_notes.append(f"{p.get('label',field)}：{p.get('old_value','')} → {new_val}")
        self.dismiss_ai_proposals()
        self._refresh_ai_drawer_context()
        applied_text='\n'.join(applied_notes)+'\n未启动 SolidWorks，请人工核对后执行生成。'
        self.add_message('已回填表单（预览态）',applied_text)
        self._append_ai_drawer_log('已回填表单（预览态）',applied_text)
        self.status.set('已将 AI 建议参数填入表单（预览态 · 未写入 CAD）')
        self.journal.record('ai_form_proposals_applied',count=len(applied_notes))

    def _refresh_ai_drawer_context(self):
        if not hasattr(self,'ai_context_var'):return
        source,ctx=self._build_ai_workbench_context()
        page_key=ctx.get('active_page','home')
        if page_key=='order':
            oc=ctx.get('order_context') or {}
            folder=oc.get('folder') or ''
            folder_name=Path(folder).name if folder else '未选择订单目录'
            if oc.get('scanned'):
                sel_name=oc.get('selected_name') or '未选行'
                self.ai_context_var.set(
                    f"当前订单：{folder_name} · 共 {oc.get('file_count',0)} 份文件（待核 {oc.get('review_count',0)} / 3D模型 {oc.get('model_count',0)}）\n"
                    f"当前选中：{sel_name} · 支持批量送出图与自定义属性核查。"
                )
            else:
                self.ai_context_var.set(f"当前订单：{folder_name}\n选择订单文件夹并预检后，可在此一键问询缺件、断链或流转建议。")
        elif page_key=='sheet':
            sel=(ctx.get('sheet_selection') or {}).get('selected_part')
            if sel:
                b=sel.get('bounds_mm') or []
                dim=f"{b[2]-b[0]:g}×{b[3]-b[1]:g} mm" if len(b)==4 else ''
                draft=sel.get('draft_length_mm')
                thk=sel.get('thickness_mm')
                thk_line=(f"板厚：{thk:g} mm ({sel.get('thickness_source') or '图面'})" if thk is not None else '板厚：待定')
                draft_line=(f"\n当前长度草稿：{draft} mm" if draft else '')
                self.ai_context_var.set(
                    f"已选零件：{sel.get('part_no')} ({sel.get('part_type')}) {dim}\n{thk_line}{draft_line}"
                )
            else:
                self.ai_context_var.set(f"当前图纸：{Path(source).name if source else '未打开图纸'}\n点选画布中的零件即可对其提问或下发改尺寸草稿。")
        elif page_key=='resize':
            rs=ctx.get('resize_selection') or {}
            sub=rs.get('active_mode','part')
            if sub=='machine':
                asm_name=Path(rs['asm_source']).name if rs.get('asm_source') else '未选总装'
                mate_info=rs.get('mate_audit_summary') or '尚未执行配合孔审计'
                self.ai_context_var.set(f"整机改型：{asm_name}\n{mate_info}")
            elif sub=='batch_part':
                cnt=int(rs.get('batch_count') or 0)
                self.ai_context_var.set(f"批量零件改型：已加载 {cnt} 件 .SLDPRT\n可先批量读取尺寸预览，再按统一或单件目标长度生成副本。")
            else:
                src_name=Path(rs['source']).name if rs.get('source') else '未选择原件'
                prev=rs.get('measured') or {}
                cur_len=prev.get('current_length_mm')
                self.ai_context_var.set(
                    f"当前原件：{src_name}" + (f" · 实测总长 {cur_len:g} mm" if isinstance(cur_len,(int,float)) else '')
                    + (f"\n目标总长：{rs['target_length']} mm · 接口策略：{rs.get('policy','')}" if rs.get('target_length') else '\n可执行如「把这根滚筒加长 20 mm」写入待核对草稿。')
                )
        elif page_key=='delivery':
            dc=ctx.get('delivery_context') or {}
            m_cnt=int(dc.get('model_count') or 0)
            ord_no=dc.get('order') or '未填订单号'
            rev=dc.get('revision') or 'R01'
            sets=dc.get('sets_qty') or '1'
            bom_cnt=int(dc.get('bom_count') or 0)
            gate_txt=dc.get('gate_summary') or '放行红绿灯待检'
            self.ai_context_var.set(
                f"出图交付：{ord_no} ({rev} · {sets}套) · 模型 {m_cnt} 件 / BOM {bom_cnt} 行\n{gate_txt}"
            )
        elif page_key=='craft':
            cc=ctx.get('craft_context') or {}
            self.ai_context_var.set(
                f"本厂工艺：折弯规则 {cc.get('confirmed_rules',0)}/{cc.get('total_rules',0)} 已确认 · 默认材料 {cc.get('default_material','-')}\n"
                f"整板 {cc.get('stock_sheet','-')} mm · 定尺型材 {cc.get('bar_stock_mm','6000')} mm"
            )
        else:
            self.ai_context_var.set(f"当前来源：{Path(source).name if source else '未选择文件'}\n可切换 Magpie 免费对话模型解释识别依据或生成改型草稿。")

    def _clear_ai_drawer_log(self):
        self.saved_drawer_messages=[]
        self.dismiss_ai_proposals()
        if not hasattr(self,'ai_drawer_log') or not self.ai_drawer_log.winfo_exists():return
        self.ai_drawer_log.configure(state='normal')
        self.ai_drawer_log.delete('1.0','end')
        self.ai_drawer_log.configure(state='disabled')

    def _append_ai_drawer_log(self,title,body,*,persist=True):
        if persist:
            self.saved_drawer_messages.append({'title':str(title),'body':str(body)})
        if not hasattr(self,'ai_drawer_log') or not self.ai_drawer_log.winfo_exists():return
        self.ai_drawer_log.configure(state='normal')
        self.ai_drawer_log.insert('end',f"【{title}】\n{body}\n\n")
        self.ai_drawer_log.see('end')
        self.ai_drawer_log.configure(state='disabled')

    def _drawer_on_return(self,_event=None):
        from ui.windows_ime import is_composing
        if self.ai_busy or is_composing(self.ai_drawer_input.winfo_id()):
            return 'break'
        return self._send_drawer_ai()

    def _send_drawer_ai(self):
        if self.ai_busy:
            self.ai_cancel.set();self.status.set('已请求停止，等待当前 API 调用结束。');return 'break'
        if self.state['busy']:return 'break'
        text=self.ai_drawer_input.get('1.0','end').strip()
        if not text:return 'break'
        if self._dispatch_instruction(text,from_drawer=True):
            self.ai_drawer_input.delete('1.0','end')
            self._sync_send_button()
        return 'break'

    def show_queue(self):
        self.refresh_task_history()
        self.queue_window.deiconify();self.queue_window.lift()
        try:
            from ui.apple_ui import apply_dwm_chrome
            apply_dwm_chrome(self.queue_window,self.theme,_THEMES[self.theme])
        except Exception:pass

    def refresh_task_history(self):
        """刷新全局跨页面任务中心（互斥锁状态 + 历史明细表）。"""
        if not hasattr(self,'ctx') or not hasattr(self,'cad_lock_status_var'):
            return
        try:
            job=self.ctx.active_cad_job() if hasattr(self.ctx,'active_cad_job') else None
            if isinstance(job,dict):
                self.cad_lock_status_var.set(f"● 运行中：{job.get('description','')}（{job.get('owner','')}）")
            elif hasattr(self.ctx,'external_cad_busy') and self.ctx.external_cad_busy():
                self.cad_lock_status_var.set('● 外部占用：当前 CAD 锁由外部进程（MCP/CLI）持有')
            else:
                self.cad_lock_status_var.set('○ 空闲 · 无正在执行的 SolidWorks 会话')
            if not hasattr(self,'history_tree') or not self.history_tree.winfo_exists():
                return
            for iid in self.history_tree.get_children(''):
                self.history_tree.delete(iid)
            owner_labels={'desktop':'工作台首页','order':'订单预检','sheet':'钣金改尺寸','resize':'模型改型','delivery':'出图与交付','craft':'工艺参数','relocate':'模型引用修复','binder':'总装母体映射'}
            status_labels={'running':'运行中','finished':'已完成','failed':'失败','cancelled':'已中止','needs_review':'待复核','interrupted':'上次中断'}
            rows=self.ctx.list_task_history() if hasattr(self.ctx,'list_task_history') else []
            for idx,row in enumerate(rows):
                st=str(row.get('status') or '')
                tags=[st] if st in {'running','failed','finished'} else []
                if idx%2==1:tags.append('stripe')
                self.history_tree.insert(
                    '',
                    'end',
                    iid=str(row.get('id') or idx),
                    values=(
                        row.get('updated_at') or row.get('started_at') or '',
                        owner_labels.get(row.get('owner',''),row.get('owner','')),
                        row.get('title',''),
                        status_labels.get(st,st),
                        row.get('output_dir') or row.get('detail') or '',
                    ),
                    tags=tuple(tags),
                )
        except Exception:
            pass

    def _clear_finished_task_history(self):
        if hasattr(self,'ctx') and hasattr(self.ctx,'clear_finished_task_history'):
            self.ctx.clear_finished_task_history()
            self.refresh_task_history()

    def _cleanup_runtime_logs(self):
        if not hasattr(self,'ctx') or not hasattr(self.ctx,'cleanup_runtime_logs'):
            return
        res=self.ctx.cleanup_runtime_logs(keep_runs=50)
        removed=int(res.get('removed_files',0))
        mb=res.get('removed_bytes',0)/(1024*1024)
        self.status.set(f'已清理 {removed} 个过期运行日志文件（释放 {mb:.2f} MB）')
        self.journal.record('runtime_logs_cleaned',**res)

    def _open_selected_history_dir(self):
        from tkinter import messagebox
        if not hasattr(self,'history_tree'):return
        sel=self.history_tree.selection()
        if not sel:return
        vals=self.history_tree.item(sel[0],'values') or ()
        out_dir=str(vals[4] or '').strip() if len(vals)>=5 else ''
        if not out_dir or not Path(out_dir).exists():
            messagebox.showinfo('暂无可用目录','所选记录尚未绑定可打开的本地输出目录。',parent=self.queue_window);return
        try:
            self.ctx.open_in_explorer(out_dir)
        except Exception as exc:
            messagebox.showerror('打开目录失败',str(exc),parent=self.queue_window)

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
        self._clear_ai_drawer_log()
        for key in ('source','output','thickness','radius','angle','k_factor'):self.values[key].set('')
        self.composer.delete('1.0','end');self.placeholder_visible=False;self._composer_blur()
        self.welcome.pack(fill='x',pady=(24,14));self._update_home_dashboard();self.feed_canvas.yview_moveto(0);self.status.set('就绪');self._save_workspace()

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
        if hasattr(self,'ai_drawer_send_btn'):
            d_has=bool(self.ai_drawer_input.get('1.0','end-1c').strip())
            self.ai_drawer_send_btn.configure(
                state='normal' if not self.state['busy'] and (d_has or self.ai_busy) else 'disabled',
                text='停止 ■' if self.ai_busy else '发送 ↑')

    def _composer_changed(self,_event=None):
        if not self.composer.edit_modified():return
        self.composer.edit_modified(False)
        self._resize_composer()
        self._sync_send_button()

    def _resize_composer(self):
        if getattr(self,'placeholder_visible',False):
            height=2
        elif int(self.composer.winfo_width() or 0)<80:
            txt=self.composer.get('1.0','end-1c')
            height=max(2,min(6,len(txt.split('\n'))))
        else:
            lines=self.composer.count('1.0','end-1c','displaylines')
            height=max(2,min(6,1+(lines[0] if lines else 0)))
        if int(self.composer.cget('height'))!=height:self.composer.configure(height=height)

    def _composer_focus(self,event=None):
        self.composer_focused=True
        if hasattr(self,'composer_shadow') and hasattr(self.composer_shadow,'_refresh_glass'):
            self.composer_shadow._refresh_glass()
        if self.placeholder_visible:
            self.composer.delete('1.0','end');self.composer.configure(fg=INK);self.placeholder_visible=False

    def _composer_blur(self,event=None):
        if event is not None:self.composer_focused=False
        if hasattr(self,'composer_shadow') and hasattr(self.composer_shadow,'_refresh_glass'):
            self.composer_shadow._refresh_glass()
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

    def add_message(self,title,body,*,request=None,overview_source=None,next_task=None,output_dir=None,model_path=None,result_entries=None,tube_handoff=None,rt_handoff=None,frame_review=None,full_error_detail=None):
        from ui.apple_ui import attach_glass_bg
        stick_to_end=self.feed_canvas.yview()[-1]>=.98 or title=='你'
        self.welcome.pack_forget()
        mine=title=='你'
        background=ACCENT_SOFT if mine else SURFACE
        card=self.tk.Frame(self.conversation,bg=BG,highlightthickness=0,bd=0,padx=18,pady=12 if mine else 14)
        attach_glass_bg(
            card,radius=16,
            fill_getter=lambda m=mine:(ACCENT_SOFT if m else SURFACE),
            border_getter=lambda m=mine:(ACCENT if m else LINE),
            parent_bg_getter=lambda:BG,
            dark_getter=lambda:self.theme=='dark',
            shadow=True,top_highlight=True,shadow_pad=3,
        )
        card.pack(anchor='e' if mine else 'w',pady=(0,13),padx=(62,3) if mine else (3,26))
        self.chat_cards.append(card)
        title_label=self.label(card,title,size=9,bold=True,color=ACCENT,bg=background)
        if not mine:title_label.pack(anchor='w',pady=(0,5))
        width=self._bubble_wrap(self.feed_canvas.winfo_width())
        body_label=self.label(card,body,size=10,bg=background,justify='left',anchor='w',wraplength=width,cursor='xterm')
        body_label.pack(anchor='w',fill='x',pady=(2,0))
        for widget in (card,body_label,title_label):
            for sequence in ('<Button-3>','<Button-2>'):widget.bind(sequence,lambda event,text=body:self._copy_menu(event,text))
        if full_error_detail:
            err_holder=[None]
            btn_holder=[None]
            def _toggle_full_err():
                txt=err_holder[0]
                btn=btn_holder[0]
                if txt is None:
                    txt=self.tk.Text(
                        card,height=8,wrap='word',relief='flat',bd=0,
                        bg=DANGER_SOFT,fg=DANGER,highlightbackground=DANGER_BORDER,highlightthickness=1,
                        font=(self.utility_family,8),padx=8,pady=6,
                    )
                    txt.insert('1.0',str(full_error_detail))
                    txt.configure(state='disabled')
                    txt.pack(anchor='w',fill='x',pady=(6,0),after=btn)
                    err_holder[0]=txt
                    btn.configure(text='收起完整错误 ▴')
                elif txt.winfo_ismapped():
                    txt.pack_forget()
                    btn.configure(text='展开完整错误 ▾')
                else:
                    txt.pack(anchor='w',fill='x',pady=(6,0),after=btn)
                    btn.configure(text='收起完整错误 ▴')
            err_btn=self.button(card,'展开完整错误 ▾',_toggle_full_err)
            err_btn.configure(padx=10,pady=3,font=(self.family,8))
            self._button_palette(err_btn,DANGER_SOFT,DANGER,DANGER_BORDER,SURFACE3,DANGER_BORDER)
            btn_holder[0]=err_btn
            err_btn.pack(anchor='w',pady=(8,0))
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
                btn=self.button(entry_bar,btn_label,lambda p=target_file: p and self.open_result_file(p))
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

    def _confirm_and_retry_sheet(self, job, row, labels, button=None):
        from tkinter import messagebox
        from uuid import uuid4
        if self.state['busy'] or any(self.pages[k].is_busy() for k in ('order', 'resize', 'delivery') if k in self.pages):
            self.status.set('请等当前操作结束后再重试。')
            return
        source = Path(job['source'])
        folder = Path(job['output_dir']).parent / f'{source.stem}-重试-{uuid4().hex[:8]}'
        prompt = f'原图：{source}\n失败件：{"、".join(labels)}\n新结果目录：{folder}\n\n按原工艺重新生成这些零件？'
        if not messagebox.askyesno('确认重试失败件', prompt, parent=self.root):
            return
        try:
            new_job = confirm_sheet_retry(job, row, labels, folder)
        except (OSError, ValueError, RuntimeError) as exc:
            messagebox.showerror('无法重试', str(exc), parent=self.root)
            return
        if button is not None:
            button.configure(state='disabled')
        self.start([new_job])

    def _add_sheet_retry(self, card, job, row):
        labels = retryable_sheet_labels(job, row)
        if not labels:
            return
        button = self.button(card, f'仅重试失败件（{len(labels)}）', lambda: self._confirm_and_retry_sheet(job, row, labels, button))
        button.pack(anchor='w', pady=(8, 0))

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

    def _build_ai_workbench_context(self):
        selected_drawing=self.values['source'].get().strip()
        active_page=getattr(self,'active_page_key','home')
        context={'active_page':active_page,'kind':self.values['kind'].get(),'action':self.action.get(),
                 'selected_file':Path(selected_drawing).name if selected_drawing else '',
                 'parameters':{k:self.values[k].get() for k in ('length','width','height','thickness','radius','angle','k_factor') if self.values[k].get().strip()},
                 'operator_confirmed':bool(self.confirmed.get()),
                 'recent_results':[{'kind':x.get('kind'),'status':x.get('status')} for x in self.running_rows[-5:] if isinstance(x,dict)]}
        if 'order' in self.pages:
            opage=self.pages['order']
            ofolder=opage.order_var.get().strip() if hasattr(opage,'order_var') else ''
            orep=getattr(opage,'report',None)
            ofiles=list((orep or {}).get('files') or ()) if isinstance(orep,dict) else []
            m_cnt=sum(1 for f in ofiles if str(f.get('format') or '').lower() in {'part','assembly','sldprt','sldasm'})
            cur_row=opage.current_row() if hasattr(opage,'current_row') else None
            sel_path=str((cur_row or {}).get('path') or '')
            context['order_context']={
                'folder':ofolder,
                'scanned':isinstance(orep,dict),
                'file_count':len(ofiles),
                'review_count':int((orep or {}).get('review_count') or 0) if isinstance(orep,dict) else 0,
                'model_count':m_cnt,
                'selected_name':Path(sel_path).name if sel_path else '',
            }
            if active_page=='order' and (sel_path or ofolder):
                selected_drawing=sel_path or ofolder
                context['selected_file']=Path(selected_drawing).name
        if 'sheet' in self.pages:
            sheet_ctx=self.pages['sheet'].get_ai_context()
            context['sheet_selection']=sheet_ctx
            if active_page=='sheet' and sheet_ctx.get('source'):
                selected_drawing=sheet_ctx['source']
                context['selected_file']=Path(selected_drawing).name
        if 'resize' in self.pages:
            rpage=self.pages['resize']
            rsrc=rpage.part_source_var.get().strip()
            asm_src=rpage.assembly_source_var.get().strip() if hasattr(rpage,'assembly_source_var') else ''
            sub_mode=getattr(rpage,'active_mode','part')
            batch_cnt=len(getattr(rpage,'batch_sources',()) or ())
            mate_rep=getattr(rpage,'last_mate_audit',None)
            mate_sum=''
            if isinstance(mate_rep,dict):
                mate_sum=f"配合孔对 {mate_rep.get('pair_count',0)} 组（干涉/错位 {mate_rep.get('error_count',0)}）"
            eff_src=asm_src if sub_mode=='machine' and asm_src else rsrc
            if active_page=='resize' and eff_src:
                selected_drawing=eff_src
                context['selected_file']=Path(eff_src).name
            context['resize_selection']={
                'active_mode':sub_mode,
                'source':rsrc,
                'asm_source':asm_src,
                'batch_count':batch_cnt,
                'mate_audit_summary':mate_sum,
                'target_length':rpage.part_target_var.get().strip(),
                'driving_dim':rpage.part_dim_var.get().strip(),
                'policy':rpage.part_policy_var.get().strip(),
                'measured':rpage.part_state.get('preview'),
            }
        if 'delivery' in self.pages:
            dpage=self.pages['delivery']
            t_models=[str(p) for p in (getattr(dpage,'target_models',()) or ())]
            gate_sum=''
            if hasattr(dpage,'collect_pre_release_gate_status'):
                try:
                    gr=dpage.collect_pre_release_gate_status()
                    cnts=gr.get('counts') or {}
                    gate_sum=f"总检红绿灯：{gr.get('overall_label','')}（绿{cnts.get('green',0)} / 黄{cnts.get('amber',0)} / 红{cnts.get('red',0)}）"
                except Exception:
                    gate_sum=''
            context['delivery_context']={
                'model_count':len(t_models),
                'models':[Path(p).name for p in t_models[:10]],
                'order':dpage.shop_order_var.get().strip() if hasattr(dpage,'shop_order_var') else '',
                'revision':dpage.shop_rev_var.get().strip() if hasattr(dpage,'shop_rev_var') else '',
                'sets_qty':dpage.sets_qty_var.get().strip() if hasattr(dpage,'sets_qty_var') else '',
                'bom_count':len(getattr(dpage,'_editable_bom',()) or ()),
                'bom_dirty':bool(getattr(dpage,'_bom_dirty',False)),
                'gate_summary':gate_sum,
            }
            if active_page=='delivery' and t_models:
                selected_drawing=t_models[0]
                context['selected_file']=Path(t_models[0]).name
        if 'craft' in self.pages:
            cpage=self.pages['craft']
            ccfg=getattr(cpage,'_cfg',None) or {}
            brules=list(ccfg.get('bend_rules') or ())
            conf_cnt=sum(1 for r in brules if r.get('confirmed'))
            mats=list(ccfg.get('materials') or ())
            def_mat=next((m.get('name','') for m in mats if m.get('default')), mats[0].get('name','') if mats else '')
            sw_v=cpage.stock_w_var.get().strip() if hasattr(cpage,'stock_w_var') else '1250'
            sl_v=cpage.stock_l_var.get().strip() if hasattr(cpage,'stock_l_var') else '2500'
            bar_v=cpage.bar_stock_var.get().strip() if hasattr(cpage,'bar_stock_var') else '6000'
            context['craft_context']={
                'total_rules':len(brules),
                'confirmed_rules':conf_cnt,
                'default_material':def_mat,
                'stock_sheet':f'{sw_v}×{sl_v}',
                'bar_stock_mm':bar_v,
            }
        return selected_drawing,context

    def _dispatch_instruction(self,text,*,from_drawer=False):
        from design_instruction import parse_existing_part_resize, parse_sheet_part_resize
        delta = parse_existing_part_resize(text)
        if delta is not None:
            page = self.open_existing_part_resize()
            if page.is_busy():
                self.status.set('原件改型正在运行，请完成后重发。')
                return False
            self.add_message('你',text)
            page.apply_length_delta(delta)
            src_name = Path(page.part_source_var.get().strip()).name if page.part_source_var.get().strip() else '未选原件（请先在页面选择）'
            cur_prev = page.part_state.get('preview') or {}
            old_len = cur_prev.get('current_length_mm')
            tgt_len = page.part_target_var.get().strip()
            dim_line = f'原总长：{old_len:g} mm → 目标总长：{tgt_len or "待计算"} mm（{delta:+g} mm）' if isinstance(old_len,(int,float)) else f'增量：{delta:+g} mm'
            reply = (f'原件：{src_name}\n{dim_line}\n'
                     f'保留接口：{page.part_policy_var.get() or "保持两端局部位置"}\n'
                     '已带入模型改型页草案。核对原件和目标总长后再生成副本。')
            self.add_message('原件改型草案',reply)
            self._append_ai_drawer_log('你',text)
            self._append_ai_drawer_log('原件改型草案',reply)
            self._refresh_ai_drawer_context()
            self.journal.record('existing_part_resize_draft', delta_mm=delta)
            return True
        if getattr(self,'active_page_key','home')=='sheet' and 'sheet' in self.pages:
            sheet_cmd = parse_sheet_part_resize(text)
            if sheet_cmd is not None:
                page = self.pages['sheet']
                self.add_message('你',text)
                self._append_ai_drawer_log('你',text)
                try:
                    draft = page.apply_ai_resize_draft(**sheet_cmd)
                    reply = (f"选中：{draft['part_no']}（{draft['label']}）\n"
                             f"原长度：{draft['original_length_mm']:g} mm → 目标长度：{draft['target_length_mm']:g} mm\n"
                             f"规则：{draft['mode_label']}\n"
                             '已填入改长草稿（未确认，未写入 CAD）。请在画布与右侧核对后确认。')
                    self.add_message('钣金改型草案',reply)
                    self._append_ai_drawer_log('钣金改型草案',reply)
                    self._refresh_ai_drawer_context()
                    self.status.set('已填入钣金改长草稿 · 请核对并确认')
                    self.journal.record('sheet_part_resize_ai_draft', **{k:draft[k] for k in ('part_no','original_length_mm','target_length_mm','mode')})
                except ValueError as exc:
                    err = str(exc)
                    self.add_message('无法应用改长草稿',err)
                    self._append_ai_drawer_log('无法应用改长草稿',err)
                return True
        proposals=self.extract_ai_form_proposals(text)
        if proposals:
            self.add_message('你',text)
            self._append_ai_drawer_log('你',text)
            self.show_ai_proposals(proposals)
            if not self.ai_drawer_open:
                self.toggle_ai_drawer()
            summary='\n'.join(f"{p['label']}：{p['old_value']} → {p['new_value']}" for p in proposals)
            tip=summary+'\n请点击 AI 侧栏上方「应用到当前表单（预览态）」写入界面。'
            self.add_message('参数回填提案',tip)
            self._append_ai_drawer_log('参数回填提案',tip)
            self.status.set('已生成 AI 参数回填草稿 · 待人工点击确认填入')
            self._save_workspace()
            return True
        if self.ai_session is not None or not self.ai_local_review:
            self._start_ai(text,from_drawer=from_drawer);return True
        from design_instruction import instruction_request
        from tkinter import messagebox
        try:request=instruction_request({'text':text})
        except (ValueError,KeyError,TypeError) as exc:
            messagebox.showerror('无法生成审核请求',str(exc),parent=self.root);return False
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
        if self.ai_drawer_open:
            self._append_ai_drawer_log('你',text)
            self._append_ai_drawer_log('方案待审核',summary)
        self.status.set('审核请求已生成 · 未执行模型修改')
        return True

    def send_instruction(self):
        if self.ai_busy:
            self.ai_cancel.set();self.status.set('已请求停止，等待当前 API 调用结束。');return 'break'
        if self.state['busy'] or self.placeholder_visible:return 'break'
        text=self.composer.get('1.0','end').strip()
        if not text:return 'break'
        if self._dispatch_instruction(text,from_drawer=False):
            if not self.ai_busy:
                self.composer.delete('1.0','end')
                self._composer_blur()
        return 'break'

    def configure_ai(self):
        from ai_assistant import AIConfig,AssistantSession,AssistantError
        from ai_assistant.protocols import LABELS,BASES
        from ai_assistant.client import scoped_api_key
        from tkinter import messagebox
        win=self.tk.Toplevel(self.root);win.title('AI 连接');win.geometry('610x720');self._style_toplevel(win,bg=SURFACE)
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

    def _start_ai(self,text,*,from_drawer=False):
        self.ai_cancel=threading.Event();self.ai_generation+=1;token=self.ai_generation
        session=self.ai_session;cancel=self.ai_cancel
        selected_drawing,context=self._build_ai_workbench_context()
        self.ai_last_submitted=text;self._ai_from_drawer=bool(from_drawer)
        self.ai_busy=True;self.add_message('你',text);self.ai_pending_card=self.add_message('设计助手','正在思考，请稍候…');self._start_thinking_animation();self.status.set('正在请求模型服务…')
        if from_drawer or self.ai_drawer_open:
            self._append_ai_drawer_log('你',text)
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
                    if self.ai_drawer_open or getattr(self,'_ai_from_drawer',False):
                        self._append_ai_drawer_log('AI 回复未完成',error)
                    if getattr(self,'_ai_from_drawer',False) and hasattr(self,'ai_drawer_input') and not self.ai_drawer_input.get('1.0','end').strip():
                        self.ai_drawer_input.insert('1.0',self.ai_last_submitted)
                    elif self.placeholder_visible or not self.composer.get('1.0','end').strip():
                        self.composer.delete('1.0','end');self.composer.insert('1.0',self.ai_last_submitted)
                        self.composer.configure(fg=INK);self.placeholder_visible=False
                    self.status.set('回复未完成 · 检查连接后可重新发送')
                else:
                    if report.get('connection_note') and report['connection_note']!=getattr(self,'last_connection_note',''):
                        self.last_connection_note=report['connection_note'];self.add_message('模型连接',report['connection_note'])
                    self.add_message('设计助手',report['text'])
                    if self.ai_drawer_open or getattr(self,'_ai_from_drawer',False):
                        self._append_ai_drawer_log('设计助手',report['text'])
                    proposals=self.extract_ai_form_proposals(report['text'])
                    if proposals:
                        self.show_ai_proposals(proposals)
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
        self._style_toplevel(self.detail_window,bg=BG)
        self.log_widget=self.tk.Text(self.detail_window,bg=SURFACE2,fg=INK,relief='flat',padx=20,pady=16,wrap='word',font=(self.family,10))
        self.log_widget.pack(fill='both',expand=True);self._update_log()

    def _update_log(self):
        if self.log_widget is not None and self.log_widget.winfo_exists():
            self.log_widget.configure(state='normal');self.log_widget.delete('1.0','end');self.log_widget.insert('end',self.report_text or '暂无运行记录。');self.log_widget.configure(state='disabled')

    def show_environment(self):
        from project_workbench import doctor,preflight_environment_diagnostics
        from capability_registry import build_capability_report,load_records,format_capability_report
        from tkinter import messagebox
        win=self.tk.Toplevel(self.root);win.title('环境与版本');win.geometry('860x660');self._style_toplevel(win,bg=SURFACE)
        self.label(win,'环境与能力状态',size=18,bold=True).pack(anchor='w',padx=24,pady=(20,6))
        self.label(win,'环境可用不代表模型或制造验收通过；启动前自动诊断关键依赖、模板与后台恢复状态。',color=MUTED).pack(anchor='w',padx=24,pady=(0,10))
        status_strip=self.tk.Frame(win,bg=SURFACE);status_strip.pack(fill='x',padx=24,pady=(0,10))
        env_chips={}
        for idx,(ck,ct) in enumerate((('sw','SolidWorks'),('dwg','DWG 转换'),('tpl','出图模板'),('worker','后台会话'))):
            status_strip.columnconfigure(idx,weight=1,uniform='env_chip')
            cf=self.tk.Frame(status_strip,bg=SURFACE2,highlightbackground=LINE,highlightthickness=1,padx=10,pady=6)
            cf.grid(row=0,column=idx,sticky='ew',padx=(0,8) if idx<3 else 0)
            t_lbl=self.tk.Label(cf,text=ct,bg=SURFACE2,fg=INK2,font=(self.family,8),anchor='w');t_lbl.pack(fill='x')
            v_lbl=self.tk.Label(cf,text='检测中…',bg=SURFACE2,fg=INK,font=(self.family,9,'bold'),anchor='w');v_lbl.pack(fill='x',pady=(2,0))
            env_chips[ck]=(cf,t_lbl,v_lbl)
        win._env_status_chips=env_chips
        bar=self.tk.Frame(win,bg=SURFACE);bar.pack(fill='x',padx=24,pady=(0,12))
        text=self.tk.Text(win,relief='flat',bg=SURFACE2,fg=INK,padx=20,pady=16,wrap='word')
        text.pack(fill='both',expand=True,padx=24,pady=(0,22))
        def _paint_chip(key,label_txt,ok_state,border_override=None):
            cf,t_lbl,v_lbl=env_chips[key]
            bg_c=OK_SOFT if ok_state=='ok' else (DANGER_SOFT if ok_state=='danger' else WARN_SOFT)
            fg_c=OK if ok_state=='ok' else (DANGER if ok_state=='danger' else WARN)
            bd_c=border_override or (LINE if ok_state=='ok' else (DANGER_BORDER if ok_state=='danger' else WARN_BORDER))
            cf.configure(bg=bg_c,highlightbackground=bd_c)
            t_lbl.configure(bg=bg_c,fg=INK2)
            v_lbl.configure(bg=bg_c,fg=fg_c,text=label_txt)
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
            sw_ok=bool(self.values['sw_exe'].get().strip() or diag['discovered_solidworks'])
            _paint_chip('sw','● 已配置' if self.values['sw_exe'].get().strip() else ('● 已发现本机' if diag['discovered_solidworks'] else '○ 未配置'),'ok' if sw_ok else 'warn')
            dwg_ok=bool(diag['dwg_converter']['dwg2dxf_path'] or diag['dwg_converter']['sw_dwg_import_available'])
            _paint_chip('dwg','● 转换可用' if dwg_ok else '○ 需配置','ok' if dwg_ok else 'warn')
            _paint_chip('tpl','● 模板就绪' if tpl['ready'] else '○ 待配置','ok' if tpl['ready'] else 'warn')
            if pm['present']:
                _paint_chip('worker',('⚠ 进程运行中' if pm['worker_alive'] else '⚠ 有待恢复标记'),'danger' if pm['worker_alive'] else 'warn')
            else:
                _paint_chip('worker','● 无超时遗留','ok')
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
        win=self.tk.Toplevel(self.root);win.title('运行记录');win.geometry('950x620');self._style_toplevel(win,bg=SURFACE)
        top=self.tk.Frame(win,bg=SURFACE,padx=18,pady=14);top.pack(fill='x')
        self.label(top,'运行记录',size=16,bold=True).pack(side='left')
        text=self.tk.Text(win,wrap='word',padx=18,pady=12,relief='flat',bg=SURFACE2,fg=INK,insertbackground=ACCENT);text.pack(fill='both',expand=True,padx=16,pady=(0,16))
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
        proc_box={'proc':None,'launching':True,'task_id':None}
        pkg_title=f'修复模型引用：{Path(package).name}'
        ok,reason=self.ctx.acquire_cad_lock(
            'relocate',
            pkg_title,
            is_alive=lambda: bool(proc_box['launching']) or (proc_box['proc'] is not None and proc_box['proc'].poll() is None),
        )
        if not ok:
            messagebox.showwarning('CAD 会话忙',reason,parent=self.root);return
        job=self.ctx.active_cad_job()
        proc_box['task_id']=job.get('task_id') if isinstance(job,dict) else None
        if proc_box['task_id']:
            self.ctx.record_task_event('relocate',pkg_title,'running',output_dir=str(package),task_id=proc_box['task_id'])
        folder=ROOT/'runtime';folder.mkdir(exist_ok=True);log=folder/('relocate-'+uuid.uuid4().hex+'.log')
        from runtime_env_selector import resolve_cli_python, subprocess_hidden_kwargs
        try:
            with log.open('x',encoding='utf-8') as stream:
                proc_box['proc']=subprocess.Popen(
                    [resolve_cli_python(sys.executable),'-X','utf8',str(ROOT/'work/relocate_model_package.py'),'--package',package,'--sw-exe',executable],
                    cwd=ROOT,stdout=stream,stderr=subprocess.STDOUT,stdin=subprocess.DEVNULL,**subprocess_hidden_kwargs(),
                )
        except OSError as exc:
            proc_box['launching']=False
            self.ctx.release_cad_lock('relocate')
            if proc_box['task_id']:
                self.ctx.record_task_event('relocate',pkg_title,'failed',output_dir=str(package),detail=str(exc),task_id=proc_box['task_id'])
            messagebox.showerror('无法启动引用修复',str(exc),parent=self.root);return
        proc_box['launching']=False
        def _watch_relocate():
            proc=proc_box['proc']
            if proc is None:return
            rc=proc.poll()
            if rc is None:
                if hasattr(self,'root') and self.root.winfo_exists():
                    self.root.after(400,_watch_relocate)
                return
            self.ctx.release_cad_lock('relocate')
            self.ctx.record_task_event(
                'relocate',
                pkg_title,
                'finished' if rc==0 else 'failed',
                output_dir=str(package),
                detail=f'exit={rc}',
                task_id=proc_box['task_id'],
            )
        if hasattr(self,'root') and self.root.winfo_exists():
            self.root.after(400,_watch_relocate)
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
        win=self.tk.Toplevel(self.root);win.title('参数改动并列预览');win.geometry('820x420');self._style_toplevel(win,bg=SURFACE)
        self.label(win,'钣金改型参数对比（原值 vs 目标值 vs 联动规则）',size=15,bold=True).pack(anchor='w',padx=20,pady=(16,6))
        meta=(f"来源图纸 SHA256：{preview.get('source_sha256','')[:16]}…   |   "
              f"预览参数摘要：{preview.get('preview_digest','')[:16]}…   |   轮廓 #{preview.get('profile')}")
        self.label(win,meta,size=9,color=MUTED).pack(anchor='w',padx=20,pady=(0,10))
        tree=self.ttk.Treeview(win,columns=('item','orig','target','rule'),show='headings',height=6)
        for col,title,w in (('item','核对项',150),('orig','原值',180),('target','目标值',180),('rule','联动规则',270)):
            tree.heading(col,text=title,anchor='w');tree.column(col,width=w,anchor='w',stretch=(col=='rule'))
        tree.tag_configure('stripe',background=STRIPE)
        for idx,row in enumerate(preview.get('diff_rows') or []):
            tree.insert('','end',values=(row.get('item',''),row.get('original',''),row.get('target',''),row.get('rule','')),tags=('stripe',) if idx%2==1 else ())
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
            sw_exe=sw_exe or self.values['sw_exe'].get(), assembly=assembly, ctx=self.ctx)
        return self.assembly_binder_window

    def open_sheet_frame_review(self,source='',cutting='',profile=1):
        from ui.sheet_direction_review import SheetFrameReviewWindow
        win=SheetFrameReviewWindow(self.root,source=str(source or ''),profile=str(profile or 1))
        if cutting:
            win.cutting.set(str(cutting))
        return win

    def open_existing_part_resize(self):
        attachment = self.values['source'].get().strip()
        source = attachment if Path(attachment).suffix.casefold() == '.sldprt' else None
        return self.switch_page('resize', {'mode': 'part', 'source': source})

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
        self._apply_queue_stripes()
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
        self._apply_queue_stripes()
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
        self._apply_queue_stripes()
        self.empty.place_forget();self.queue_count.set(f"{len(self.state['jobs'])} 项待运行")
        self.journal.record('job_queued',job=job);self._sync_buttons()
        self.add_message('平板改型已加入队列','核对后的参数已绑定图纸；在任务队列开始运行。结果目录：'+job['output'])
        return True

    def open_drawing(self):
        from drawing_setup import open_drawing_setup
        page = self.pages.get('delivery') if self.active_page_key == 'delivery' else None
        models = page.target_models if page else []
        open_drawing_setup(self.root,ROOT,self.add_message,context={
            'assembly':str(models[0]) if models else self.values['source'].get(),
            'model_paths':list(map(str, models)), 'sw_exe':self.ctx.sw_exe})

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
        return self.switch_page('sheet', {'source':source})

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
        if kind == 'order_folder':
            folder = paths[0]
            if self.active_page_key == 'delivery':
                delivery_markers = (
                    'full_delivery_manifest.json',
                    'five_sheets_manifest.json',
                    'laser_export_manifest.json',
                    'batch_drawing_manifest.json',
                )
                if any((folder / marker).is_file() for marker in delivery_markers):
                    d_page = self.pages.get('delivery')
                    if d_page is not None and d_page.is_busy():
                        self.status.set('当前出图尚未结束，请稍候再加载交付目录')
                        return
                    target_page = self.switch_page('delivery')
                    try:
                        target_page.load_existing_pack_dir(folder)
                    except Exception as exc:
                        messagebox.showerror('加载交付目录失败', str(exc), parent=self.root)
                    return
            order_page = self.pages.get('order')
            if order_page is not None and order_page.is_busy():
                self.status.set('当前订单预检正在进行，请稍候再切换目录')
                return
            self.switch_page('order', {'folder': str(folder)})
            return
        if kind == 'sheet' and len(paths) == 1 and paths[0].suffix.casefold() == '.dxf':
            self.switch_page('sheet', {'source': str(paths[0])})
            return
        if kind == 'drawing':
            if self.active_page_key == 'resize' and len(paths) == 1:
                page = self.pages['resize']
                if page.is_busy():
                    self.status.set('当前模型正在处理，请稍候再打开')
                    return
                self.switch_page('resize', {'source': str(paths[0])})
            elif self.active_page_key == 'resize' and len(paths) > 1 and all(p.suffix.casefold() == '.sldprt' for p in paths):
                page = self.pages['resize']
                if page.is_busy():
                    self.status.set('当前模型正在处理，请稍候再打开')
                    return
                self.switch_page('resize', {'models': [str(path) for path in paths], 'submode': 'batch_part'})
            else:
                page = self.pages.get('delivery')
                if page is not None and page.is_busy():
                    self.status.set('当前出图尚未结束，请稍候再打开')
                    return
                self.switch_page('delivery', {'models': [str(path) for path in paths]})
            return
        exe=self.values['sw_exe'].get().strip()
        if not exe or not Path(exe).is_file() or Path(exe).name.casefold()!='sldworks.exe':
            exe=installed_solidworks() or filedialog.askopenfilename(parent=self.root,title='首次使用，选择 SLDWORKS.exe',
                                                                      filetypes=[('SolidWorks','SLDWORKS.exe')])
            if not exe:return
            self.values['sw_exe'].set(exe)
        self._prepare_direct_sheets(paths,exe)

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
                    rows.append((str(path),read_sheet_batch(str(path),binding),None))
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
        import uuid
        from tkinter import messagebox
        from export_dialog import ask_export_all_options,list_part_rows

        parent=parent_win or self.root
        initial_dir=(str(self.ctx.resolve_output_dir('图纸转模型', f'{Path(source).stem}-{uuid.uuid4().hex[:8]}'))
                     if direct else str(Path(source).parent))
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
            _,_,jobs=prepared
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
                prepared=read_sheet_batch(source,self.batch_line_review_binding)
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
            from batch_export import batch_process_plan,selected_sheet_jobs
            from ui.dialogs.sheet_bend_confirm_dialog import (
                extract_bend_pending_rows,format_sheet_bend_error,is_bend_rule_pending_row,open_sheet_bend_confirm_dialog
            )
            part_overrides={}
            part_bend_overrides={}
            bend_kwargs={}
            interactive_allowed=(
                (not bool(os.environ.get('PYTEST_CURRENT_TEST')))
                or getattr(self,'_allow_bend_dialog_in_test',False)
                or hasattr(open_sheet_bend_confirm_dialog,'assert_called')
            )
            if interactive_allowed:
                while not bend_kwargs:
                    sel_jobs=selected_sheet_jobs(prepared[2],options.selected_labels)
                    plan_preview=batch_process_plan(
                        sel_jobs,options.thickness_mm,options.radius_mm,options.angle_degrees,
                        thickness_overrides=part_overrides or None,
                        part_bend_overrides=part_bend_overrides or None,
                    )
                    not_ready=[row for row in plan_preview if row.get('status')!='ready']
                    if not not_ready or not all(is_bend_rule_pending_row(row) for row in not_ready):
                        break
                    pending_rows=extract_bend_pending_rows(
                        not_ready,
                        thickness_overrides=part_overrides,
                        fallback_thickness_mm=options.thickness_mm,
                        fallback_radius_mm=options.radius_mm,
                        fallback_angle_degrees=options.angle_degrees,
                    )
                    if not pending_rows:
                        break
                    dlg_res=open_sheet_bend_confirm_dialog(
                        parent_win or self.root,
                        pending_rows=pending_rows,
                        tokens=_THEMES[self.theme],
                        ctx=self.ctx,
                        family=self.family,
                        mono_family=self.utility_family,
                        default_thickness_hint=options.thickness_mm,
                        delivery_enabled=bool(options.sheet_delivery),
                    )
                    if dlg_res is None:
                        return
                    for lbl,ov_t in (dlg_res.get('thickness_overrides') or {}).items():
                        part_overrides[str(lbl)]=float(ov_t)
                        part_bend_overrides.pop(str(lbl),None)
                    if dlg_res.get('action')=='explicit_once':
                        dlg_bend_ov=dlg_res.get('part_bend_overrides') or {}
                        if dlg_bend_ov:
                            for lbl,spec_dict in dlg_bend_ov.items():
                                part_bend_overrides[str(lbl)]=dict(spec_dict)
                            if not dlg_res.get('thickness_overrides'):
                                break
                            continue
                        bm=str(dlg_res['bend_mode'])
                        bend_kwargs={'bend_mode':bm}
                        if bm=='k_factor':bend_kwargs['k_factor']=float(dlg_res['k_factor'])
                        elif bm=='bend_deduction':bend_kwargs['bend_deduction_mm']=float(dlg_res['bend_deduction_mm'])
                        elif bm=='bend_allowance':bend_kwargs['bend_allowance_mm']=float(dlg_res['bend_allowance_mm'])
                        break
            job, process_plan = confirm_sheet_batch(source, prepared, options.selected_labels,
                sw_exe=sw_exe, output_dir=options.output_dir, thickness=options.thickness_mm,
                radius=options.radius_mm, angle=options.angle_degrees, delivery=options.sheet_delivery,
                part_thickness_overrides=part_overrides or None,
                part_bend_overrides=part_bend_overrides or None, **bend_kwargs)
            self.journal.record('sheet_batch_process_preview',parts=process_plan)
            return job
        except Exception as exc:
            self.journal.exception('sheet_batch_export_confirm_failed',exc)
            from ui.dialogs.sheet_bend_confirm_dialog import format_sheet_bend_error
            messagebox.showerror('参数错误',format_sheet_bend_error(exc),parent=parent_win or self.root)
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
            prepared=read_sheet_batch(source,self.batch_line_review_binding)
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
        self._apply_queue_stripes()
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
        win=self.tk.Toplevel(self.root);win.title('DXF 图纸概览');win.geometry('850x620');self._style_toplevel(win,bg=SURFACE)
        top=self.tk.Frame(win,bg=SURFACE);top.pack(fill='x',padx=18,pady=12)
        self.label(top,'只读检查 · 未执行建模',color=MUTED).pack(side='left')
        text=self.tk.Text(win,wrap='word',padx=16,pady=12,relief='flat',bg=SURFACE2,fg=INK,insertbackground=ACCENT)
        text.pack(fill='both',expand=True,padx=16,pady=(0,16));text.insert('end','正在读取…');text.configure(state='disabled')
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
        win=tk.Toplevel(self.root);win.title('DXF 图形预览');win.geometry('1040x680');self._style_toplevel(win,bg=SURFACE)
        self.label(win,'仅供查看：线条近似显示，文字、标注、块及部分实体可能未显示；不能用于尺寸或制造判断。',
                   color=MUTED,wraplength=980,justify='left').pack(anchor='w',padx=14,pady=10)
        body=tk.Frame(win,bg=SURFACE);body.pack(fill='both',expand=True,padx=14,pady=(0,14))
        panel=tk.Frame(body,bg=SURFACE,width=210);panel.pack(side='left',fill='y');panel.pack_propagate(False)
        self.label(panel,'显示图层',bold=True).pack(anchor='w',pady=(0,8))
        listing=tk.Listbox(panel,selectmode='extended',exportselection=False,bg=SURFACE2,fg=INK,selectbackground=ACCENT_SOFT,selectforeground=INK,relief='flat',highlightbackground=LINE,highlightthickness=1)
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
        win=self.tk.Toplevel(self.root);win.title('历史对话');win.geometry('650x420');self._style_toplevel(win,bg=SURFACE)
        listing=self.tk.Listbox(win,font=(self.family,11),bg=SURFACE2,fg=INK,selectbackground=ACCENT_SOFT,selectforeground=INK,relief='flat',highlightbackground=LINE,highlightthickness=1);listing.pack(fill='both',expand=True,padx=16,pady=16)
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
                'drawer_messages':self.saved_drawer_messages,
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
            self._clear_ai_drawer_log()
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
            drawer_rows=state.get('drawer_messages')
            if not isinstance(drawer_rows,list):
                drawer_rows=state.get('messages',[])
            for row in drawer_rows:
                if isinstance(row,dict) and row.get('title') is not None:
                    self._append_ai_drawer_log(row['title'],row.get('body',''))
            self.restored_history=state.get('history',[])
            if self.ai_session:self.ai_session.history=list(self.restored_history)
            if state.get('draft'):
                self.composer.delete('1.0','end');self.composer.insert('1.0',state['draft']);self.placeholder_visible=False;self.composer.configure(fg=INK)
            if state:self.status.set('已恢复对话与任务草稿 · 请重新核对参数后执行')
        except Exception as exc:self.status.set('历史记录暂时无法恢复；请查看运行日志');self.journal.record('workspace_restore_failed',error_type=type(exc).__name__)
        self.workspace_store=store
        store_path=getattr(store,'path',None)
        if session_id is None and isinstance(store_path,(str,Path)) and hasattr(self,'ctx') and hasattr(self.ctx,'bind_task_history_path'):
            try:
                self.ctx.bind_task_history_path(Path(store_path).with_name('task-history.json'))
                self.refresh_task_history()
            except Exception:
                pass

    def open_command_palette(self, initial_query: str = ''):
        from ui.command_palette import open_command_palette_dialog

        return open_command_palette_dialog(self, initial_query=initial_query)

    def run_tool_plugin(self, plugin_id: str, **kwargs):
        from ui.tool_plugin_registry import invoke_tool_plugin

        return invoke_tool_plugin(self, plugin_id, **kwargs)

    def _populate_plugin_toolbox_menu(self):
        from ui.tool_plugin_registry import list_menu_groups, list_tool_plugins

        menu = getattr(self, 'plugin_toolbox_menu', None)
        if menu is None:
            return
        menu.delete(0, 'end')
        for grp in list_menu_groups():
            sub = self.tk.Menu(menu, tearoff=False)
            for sp in list_tool_plugins(menu_group=grp):
                sub.add_command(label=sp.short_label, command=lambda pid=sp.id: self.run_tool_plugin(pid))
            menu.add_cascade(label=grp, menu=sub)
        menu.add_separator()
        menu.add_command(label='🔍 全局快搜全部工具 (Ctrl+K)…', command=self.open_command_palette)

    def sync_active_solidworks_doc(self, *, offline_fixture=None):
        import time as _time
        from tkinter import messagebox
        from sw_active_doc_bridge import read_active_solidworks_document

        def _apply_doc_info(info, *, show_dialog: bool):
            if not info.get('connected') or info.get('has_active_doc') is False:
                msg = str(info.get('reason') or '未检测到正在运行的 SolidWorks 当前激活文档')
                self.status.set(msg)
                if show_dialog:
                    messagebox.showinfo('读取 SolidWorks 当前文档', msg, parent=self.root)
                return info

            doc_path = str(info.get('path') or '').strip()
            title = str(info.get('title') or (Path(doc_path).name if doc_path else '当前模型'))
            dtype = str(info.get('doc_type') or 'assembly')
            cfg = str(info.get('active_configuration') or '')
            if doc_path and Path(doc_path).is_file() and dtype in {'assembly', 'part'}:
                self.switch_page('delivery', {'models': [doc_path]})
                if dtype == 'assembly' and 'resize' in self.pages and hasattr(self.pages['resize'], 'assembly_source_var'):
                    self.pages['resize'].assembly_source_var.set(doc_path)
                self.status.set(f'已接管 SolidWorks 当前打开{"总装" if dtype == "assembly" else "零件"}：{title}（配置 {cfg or "默认"} · 只读关联，原件未改）')
            else:
                self.status.set(f'已读取 SolidWorks 当前窗口：{title}（未保存或工程图文档，建议先保存实体路径后再联动出图）')
            return info

        if offline_fixture is not None:
            info = read_active_solidworks_document(offline_fixture=offline_fixture)
            return _apply_doc_info(info, show_dialog=False)

        if getattr(self, '_sw_doc_syncing', False):
            self.status.set('正在后台读取 SolidWorks 当前文档，请稍候…')
            return {'connected': False, 'busy': True, 'reason': '正在后台读取 SolidWorks 当前文档'}

        self._sw_doc_syncing = True
        self.status.set('正在后台读取 SolidWorks 当前激活文档…')
        res_q: queue.Queue = queue.Queue()
        started = _time.monotonic()

        def _worker():
            try:
                res_q.put((read_active_solidworks_document(), None))
            except Exception as exc:
                res_q.put((None, exc))

        def _poll_sw_doc():
            if not hasattr(self, 'root') or not self.root.winfo_exists():
                self._sw_doc_syncing = False
                return
            try:
                info, err = res_q.get_nowait()
            except queue.Empty:
                if _time.monotonic() - started >= 10.0:
                    self._sw_doc_syncing = False
                    msg = '读取 SolidWorks 当前文档超时（>10 秒），SolidWorks 可能正在弹窗或繁忙，主界面未受阻塞。'
                    self.status.set(msg)
                    messagebox.showwarning('读取 SolidWorks 超时', msg, parent=self.root)
                    return
                self.root.after(80, _poll_sw_doc)
                return
            self._sw_doc_syncing = False
            if err is not None:
                msg = f'读取 SolidWorks 当前文档失败：{err}'
                self.status.set(msg)
                messagebox.showerror('读取 SolidWorks 失败', msg, parent=self.root)
                return
            _apply_doc_info(info or {}, show_dialog=True)

        threading.Thread(target=_worker, daemon=True, name='sync-active-sw-doc').start()
        self.root.after(80, _poll_sw_doc)
        return {'connected': False, 'async_pending': True}

    def capture_active_order_snapshot(self):
        dp = self.pages.get('delivery')
        op = self.pages.get('order')
        order_id = ''
        rev = 'R01'
        pack = ''
        delivery_out = ''
        editable_bom = []
        target_models = []
        gate_summary = {}
        order_dir = ''

        if op is not None and hasattr(op, 'order_var'):
            order_dir = str(op.order_var.get() or '').strip()
            if order_dir:
                order_id = Path(order_dir).name
        if dp is not None:
            if hasattr(dp, 'shop_order_var') and str(dp.shop_order_var.get() or '').strip():
                order_id = str(dp.shop_order_var.get()).strip()
            if hasattr(dp, 'shop_rev_var') and str(dp.shop_rev_var.get() or '').strip():
                rev = str(dp.shop_rev_var.get()).strip()
            if hasattr(dp, 'machine_pack_var'):
                pack = str(dp.machine_pack_var.get() or '').strip()
            if hasattr(dp, '_editable_bom'):
                editable_bom = [dict(r) for r in (dp._editable_bom or ())]
            if hasattr(dp, 'target_models'):
                target_models = [str(p) for p in (dp.target_models or ())]
            if getattr(dp, '_last_package_dir', '') or getattr(dp, '_draw_out_dir', None):
                delivery_out = str(dp._last_package_dir or dp._draw_out_dir or '')
            if hasattr(dp, 'collect_pre_release_gate_status'):
                try:
                    g = dp.collect_pre_release_gate_status()
                    gate_summary = {'overall_status': g.get('overall_status', ''), 'headline': g.get('headline', ''), 'counts': g.get('counts', {})}
                except Exception:
                    gate_summary = {}

        if not order_id:
            order_id = '当前工作台订单'
        return {
            'order_id': order_id,
            'revision': rev,
            'machine_pack': pack,
            'order_dir': order_dir,
            'target_models': target_models,
            'editable_bom': editable_bom,
            'delivery_output_dir': delivery_out,
            'gate_summary': gate_summary,
        }

    def restore_order_project(self, order_id: str, *, projects_dir=None):
        from order_project_hub import load_order_project

        loaded = load_order_project(order_id, projects_dir=projects_dir)
        proj = loaded['project']
        if proj.get('order_dir') and Path(str(proj['order_dir'])).exists():
            op = self.switch_page('order')
            op.order_var.set(str(proj['order_dir']))

        dp = self.switch_page('delivery')
        dp.shop_order_var.set(str(proj.get('order_id') or ''))
        if proj.get('revision'):
            dp.shop_rev_var.set(str(proj['revision']))
        if proj.get('machine_pack') and hasattr(dp, 'machine_pack_var'):
            dp.machine_pack_var.set(str(proj['machine_pack']))
        existing_models = [p for p in (proj.get('target_models') or ()) if Path(str(p)).is_file()]
        if existing_models:
            dp.accept_handoff({'models': existing_models})
        bom = [dict(r) for r in (proj.get('editable_bom') or ())]
        if bom:
            dp._editable_bom = bom
            dp._render_bom_rows()
            dp._mark_bom_dirty(True, '● 已从订单项目总档案恢复上次 BOM 进度')
        if proj.get('delivery_output_dir') and Path(str(proj['delivery_output_dir'])).is_dir():
            dp.shop_source_var.set(str(proj['delivery_output_dir']))
            dp.scan_shop_inputs(silent=True)

        self.status.set(f"已一键恢复订单档案：{proj['order_id']} {proj.get('revision', '')}（可继续出图、报价或放行签认）")
        return loaded

    def open_order_project_hub_dialog(self, *, projects_dir=None):
        from ui.dialogs.project_hub_dialogs import open_order_project_hub_dialog

        return open_order_project_hub_dialog(self, projects_dir=projects_dir)

    def open_accessory_finder_dialog(
        self,
        *,
        initial_dxf=None,
        initial_query: str = '',
        initial_bom_rows=None,
        modal: bool = False,
    ):
        from ui.dialogs.accessory_finder_dialog import open_accessory_finder_dialog

        resolved_dxf = initial_dxf
        if resolved_dxf is None and getattr(self, 'active_page_key', '') == 'sheet':
            sheet_page = self.pages.get('sheet')
            if sheet_page is not None and hasattr(sheet_page, 'source_var'):
                src = str(sheet_page.source_var.get() or '').strip()
                if src and src.lower().endswith('.dxf') and Path(src).is_file():
                    resolved_dxf = src
        dlg = open_accessory_finder_dialog(
            self.root,
            ctx=self.ctx,
            tokens=_THEMES[self.theme],
            family=self.family,
            mono_family=self.utility_family,
            initial_dxf=resolved_dxf,
            initial_query=initial_query,
            initial_bom_rows=initial_bom_rows,
            modal=modal,
        )
        self._accessory_finder_dialog = dlg
        return dlg

    def close(self):
        from tkinter import messagebox
        page_busy=any(getattr(p,'is_busy',lambda:False)() for p in getattr(self,'pages',{}).values())
        cad_busy=bool(hasattr(self,'ctx') and hasattr(self.ctx,'is_cad_busy') and self.ctx.is_cad_busy())
        if self.state['busy'] or page_busy or cad_busy or any(panel.busy for panel in self.tool_panels):
            self.stop.set();messagebox.showinfo('等待当前任务结束','已停止后续排队。请等待当前任务结束再关闭，不会强制结束 CAD 进程。',parent=self.root)
        else:
            self._save_workspace()
            if not os.environ.get('PYTEST_CURRENT_TEST'):
                try:
                    st=self.root.state()
                    self.ctx.window_zoomed=(st=='zoomed')
                    if st=='normal':
                        self.ctx.window_geometry=self.root.geometry()
                except Exception:
                    pass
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
