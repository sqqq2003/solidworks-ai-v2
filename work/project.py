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
    batch_drw=commands.add_parser('batch-drawings',help='隔离 SolidWorks 会话批量一键出工程图（SLDDRW+PDF+BOM CSV+PDF核验）')
    batch_drw.add_argument('--manifest',type=Path,help='批量出图 JSON 清单（含 items 数组）；与 --model 二选一')
    batch_drw.add_argument('--model',dest='models',action='append',type=Path,help='单个或多个零件/总装模型路径（可重复）')
    batch_drw.add_argument('--models-root',type=Path,required=True,help='只读模型工作副本根目录（执行前后校验原件未修改）')
    batch_drw.add_argument('--out',type=Path,required=True,help='新建输出目录（已存在则拒绝）')
    batch_drw.add_argument('--sw-exe',type=Path,required=True,help='本机 SLDWORKS.exe 路径')
    batch_drw.add_argument('--sheet',choices=('A2','A3'),default='A2',help='未用清单时的默认图幅')
    batch_drw.add_argument('--scale',default='1:5',help='未用清单时的默认比例，如 1:5')
    batch_drw.add_argument('--config-name',action='append',dest='config_names',help='可选的多配置名称（可重复，为同一模型按配置分别出图）')
    batch_drw.add_argument('--drawing-preset',type=Path,help='带文件哈希的工厂图框和 BOM 记录')
    batch_drw.add_argument('--details-file',type=Path,help='单件模型可选的尺寸/标题栏 JSON 方案')
    batch_drw.add_argument('--reuse-existing',action='store_true',help='复用唯一已运行的空白 SolidWorks 实例')
    batch_drw.add_argument('--no-png',action='store_true',help='跳过 PDF 首页 PNG 渲染')
    five_drw=commands.add_parser('five-sheets',help='生成与桌面 Chutu 一致的公司五张套图 DXF（钣金/方管/明细/总图/三视图）')
    five_drw.add_argument('--asm',type=Path,help='可选的总装 .SLDASM 路径（默认只读 SolidWorks 2025 提取尺寸与数量）')
    five_drw.add_argument('--sw-exe',type=Path,help='本机 SLDWORKS.exe 路径（实机读取总装时必填）')
    five_drw.add_argument('--template-dir',type=Path,help='可选的 Chutu 模板目录（默认自动检测 D:\\工程\\出图自动化）')
    five_drw.add_argument('--out',type=Path,required=True,help='新建输出目录（已存在则拒绝）')
    five_drw.add_argument('--machine-name',default='',help='机器名称（用于文件名前缀与标题栏）')
    five_drw.add_argument('--title-block-name',default='',help='可选标题栏图名覆盖')
    five_drw.add_argument('--thickness',type=float,help='可选钣金板厚（mm）')
    five_drw.add_argument('--order',default='',help='可选订单编号')
    five_drw.add_argument('--revision',default='',help='可选交付版次')
    five_drw.add_argument('--config-override',type=Path,help='可选 JSON 配置覆盖文件')
    five_drw.add_argument('--offline',action='store_true',help='仅按模板/配置离线出图，不启动 SolidWorks')
    five_drw.add_argument('--no-preview',action='store_true',help='跳过 DXF 预览 PNG 渲染')
    five_drw.add_argument('--laser-manifest',type=Path,help='可选整机 laser_export_manifest.json，用实机展开几何替换模板钣金图')
    five_drw.add_argument('--live-banjin',action='store_true',help='直接遍历总装实机导出展开几何替换模板钣金图')
    five_drw.add_argument('--reuse-existing',action='store_true',help='复用唯一已运行的空白 SolidWorks 实例')
    five_drw.add_argument('--machine-pack',default='',help='可选通用机型模板包 ID 或 JSON 路径')
    asm_audit=commands.add_parser('assembly-audit',help='只读审计 SolidWorks 装配体引用完整性、焊件分组与可选配合/干涉检查')
    asm_audit.add_argument('assembly',type=Path,help='装配体 .SLDASM 工作副本路径')
    asm_audit.add_argument('--sw-exe',type=Path,required=True,help='本机 SLDWORKS.exe 路径')
    asm_audit.add_argument('--expected-root',type=Path,help='期望所有引用子件所在的根目录（越界引用判为 external）')
    asm_audit.add_argument('--check-mates',action='store_true',help='同时打开装配体只读检查配合错误与体积干涉')
    asm_audit.add_argument('--out',type=Path,help='可选的新 JSON 报告保存路径')

    laser_exp=commands.add_parser('export-laser-dxf',help='遍历整机装配体按板厚分组批量导出激光下料 DXF 与汇总表')
    laser_exp.add_argument('--asm',type=Path,help='总装 .SLDASM 路径')
    laser_exp.add_argument('--out',type=Path,required=True,help='新建输出目录（已存在则拒绝）')
    laser_exp.add_argument('--sw-exe',type=Path,help='本机 SLDWORKS.exe 路径（实机遍历导出时必填）')
    laser_exp.add_argument('--sets',type=int,default=1,help='生产套数（默认 1）')
    laser_exp.add_argument('--order',default='',help='可选订单编号')
    laser_exp.add_argument('--revision',default='',help='可选交付版次')
    laser_exp.add_argument('--no-bend-ref',action='store_true',help='不导出折弯参考 DXF')
    laser_exp.add_argument('--no-excel',action='store_true',help='不自动生成采购与下料汇总 Excel')
    laser_exp.add_argument('--no-preview',action='store_true',help='跳过 DXF 预览 PNG 渲染')
    laser_exp.add_argument('--reuse-existing',action='store_true',help='复用唯一已运行的空白 SolidWorks 实例')
    laser_exp.add_argument('--offline-fixture',type=Path,help='可选离线测试/夹具 JSON 文件（跳过 SolidWorks）')
    laser_exp.add_argument('--resume',action='store_true',help='从断点续跑，跳过已完成并校验通过的零件 DXF')
    laser_exp.add_argument('--retry-failed-only',action='store_true',help='仅重跑此前失败的零件')
    laser_exp.add_argument('--recycle-every',type=int,default=25,help='实机每处理多少个零件安全重启一次 SolidWorks 会话（默认 25）')

    excel_exp=commands.add_parser('export-excel',help='从五张套图清单或整机激光导出清单生成采购与下料汇总 Excel')
    excel_exp.add_argument('--five-sheets-manifest',type=Path,help='可选 five_sheets_manifest.json 路径')
    excel_exp.add_argument('--laser-manifest',type=Path,help='可选 laser_export_manifest.json 路径')
    excel_exp.add_argument('--out',type=Path,required=True,help='新建 .xlsx 文件路径或输出目录')
    excel_exp.add_argument('--sets',type=int,default=1,help='生产套数（默认 1）')
    excel_exp.add_argument('--order',default='',help='可选订单编号')
    excel_exp.add_argument('--revision',default='',help='可选交付版次')

    bprops=commands.add_parser('batch-props',help='只读核对或向模型副本批量写入 SolidWorks 自定义属性（绝不改动原件）')
    bprops_mode=bprops.add_mutually_exclusive_group()
    bprops_mode.add_argument('--read-only',action='store_true',help='仅只读巡检自定义属性')
    bprops_mode.add_argument('--write',action='store_true',help='复制到 --out 后批量写入并重开核对')
    bprops.add_argument('--source',action='append',type=Path,required=True,help='输入模型 (.SLDASM/.SLDPRT) 或目录（可重复传入）')
    bprops.add_argument('--out',type=Path,help='--write 模式下的新建副本输出目录')
    bprops.add_argument('--sw-exe',type=Path,help='本机 SLDWORKS.exe 路径')
    bprops.add_argument('--prop',action='append',default=[],help='待写入键值，格式 KEY=VALUE（可重复传入）')
    bprops.add_argument('--config-name',default='',help='配置名（留空写入通用自定义属性）')
    bprops.add_argument('--drawing-prefix',default='',help='自动顺序生成「图号」属性的前缀')
    bprops.add_argument('--no-auto-mass',action='store_true',help='跳过自动计算并写入「重量」属性')
    bprops.add_argument('--reuse-existing',action='store_true',help='复用唯一已运行的空白 SolidWorks 实例')
    bprops.add_argument('--offline-fixture',type=Path,help='可选离线测试夹具 JSON 文件')

    vis_rev=commands.add_parser('visual-review',help='对五张套图或整机激光导出目录执行确定性视觉与 DXF 自检')
    vis_rev.add_argument('--pack',type=Path,required=True,help='导出输出目录（含 five_sheets_manifest.json 或 laser_export_manifest.json）')
    vis_rev.add_argument('--kind',choices=('auto','five_sheets','laser'),default='auto',help='清单类型（默认自动识别）')
    vis_rev.add_argument('--no-write',action='store_true',help='仅返回 JSON，不写出 visual_review_report.json')

    full_del=commands.add_parser('full-delivery',help='一键全套交付：整机激光分厚DXF -> 真钣金五张套图/合订本PDF -> 4-Sheet Excel -> 视觉自检 -> 车间交付包')
    full_del.add_argument('--out',type=Path,required=True,help='新建全套交付输出目录（已存在则拒绝）')
    full_del.add_argument('--asm',type=Path,help='总装 .SLDASM 路径')
    full_del.add_argument('--sw-exe',type=Path,help='本机 SLDWORKS.exe 路径')
    full_del.add_argument('--template-dir',type=Path,help='可选 Chutu 模板目录')
    full_del.add_argument('--machine-name',default='',help='机器名称（用于文件名前缀与标题栏）')
    full_del.add_argument('--thickness',type=float,help='可选钣金板厚（mm）')
    full_del.add_argument('--order',default='ORD-AUTO',help='订单编号')
    full_del.add_argument('--revision',default='R01',help='交付版次')
    full_del.add_argument('--sets',type=int,default=1,help='生产套数（默认 1）')
    full_del.add_argument('--offline',action='store_true',help='离线按模板与可选激光夹具执行，不启动 SolidWorks')
    full_del.add_argument('--offline-laser-fixture',type=Path,help='可选离线激光导出夹具 JSON 路径')
    full_del.add_argument('--reuse-existing',action='store_true',help='复用唯一已运行的空白 SolidWorks 实例')
    full_del.add_argument('--no-preview',action='store_true',help='跳过 PNG 预览、合订本 PDF 与像素视觉自检')
    full_del.add_argument('--resume',action='store_true',help='基于断点文件续跑已完成的交付阶段')
    full_del.add_argument('--machine-pack',default='',help='可选通用机型模板包 ID 或 JSON 路径')
    full_del.add_argument('--include-cost-sheet',action='store_true',help='在 Excel 汇总中附带板材排样与成本估算页')
    full_del.add_argument('--include-bar-cutting-sheet',action='store_true',help='在 Excel 汇总中附带 6 米型材定尺锯切排料单页')

    dfm_p=commands.add_parser('dfm-preflight',help='对整机激光下料目录或单张 DXF 执行钣金 DFM 可制造性预检')
    dfm_p.add_argument('--pack',type=Path,help='激光导出/全套交付目录或 laser_export_manifest.json 路径')
    dfm_p.add_argument('--dxf',type=Path,help='单张切割 DXF 文件路径')
    dfm_p.add_argument('--bend-ref-dxf',type=Path,help='可选单张折弯参考 DXF 路径')
    dfm_p.add_argument('--thickness',type=float,default=4.0,help='单张 DXF 预检板厚 mm（默认 4.0）')
    dfm_p.add_argument('--radius',type=float,default=1.0,help='单张 DXF 折弯内R mm（默认 1.0）')
    dfm_p.add_argument('--no-write',action='store_true',help='仅返回 JSON，不写出 dfm_preflight_report.json')

    intf_p=commands.add_parser('interference-preflight',help='执行总装 3D 干涉、最小间隙预检与历史基线比对')
    intf_p.add_argument('--asm',type=Path,help='总装 .SLDASM 路径')
    intf_p.add_argument('--sw-exe',type=Path,help='本机 SLDWORKS.exe 路径')
    intf_p.add_argument('--out',type=Path,help='可选报告输出目录（写出 interference_preflight_report.json）')
    intf_p.add_argument('--min-clearance',type=float,default=0.5,help='最小安全间隙阈值 mm（默认 0.5）')
    intf_p.add_argument('--offline-fixture',type=Path,help='可选离线干涉与间隙测试夹具 JSON 路径')
    intf_p.add_argument('--reuse-existing',action='store_true',help='复用唯一已运行的空白 SolidWorks 实例')

    rev_p=commands.add_parser('revision-diff',help='对比旧版与新版交付目录/清单差异，生成 JSON 与 Markdown 改版变更单')
    rev_p.add_argument('--old',type=Path,required=True,help='旧版交付目录或 manifest JSON 路径')
    rev_p.add_argument('--new',type=Path,required=True,help='新版交付目录或 manifest JSON 路径')
    rev_p.add_argument('--out',type=Path,help='可选差异报告输出目录（写出 revision_diff_report.json 与 改版变更清单.md）')

    mp_p=commands.add_parser('machine-packs',help='列出、识别或校验通用多机型模板包（滚筒/皮带/提升机架/钣金机箱与自定义包）')
    mp_p.add_argument('--list',action='store_true',help='列出所有可用内置与自定义机型模板包')
    mp_p.add_argument('--detect-name',default='',help='按总装名称与可选零件关键词自动识别最匹配机型包')
    mp_p.add_argument('--part',action='append',default=[],help='可选零件名称（可重复传入）')
    mp_p.add_argument('--pack',default='',help='查看指定 pack_id 或 JSON 文件详情')

    lay_p=commands.add_parser('drawing-layout-check',help='执行工程图智能图幅/比例推荐及只读 DXF/标注防重叠避让重排')
    lay_p.add_argument('--dxf',type=Path,help='可选待审计 DXF 文件路径')
    lay_p.add_argument('--fixture',type=Path,help='可选图幅与标注几何布局夹具 JSON 文件路径')
    lay_p.add_argument('--preferred-sheet',default='A3',help='优先推荐图幅（默认 A3）')
    lay_p.add_argument('--out',type=Path,help='可选布局报告输出目录（写出 drawing_layout_report.json）')

    adiag_p=commands.add_parser('assembly-diagnostics',help='执行总装配合/方程式/外部引用/特征统一因果诊断与修复排序规划')
    adiag_p.add_argument('--asm',type=Path,help='总装 .SLDASM 路径')
    adiag_p.add_argument('--sw-exe',type=Path,help='本机 SLDWORKS.exe 路径')
    adiag_p.add_argument('--offline-fixture',type=Path,help='可选离线装配诊断快照夹具 JSON 路径')
    adiag_p.add_argument('--out',type=Path,help='可选诊断输出目录（写出 reconstruction_diagnostics_report.json 与 Markdown 修复方案）')
    adiag_p.add_argument('--reuse-existing',action='store_true',help='复用唯一已运行的空白 SolidWorks 实例')

    commands.add_parser('mcp-server',help='启动标准库 Stdio JSON-RPC 2.0 MCP Server（供 AI 客户端直接接入）')
    args = p.parse_args()
    try:
        if args.command == 'mcp-server':
            from sw_mcp_server import serve_stdio
            serve_stdio()
            return 0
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
        elif args.command == 'batch-drawings':
            if sys.platform!='win32':raise ValueError('batch-drawings requires Windows SolidWorks')
            from batch_drawing_export import export_batch_drawings
            from drawing_setup import detect_drawing_resources, load_drawing_details
            if bool(args.manifest) == bool(args.models):
                raise ValueError('batch-drawings 请指定 --manifest 或至少一个 --model（二选一）')
            if args.manifest:
                payload = json.loads(args.manifest.read_text(encoding='utf-8-sig'))
                items = payload['items'] if isinstance(payload, dict) and 'items' in payload else payload
                if not isinstance(items, list) or not items:
                    raise ValueError('batch-drawings 清单必须包含非空 items 数组')
            else:
                if ':' not in args.scale:
                    raise ValueError('比例格式应为 1:N，例如 1:5')
                denom = int(args.scale.split(':', 1)[1])
                details = None
                if args.details_file:
                    if len(args.models) != 1:
                        raise ValueError('--details-file 仅支持单个零件模型')
                    details = load_drawing_details(args.details_file, args.models[0])
                configs = args.config_names or [None]
                items = []
                for m_idx, m_path in enumerate(args.models, start=1):
                    resolved_m = m_path.expanduser().resolve(strict=True)
                    safe_stem = ''.join(ch if (ch.isalnum() or ch in '_-') else '_' for ch in resolved_m.stem).strip('_') or f'item{m_idx}'
                    for c_idx, cfg_name in enumerate(configs, start=1):
                        suffix = f'_cfg{c_idx}' if cfg_name else ''
                        entry = {
                            'id': f'{m_idx:02d}_{safe_stem}{suffix}',
                            'model_path': str(resolved_m),
                            'sheet': args.sheet,
                            'denominator': denom,
                        }
                        if cfg_name:
                            entry['configuration'] = cfg_name
                        if details is not None:
                            entry['drawing_details'] = details
                            entry['correlate_model_dimensions_pdf'] = True
                        items.append(entry)
            needed_sheets = tuple(sorted({str(it.get('sheet', args.sheet)) for it in items}))
            templates, bom_tpl = detect_drawing_resources(args.sw_exe, sheets=needed_sheets, preset=args.drawing_preset)
            raw_report = export_batch_drawings(
                items,
                args.out,
                models_root=args.models_root,
                sw_exe=args.sw_exe,
                templates=templates,
                bom_template=bom_tpl,
                render_png=not args.no_png,
                reuse_existing=args.reuse_existing,
            )
            report = {
                **raw_report,
                'status': 'failed' if raw_report.get('status') != 'passed' else 'review_required',
                'native_batch_status': raw_report.get('status'),
                'production_approved': False,
            }
        elif args.command == 'five-sheets':
            from five_sheet_drawing import generate_five_sheets
            if not args.offline and args.asm is not None and not args.sw_exe:
                raise ValueError('five-sheets 指定 --asm 实机读取时必须提供 --sw-exe（或使用 --offline）')
            if not args.offline and args.asm is not None and sys.platform != 'win32':
                raise ValueError('five-sheets 实机读取总装需要 Windows SolidWorks')
            cfg_ov = None
            if args.config_override:
                cfg_ov = json.loads(args.config_override.read_text(encoding='utf-8-sig'))
                if not isinstance(cfg_ov, dict):
                    raise ValueError('--config-override 必须是 JSON 对象')
            report = generate_five_sheets(
                args.out,
                asm_path=args.asm,
                sw_exe=args.sw_exe,
                template_dir=args.template_dir,
                machine_name=args.machine_name or None,
                title_block_name=args.title_block_name or None,
                thickness_mm=args.thickness,
                order=args.order,
                revision=args.revision,
                config_override=cfg_ov,
                offline=args.offline or args.asm is None,
                render_preview=not args.no_preview,
                laser_manifest=args.laser_manifest,
                live_banjin=args.live_banjin,
                reuse_existing=args.reuse_existing,
                machine_pack=args.machine_pack or None,
            )
        elif args.command == 'assembly-audit':
            if sys.platform!='win32':raise ValueError('assembly-audit requires Windows SolidWorks')
            import hashlib
            from native_assembly_acceptance import (
                audit_assembly_references_native,
                classify_weldment_groups,
                inspect_assembly_mates_and_interferences,
            )
            from sw_owned_launch import owned_solidworks
            from sw_session import close_owned_document, require_model_write, run_on_task_sta
            import solidworks_generator as sw
            asm_path = args.assembly.expanduser().resolve(strict=True)
            if asm_path.suffix.casefold() != '.sldasm':
                raise ValueError('assembly-audit 需要 .SLDASM 装配体文件')
            if args.out is not None and args.out.expanduser().resolve().exists():
                raise ValueError('输出报告路径已存在，请指定新文件')
            before_sha = hashlib.sha256(asm_path.read_bytes()).hexdigest()
            def _audit_job():
                with owned_solidworks(args.sw_exe.expanduser().resolve(strict=True)) as binding:
                    lease = require_model_write()
                    module = sw.ensure_solidworks_typelib()
                    app = sw._as_interface(module, binding.app, 'ISldWorks')
                    lease.note_bound_application(binding.app)
                    lease.note_bound_application(app)
                    ref_audit = audit_assembly_references_native(
                        app,
                        module,
                        asm_path,
                        expected_root=args.expected_root,
                    )
                    weldment = classify_weldment_groups(
                        [{'name': r['name'], 'path': r['path']} for r in ref_audit['present_references']]
                    )
                    mate_audit = None
                    if args.check_mates and ref_audit['missing_count'] == 0:
                        opened = app.OpenDoc6(str(asm_path), 2, 1, '', 0, 0)
                        raw_doc = opened[0] if isinstance(opened, tuple) else opened
                        if raw_doc is None:
                            raise RuntimeError(f'无法打开装配体：{asm_path}')
                        model = sw._as_interface(module, raw_doc, 'IModelDoc2')
                        title = str(sw._com_read(model, 'GetTitle'))
                        lease.note_owned_document(title, handle_id=id(raw_doc))
                        try:
                            mate_audit = inspect_assembly_mates_and_interferences(model, module)
                        finally:
                            close_owned_document(lease, app, title)
                            for child_t in list(lease.owned_docs):
                                close_owned_document(lease, app, child_t)
                    return ref_audit, weldment, mate_audit
            ref_audit, weldment, mate_audit = run_on_task_sta(_audit_job, timeout=300, task_name='assembly-audit-cli')
            after_sha = hashlib.sha256(asm_path.read_bytes()).hexdigest()
            has_issue = (
                ref_audit['status'] != 'all_references_present'
                or after_sha != before_sha
                or (mate_audit is not None and (not mate_audit['mates_solved'] or mate_audit['interference_count'] > 0))
            )
            report = {
                'status': 'failed' if has_issue else 'review_required',
                'assembly_path': str(asm_path),
                'source_unchanged': after_sha == before_sha,
                'reference_audit': ref_audit,
                'weldment_groups': weldment,
                'mate_and_interference_audit': mate_audit,
                'production_approved': False,
            }
            if args.out is not None:
                out_file = args.out.expanduser().resolve()
                out_file.parent.mkdir(parents=True, exist_ok=True)
                with out_file.open('x', encoding='utf-8') as stream:
                    json.dump(report, stream, ensure_ascii=False, indent=2)
        elif args.command == 'export-laser-dxf':
            from assembly_laser_export import export_assembly_laser_dxfs
            if args.offline_fixture is None and sys.platform != 'win32':
                raise ValueError('实机 export-laser-dxf 需要 Windows SolidWorks（或指定 --offline-fixture）')
            report = export_assembly_laser_dxfs(
                args.asm,
                args.out,
                sw_exe=args.sw_exe,
                sets_qty=args.sets,
                order=args.order,
                revision=args.revision,
                export_bend_ref=not args.no_bend_ref,
                generate_excel=not args.no_excel,
                render_preview=not args.no_preview,
                reuse_existing=args.reuse_existing,
                offline_fixture=args.offline_fixture,
                resume=args.resume,
                retry_failed_only=args.retry_failed_only,
                recycle_every=args.recycle_every,
            )
        elif args.command == 'export-excel':
            from excel_summary_export import export_excel_summary
            raw_xl = export_excel_summary(
                args.out,
                five_sheets_manifest=args.five_sheets_manifest,
                laser_manifest=args.laser_manifest,
                sets_qty=args.sets,
                order=args.order,
                revision=args.revision,
            )
            report = {**raw_xl, 'status': 'review_required'}
        elif args.command == 'batch-props':
            from batch_custom_properties import read_assembly_properties, write_batch_custom_properties
            do_write = bool(args.write or (args.out is not None and not args.read_only))
            if do_write:
                if args.out is None:
                    raise ValueError('batch-props --write 模式必须指定新建输出目录 --out')
                props_map: dict[str, str] = {}
                for kv in args.prop or ():
                    if '=' not in kv:
                        raise ValueError(f'--prop 必须为 KEY=VALUE 格式：{kv}')
                    k, v = kv.split('=', 1)
                    props_map[k.strip()] = v
                report = write_batch_custom_properties(
                    args.source,
                    args.out,
                    props_map,
                    sw_exe=args.sw_exe,
                    config_name=args.config_name,
                    auto_drawing_prefix=args.drawing_prefix,
                    auto_mass=not args.no_auto_mass,
                    reuse_existing=args.reuse_existing,
                    offline_fixture=args.offline_fixture,
                )
            else:
                if len(args.source) != 1 and args.offline_fixture is None:
                    raise ValueError('batch-props 只读巡检请传入单个 --source 模型或装配体路径')
                report = {
                    **read_assembly_properties(
                        args.source[0],
                        args.sw_exe,
                        config_name=args.config_name,
                        reuse_existing=args.reuse_existing,
                        offline_fixture=args.offline_fixture,
                    ),
                    'status': 'review_required',
                }
        elif args.command == 'visual-review':
            from drawing_visual_review import audit_pack_visual_auto
            report = audit_pack_visual_auto(
                args.pack,
                kind=args.kind,
                write_report=not args.no_write,
            )
        elif args.command == 'full-delivery':
            from full_delivery_pipeline import run_full_delivery_pipeline
            if not args.offline and args.asm is not None and not args.sw_exe:
                raise ValueError('full-delivery 指定 --asm 实机执行时必须提供 --sw-exe（或使用 --offline）')
            report = run_full_delivery_pipeline(
                args.out,
                asm_path=args.asm,
                sw_exe=args.sw_exe,
                template_dir=args.template_dir,
                machine_name=args.machine_name or None,
                thickness_mm=args.thickness,
                order=args.order,
                revision=args.revision,
                sets_qty=args.sets,
                offline=args.offline or args.asm is None,
                offline_laser_fixture=args.offline_laser_fixture,
                reuse_existing=args.reuse_existing,
                render_preview=not args.no_preview,
                resume=args.resume,
                machine_pack=args.machine_pack or None,
                include_cost_sheet=bool(getattr(args, 'include_cost_sheet', False)),
                include_bar_cutting_sheet=bool(getattr(args, 'include_bar_cutting_sheet', False)),
            )
        elif args.command == 'dfm-preflight':
            from sheetmetal_dfm_preflight import inspect_dxf_dfm, run_laser_pack_dfm_preflight
            if bool(args.pack) == bool(args.dxf):
                raise ValueError('dfm-preflight 请传入 --pack 或 --dxf（二选一）')
            if args.dxf:
                report = inspect_dxf_dfm(
                    args.dxf,
                    thickness_mm=args.thickness,
                    radius_mm=args.radius,
                    bend_reference_dxf=args.bend_ref_dxf,
                )
            else:
                report = run_laser_pack_dfm_preflight(args.pack, write_report=not args.no_write)
        elif args.command == 'interference-preflight':
            from assembly_interference_preflight import run_assembly_interference_preflight
            report = run_assembly_interference_preflight(
                args.asm,
                sw_exe=args.sw_exe,
                out_dir=args.out,
                min_clearance_mm=args.min_clearance,
                reuse_existing=args.reuse_existing,
                offline_fixture=args.offline_fixture,
            )
        elif args.command == 'revision-diff':
            from delivery_revision_diff import compare_delivery_revisions
            report = compare_delivery_revisions(args.old, args.new, write_dir=args.out)
        elif args.command == 'machine-packs':
            from machine_template_packs import (
                detect_machine_template_pack,
                get_machine_template_pack,
                list_machine_template_packs,
            )
            if args.detect_name or args.part:
                report = {
                    **detect_machine_template_pack(args.detect_name, args.part),
                    'status_raw': 'ok',
                    'production_approved': False,
                }
                report['status'] = 'review_required'
            elif args.pack:
                report = {
                    'schema_version': 1,
                    'status': 'review_required',
                    'pack': get_machine_template_pack(args.pack),
                    'production_approved': False,
                }
            else:
                packs = list_machine_template_packs()
                report = {
                    'schema_version': 1,
                    'status': 'review_required',
                    'count': len(packs),
                    'packs': [{'pack_id': pk['pack_id'], 'display_name': pk['display_name'], 'builtin': pk['builtin']} for pk in packs],
                    'production_approved': False,
                }
        elif args.command == 'drawing-layout-check':
            from drawing_smart_layout import (
                audit_dxf_annotation_collisions,
                recommend_sheet_and_scale,
                solve_annotation_layout,
            )
            if args.dxf:
                report = audit_dxf_annotation_collisions(args.dxf, write_dir=args.out)
            elif args.fixture:
                fx = json.loads(args.fixture.read_text(encoding='utf-8-sig'))
                if not isinstance(fx, dict):
                    raise ValueError('drawing-layout-check 夹具必须是 JSON 对象')
                extents = fx.get('model_extents_mm')
                rec = recommend_sheet_and_scale(extents, preferred_sheet=args.preferred_sheet) if extents else None
                items = fx.get('items') or []
                bounds = fx.get('sheet_bounds') or (rec['sheet_bounds'] if rec else [0.0, 0.0, 420.0, 297.0])
                ko = fx.get('keepout_zones') if 'keepout_zones' in fx else (rec['keepout_zones'] if rec else ())
                vb = fx.get('view_boxes') if 'view_boxes' in fx else (rec['view_boxes'] if rec else ())
                solved = solve_annotation_layout(items, sheet_bounds=bounds, keepout_zones=ko, view_boxes=vb)
                if rec is not None:
                    solved['recommended_sheet'] = rec['sheet']
                    solved['recommended_scale'] = rec['scale']
                if args.out is not None:
                    args.out.mkdir(parents=True, exist_ok=True)
                    (args.out / 'drawing_layout_report.json').write_text(
                        json.dumps(solved, ensure_ascii=False, indent=2),
                        encoding='utf-8',
                    )
                report = solved
            else:
                raise ValueError('drawing-layout-check 需要 --dxf 或 --fixture')
        elif args.command == 'assembly-diagnostics':
            from assembly_reconstruction_diagnostics import run_assembly_reconstruction_diagnostics
            report = run_assembly_reconstruction_diagnostics(
                args.asm,
                sw_exe=args.sw_exe,
                out_dir=args.out,
                reuse_existing=args.reuse_existing,
                offline_fixture=args.offline_fixture,
            )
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
