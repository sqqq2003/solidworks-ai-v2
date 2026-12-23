"""Thinking feedback must start after its card exists and stop on completion."""
import os
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]

@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop display unavailable')
class ThinkingAnimationTests(unittest.TestCase):
    def test_request_animates_and_error_stops_it_preserving_input(self):
        import tkinter as tk
        from ui import desktop
        root=tk.Tk();view=desktop.Workbench(root);self.addCleanup(view.close)
        with patch.object(desktop.threading,'Thread'):
            view._start_ai('合成请求，不发送网络')
        root.update()
        self.assertIsNotNone(getattr(view,'_thinking_timer',None))
        before=view._ai_pending_label.cget('text')
        tick=tk.BooleanVar(root,value=False)
        root.after(350,lambda:tick.set(True));root.wait_variable(tick)
        self.assertNotEqual(before,view._ai_pending_label.cget('text'))
        view.ai_events.put((view.ai_generation,None,'合成连接失败',None))
        view._poll_ai();root.update()
        self.assertIsNone(view._thinking_timer)
        self.assertIsNone(view.ai_pending_card)
        self.assertFalse(view.ai_busy)
        self.assertEqual(view.composer.get('1.0','end').strip(),'合成请求，不发送网络')

if __name__=='__main__':unittest.main()
