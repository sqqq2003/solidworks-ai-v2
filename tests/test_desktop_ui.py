"""Actual Tk smoke checks when a display is explicitly available; no COM."""
import gc
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

@unittest.skipUnless(os.environ.get('DISPLAY') or os.name=='nt','desktop display unavailable; run with a virtual display or Windows')
class DesktopUITests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from desktop_ui import Workbench
        gc.collect()
        self.root=tk.Tk();self.view=Workbench(self.root);self.root.update()
        def _cleanup_tk():
            if self.view is not None:
                delivery = getattr(self.view, 'pages', {}).get('delivery')
                if delivery is not None:
                    delivery._preview_photo = None
                    delivery._preview_modal_photo = None
                self.view.close()
            self.view = None
            self.root = None
            gc.collect()
        self.addCleanup(_cleanup_tk)

    def test_mousewheel_uses_hovered_parameters_even_with_composer_focused(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        self.view.toggle_settings();self.root.update()
        with patch.object(self.root,'winfo_containing',return_value=self.view.parameter_entries['thickness']), \
                patch.object(self.view.canvas,'yview_scroll') as form_scroll, \
                patch.object(self.view.feed_canvas,'yview_scroll') as chat_scroll:
            result=self.view.scroll_content(SimpleNamespace(widget=self.view.composer,x_root=100,y_root=100,delta=-120,num=None))
        self.assertEqual(result,'break');form_scroll.assert_called_once_with(3,'units');chat_scroll.assert_not_called()

    def test_settings_drawer_and_relevant_parameters(self):
        self.assertFalse(self.view.settings_open)
        self.view.quick_task('sheet');self.root.update()
        self.assertTrue(self.view.settings_open);self.assertTrue(self.view.sheet_frame.winfo_ismapped())
        self.view.action.set('识别图纸');self.root.update()
        self.assertFalse(self.view.sheet_frame.winfo_ismapped())
        self.view.switch_mode('ql5050px');self.root.update()
        self.assertFalse(self.view.native.winfo_ismapped())

    def test_draft_button_invalidates_when_drawing_changed(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'plate.dxf';path.write_bytes(b'fixture v1')
            current=hashlib.sha256(b'fixture v1').hexdigest()
            with patch('tkinter.messagebox.showerror') as err:
                self.view.prepare_model_settings('sheet',str(path),hashlib.sha256(b'fixture v2').hexdigest())
            err.assert_called_once();self.assertEqual(self.view.state['jobs'],[])
            with patch.object(self.view,'quick_task') as qt:
                self.view.prepare_model_settings('sheet',str(path),current)
            qt.assert_called_once_with('sheet')
            self.assertEqual(self.view.values['source'].get(),str(path))
            self.assertEqual(self.view.action.get(),'生成计划')

    def test_placeholder_cannot_contaminate_next_input(self):
        self.view._composer_focus()
        self.view.composer.delete('1.0','end');self.view._composer_blur()
        self.assertEqual(self.view.composer.get('1.0','end').strip(),'')
        self.view.composer.insert('1.0',self.view.placeholder);self.view.placeholder_visible=True
        self.view._composer_key(None)
        self.assertFalse(self.view.placeholder_visible)
        self.assertEqual(self.view.composer.get('1.0','end').strip(),'')
        self.view._composer_blur(event='focus-out')
        self.view.composer.delete('1.0','end');self.view._composer_blur()
        self.assertTrue(self.view.placeholder_visible)

    def test_small_window_keeps_actions_and_hover_feedback(self):
        self.root.geometry('1000x700');self.root.update()
        self.view.toggle_settings();self.root.update()
        self.assertFalse(self.view.add_button.winfo_ismapped())
        self.assertFalse(self.view.queue_button.winfo_ismapped())
        for widget in (self.view.run_current_button,self.view.generate_button,self.view.send_button,self.view.composer):
            self.assertTrue(widget.winfo_ismapped())
            self.assertLessEqual(widget.winfo_rooty()+widget.winfo_height(),self.root.winfo_rooty()+700)
        button=self.view.generate_button
        button.event_generate('<Enter>');self.root.update()
        self.assertEqual(button.cget('bg'),button.hover_bg)
        button.event_generate('<Leave>');self.root.update()
        self.assertEqual(button.cget('bg'),button.idle_bg)
        button.configure(state='disabled');button.event_generate('<Enter>');self.root.update()
        self.assertEqual(button.cget('bg'),button.idle_bg)

    def test_composer_grows_and_keeps_enter_for_ime(self):
        self.assertEqual(str(self.view.send_button.cget('state')),'disabled')
        self.view._composer_focus()
        self.view.composer.insert('1.0','第一行\n第二行\n第三行\n第四行')
        self.root.update()
        self.assertEqual(str(self.view.send_button.cget('state')),'normal')
        self.assertGreaterEqual(int(self.view.composer.cget('height')),4)
        with patch('ui.windows_ime.is_composing',return_value=True), patch.object(self.view,'send_instruction') as send:
            self.assertEqual(self.view._send_on_return(),'break')
            send.assert_not_called()
        with patch('ui.windows_ime.is_composing',return_value=False), patch.object(self.view,'send_instruction') as send:
            self.view._send_on_return()
            send.assert_called_once()
            send.reset_mock()
            self.view.ai_busy=True
            try:
                self.assertEqual(self.view._send_on_return(),'break')
                send.assert_not_called()
            finally:
                self.view.ai_busy=False

    def test_default_chat_uses_magpie_and_keeps_conversation_session(self):
        import time
        from types import SimpleNamespace
        session=SimpleNamespace(config=SimpleNamespace(model='synthetic',is_local=lambda:True),chat=lambda text,cancel=None:{'text':'测试回复','review_requests':[],'incomplete':False})
        self.view._composer_focus();self.view.composer.insert('1.0','请帮我分析')
        with patch('ai_assistant.magpie.load_magpie_config',return_value=object()), patch('ai_assistant.AssistantSession',return_value=session):
            self.view.send_instruction()
            deadline=time.monotonic()+3
            while self.view.ai_events.empty() and time.monotonic()<deadline:time.sleep(.01)
            self.view._poll_ai()
        self.assertIs(self.view.ai_session,session)
        self.assertEqual(self.view.ai_status.get(),'Magpie · synthetic')
        self.assertFalse(self.view.ai_busy)

    def test_relative_resize_chat_opens_review_without_cad_write(self):
        self.view._composer_focus()
        self.view.composer.insert('1.0', '把这根滚筒加长 20.5 mm')
        with patch.object(self.view, '_start_ai') as remote, patch.object(self.view,'start') as run:
            self.view.send_instruction()
        self.assertEqual(self.view.active_page_key, 'resize')
        page = self.view.pages['resize']
        self.assertEqual(page.part_state['delta'], 20.5)
        self.assertIn('+20.5 mm', page.part_info_var.get())
        page.accept_handoff({'source': '第一个滚筒.SLDPRT'})
        self.assertEqual(page.part_state['delta'], 20.5)
        page.part_target_var.set('999')
        page.accept_handoff({'source': '另一个滚筒.SLDPRT'})
        self.assertEqual(page.part_target_var.get(), '')
        self.assertIsNone(page.part_state['delta'])
        page.part_state['preview'] = {'source': '另一个滚筒.SLDPRT'}
        page.part_target_var.set('1200')
        page.part_source_var.set('手动粘贴的路径.SLDPRT')
        self.assertIsNone(page.part_state['preview'])
        self.assertEqual(page.part_target_var.get(), '')
        self.assertEqual(self.view.state['jobs'], [])
        remote.assert_not_called()
        run.assert_not_called()

    def test_instruction_creates_review_only(self):
        self.view.ai_local_review=True
        self.view.quick_task('sheet');self.view.values['source'].set('pending-plate.dxf')
        self.view._composer_focus();self.view.composer.insert('1.0','把这个滚筒总长度改成800 mm，轴径不变，两端安装结构不变。')
        self.view.send_instruction();self.root.update()
        self.assertEqual(self.view.last_request['parsed']['target_overall_mm'],800)
        self.assertFalse(self.view.last_request['native_write_allowed'])
        self.assertEqual(self.view.state['jobs'],[])
        self.assertEqual(len(self.view.chat_cards),2)
        self.assertFalse(self.view.settings_open)
        self.assertEqual(self.view.values['source'].get(),'pending-plate.dxf')
        self.assertEqual(self.view.values['kind'].get(),'sheet')

    def test_roller_model_handoff_preserves_intent_without_native_write(self):
        from design_instruction import instruction_request
        from cad_checkpoint import digest_file
        request=instruction_request({'text':'滚筒总长度改成800 mm，轴径不变'})
        with tempfile.TemporaryDirectory() as folder:
            model=Path(folder)/'roller.SLDPRT';model.write_bytes(b'fixture only')
            with patch('tkinter.filedialog.askopenfilename',return_value=str(model)),patch.object(self.view,'save_request') as save:
                self.view.select_roller_model(request)
            bound=save.call_args.args[0]
            self.assertEqual(bound['parsed']['target_overall_mm'],800)
            self.assertEqual(bound['source_model']['sha256'],digest_file(model))
            self.assertFalse(bound['native_write_allowed']);self.assertFalse(bound['cad_executed'])
            self.assertNotIn('source_model',request);self.assertEqual(self.view.state['jobs'],[])

    def test_input_changes_clear_confirmation(self):
        self.view.confirmed.set(True);self.view.values['source'].set('changed.json')
        self.assertFalse(self.view.confirmed.get())
        self.view.confirmed.set(True);self.view.preserve_circle_holes.set(True)
        self.assertFalse(self.view.confirmed.get())

    def test_direct_run_preserves_existing_queue(self):
        pending={'kind':'sheet'}
        direct={'kind':'tube','name':'current'}
        self.view.state['jobs']=[pending]
        with patch.object(self.view,'_job_from_current_form',return_value=direct), patch.object(self.view,'start') as start:
            self.view.run_current()
        start.assert_called_once_with([direct])
        self.assertEqual(self.view.state['jobs'],[pending])

    def test_direct_run_only_starts_after_successful_validation(self):
        with patch.object(self.view,'_job_from_current_form',side_effect=ValueError('invalid')), \
                patch.object(self.view,'start') as start, patch('tkinter.messagebox.showerror'):
            self.view.run_current()
        start.assert_not_called()

    def test_file_intake_routes_without_enqueuing(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)
            source=root/'中文钣金.dxf'
            model=root/'总装.SLDASM'
            exe=root/'SLDWORKS.exe'
            for item in (source,model,exe):item.write_bytes(b'fixture')
            second = root/'另一张.dxf'
            second.touch()
            self.view.values['sw_exe'].set('')
            with patch('ui.pages.sheet_page.SheetPipelinePage.inspect_current') as inspect, \
                    patch('tkinter.filedialog.askopenfilename') as choose_exe, \
                    patch.object(self.view, 'start') as run:
                self.view.accept_generation_files((str(source),))
                inspect.assert_called_once()
                self.assertEqual(self.view.active_page_key, 'sheet')
                self.assertEqual(self.view.pages['sheet'].source_var.get(), str(source))
                self.view.accept_generation_files((str(model),))
                self.assertEqual(self.view.pages['delivery'].target_models, [model])
                self.view.switch_page('resize')
                self.view.accept_generation_files((str(model),))
                self.assertEqual(self.view.pages['resize'].assembly_source_var.get(), str(model))
                choose_exe.assert_not_called()
                run.assert_not_called()
            self.view.values['sw_exe'].set(str(exe))
            with patch.object(self.view, '_prepare_direct_sheets') as sheets:
                self.view.accept_generation_files((str(source), str(second)))
                sheets.assert_called_once_with((source, second), str(exe))
            self.assertEqual(self.view.state['jobs'],[])

    def test_direct_sheet_confirmation_reloads_after_line_review(self):
        from dataclasses import replace
        from types import SimpleNamespace
        import tkinter as tk
        from batch_export import SheetPartJob

        pending = SheetPartJob(profile_index=0, bend_indices=(), area_mm2=100,
                               label='件01', thickness_mm=4, line_role_pending=('待核对',))
        reviewed = replace(pending, line_role_pending=())
        shown = []

        def review(_source, dialog, *, on_applied):
            window = tk.Toplevel(dialog)
            window.after(10, on_applied)
            return SimpleNamespace(window=window, close=window.destroy)

        def preview(parent, **kwargs):
            shown.append(kwargs['parts'][0].needs_line_review)
            if shown[-1]:
                dialog = tk.Toplevel(parent)
                self.addCleanup(dialog.destroy)
                self.assertTrue(kwargs['on_review'](dialog))
            return None

        with patch.object(self.view, 'open_batch_line_review', side_effect=review), \
                patch('desktop_ui.read_sheet_batch', return_value=('sha', [], [reviewed])) as reread, \
                patch('export_dialog.ask_export_all_options', side_effect=preview):
            self.assertIsNone(self.view._confirm_sheet_batch('part.dxf', '', ('sha', [], [pending]), direct=True))
        self.assertEqual(shown, [True, False])
        reread.assert_called_once()

    @unittest.skipUnless(os.name=='nt','Explorer drop requires Windows')
    def test_windows_drop_delivers_unicode_paths_to_direct_generation(self):
        import ctypes as ct
        from ctypes import wintypes as wt
        import struct

        self.assertIsNotNone(self.view.file_drop)
        kernel=ct.windll.kernel32
        kernel.GlobalAlloc.argtypes=(wt.UINT,ct.c_size_t)
        kernel.GlobalAlloc.restype=wt.HGLOBAL
        kernel.GlobalLock.argtypes=(wt.HGLOBAL,)
        kernel.GlobalLock.restype=ct.c_void_p
        kernel.GlobalUnlock.argtypes=(wt.HGLOBAL,)
        user=ct.windll.user32
        user.SendMessageW.argtypes=(wt.HWND,wt.UINT,wt.WPARAM,wt.LPARAM)
        user.SendMessageW.restype=ct.c_ssize_t
        with tempfile.TemporaryDirectory() as temp:
            folder=Path(temp)
            files=[folder/'钣金 1.dxf',folder/'钣金 2.dxf']
            exe=folder/'SLDWORKS.exe'
            for item in files+[exe]:item.write_bytes(b'fixture')
            self.view.values['sw_exe'].set(str(exe))
            names=('\0'.join(str(path) for path in files)+'\0\0').encode('utf-16-le')
            data=struct.pack('<IiiII',20,0,0,0,1)+names
            handle=kernel.GlobalAlloc(0x42,len(data))
            self.assertTrue(handle)
            memory=kernel.GlobalLock(handle)
            self.assertTrue(memory)
            ct.memmove(memory,data,len(data))
            kernel.GlobalUnlock(handle)
            with patch.object(self.view,'_prepare_direct_sheets') as start:
                user.SendMessageW(self.view.composer.winfo_id(),0x0233,handle,0)
                self.root.update()
            start.assert_called_once_with(tuple(path.resolve() for path in files),str(exe))

    def test_analysis_summary_exposes_limits(self):
        from desktop_ui import explain_task_result
        result=explain_task_result({'status':'analyzed','events':[{'event':'analysis','profile_count':1,'bend_line_count':0}]})
        self.assertIn('候选轮廓：1',result);self.assertIn('候选折弯线：0',result);self.assertIn('尚未生成或验收',result)

    def test_analysis_warnings_are_visible(self):
        from desktop_ui import explain_task_result
        result=explain_task_result({'status':'analyzed','events':[{'event':'analysis','warnings':['折弯线需核对']}]})
        self.assertIn('折弯线需核对',result)

    def test_unverified_native_result_shows_file_and_missing_reopen(self):
        from desktop_ui import explain_task_result
        result=explain_task_result({'status':'review_required','artifact':{'path':'test.SLDPRT'},
                                    'events':[{'event':'done','reopen':None}]})
        self.assertIn('test.SLDPRT',result);self.assertIn('重开验证尚未完成',result)
        self.assertIn('不能作为生产验收',result)

    def test_environment_shows_separate_evidence_states(self):
        import tkinter as tk
        self.view.show_environment();self.root.update()
        win=next(w for w in self.root.winfo_children() if isinstance(w,tk.Toplevel) and w.title()=='环境与版本')
        text=next(w for w in win.winfo_children() if isinstance(w,tk.Text)).get('1.0','end')
        self.assertIn('模拟测试',text);self.assertIn('SolidWorks 实机',text)
        self.assertIn('工程验收',text);self.assertIn('未验证',text)
        self.assertIn('不代表生产放行',text)
        win.destroy()

    def test_export_cannot_overwrite_existing_request(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'request.json';path.write_text('original')
            with patch('tkinter.filedialog.asksaveasfilename',return_value=str(path)),patch('tkinter.messagebox.showerror') as error:
                self.view.save_request({'native_write_allowed':False})
            error.assert_called_once();self.assertEqual(path.read_text(),'original')

    def test_native_result_does_not_discard_pending_queue(self):
        pending={'kind':'ql5050px'};self.view.state['jobs']=[pending]
        self.view.messages.put(({'status':'review_required','native_batch':{}},None))
        self.view.poll()
        self.assertEqual(self.view.state['jobs'],[pending])

    def test_dxf_overview_runs_without_creating_a_cad_job(self):
        import time
        import tkinter as tk
        import ezdxf
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'sample.dxf'
            doc=ezdxf.new();doc.units=4;doc.modelspace().add_text('参考图纸');doc.saveas(path)
            with patch('tkinter.filedialog.askopenfilename',return_value=str(path)):
                self.view.open_dxf_overview()
            window=next(w for w in self.root.winfo_children() if isinstance(w,tk.Toplevel) and w.title()=='DXF 图纸概览')
            widget=next(w for w in window.winfo_children() if isinstance(w,tk.Text))
            deadline=time.monotonic()+5
            while '参考图纸' not in widget.get('1.0','end') and time.monotonic()<deadline:
                self.root.update();time.sleep(.03)
            self.assertIn('参考图纸',widget.get('1.0','end'))
            self.assertIn('不能作为生产参数',widget.get('1.0','end'))
            self.assertEqual(self.view.state['jobs'],[])
            window.destroy()

    def test_batch_review_button_is_read_only(self):
        import time,tkinter as tk,ezdxf
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'plate.dxf';doc=ezdxf.new();doc.units=4
            doc.modelspace().add_lwpolyline([(0,0),(100,0),(100,40),(0,40)],close=True);doc.saveas(path)
            initial = [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)]
            with patch('tkinter.filedialog.askopenfilename',return_value=str(path)):
                page = self.view.open_sheet_batch_review()
            deadline=time.monotonic()+8
            while page.is_busy() and time.monotonic()<deadline:
                self.root.update();time.sleep(.03)
            self.assertEqual(page.report['source_sha256'], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertFalse(page.report['cad_written'])
            self.assertEqual(page.report['candidates'][0]['thickness_mm'], None)
            page.select_safe_only()
            self.assertEqual(page.checked_labels, set())
            page.warn_only_var.set(True)
            self.assertEqual(len(page.tree.get_children()), 1)
            self.assertEqual(initial, [w for w in self.root.winfo_children() if isinstance(w, tk.Toplevel)])
            self.assertEqual(self.view.state['jobs'],[])

    def test_sheet_selection_and_thickness_belong_to_current_drawing(self):
        import ezdxf
        from sheet_batch_review import inspect_sheet_batch

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            drawing = base / '两块板.dxf'
            doc = ezdxf.new()
            doc.units = 4
            for x in (0, 200):
                doc.modelspace().add_lwpolyline([(x,0),(x+100,0),(x+100,40),(x,40)], close=True)
            doc.saveas(drawing)
            report = inspect_sheet_batch(drawing)
            ready, pending = report['candidates']
            pending['line_role_pending'] = ['打码线待确认']
            page = self.view.switch_page('sheet')
            page.source_var.set(str(drawing))
            page._apply_report(report)
            page.select_none()
            page.select_all()
            page._toggle_profile_check(pending['profile'])
            self.assertEqual(page.checked_labels, {ready['label']})
            self.assertIn('逐线核对', page.summary_var.get())
            page.thickness_var.set('3')
            page._apply_report(report)
            self.assertEqual(page.thickness_var.get(), '3')
            # Only the selected ready contour reaches the submission boundary.
            exe = base/'SLDWORKS.exe'
            exe.touch()
            self.view.ctx.sw_exe = str(exe)
            out = base/'结果'
            page.output_var.set(str(out))
            page.confirmed_var.set(True)
            captured = []
            with patch.dict(page.callbacks, start_jobs=captured.extend), \
                    patch('tkinter.messagebox.showerror') as error, patch('tkinter.messagebox.showwarning') as warning:
                page.generate_selected()
                error.assert_not_called()
                warning.assert_not_called()
            self.assertEqual(captured[0]['selected_profiles'], {ready['label']: ready['profile']})
            self.assertFalse(out.exists())
            page._apply_report(dict(report, source_sha256='changed'))
            self.assertEqual(page.thickness_var.get(), '')
            page.set_explicit_thickness('4')
            page.source_var.set(str(base/'另一张.dxf'))
            self.assertEqual(page.thickness_var.get(), '')
            self.assertIsNone(page.report)
            self.assertFalse(page.confirmed_var.get())
            self.assertFalse(page.checked_labels)

    def test_busy_relink_and_delivery_do_not_launch_another_task(self):
        order = self.view.switch_page('order')
        self.addCleanup(setattr, order, '_busy_flag', False)
        with patch('ui.pages.order_page.Thread.start') as worker:
            order._run_relink_step('propose', lambda: None)
            self.assertTrue(order.is_busy())
            order.accept_handoff({'order_dir': '另一个订单', 'auto_scan': True})
            order._run_relink_step('apply', lambda: None)
            worker.assert_called_once()
            self.assertNotEqual(order.order_var.get(), '另一个订单')
        order._busy_flag = False
        page = self.view.switch_page('delivery')
        with patch.object(page, '_busy_flag', True), \
                patch('tkinter.messagebox.showinfo') as info, patch('subprocess.Popen') as spawn:
            page.start_batch_drawing()
            page.build_workshop_pkg()
            page._retry_launch([{}])
            page.accept_handoff({'models': ['另一个模型.SLDPRT']})
            self.assertFalse(page.target_models)
            self.assertEqual(info.call_count, 2)
            spawn.assert_not_called()

    def test_sheet_retry_card_uses_original_job_after_switching_files(self):
        job = {'source': '原图.dxf', 'output_dir': '原批次'}
        row = {'status': 'review_required'}
        card = self.view.add_message('批次结果', '有一件失败')
        with patch('desktop_ui.retryable_sheet_labels', return_value=['甲件']):
            self.view._add_sheet_retry(card, job, row)
        button = next(w for w in card.winfo_children() if w.winfo_class() == 'Button')
        self.view.values['source'].set('切换后的图.dxf')
        with patch('desktop_ui.confirm_sheet_retry', return_value={'name':'原图重试'}) as confirm, \
                patch.object(self.view, 'start') as submit, \
                patch('tkinter.messagebox.askyesno', side_effect=[False, True]) as ask:
            button.invoke()
            confirm.assert_not_called()
            submit.assert_not_called()
            button.invoke()
            self.assertEqual(confirm.call_args.args[:3], (job, row, ['甲件']))
            self.assertIn('原图.dxf', ask.call_args.args[1])
            submit.assert_called_once_with([{'name':'原图重试'}])
            self.assertEqual(str(button.cget('state')), 'disabled')

    def test_quick_review_selects_file_once_and_never_queues_generation(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'drawing.dxf';path.write_bytes(b'not parsed in this test')
            with patch('tkinter.filedialog.askopenfilename',return_value=str(path)) as choose, \
                 patch.object(self.view,'open_dxf_overview') as overview:
                self.view.start_dxf_review()
            choose.assert_called_once()
            overview.assert_called_once_with(str(path))
            self.assertEqual(self.view.values['source'].get(),str(path))
            self.assertEqual(self.view.action.get(),'识别图纸')
            self.assertEqual(self.view.state['jobs'],[])
            self.assertFalse(self.view.confirmed.get())

    def test_preview_layer_filter_only_changes_visual_display(self):
        import tkinter as tk
        preview={'paths':[{'layer':'a','points':[(0,0),(10,0)]},
                          {'layer':'b','points':[(0,0),(0,10)]}],
                 'omitted':{'TEXT':1},'truncated':False}
        self.view.show_dxf_preview(preview);self.root.update()
        win=next(w for w in self.root.winfo_children() if isinstance(w,tk.Toplevel) and w.title()=='DXF 图形预览')
        body=next(w for w in win.winfo_children() if isinstance(w,tk.Frame))
        panel=next(w for w in body.winfo_children() if isinstance(w,tk.Frame))
        canvas=next(w for w in body.winfo_children() if isinstance(w,tk.Canvas))
        listing=next(w for w in panel.winfo_children() if isinstance(w,tk.Listbox))
        listing.selection_clear(0,'end');listing.selection_set(0)
        next(w for w in panel.winfo_children() if isinstance(w,tk.Button) and w.cget('text')=='显示所选图层').invoke()
        self.assertEqual(len(canvas.find_all()),1)
        self.assertEqual(self.view.state['jobs'],[])
        win.destroy()

    def test_failed_result_explains_contour_limit_and_offers_same_file(self):
        import tkinter as tk
        source='example.dxf'
        self.view.running_jobs=[{'source':source}]
        self.view.messages.put(({'status':'failed','results':[{'status':'failed','name':'example.dxf',
            'events':[{'event':'error','message':'Contour search limit reached'}]}]},None))
        with patch.object(self.view,'open_dxf_overview') as overview:
            self.view.poll();self.root.update()
            card=self.view.chat_cards[-1]
            labels=[w.cget('text') for w in card.winfo_children() if isinstance(w,tk.Label)]
            self.assertTrue(any('无法完整识别轮廓' in label for label in labels))
            button=next(w for w in card.winfo_children() if isinstance(w,tk.Button) and w.cget('text')=='查看这张图的概览')
            button.invoke();overview.assert_called_once_with(source)

    def test_analysis_result_keeps_file_and_offers_next_step_without_generation(self):
        import tkinter as tk
        source='reviewed.dxf'
        self.view.running_jobs=[{'kind':'sheet','source':source}]
        self.view.messages.put(({'status':'completed','results':[{'status':'analyzed','name':source,
            'events':[{'event':'analysis','profile_count':2,'bend_line_count':0}]}]},None))
        self.view.poll();self.root.update()
        self.assertEqual(self.view.status.get(),'识别完成 · 未生成模型')
        card=self.view.chat_cards[-1]
        button=next(w for w in card.winfo_children() if isinstance(w,tk.Button) and w.cget('text')=='填写建模参数')
        button.invoke();self.root.update()
        self.assertTrue(self.view.settings_open)
        self.assertEqual(self.view.values['source'].get(),source)
        self.assertEqual(self.view.action.get(),'生成计划')
        self.assertFalse(self.view.confirmed.get())
        self.assertFalse(self.view.state['busy'])
        self.assertEqual(self.view.state['jobs'],[])

    def test_missing_parameter_opens_settings_without_queuing(self):
        self.view.values['source'].set('plate.dxf')
        with patch('tkinter.messagebox.showerror') as error:
            self.view.run_current()
        self.root.update()
        error.assert_called_once()
        self.assertTrue(self.view.settings_open)
        self.assertTrue(self.view.parameter_entries['thickness'].winfo_ismapped())
        self.assertEqual(self.view.state['jobs'],[])
