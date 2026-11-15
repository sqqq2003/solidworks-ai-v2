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
        # Part 1: asymmetric (matched)
        p1=self.root/'p1.SLDPRT';p1.write_bytes(b'p1')
        with patch('solidworks_generator.export_flat_pattern_dxf',side_effect=lambda p,t,**kw:t.write_bytes(self.cut.read_bytes())):
            r1=export_sheet_delivery(p1,source=self.source,source_sha256=sha(self.source),expected_size_mm=[80,40],
                thickness_mm=3,bend_count=0,selection=None,reopen={'sheet_parameters_verified':True},source_profile=self.profile)
        # Part 2: symmetric rectangle (frame_review_required)
        src2=self.root/'src2.dxf';cut2=self.root/'cut2.dxf'
        draw(src2);draw(cut2,mirror=True)
        p2=self.root/'p2.SLDPRT';p2.write_bytes(b'p2')
        with patch('solidworks_generator.export_flat_pattern_dxf',side_effect=lambda p,t,**kw:t.write_bytes(cut2.read_bytes())):
            r2=export_sheet_delivery(p2,source=src2,source_sha256=sha(src2),expected_size_mm=[80,40],
                thickness_mm=3,bend_count=0,selection=None,reopen={'sheet_parameters_verified':True},source_profile=1)
        # Even if only checking p1 + p2 under same source hash in job:
        done={'ok':2,'failed':0,'not_run':[],'deliveries':[
            {'label':'A','profile':self.profile,'path':str(p1),'bend_count':0,'status':'exported_pending_engineering_review',
             'reopen':{'sheet_parameters_verified':True},'sheet_delivery':r1},
            {'label':'B','profile':1,'path':str(p2),'bend_count':0,'status':'exported_pending_engineering_review',
             'reopen':{'sheet_parameters_verified':True},'sheet_delivery':r2},
        ]}
        # Use p1's source for both in validate_batch_delivery_event? p2 was exported from src2, so test summarize_batch_delivery directly:
        summary=summarize_batch_delivery(done,{'selected_labels':['A','B']})
        self.assertEqual(summary['batch_models_completed'],2)
        self.assertEqual(summary['batch_delivery_verified_parts'],2)
        self.assertEqual(summary['hole_checks_matched'],1)
        self.assertEqual(summary['hole_checks_pending'],1)
        msg=explain_task_result(dict(summary,status='reopen_sheet_parameters_verified',name='batch',output_dir=str(self.root)))
        self.assertIn('模型完成：2/2 件',msg)
        self.assertIn('孔槽匹配：1 件；待确认：1 件',msg)
