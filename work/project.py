"""Whole-project capability, environment and serial job-manifest entrypoint."""
import argparse
import json
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT),str(ROOT/'src')]
from app_logging import configure_utf8_streams, project_version
from project_workbench import capabilities, doctor, run_batch, write_report

EXIT_CODES_EPILOG = """退出码说明:
  0: 命令成功（不等于 SolidWorks 实机或机械验收通过）
  1: 执行失败 / 冲突 (failed / conflict)
  2: 命令行参数缺失或错误 (argument error)
  3: 需要人工审核 / 待映射 / 待原生执行 (review_required / pending_mapping / ready_for_native)
示例: python examples/project_smoke.py
      python work/project.py batch runtime/whole-project-smoke/jobs.json
"""
QL_LIST_GUIDANCE = (
    'QL 配置必须是 JSON 对象；ql --config 请使用 examples/ql5050px_unified_config.json。'
    'examples/ql5050px_pipeline.json 是低层流水线任务列表，请使用 '
    'python examples/ql5050px_worker.py examples/ql5050px_pipeline.json --output <新目录>；'
    '不是 work/project.py batch 所需的 schema_version/jobs 作业清单。'
)


def main():
    configure_utf8_streams()
    p = argparse.ArgumentParser(description=__doc__, epilog=EXIT_CODES_EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--version', action='version', version=project_version(ROOT))
    commands = p.add_subparsers(dest='command', required=True)
    commands.add_parser('status', help='检查并输出当前系统的 CAD 自动化能力与待验范围')
    commands.add_parser('doctor', help='诊断 Python 依赖；不会启动 SolidWorks 或验证实机')
    ql = commands.add_parser('ql', help='QL-5050PX 离线工作流，不写入原生 CAD')
    from ql5050px.workflow import ACTIONS
    ql.add_argument('--action', choices=sorted(ACTIONS), default='plan', help='离线工作流动作，默认 plan')
    ql.add_argument('--config', type=Path, required=True,
        help='JSON 对象配置，如 examples/ql5050px_unified_config.json（不是任务列表）')
    ql.add_argument('--output-dir', type=Path, help='新输出目录；pipeline 等写入动作需要此项')
    ql.add_argument('--resume', action='store_true', help='恢复同一 pipeline 的输出目录，保持输入不变')
    batch = commands.add_parser('batch', help='批量串行执行 schema_version/jobs 作业清单')
    batch.add_argument('manifest', type=Path,
        help='JSON 作业清单；先运行 examples/project_smoke.py 可生成 runtime/whole-project-smoke/jobs.json')
    batch.add_argument('--reports', type=Path, default=ROOT/'runtime/project-reports', help='批次报告保存目录')
    release=commands.add_parser('release',help='Unified offline planning/package; no CAD execution')
    release.add_argument('request',type=Path)
    release.add_argument('--out',type=Path,required=True)
    native_doctor=commands.add_parser('native-doctor',help='Read-only active COM environment; no writes or spawn')
    native_doctor.add_argument('--sw-exe',type=Path)
    acceptance=commands.add_parser('export-acceptance',help='Redacted evidence export without CAD binaries')
    acceptance.add_argument('batch_root',type=Path)
    acceptance.add_argument('--out',type=Path,required=True)
    production_review=commands.add_parser('review-production',help='Bind declared local CAD/template bytes and implementation to reviewed plan')
    production_review.add_argument('plan',type=Path)
    production_review.add_argument('--out',type=Path,required=True)
    production_export=commands.add_parser('export-production',help='Audit whole-machine checkpoint and export evidence ZIP')
    production_export.add_argument('directory',type=Path)
    production_export.add_argument('--out',type=Path,required=True)
    production=commands.add_parser('native-production',help='Explicit owned Windows whole-machine execution')
    production.add_argument('plan',type=Path)
    production.add_argument('--sw-exe',type=Path,required=True)
    production.add_argument('--output',type=Path,required=True)
    production.add_argument('--review-sha256',required=True)
    native = commands.add_parser('native-parts',help='Explicit Windows native batch; requires reviewed templates and plans')
    native.add_argument('manifest',type=Path)
    native.add_argument('--output',type=Path,required=True)
    native.add_argument('--resume',action='store_true')
    golden=commands.add_parser('golden-check',help='Assess reported p248 evidence without rewriting it')
    golden.add_argument('accept',type=Path)
    golden.add_argument('--verification',type=Path)
    recovery=commands.add_parser('recover-parts',help='Record operator recovery only after worker exit')
    recovery.add_argument('attempt',type=Path)
    recovery.add_argument('--reviewer',required=True)
    recovery.add_argument('--evidence',required=True)
    cad=commands.add_parser('plan-cad',help='Analyze CAD and attach reviewed feature IR without guessing depth')
    cad.add_argument('input',type=Path)
    cad.add_argument('--features',type=Path,required=True)
    cad.add_argument('--out',type=Path,required=True)
    review=commands.add_parser('review-parts',help='Bind explicit recipe review to local SW/template configuration')
    review.add_argument('manifest',type=Path)
    review.add_argument('--sw-exe',type=Path,required=True)
    review.add_argument('--template',type=Path,required=True)
    review.add_argument('--sketch-plane',required=True)
    review.add_argument('--out',type=Path,required=True)
    args = p.parse_args()
    try:
        if args.command == 'release':
            from unified_project import build_release
            report=build_release(json.loads(args.request.read_text(encoding='utf-8-sig')),args.out)
        elif args.command == 'status':
            report = capabilities()
        elif args.command == 'native-doctor':
            from ql5050px.native_environment import inspect_environment
            report=inspect_environment(args.sw_exe)
        elif args.command == 'export-acceptance':
            from ql5050px.acceptance_report import export_acceptance
            report=export_acceptance(args.batch_root,args.out)
        elif args.command == 'doctor':
            report = doctor()
            missing = [name for name in ('ezdxf', 'tkinter') if not report[name + '_available']]
            report['summary'] = ('WARN: 缺少依赖 ' + ', '.join(missing) if missing else 'PASS: 离线/桌面依赖可导入')
            report['summary'] += '；WARN: 桌面显示、SolidWorks 实机和机械验收尚未验证，不能生产放行。'
            print(report['summary'], file=sys.stderr)
        elif args.command == 'golden-check':
            from ql5050px.golden_gate import evaluate_p248
            evidence=json.loads(args.accept.read_text(encoding='utf-8-sig'))
            verification=json.loads(args.verification.read_text(encoding='utf-8-sig')) if args.verification else None
            report={'status':'review_required','evidence':evaluate_p248(evidence,verification)}
        elif args.command == 'recover-parts':
            from ql5050px.modeling_recovery import recover_attempt
            report={'status':'review_required','recovery':recover_attempt(args.attempt,reviewer=args.reviewer,evidence=args.evidence)}
        elif args.command == 'plan-cad':
            import hashlib
            from ql5050px.cad_features import geometry,feature_plan
            request=json.loads(args.features.read_text(encoding='utf-8-sig'));request['cad_path']=str(args.input.resolve())
            plan=feature_plan(request);plan['cad_source']={'path':str(args.input.resolve()),'sha256':hashlib.sha256(args.input.read_bytes()).hexdigest()}
            report={'status':'review_required','geometry':geometry(request),'plan':plan}
            with args.out.open('x',encoding='utf-8') as stream:json.dump(report,stream,ensure_ascii=False,indent=2)
        elif args.command == 'review-parts':
            from ql5050px.modeling_delivery import prepare_jobs
            data=json.loads(args.manifest.read_text(encoding='utf-8-sig'))
            jobs=prepare_jobs(data,sw_exe=args.sw_exe,template=args.template,sketch_plane=args.sketch_plane,review=True)
            with args.out.open('x',encoding='utf-8') as stream:json.dump({'jobs':jobs},stream,ensure_ascii=False,indent=2)
            report={'status':'review_required','reviewed_manifest':str(args.out),'job_count':len(jobs)}
        elif args.command == 'review-production':
            from ql5050px.production_review import seal_production_review
            plan=seal_production_review(json.loads(args.plan.read_text(encoding='utf-8-sig')))
            with args.out.open('x',encoding='utf-8') as stream:json.dump(plan,stream,ensure_ascii=False,indent=2)
            report={'status':'review_required','reviewed_plan':str(args.out),'review_sha256':plan['review_sha256']}
        elif args.command == 'export-production':
            from ql5050px.production_acceptance import export_production_acceptance
            report=export_production_acceptance(args.directory,args.out)
        elif args.command == 'native-production':
            from ql5050px.production import validate_review
            from ql5050px.native_machine import run_owned_native
            plan=json.loads(args.plan.read_text(encoding='utf-8-sig'))
            validate_review(plan,args.review_sha256)
            from ql5050px.production_review import verify_production_inputs
            verify_production_inputs(plan,require_seal=True)
            report=run_owned_native(args.sw_exe,args.output,'production',{'plan':plan,'review_sha256':args.review_sha256})
        elif args.command == 'native-parts':
            if sys.platform!='win32':raise ValueError('native batch requires Windows')
            from ql5050px.modeling_supervisor import supervise
            data=json.loads(args.manifest.read_text(encoding='utf-8-sig'))
            report=supervise(data['jobs'],args.output,resume=args.resume)
        elif args.command == 'ql':
            from ql5050px.workflow import run_workflow
            config = json.loads(args.config.read_text(encoding='utf-8-sig'))
            if not isinstance(config, dict):
                raise ValueError(QL_LIST_GUIDANCE)
            report = run_workflow(args.action, config, output_dir=args.output_dir, resume=args.resume)
        else:
            data = json.loads(args.manifest.read_text(encoding='utf-8-sig'))
            if not isinstance(data, dict):
                raise ValueError('batch 作业清单必须是含 schema_version=1 和 jobs 数组的 JSON 对象。' + QL_LIST_GUIDANCE)
            if data.get('schema_version') != 1:
                raise ValueError('unsupported job manifest schema')
            jobs = data['jobs']
            if not isinstance(jobs, list) or any(not isinstance(job, dict) for job in jobs):
                raise ValueError('jobs 必须是 JSON 对象数组')
            for job in jobs:
                for key in ('source','output','sw_exe','config','output_dir'):
                    if key in job and not Path(job[key]).is_absolute():
                        job[key] = str((args.manifest.resolve().parent/job[key]).resolve())
            report = run_batch(jobs)
            report['report_file'] = str(write_report(report, args.reports))
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1 if report.get('status') in {'failed','conflict'} else (3 if report.get('status') in {'review_required','pending_mapping','ready_for_native'} else 0)
    except (OSError, ValueError, KeyError, TypeError, RuntimeError, TimeoutError) as exc:
        err_msg = str(exc)
        filename = str(getattr(exc, 'filename', None) or '').replace('\\', '/')
        if isinstance(exc, FileNotFoundError):
            err_msg = f'指定的文件或路径不存在: {filename}'
            if args.command == 'batch' and filename == str(args.manifest).replace('\\', '/'):
                err_msg += '；示例 jobs.json 请先运行 python examples/project_smoke.py 生成。'
        elif isinstance(exc, PermissionError):
            err_msg = f'没有权限访问文件或路径: {filename}'
        elif isinstance(exc, IsADirectoryError):
            err_msg = f'需要文件，但指定的是目录: {filename}'
        print(json.dumps({'status': 'failed', 'error': err_msg}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
