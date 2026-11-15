"""Collect existing single-part operator reviews for a source-bound batch."""
import hashlib
import queue
import threading
from pathlib import Path


class BatchLineRoleWindow:
    def __init__(self,parent,source,on_apply,entries=None):
        import tkinter as tk
        from tkinter import ttk
        self.tk=tk;self.source=Path(source).resolve(strict=True);self.on_apply=on_apply
        from app_logging import get_journal
        self.journal=get_journal()
        self.entries=list(entries or []);self.events=queue.Queue();self.analysis=None;self.closed=False;self.busy=False
        self.window=tk.Toplevel(parent);self.window.title('批量逐件线用途核对');self.window.geometry('900x560')
        self.window.protocol('WM_DELETE_WINDOW',self.close)
        self.status=tk.StringVar(value='读取整图，逐件绑定审核；不运行CAD。')
        ttk.Label(self.window,text=str(self.source),wraplength=850).pack(anchor='w',padx=14,pady=10)
        bar=ttk.Frame(self.window);bar.pack(fill='x',padx=14,pady=5)
        ttk.Button(bar,text='核对选中件的线',command=self.review_selected).pack(side='left')
        ttk.Button(bar,text='清除绑定并重新读取',command=self.reload).pack(side='left',padx=8)
        ttk.Button(bar,text='应用审核到批量任务',command=self.apply).pack(side='right')
        self.tree=ttk.Treeview(self.window,columns=('label','profile','lines','bends','state'),show='headings',selectmode='browse')
        for name,title,width in [('label','编号',140),('profile','轮廓序号',90),('lines','候选线数',90),('bends','确认折弯数',110),('state','审核状态',380)]:
            self.tree.heading(name,text=title);self.tree.column(name,width=width)
        self.tree.pack(fill='both',expand=True,padx=14,pady=8)
        ttk.Label(self.window,textvariable=self.status,wraplength=850).pack(anchor='w',padx=14,pady=10)
        ttk.Label(self.window,text='逐件保存确认，不推断焊接范围；反刀方向待验证仍阻止生成。').pack(anchor='w',padx=14,pady=(0,12))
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
        from batch_export import discover_sheet_parts
        from line_role_review import candidate_indices
        reviews=load_batch_line_reviews(self.analysis,self.entries)
        for item in self.tree.get_children():self.tree.delete(item)
        for job in discover_sheet_parts(self.analysis,line_role_reviews=reviews):
            if job.text_frame:continue
            state='用途待确认' if job.line_role_pending else '已绑定确认记录' if job.profile_index in reviews else '无特殊用途阻塞（仍需确认工艺）'
            self.tree.insert('', 'end',iid=str(job.profile_index),values=(job.label,job.profile_index+1,
                len(candidate_indices(self.analysis,job.profile_index)),
                '待确认' if job.line_role_pending else len(job.bend_indices),state))
        self.status.set(f'已绑定 {len(reviews)} 件审核。请逐件核对；未确认件不会自动放行。')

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
