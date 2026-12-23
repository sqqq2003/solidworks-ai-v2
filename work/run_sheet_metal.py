"""P0 CAD feature planning, trace simulation, or guarded Windows native execution."""
import argparse
import json
import logging
from pathlib import Path
import sys
ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'src')]
from cad_analyzer import analyze_cad_file
from sheet_metal_pipeline import build_plan, run_plan, MockSheetMetalPort, file_hash


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('source', type=Path)
    p.add_argument('--diagnostic-log', type=Path, help='new UTF-8 diagnostic log, never overwrite')
    p.add_argument('--no-relief-retries', action='store_true', help='single original-geometry attempt; no deepen or flat fallback')
    p.add_argument('--sw-exe', type=Path, help='installed SLDWORKS.exe; spawn and verify a dedicated process')
    p.add_argument('--profile', type=int, default=0, help='zero-based contour index')
    for key in ('thickness','radius','angle','k-factor'):
        p.add_argument('--'+key, type=float)
    p.add_argument('--bend-deduction',type=float,help='explicit shop deduction in mm per bend; mutually exclusive with K')
    p.add_argument('--bend-rule-table',type=Path)
    p.add_argument('--material',default='')
    p.add_argument('--process',default='')
    p.add_argument('--direction', choices=('normal','reverse'))
    p.add_argument('--confirm-bends', action='store_true', help='operator confirmed analyzer bend candidates')
    p.add_argument('--line-role-review',type=Path,help='source-bound explicit per-line role review JSON')
    p.add_argument('--confirm-unitless-mm', action='store_true')
    p.add_argument('--relief-bends', type=int, nargs='*', default=[])
    p.add_argument('--out', type=Path, default=ROOT/'runtime/sheet-metal')
    group = p.add_mutually_exclusive_group()
    group.add_argument('--dry-run', action='store_true')
    group.add_argument('--live', action='store_true')
    args = p.parse_args()
    try:
        if args.diagnostic_log is not None:
            args.diagnostic_log.parent.mkdir(parents=True, exist_ok=True)
            logging.basicConfig(level=logging.INFO, handlers=[
                logging.FileHandler(args.diagnostic_log, mode='x', encoding='utf-8'),
                logging.StreamHandler(sys.stderr)], force=True)
        source_before=file_hash(args.source)
        analysis = analyze_cad_file(args.source)
        from line_role_review import load_line_role_review
        review=load_line_role_review(args.line_role_review) if args.line_role_review else None
        factory=None
        if args.bend_rule_table:
            from factory_bend_rules import load_factory_bend_rules,select_factory_bend_rule
            if args.direction is None:raise ValueError('factory selection requires explicit --direction')
            loaded=load_factory_bend_rules(args.bend_rule_table)
            factory=select_factory_bend_rule(loaded['table'],material=args.material,process=args.process,
                thickness_mm=args.thickness,radius_mm=args.radius,angle_degrees=args.angle,direction=args.direction)
            factory['table_file_sha256']=loaded['file_sha256']
        plan = build_plan(analysis, profile_index=args.profile, thickness_mm=args.thickness,
            radius_mm=args.radius, angle_degrees=args.angle, k_factor=args.k_factor,
            flip_direction=None if args.direction is None else args.direction == 'reverse',
            units_confirmed=args.confirm_unitless_mm, relief_bend_indices=args.relief_bends,
            bends_confirmed=args.confirm_bends,line_role_review=review,bend_deduction_mm=args.bend_deduction,factory_rule=factory)
        if plan['source_sha256']!=source_before or file_hash(args.source)!=source_before:
            raise ValueError('source changed during analysis or review; regenerate plan')
        report = {'plan': plan}
        if args.dry_run:
            report['execution'] = run_plan(analysis, plan, args.out, MockSheetMetalPort())
        elif args.live and not plan['pending']:
            from sheet_metal_windows import WindowsSheetMetalPort
            from sw_session import run_on_task_sta
            def live_job():
                if args.sw_exe is None:
                    return run_plan(analysis, plan, args.out, WindowsSheetMetalPort(allow_relief_retries=not args.no_relief_retries))
                from sw_owned_launch import owned_solidworks
                with owned_solidworks(args.sw_exe) as binding:
                    report['session'] = binding.evidence()
                    result = run_plan(analysis, plan, args.out, WindowsSheetMetalPort(allow_relief_retries=not args.no_relief_retries))
                report['session'] = binding.evidence()
                return result
            report['execution'] = run_on_task_sta(live_job,
                timeout=300, task_name='p0-sheet-metal')
        print(json.dumps(report, indent=2, ensure_ascii=False, default=str, allow_nan=False))
        from part_verification import execution_exit_code
        status = report.get('execution', plan)['status']
        return execution_exit_code(status)
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        print(json.dumps({'status':'failed', 'error':str(exc), 'sw_live_verified':False}, ensure_ascii=False))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())

