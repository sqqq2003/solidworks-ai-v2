"""Run a reviewed roller/turned parametric resize request in owned SolidWorks STA."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--request-json", required=True)
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--sw-exe", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    from app_logging import bootstrap

    journal = bootstrap(ROOT, "roller_turned_parametric_cli")
    try:
        from roller_turned_workflow import (
            execute_roller_turned_request,
            validate_roller_turned_request,
        )

        request = validate_roller_turned_request(json.loads(args.request_json))
        if not args.live:
            result = {
                "event": "plan",
                "kind": "roller_turned_parametric",
                "request": request,
                "cad_executed": False,
            }
        else:
            if args.sw_exe is None or args.out is None:
                raise ValueError("实机执行需要 --sw-exe 和新的 --out 目录")
            if args.out.exists():
                raise FileExistsError("改型输出目录已存在")
            from sw_owned_launch import owned_solidworks
            from sw_session import run_on_task_sta

            def job():
                with owned_solidworks(args.sw_exe) as session:
                    res = execute_roller_turned_request(request, args.out)
                res["session"] = session.evidence()
                if (
                    res["session"].get("cleanup_status")
                    not in ("left_open_keepalive", "process_exited_cleanly")
                    or res["session"].get("cleanup_error")
                ):
                    raise RuntimeError("零件已保存，但会话收尾未核实，需复核回执")
                return res

            receipt = run_on_task_sta(
                job, timeout=300, task_name="roller-turned-parametric-cli"
            )
            result = {
                "event": "done",
                "kind": "roller_turned_parametric",
                "status": receipt["status"],
                "output_dir": str(args.out.resolve()),
                "request_sha256": request["request_sha256"],
                "session": receipt["session"],
                "production_approved": False,
            }
        journal.record(
            "roller_turned_parametric_completed",
            status=result.get("status"),
            request_sha256=request["request_sha256"],
        )
        print(json.dumps(result, ensure_ascii=False))
        return 0
    except Exception as exc:
        journal.exception("roller_turned_parametric_failed", exc)
        print(
            json.dumps(
                {"event": "error", "message": str(exc), "detail": type(exc).__name__},
                ensure_ascii=False,
            )
        )
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
