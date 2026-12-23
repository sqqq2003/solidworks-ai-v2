import copy
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import ezdxf
from batch_sheet_delivery import selected_profile_map,validate_batch_delivery_event,summarize_batch_delivery
from sheet_desktop_delivery import export_sheet_delivery,sha


def receipt_fixture(root):
    from test_sheet_export_frame import asymmetric
    from test_sheet_hole_compare import draw
    from cad_analyzer import analyze_cad_file
    from batch_export import discover_sheet_parts
    source=root/'source.dxf';d=ezdxf.new();d.units=4
    components=[]
    for i,writer in enumerate((asymmetric,draw)):
        p=root/f'component{i}.dxf';writer(p);components.append(p)
        for entity in ezdxf.readfile(p).modelspace():
            e=entity.copy();e.translate(i*150,0,0);d.modelspace().add_entity(e)
    d.saveas(source);parts=discover_sheet_parts(analyze_cad_file(source));rows=[];models=[]
    for i,part in enumerate(parts):
        path=root/f'part{i}.SLDPRT';path.write_bytes(f'SYNTHETIC MODEL {i}'.encode())
        def exporter(part,target,**kw):target.write_bytes(components[i].read_bytes())
        with patch('solidworks_generator.export_flat_pattern_dxf',side_effect=exporter):
            receipt=export_sheet_delivery(path,source=source,source_sha256=sha(source),expected_size_mm=[80,40],
                thickness_mm=3,bend_count=0,selection=None,reopen={'sheet_parameters_verified':True},source_profile=part.profile_index+1)
        rows.append({'label':part.label,'profile':part.profile_index+1,'path':str(path),'bend_count':0,
            'status':'exported_pending_engineering_review','reopen':{'sheet_parameters_verified':True},'sheet_delivery':receipt})
        models.append({'label':part.label,'profile':part.profile_index+1,'path':str(path),'status':'passed'})
    job={'source':str(source),'source_sha256':sha(source),'selected_labels':[p.label for p in parts],'output_dir':str(root)}
    job['selected_profiles']=selected_profile_map(job)
    return job,{'deliveries':rows,'parts':models,'ok':2,'failed':0,'not_run':[],'total':2}


class BatchIdentityTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)
        self.job,self.done=receipt_fixture(self.root)

    def test_valid_same_source_mixed_hole_states(self):
        summary=summarize_batch_delivery(self.done,self.job)
        self.assertTrue(summary['batch_delivery_verified']);self.assertEqual(summary['hole_checks_matched'],1)
        self.assertEqual(summary['hole_checks_pending'],1)

    def test_same_model_cannot_count_twice_even_with_unique_labels(self):
        self.done['parts'][1]['path']=self.done['parts'][0]['path']
        self.done['deliveries'][1]['path']=self.done['deliveries'][0]['path']
        self.done['deliveries'][1]['sheet_delivery']=self.done['deliveries'][0]['sheet_delivery']
        with self.assertRaisesRegex(ValueError,'重复'):summarize_batch_delivery(self.done,self.job)

    def test_profile_swap_does_not_use_event_as_expected_identity(self):
        rows=self.done['deliveries'];rows[0]['profile'],rows[1]['profile']=rows[1]['profile'],rows[0]['profile']
        with self.assertRaisesRegex(ValueError,'轮廓'):validate_batch_delivery_event(self.done,self.job)

    def test_inflated_or_missing_model_counts_cannot_come_from_summary_only(self):
        for key,value in [('ok',3),('failed',1),('total',8),('not_run',[self.job['selected_labels'][0]])]:
            done=copy.deepcopy(self.done);done[key]=value
            with self.subTest(key=key),self.assertRaises(ValueError):summarize_batch_delivery(done,self.job)
        self.done.pop('parts')
        with self.assertRaises(ValueError):summarize_batch_delivery(self.done,self.job)

    def test_hardlink_alias_cannot_bypass_unique_artifact_count(self):
        alias=self.root/'alias.SLDPRT'
        try:os.link(self.done['parts'][0]['path'],alias)
        except OSError:self.skipTest('hardlink unavailable')
        self.done['parts'][1]['path']=str(alias)
        with self.assertRaisesRegex(ValueError,'重复'):validate_batch_delivery_event(self.done,self.job)

    def test_partial_model_failure_preserves_honest_zero_delivery_count(self):
        self.done['parts'][1].update(status='failed',path=None)
        self.done.update(ok=1,failed=1)
        self.done['deliveries']=[{'label':label,'status':'not_run'} for label in self.job['selected_labels']]
        summary=summarize_batch_delivery(self.done,self.job)
        self.assertEqual(summary['batch_models_completed'],1);self.assertEqual(summary['batch_models_failed'],1)
        self.assertEqual(summary['batch_delivery_verified_parts'],0);self.assertFalse(summary['batch_delivery_verified'])

    def test_missing_models_or_duplicate_directory_or_label_are_rejected(self):
        for kind in ('missing_file','duplicate_directory','duplicate_label'):
            done=copy.deepcopy(self.done)
            if kind=='missing_file':done['parts'][0]['path']=str(self.root/'missing.SLDPRT')
            elif kind=='duplicate_directory':done['deliveries'][1]['sheet_delivery']=done['deliveries'][0]['sheet_delivery']
            else:done['parts'][1]['label']=done['parts'][0]['label']
            with self.subTest(kind=kind),self.assertRaises((ValueError,OSError)):validate_batch_delivery_event(done,self.job)

    def test_confirmed_profile_map_cannot_be_substituted(self):
        from project_workbench import confirm_job,build_command
        exe=self.root/'SLDWORKS.exe';exe.touch()
        job=confirm_job(dict(self.job,kind='sheet',action='batch',sheet_delivery=True,sw_exe=str(exe),
            output_dir=str(self.root/'new'),thickness=3,radius=1,angle=90))
        self.assertEqual(job['selected_profiles'],self.job['selected_profiles'])
        build_command(job)
        key=job['selected_labels'][0];job['selected_profiles'][key]+=1
        with self.assertRaises(ValueError):confirm_job(job)
