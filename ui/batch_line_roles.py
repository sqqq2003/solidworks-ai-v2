"""Collect existing single-part operator reviews for a source-bound batch."""
from datetime import datetime
import hashlib
import queue
import threading
import uuid
from pathlib import Path


class BatchLineRoleWindow:
    def __init__(self,parent,source,on_apply,entries=None,*,batch_review_dir=None):
        import tkinter as tk
        from tkinter import ttk
        self.tk=tk;self.source=Path(source).resolve(strict=True);self.on_apply=on_apply
        from app_logging import get_journal
        self.journal=get_journal()
        self.batch_review_dir=Path(batch_review_dir) if batch_review_dir else Path(__file__).resolve().parents[1]/'runtime'/'batch-line-reviews'
        self.entries=list(entries or []);self.events=queue.Queue();self.analysis=None;self.scope_info=None;self.closed=False;self.busy=False
        self.window=tk.Toplevel(parent);self.window.title('批量逐件线用途核对');self.window.geometry('1020x620')
        self.window.protocol('WM_DELETE_WINDOW',self.close)
        self.status=tk.StringVar(value='读取整图，展示局部特殊说明聚类并逐件绑定审核；不运行CAD。')
        self.batch_reviewer=tk.StringVar(value='')
        self.batch_confirmed=tk.BooleanVar(value=False)
        ttk.Label(self.window,text=str(self.source),wraplength=980).pack(anchor='w',padx=14,pady=10)
        bar=ttk.Frame(self.window);bar.pack(fill='x',padx=14,pady=5)
        ttk.Button(bar,text='核对选中件的线',command=self.review_selected).pack(side='left')
        ttk.Button(bar,text='清除绑定并重新读取',command=self.reload).pack(side='left',padx=8)
        ttk.Button(bar,text='应用审核到批量任务',command=self.apply).pack(side='right')
        batch_bar=ttk.Frame(self.window);batch_bar.pack(fill='x',padx=14,pady=(0,6))
        ttk.Label(batch_bar,text='批量审核人').pack(side='left')
        ttk.Entry(batch_bar,textvariable=self.batch_reviewer,width=16).pack(side='left',padx=(4,10))
        ttk.Checkbutton(
            batch_bar,
            text='已核对所选零件附近无打码/焊接/反刀说明，确认其候选线均为普通折弯',
            variable=self.batch_confirmed,
        ).pack(side='left')
        ttk.Button(batch_bar,text='批量确认所选无注记件为普通折弯',command=self.batch_confirm_plain_bends).pack(side='right')
        self.tree=ttk.Treeview(self.window,columns=('label','profile','lines','bends','state','notes'),show='headings',selectmode='extended')
        for name,title,width in [('label','编号',120),('profile','轮廓序号',80),('lines','候选线数',80),('bends','确认折弯数',95),('state','审核状态',260),('notes','局部特殊注记',290)]:
            self.tree.heading(name,text=title);self.tree.column(name,width=width)
        self.tree.pack(fill='both',expand=True,padx=14,pady=8)
        ttk.Label(self.window,textvariable=self.status,wraplength=980).pack(anchor='w',padx=14,pady=10)
        ttk.Label(self.window,text='含局部打码/焊接/反刀注记件必须逐件点「核对选中件的线」审核；近邻距离仅作只读证据，不自动推断焊接范围。').pack(anchor='w',padx=14,pady=(0,12))
        self.read();self.poll_id=self.window.after(100,self.poll)

    def read(self):
        if self.busy:return
        self.busy=True;entries=list(self.entries)
        def worker():
            try:
                from cad_analyzer import analyze_cad_file
                from batch_line_reviews import load_batch_line_reviews
                before=hashlib.sha256(self.source.read_bytes()).hexdigest();analysis=analyze_cad_file(self.source)
                load_batch_line_reviews(analysis,entries)
                if hashlib.sha256(self.source.read_bytes()).hexdigest()!=before:raise ValueError('图纸读取期间变化，请重新读取')
                self.events.put((analysis,None))
            except Exception as error:
                self.journal.exception('batch_line_review_read_failed',error,source=str(self.source))
                self.events.put((None,str(error)))
        threading.Thread(target=worker,daemon=True,name='batch-line-review-read').start()

    def poll(self):
        if self.closed:return
        try:
            analysis,error=self.events.get_nowait();self.busy=False
            if error:self.status.set('无法读取：'+error+'；可清除绑定后重新读取。')
            else:
                try:self.analysis=analysis;self.refresh()
                except (OSError,ValueError) as exc:
                    self.analysis=None;self.status.set('审核绑定失效：'+str(exc))
                    self.journal.exception('batch_line_review_refresh_failed',exc)
        except queue.Empty:pass
        self.poll_id=self.window.after(100,self.poll)

    def refresh(self):
        from batch_line_reviews import load_batch_line_reviews
        from batch_line_scope import analyze_special_note_spatial_scope
        from batch_export import discover_sheet_parts
        from line_role_review import candidate_indices
        reviews=load_batch_line_reviews(self.analysis,self.entries)
        self.scope_info=analyze_special_note_spatial_scope(self.analysis)
        profiles_scope=self.scope_info.get('profiles') or {}
        global_only=self.scope_info.get('global_unpositioned_special_notes') or []
        for item in self.tree.get_children():self.tree.delete(item)
        for job in discover_sheet_parts(self.analysis,line_role_reviews=reviews):
            if job.text_frame:continue
            p_scope=profiles_scope.get(job.profile_index,{})
            local_notes=p_scope.get('local_special_notes') or []
            if local_notes:
                notes_col='局部注记：'+'；'.join(f"{n['text']}({n['distance_to_profile_bbox_mm']:.1f}mm)" for n in local_notes[:2])
            elif global_only:
                notes_col='存在无坐标全图特殊文字（须逐件核对）'
            else:
                notes_col='局部无焊接/打码/反刀注记'
            state='用途待确认' if job.line_role_pending else '已绑定确认记录' if job.profile_index in reviews else '无特殊用途阻塞（仍需确认工艺）'
            self.tree.insert('', 'end',iid=str(job.profile_index),values=(job.label,job.profile_index+1,
                len(candidate_indices(self.analysis,job.profile_index)),
                '待确认' if job.line_role_pending else len(job.bend_indices),state,notes_col))
        self.status.set(f'已绑定 {len(reviews)} 件审核。含局部注记件请单独核对；无局部注记件可多选后具名批量确认。')

    def batch_confirm_plain_bends(self):
        if self.busy or self.analysis is None:return False
        selection=self.tree.selection()
        if not selection:
            self.status.set('请先在表格中选择需要确认的无注记零件（支持多选）。');return False
        if not self.batch_confirmed.get() or not self.batch_reviewer.get().strip():
            self.status.set('请先填写批量审核人姓名并勾选显式确认框。');return False
        from batch_line_scope import analyze_special_note_spatial_scope,save_batch_profile_reviews
        from line_role_review import candidate_indices
        scope=self.scope_info or analyze_special_note_spatial_scope(self.analysis)
        if scope.get('global_unpositioned_special_notes'):
            self.status.set('拒绝批量确认：图纸存在无坐标全图特殊文字说明，请点击「核对选中件的线」逐件核实。');return False
        profiles_scope=scope.get('profiles') or {}
        roles_map={}
        blocked=[]
        for item_id in selection:
            p_idx=int(item_id)
            if (profiles_scope.get(p_idx) or {}).get('has_local_special_note'):
                blocked.append(f'#{p_idx+1}')
                continue
            roles_map[p_idx]={bi:'bend' for bi in candidate_indices(self.analysis,p_idx)}
        if blocked:
            self.status.set(f"拒绝批量确认：轮廓 {'、'.join(blocked)} 周边存在焊接/打码/反刀局部注记，必须单件逐线审核！");return False
        try:
            batch_dir=self.batch_review_dir/f"batch-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
            new_entries=save_batch_profile_reviews(self.analysis,roles_map,batch_dir,confirmed_by=self.batch_reviewer.get().strip())
            by_prof={e['profile']:e for e in self.entries}
            for e in new_entries:by_prof[e['profile']]=e
            self.entries=list(by_prof.values())
            self.batch_confirmed.set(False)
            self.refresh()
            self.status.set(f'已为 {len(new_entries)} 个无局部注记件签名保存普通折弯确认记录。')
            return True
        except Exception as exc:
            self.status.set(f'批量确认未保存：{exc}');self.journal.exception('batch_confirm_plain_bends_failed',exc);return False

    def reload(self):
        if self.busy:return
        self.entries=[];self.analysis=None
        for item in self.tree.get_children():self.tree.delete(item)
        self.status.set('重新读取中…');self.read()

    def review_selected(self):
        if self.busy or self.analysis is None:return
        selection=self.tree.selection()
        if not selection:self.status.set('请先选择要核对的零件。');return
        from ui.line_roles import LineRoleWindow
        LineRoleWindow(self.window,self.bind_review,source=str(self.source),profile=int(selection[0])+1)

    def bind_review(self,data):
        if self.closed or self.busy or self.analysis is None:return False
        from batch_line_reviews import load_batch_line_reviews
        profile=data['profile'];entry={'profile':profile,'path':data['path'],
                                     'file_sha256':hashlib.sha256(Path(data['path']).read_bytes()).hexdigest()}
        entries=[e for e in self.entries if e['profile']!=profile]+[entry]
        load_batch_line_reviews(self.analysis,entries)
        self.entries=entries;self.refresh();return True

    def apply(self):
        if self.busy or self.analysis is None:return False
        try:
            from batch_line_reviews import load_batch_line_reviews
            load_batch_line_reviews(self.analysis,self.entries)
            if not self.entries:self.status.set('尚无已保存确认记录可应用。');return False
            data={'source':str(self.source),'source_sha256':hashlib.sha256(self.source.read_bytes()).hexdigest(),'entries':list(self.entries)}
            if self.on_apply(data) is False:return False
            self.status.set('已绑定到批量任务设置；还需勾选零件并确认工艺。');return True
        except (OSError,ValueError) as error:
            self.status.set('绑定失效：'+str(error));self.journal.exception('batch_line_review_apply_failed',error);return False

    def close(self):
        if self.closed:return
        self.closed=True;self.window.after_cancel(self.poll_id);self.window.destroy()
