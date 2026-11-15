import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class ResultFileActionsTests(unittest.TestCase):
    def setUp(self):
        import tkinter as tk
        from desktop_ui import Workbench
        self.root=tk.Tk();self.view=Workbench(self.root);self.addCleanup(self.view.close)

    def test_queue_result_routes_model_buttons_without_changing_acceptance(self):
        import tkinter as tk
        with tempfile.TemporaryDirectory() as folder:
            part=Path(folder)/'中文 模型.SLDPRT';part.write_bytes(b'test file, not native evidence')
            row={'status':'review_required','kind':'sheet','artifact':{'path':str(part)},'events':[]}
            self.view.messages.put(({'status':'completed','results':[row]},None));self.view.poll();self.root.update()
            card=self.view.chat_cards[-1]
            buttons={w.cget('text'):w for w in card.winfo_children() if isinstance(w,tk.Button)}
            with patch.object(self.view,'open_result_folder') as locate:
                buttons['打开模型所在文件夹'].invoke()
            locate.assert_called_once_with(part.parent)
            with patch.object(self.view,'_copy_text') as copy:
                buttons['复制模型路径'].invoke()
            copy.assert_called_once_with(str(part))
            self.assertFalse(self.view.state['jobs']);self.assertFalse(self.view.confirmed.get())
            self.assertIn('不能作为生产验收',self.view.saved_messages[-1]['body'])

    def test_moved_result_shows_error_without_launching_file(self):
        with tempfile.TemporaryDirectory() as folder:
            missing=Path(folder)/'moved.SLDPRT'
            with patch('tkinter.messagebox.showerror') as error,patch.object(self.view,'open_result_folder') as folder_open:
                self.view.locate_result_model(missing)
            error.assert_called_once();folder_open.assert_not_called()
