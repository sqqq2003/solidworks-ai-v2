"""Generate and verify a native roller from its reviewed axial sketches."""
import argparse
import json
import math
from pathlib import Path
import sys
import traceback

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'src')]

from cad_checkpoint import digest_file
from drawing_review import atomic_json
from existing_part_resize import _geometry,_interface,_span
from ql5050px.native_machine import NativeMachineDriver
from roller_profile_template import build_profile_roller,capture_profiles,resize_profiles
from sw_owned_launch import attached_solidworks
from sw_session import current_lease,run_on_task_sta
from turned_part import _model_volume


def verify_roller_rebuild(source,configuration,sketches,target,out,executable):
    import solidworks_generator as sw

    source=source.resolve(strict=True)
    if source.suffix.casefold()!='.sldprt' or not configuration or len(sketches)<2:
        raise ValueError('需提供滚筒零件、配置及按凸台和切除顺序排列的草图')
    out=out.resolve()
    out.mkdir(exist_ok=False)
    source_hash=digest_file(source)
    report={'status':'started','target_mm':target,'production_approved':False}

    def native():
        with attached_solidworks(executable, require_empty=True) as binding:
            module=sw.ensure_solidworks_typelib()
            app=sw._as_interface(module,binding.app,'ISldWorks')
            lease=current_lease()
            lease.note_bound_application(app)
            driver=NativeMachineDriver(lease,out)
            driver.app=app
            before=driver.open_document(source,configuration,readonly=True)
            try:
                from part_verification import read_active_configuration_name
                if read_active_configuration_name(before,sw)!=configuration:
                    raise RuntimeError('原件活动配置与指定配置不一致')
                master=capture_profiles(before,source,sketches,sw,module)
                geometry=_geometry(before,sw,module)
                volume=_model_volume(before)
            finally:
                driver.close_document(before)
            baseline=_span(geometry)[0]
            if baseline<=0 or volume is None or volume<=0:
                raise RuntimeError('原件基准长度或体积未确认')
            master.update(schema_version=1,baseline_mm=baseline,source_configuration=configuration,
                          parameter='roller_overall_length_mm')
            atomic_json(out/'滚筒旋转母版.json',master,exclusive=True)
            report['original_mm']=_span(geometry)
            report['original_volume_m3']=volume
            report['profile_counts']=[len(profile) for profile in master['profiles']]
            report['arc_count']=sum(row['kind']=='arc' for profile in master['profiles'] for row in profile)
            for label,length in [('基准复建',baseline),('目标滚筒',target)]:
                path=out/(label+'.SLDPRT')
                report['current_step']=label
                plan=resize_profiles(master['profiles'],baseline,length)
                build_profile_roller(driver,plan,length,path)
                reopened=driver.open_document(path,readonly=True)
                try:
                    candidate=_geometry(reopened,sw,module)
                    measured_volume=_model_volume(reopened)
                finally:
                    driver.close_document(reopened)
                original_interfaces=_interface(geometry,0,False)
                new_interfaces=_interface(candidate,0,False)
                checks={'axial_length':math.isclose(_span(candidate)[0],length,abs_tol=.01),
                        'radial_envelope':_span(candidate)[1:]==_span(geometry)[1:],
                        'body_face_counts':(candidate['bodies'],candidate['faces'])==(geometry['bodies'],geometry['faces']),
                        'end_cylinders':new_interfaces==original_interfaces}
                if length==baseline:
                    checks['baseline_volume']=measured_volume is not None and math.isclose(measured_volume,volume,rel_tol=1e-5)
                evidence={'path':str(path),'reopened_mm':_span(candidate),'volume_m3':measured_volume,'checks':checks}
                report[label]=evidence
                if not all(checks.values()):
                    evidence.update(
                        original_face_counts=[geometry['bodies'],geometry['faces']],
                        candidate_face_counts=[candidate['bodies'],candidate['faces']],
                        missing_interfaces=[repr(x) for x in (original_interfaces-new_interfaces).elements()],
                        extra_interfaces=[repr(x) for x in (new_interfaces-original_interfaces).elements()])
                    raise RuntimeError(label+'与原件实测形状核对未通过')
            report['status']='part_reopen_verified'

    try:
        run_on_task_sta(native,timeout=420,task_name='roller-profile-reconstruction')
    except Exception as error:
        report.update(status='blocked',error=str(error),diagnostic=traceback.format_exc())
    report['source_unchanged']=digest_file(source)==source_hash
    if not report['source_unchanged']:
        report['status']='blocked'
    atomic_json(out/'滚筒母版实机对照.json',report,exclusive=True)
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source',type=Path,required=True)
    parser.add_argument('--configuration',required=True)
    parser.add_argument('--sketch',dest='sketches',action='append',required=True)
    parser.add_argument('--target-mm',type=float,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--sw-exe',type=Path,required=True,
                        help='正在运行且未打开文档的唯一 SolidWorks 实例')
    args=parser.parse_args()
    result=verify_roller_rebuild(args.source,args.configuration,args.sketches,args.target_mm,args.out,args.sw_exe)
    print(json.dumps(result,ensure_ascii=False))
    raise SystemExit(0 if result['status']=='part_reopen_verified' else 1)
