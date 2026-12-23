import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import ezdxf
from cad_analyzer import analyze_cad_file
from profile_selection import outermost_containing_profile_index
from sheet_hole_compare import compare_sheet_holes


def draw(path,*,scale=1,preserve=False,mirror=False,shift=(0,0),missing=False,extra=False,diameter_error=0,position_error=0,slot_length_error=0):
    doc=ezdxf.new();doc.units=4;m=doc.modelspace()
    def pt(x,y):return (shift[0]+(80*scale-x if mirror else x),shift[1]+y)
    m.add_lwpolyline([pt(x*scale,y*scale) for x,y in ((0,0),(80,0),(80,40),(0,40))],close=True)
    for i,(x,y,r) in enumerate(((13,11,2),(55,25,3))):
        if missing and i==0:continue
        m.add_circle(pt(x*scale+(position_error if i==0 else 0),y*scale),r*(1 if preserve else scale)+(diameter_error/2 if i==0 else 0))
    if extra:m.add_circle(pt(70*scale,10*scale),1)
    k=1 if preserve else scale;cx,cy=40*scale,12*scale
    # Clockwise mirror is tested with circles only below; bulges reverse too.
    vertices=[(cx-4*k-slot_length_error/2,cy-2*k,0),(cx+4*k+slot_length_error/2,cy-2*k,1),
              (cx+4*k+slot_length_error/2,cy+2*k,0),(cx-4*k-slot_length_error/2,cy+2*k,1)]
    m.add_lwpolyline([(*pt(x,y),-b if mirror else b) for x,y,b in vertices],format='xyb',close=True)
    doc.saveas(path)


class HoleCompareTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.source=self.root/'source.dxf';self.cut=self.root/'cut.dxf';draw(self.source);draw(self.cut)
        a=analyze_cad_file(self.source);self.profile=next(i+1 for i in range(len(a.profiles)) if outermost_containing_profile_index(a.profiles,i)==i)

    def check(self,**kwargs):return compare_sheet_holes(self.source,self.cut,profile=self.profile,**kwargs)

    def test_unscaled_translated_and_reordered_features_match(self):
        draw(self.cut,shift=(100,200));before=self.source.read_bytes(),self.cut.read_bytes()
        r=self.check(axis_map='xy');self.assertTrue(r['geometry_matches_declared_frame']);self.assertEqual(r['expected_count'],3)
        self.assertEqual((self.source.read_bytes(),self.cut.read_bytes()),before);self.assertFalse(r['native_frame_verified'])

    def test_both_scale_modes_match_only_the_requested_hole_policy(self):
        for preserve in (False,True):
            draw(self.cut,scale=1.5,preserve=preserve)
            self.assertTrue(self.check(axis_map='xy',scale=1.5,preserve_holes=preserve)['geometry_matches_declared_frame'])
            self.assertFalse(self.check(axis_map='xy',scale=1.5,preserve_holes=not preserve)['geometry_matches_declared_frame'])

    def test_missing_extra_diameter_shift_and_slot_length_are_rejected(self):
        for values in ({'missing':True},{'extra':True},{'diameter_error':.3},{'position_error':1},{'slot_length_error':.03}):
            with self.subTest(values=values):
                draw(self.cut,**values);r=self.check(axis_map='xy')
                self.assertFalse(r['geometry_matches_declared_frame']);self.assertTrue(r['cutting_audit']['numeric_scale_verified'])

    def test_no_automatic_best_fit_to_a_mirrored_hole_pattern(self):
        draw(self.cut,mirror=True)
        self.assertFalse(self.check(axis_map='xy')['geometry_matches_declared_frame'])
        self.assertTrue(self.check(axis_map='-xy')['geometry_matches_declared_frame'])
        r=self.check();self.assertEqual(r['status'],'alignment_required');self.assertFalse(r['geometry_matches_declared_frame'])

    def test_unsupported_hole_shape_is_not_silently_omitted(self):
        d=ezdxf.readfile(self.source);d.modelspace().add_lwpolyline([(65,28),(69,28),(70,31),(67,33),(64,31)],close=True);d.saveas(self.source)
        with self.assertRaisesRegex(ValueError,'孔型'):self.check(axis_map='xy')

    def test_rectangular_holes_match_and_reject_wrong_size_center_or_angle(self):
        import math
        def add_rect(path, cx, cy, w, h, angle_deg=0.0, mirror_x=False):
            d=ezdxf.readfile(path);m=d.modelspace();rad=math.radians(angle_deg)
            c,s=math.cos(rad),math.sin(rad)
            pts=[]
            for dx,dy in ((-w/2,-h/2),(w/2,-h/2),(w/2,h/2),(-w/2,h/2)):
                px=cx+dx*c-dy*s;py=cy+dx*s+dy*c
                pts.append((80-px if mirror_x else px,py))
            m.add_lwpolyline(pts,close=True);d.saveas(path)
        draw(self.source);add_rect(self.source,66,12,8,4,angle_deg=25)
        a=analyze_cad_file(self.source);self.profile=next(i+1 for i in range(len(a.profiles)) if outermost_containing_profile_index(a.profiles,i)==i)
        draw(self.cut,mirror=True);add_rect(self.cut,66,12,8,4,angle_deg=25,mirror_x=True)
        r=self.check(axis_map='-xy');self.assertTrue(r['geometry_matches_declared_frame']);self.assertEqual(r['expected_count'],4)
        # Wrong width, length, center, or rotation angle must fail.
        for bad in ((66,12,8.1,4,25),(66,12,8,4.1,25),(66.2,12,8,4,25),(66,12,8,4,-25),(66,12,8,4,26)):
            with self.subTest(bad=bad):
                draw(self.cut,mirror=True);add_rect(self.cut,*bad,mirror_x=True)
                self.assertFalse(self.check(axis_map='-xy')['geometry_matches_declared_frame'])
        # Preserving hole sizes with rectangular holes remains explicitly refused.
        with self.assertRaisesRegex(ValueError,'孔径保持不变'):
            self.check(axis_map='-xy',scale=1.5,preserve_holes=True)

    def test_unknown_units_invalid_scale_profile_and_loose_tolerance_refuse(self):
        for kw in ({'scale':float('nan')},{'preserve_holes':True},{'tolerance_mm':10}):
            with self.assertRaises(ValueError):self.check(axis_map='xy',**kw)
        d=ezdxf.readfile(self.source);d.units=0;d.saveas(self.source)
        with self.assertRaisesRegex(ValueError,'单位'):self.check(axis_map='xy')

    def test_cli_reports_mismatch_and_preserves_existing_report(self):
        script=Path(__file__).resolve().parents[1]/'work/check_sheet_holes.py';out=self.root/'report.json'
        args=[sys.executable,'-X','utf8',str(script),'--source',str(self.source),'--cutting',str(self.cut),'--profile',str(self.profile),'--axis-map=xy','--output',str(out)]
        p=subprocess.run(args,capture_output=True,text=True,encoding='utf-8');self.assertEqual(p.returncode,0,p.stdout+p.stderr)
        before=out.read_bytes();draw(self.cut,missing=True)
        p=subprocess.run(args,capture_output=True,text=True,encoding='utf-8');self.assertEqual(p.returncode,2);self.assertEqual(out.read_bytes(),before)
        p=subprocess.run(args[:-2],capture_output=True,text=True,encoding='utf-8');self.assertEqual(p.returncode,2)
        self.assertFalse(json.loads(p.stdout)['geometry_matches_declared_frame'])
