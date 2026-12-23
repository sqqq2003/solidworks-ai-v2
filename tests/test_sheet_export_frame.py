import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import ezdxf
from test_sheet_hole_compare import draw
from sheet_export_frame import check_export_holes
from sheet_desktop_delivery import export_sheet_delivery,sha,validate_delivery_receipt

OUTER=[(0,0),(70,0),(80,10),(80,40),(50,40),(50,35),(40,35),(40,40),(0,40)]


def asymmetric(path,mirror=False,**kwargs):
    draw(path,mirror=mirror,**kwargs);d=ezdxf.readfile(path);m=d.modelspace();m.delete_entity(next(iter(m)))
    m.add_lwpolyline([(80-x if mirror else x,y) for x,y in OUTER],close=True);d.saveas(path)


class ExportFrameTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.source=self.root/'source.dxf';self.cut=self.root/'cut.dxf'
        asymmetric(self.source);asymmetric(self.cut,mirror=True)
        from cad_analyzer import analyze_cad_file
        from profile_selection import outermost_containing_profile_index
        a=analyze_cad_file(self.source);self.profile=next(i+1 for i in range(len(a.profiles)) if outermost_containing_profile_index(a.profiles,i)==i)

    def check(self):return check_export_holes(self.source,self.cut,self.profile)

    def test_asymmetric_outer_uniquely_binds_without_fitting_holes(self):
        r=self.check();self.assertEqual(r['status'],'matched');self.assertEqual(r['axis_map'],'-xy')
        self.assertFalse(r['native_api_transform_verified']);self.assertTrue(r['outer_frame_verified'])

    def test_mirrored_holes_cannot_choose_another_frame(self):
        # Keep the reflected outer, but put circles on the wrong side.
        d=ezdxf.readfile(self.cut)
        for e in d.modelspace().query('CIRCLE'):e.dxf.center=(80-e.dxf.center.x,e.dxf.center.y,0)
        d.saveas(self.cut);r=self.check();self.assertEqual(r['axis_map'],'-xy');self.assertEqual(r['status'],'mismatch')

    def test_missing_wrong_diameter_and_shifted_holes_fail(self):
        for kw in ({'missing':True},{'diameter_error':.2},{'position_error':1}):
            asymmetric(self.cut,mirror=True,**kw);self.assertEqual(self.check()['status'],'mismatch')

    def test_symmetric_rectangle_stays_pending_even_with_asymmetric_holes(self):
        draw(self.source);draw(self.cut,mirror=True);self.profile=1
        r=self.check();self.assertEqual(r['status'],'frame_review_required');self.assertGreater(len(r['candidate_axis_maps']),1)
        self.assertNotIn('hole_comparison',r)

    def test_changed_outer_is_a_mismatch(self):
        d=ezdxf.readfile(self.cut);m=d.modelspace();p=next(e for e in m.query('LWPOLYLINE') if len(e)>4)
        coords=list(p.get_points('xy'));coords[4]=(coords[4][0]-1,coords[4][1]);p.set_points(coords,format='xy');d.saveas(self.cut)
        self.assertEqual(self.check()['status'],'mismatch')

    def test_curved_asymmetric_outer_uniquely_binds_and_rejects_radius_or_polyline_fake(self):
        import math
        from cad_analyzer import analyze_cad_file
        from profile_selection import outermost_containing_profile_index
        # Asymmetric plate: 80x40 with a single R8 quarter-circle fillet at top-right corner (72,40)->(80,32)
        def curved_asym(path, *, mirror=False, r_fillet=8.0, polyline_approx=False):
            doc=ezdxf.new();doc.units=4;m=doc.modelspace()
            def pt(x,y):return (80-x if mirror else x, y)
            if polyline_approx:
                pts=[pt(0,0),pt(80,0),pt(80,40-r_fillet)]
                for k in range(1,16):
                    ang=math.pi/2*(k/16)
                    pts.append(pt(80-r_fillet+r_fillet*math.cos(ang),40-r_fillet+r_fillet*math.sin(ang)))
                pts.extend([pt(80-r_fillet,40),pt(0,40)])
                m.add_lwpolyline(pts,close=True)
            else:
                # bulge = tan(theta/4); CCW from (80, 40-r) to (80-r, 40) is +90 deg -> bulge = tan(pi/8)
                b=math.tan(math.pi/8)
                verts=[(*pt(0,0),0),(*pt(80,0),0),(*pt(80,40-r_fillet),-b if mirror else b),(*pt(80-r_fillet,40),0),(*pt(0,40),0)]
                m.add_lwpolyline(verts,format='xyb',close=True)
            m.add_circle(pt(15,12),2.5)
            doc.saveas(path)
        curved_asym(self.source,mirror=False)
        a=analyze_cad_file(self.source)
        self.profile=next(i+1 for i in range(len(a.profiles)) if outermost_containing_profile_index(a.profiles,i)==i)
        curved_asym(self.cut,mirror=True)
        r=self.check();self.assertEqual(r['status'],'matched');self.assertEqual(r['axis_map'],'-xy')
        # Wrong fillet radius (R6 instead of R8, same 80x40 bounds!) must be rejected
        curved_asym(self.cut,mirror=True,r_fillet=6.0)
        self.assertEqual(self.check()['status'],'mismatch')
        # Polyline approximation of the arc must be rejected
        curved_asym(self.cut,mirror=True,r_fillet=8.0,polyline_approx=True)
        self.assertEqual(self.check()['status'],'mismatch')

    def test_symmetric_rounded_rectangle_stays_frame_review_required(self):
        import math
        from cad_analyzer import analyze_cad_file
        from profile_selection import outermost_containing_profile_index
        def sym_rounded(path, r=4.0):
            doc=ezdxf.new();doc.units=4;m=doc.modelspace();b=math.tan(math.pi/8)
            m.add_lwpolyline([
                (r,0,0),(60-r,0,b),(60,r,0),(60,35-r,b),
                (60-r,35,0),(r,35,b),(0,35-r,0),(0,r,b)
            ],format='xyb',close=True)
            m.add_circle((15,10),2.0)
            doc.saveas(path)
        sym_rounded(self.source,4.0);sym_rounded(self.cut,4.0)
        a=analyze_cad_file(self.source)
        self.profile=next(i+1 for i in range(len(a.profiles)) if outermost_containing_profile_index(a.profiles,i)==i)
        r=self.check()
        self.assertEqual(r['status'],'frame_review_required')
        self.assertEqual(r['reason'],'outer_frame_ambiguous')
        # Wrong radius on symmetric rounded rectangle still fails!
        sym_rounded(self.cut,2.0)
        self.assertEqual(self.check()['status'],'mismatch')

    def test_symmetric_rectangle_with_symmetric_holes_matches_without_ambiguity(self):
        from cad_analyzer import analyze_cad_file
        from profile_selection import outermost_containing_profile_index

        def make_sym(path, *, holes_x=(40, 80, 120, 160), radius=5.0):
            doc=ezdxf.new();doc.units=4;m=doc.modelspace()
            m.add_lwpolyline([(0,0),(200,0),(200,80),(0,80)],close=True)
            for hx in holes_x:
                m.add_circle((hx, 40.0), radius)
            doc.saveas(path)

        make_sym(self.source)
        make_sym(self.cut)
        a=analyze_cad_file(self.source)
        prof=next(i+1 for i in range(len(a.profiles)) if outermost_containing_profile_index(a.profiles,i)==i)
        r=check_export_holes(self.source,self.cut,prof)
        self.assertEqual(r['status'],'matched')
        self.assertTrue(r['outer_frame_verified'])
        self.assertTrue(r.get('symmetry_invariant'))
        self.assertEqual(len(r['candidate_axis_maps']),4)

        # Missing hole under all candidate frames -> explicit mismatch (not frame_review_required)
        make_sym(self.cut,holes_x=(40, 80, 120))
        r_missing=check_export_holes(self.source,self.cut,prof)
        self.assertEqual(r_missing['status'],'mismatch')
        self.assertEqual(r_missing['reason'],'holes_mismatch_under_all_candidate_frames')

        # Wrong diameter under all candidate frames -> explicit mismatch
        make_sym(self.cut,holes_x=(40, 80, 120, 160),radius=4.5)
        r_diam=check_export_holes(self.source,self.cut,prof)
        self.assertEqual(r_diam['status'],'mismatch')
        self.assertEqual(r_diam['reason'],'holes_mismatch_under_all_candidate_frames')

    def test_delivery_publishes_check_and_revalidates_without_touching_files(self):
        part=self.root/'test.SLDPRT';part.write_bytes(b'synthetic, not CAD evidence')
        def exporter(part,target,**kw):target.write_bytes(self.cut.read_bytes())
        with patch('solidworks_generator.export_flat_pattern_dxf',side_effect=exporter):
            receipt=export_sheet_delivery(part,source=self.source,source_sha256=sha(self.source),expected_size_mm=[80,40],
                thickness_mm=3,bend_count=0,selection=None,reopen={'sheet_parameters_verified':True},source_profile=self.profile)
        self.assertEqual(receipt['hole_check_status'],'matched')
        validate_delivery_receipt(receipt,part,sha(self.source),bend_count=0)

    def test_delivery_preserves_model_and_refuses_manifest_on_hole_error(self):
        asymmetric(self.cut,mirror=True,missing=True);part=self.root/'test.SLDPRT';part.write_bytes(b'keep model')
        def exporter(part,target,**kw):target.write_bytes(self.cut.read_bytes())
        with patch('solidworks_generator.export_flat_pattern_dxf',side_effect=exporter),self.assertRaises(ValueError):
            export_sheet_delivery(part,source=self.source,source_sha256=sha(self.source),expected_size_mm=[80,40],
                thickness_mm=3,bend_count=0,selection=None,reopen={'sheet_parameters_verified':True},source_profile=self.profile)
        self.assertEqual(part.read_bytes(),b'keep model');folder=part.parent/(part.stem+'-下料资料')
        self.assertTrue((folder/'failure.json').exists());self.assertFalse((folder/'manifest.json').exists())


class ReceiptConsistencyTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.source=self.root/'source.dxf';self.cut=self.root/'cut.dxf'
        asymmetric(self.source);asymmetric(self.cut,mirror=True)
        from cad_analyzer import analyze_cad_file
        from profile_selection import outermost_containing_profile_index
        a=analyze_cad_file(self.source);self.profile=next(i+1 for i in range(len(a.profiles)) if outermost_containing_profile_index(a.profiles,i)==i)
        self.part=self.root/'part.SLDPRT';self.part.write_bytes(b'synthetic model')

    def _export(self,*,source_profile=None,cut_file=None,resize=None):
        cut_src=cut_file or self.cut
        with patch('solidworks_generator.export_flat_pattern_dxf',side_effect=lambda p,t,**kw:t.write_bytes(cut_src.read_bytes())):
            return export_sheet_delivery(self.part,source=self.source,source_sha256=sha(self.source),expected_size_mm=[80,40],
                thickness_mm=3,bend_count=0,selection=None,reopen={'sheet_parameters_verified':True},
                resize=resize,source_profile=source_profile)

    def test_tampered_event_status_without_manifest_change_is_rejected(self):
        draw(self.source);draw(self.cut,mirror=True)
        receipt=self._export(source_profile=1)
        self.assertEqual(receipt['hole_check_status'],'frame_review_required')
        tampered=dict(receipt,hole_check_status='matched')
        with self.assertRaises(ValueError):
            validate_delivery_receipt(tampered,self.part,sha(self.source),bend_count=0,source_profile=1)

    def test_wrong_source_profile_model_resize_missing_file_and_hash_mismatch_rejected(self):
        from sheet_desktop_delivery import delivery_directory,resize_metadata
        receipt=self._export(source_profile=self.profile)
        with self.assertRaises(ValueError):
            validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=0,source_profile=self.profile+1)
        with self.assertRaises(ValueError):
            validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=0,resize=resize_metadata(2.0,False),source_profile=self.profile)
        # Swap model bytes
        orig_part=self.part.read_bytes();self.part.write_bytes(b'other model')
        with self.assertRaises(ValueError):
            validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=0,source_profile=self.profile)
        self.part.write_bytes(orig_part)
        # Tamper notes file hash
        folder=delivery_directory(self.part);notes=folder/'尺寸与工艺说明.txt';orig_notes=notes.read_bytes()
        notes.write_bytes(orig_notes+b'tamper')
        with self.assertRaises(ValueError):
            validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=0,source_profile=self.profile)
        # Missing file
        notes.unlink()
        with self.assertRaises(ValueError):
            validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=0,source_profile=self.profile)

    def test_legacy_receipt_cannot_claim_matched_and_reports_lower_scope(self):
        from sheet_desktop_delivery import inspect_delivery_manifest
        from ui.desktop import explain_task_result
        receipt=self._export(source_profile=None)
        self.assertEqual(receipt['hole_check_status'],'not_requested')
        validate_delivery_receipt(receipt,self.part,sha(self.source),bend_count=0)
        with self.assertRaises(ValueError):
            validate_delivery_receipt(dict(receipt,hole_check_status='matched'),self.part,sha(self.source),bend_count=0)
        info=inspect_delivery_manifest(self.part)
        self.assertEqual(info['hole_check_status'],'legacy_unverified')
        msg=explain_task_result({'status':'reopen_sheet_parameters_verified','name':'legacy','sheet_delivery_verified':True,
            'hole_check_status':info['hole_check_status'],'output_dir':receipt['directory'],'artifact':{'path':str(self.part)}})
        self.assertIn('较低验证范围',msg)
        self.assertNotIn('孔槽已在外轮廓唯一方向下核对',msg)

    def test_batch_summary_separates_matched_and_pending_from_manifest(self):
        from batch_sheet_delivery import summarize_batch_delivery,validate_batch_delivery_event
        from ui.desktop import explain_task_result
        from test_batch_delivery_identity import receipt_fixture
        job,done=receipt_fixture(self.root)
        summary=summarize_batch_delivery(done,job)
        self.assertEqual(summary['batch_models_completed'],2)
        self.assertEqual(summary['batch_delivery_verified_parts'],2)
        self.assertEqual(summary['hole_checks_matched'],1)
        self.assertEqual(summary['hole_checks_pending'],1)
        msg=explain_task_result(dict(summary,status='reopen_sheet_parameters_verified',name='batch',output_dir=str(self.root)))
        self.assertIn('模型完成：2/2 件',msg)
        self.assertIn('孔槽匹配：1 件；待确认：1 件',msg)
