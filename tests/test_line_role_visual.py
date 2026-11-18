"""Interactive drawing review contracts; synthetic DXF only, no CAD or network."""
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]


@unittest.skipUnless(os.name=='nt' or os.environ.get('DISPLAY'),'desktop unavailable')
class VisualLineReviewTests(unittest.TestCase):
    def setUp(self):
        import ezdxf
        import tkinter as tk
        from ui.line_roles import LineRoleWindow
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.folder=Path(temp.name);self.source=self.folder/'visual-review.dxf'
        doc=ezdxf.new();doc.units=4;space=doc.modelspace()
        doc.layers.new('BEND',dxfattribs={'color':1})
        space.add_lwpolyline([(0,0),(60,0),(60,40),(0,40)],close=True)
        space.add_circle((10,10),3)
        for x in (20,40):space.add_line((x,0),(x,40),dxfattribs={'layer':'BEND'})
        doc.saveas(self.source)
        self.original=hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.root=tk.Tk();self.root.withdraw();self.addCleanup(self.root.destroy)
        self.applied=[]
        self.form=LineRoleWindow(self.root,self.applied.append,source=str(self.source),record_dir=self.folder/'records')
        self.addCleanup(self.form.close)
        self.load()

    def load(self):
        self.form.load();deadline=time.monotonic()+8
        while self.form.busy and time.monotonic()<deadline:
            self.root.update();time.sleep(.01)
        self.root.update()
        self.assertIsNotNone(self.form.analysis,self.form.status.get())

    def line_midpoint(self,index):
        canvas=self.form.canvas
        item=next(i for i in canvas.find_withtag(f'line:{index}') if canvas.type(i)=='line')
        a,b,c,d=canvas.coords(item)
        return ((a+c)/2,(b+d)/2)

    def click(self,x,y):
        self.form.canvas.event_generate('<Button-1>',x=round(x),y=round(y));self.root.update()

    def test_canvas_pick_updates_list_without_confirmation_or_cad(self):
        with patch('sw_session.require_model_write') as write:
            self.click(*self.line_midpoint(0))
        self.assertEqual(self.form.tree.selection(),('0',))
        self.assertIn('图层 BEND',self.form.detail.get())
        self.assertEqual(set(self.form.roles.values()),{'unreviewed'})
        self.assertFalse(self.form.approved.get());self.assertFalse(self.applied);write.assert_not_called()

    def test_hole_click_shows_diameter_but_cannot_edit_bend_roles(self):
        self.click(*self.line_midpoint(0))
        index=self.form.hole_indices[0];canvas=self.form.canvas
        item=next(i for i in canvas.find_withtag(f'hole:{index}') if canvas.type(i)=='oval')
        x0,y0,x1,y1=canvas.coords(item)
        self.click((x0+x1)/2,y0)
        self.assertEqual(self.form.tree.selection(),())
        self.assertIn('直径 6.000',self.form.detail.get())
        self.assertIn('10.000, 10.000',self.form.detail.get())
        self.assertIn('不确认模型方向',self.form.detail.get())
        self.assertEqual(self.form.selected_profile,index)
        self.assertEqual(str(self.form.role_button['state']),'disabled')
        item=next(i for i in canvas.find_withtag(f'hole:{index}') if canvas.type(i)=='oval')
        self.assertEqual(float(canvas.itemcget(item,'width')),4)
        before=dict(self.form.roles);self.form.role_choice.set('焊接 / 打码');self.form.assign()
        self.assertEqual(self.form.roles,before)

    def test_edit_invalidates_confirmation_and_next_skips_reviewed_lines(self):
        self.form.next_unreviewed();self.root.update()
        self.assertEqual(self.form.tree.selection(),('0',))
        self.form.role_choice.set('焊接 / 打码');self.form.assign()
        self.assertTrue(self.form.save(False));self.assertIsNotNone(self.form.saved_path)
        self.form.approved.set(True);self.form.role_choice.set('折弯');self.form.assign()
        self.assertFalse(self.form.approved.get());self.assertIsNone(self.form.saved_path)
        self.form.next_unreviewed();self.root.update()
        self.assertEqual(self.form.tree.selection(),('1',))
        self.assertIn('待核对 1 条',self.form.progress.get())
        self.assertFalse(self.applied)

    def test_zoom_anchors_point_and_hit_test_survives_pan(self):
        x,y=self.line_midpoint(0)
        self.form.zoom_view(SimpleNamespace(x=x,y=y,delta=120))
        self.assertAlmostEqual(self.line_midpoint(0)[0],x)
        self.assertAlmostEqual(self.line_midpoint(0)[1],y)
        self.form.start_pan(SimpleNamespace(x=10,y=10))
        self.form.move_pan(SimpleNamespace(x=40,y=25))
        a,b=self.line_midpoint(0);self.assertAlmostEqual(a,x+30);self.assertAlmostEqual(b,y+15)
        self.click(a,b);self.assertEqual(self.form.tree.selection(),('0',))
        self.form.fit_view();self.assertEqual(self.form.zoom,1);self.assertEqual(self.form.pan,(0,0))

    def test_intersection_does_not_silently_select_or_change_a_line(self):
        import ezdxf
        doc=ezdxf.readfile(self.source)
        doc.modelspace().add_line((0,20),(60,20),dxfattribs={'layer':'BEND'})
        doc.saveas(self.source);self.load()
        self.form.tree.selection_set('1');self.root.update()
        self.click(*self.line_midpoint(0))
        self.assertEqual(self.form.tree.selection(),())
        self.assertIn('多条',self.form.detail.get())
        self.assertEqual(set(self.form.roles.values()),{'unreviewed'})

    def test_only_explicit_roles_are_saved_and_source_is_unchanged(self):
        from line_role_review import load_line_role_review,resolve_line_role_review
        for index,label in ((0,'焊接 / 打码'),(1,'折弯')):
            self.click(*self.line_midpoint(index));self.form.role_choice.set(label);self.form.assign()
        self.form.identity.set('synthetic-reviewer');self.form.approved.set(True)
        with patch('sw_session.require_model_write') as write:self.assertTrue(self.form.save(True))
        record=load_line_role_review(self.form.saved_path)
        resolved=resolve_line_role_review(self.form.analysis,0,record)
        self.assertEqual(resolved['excluded_indices'],(0,));self.assertEqual(resolved['bend_indices'],(1,))
        self.assertFalse(record['native_write_allowed']);write.assert_not_called()
        self.assertEqual(hashlib.sha256(self.source.read_bytes()).hexdigest(),self.original)

    def test_changed_input_clears_visual_details_selection_and_view(self):
        self.click(*self.line_midpoint(0));self.form.zoom=3
        self.form.profile.set('2');self.root.update()
        self.assertIsNone(self.form.analysis);self.assertEqual(self.form.canvas.find_all(),())
        self.assertEqual(self.form.hole_indices,());self.assertEqual(self.form.zoom,1)
        self.assertIn('旧选择与尺寸不再有效',self.form.detail.get())
        self.assertEqual(str(self.form.next_button['state']),'disabled')


if __name__=='__main__':unittest.main()
