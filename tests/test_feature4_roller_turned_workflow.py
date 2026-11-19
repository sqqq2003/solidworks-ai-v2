"""Feature 4 tests: roller/turned parametric length resize workflow, CLI, workbench, and UI."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


def _make_roller_dxf(path: Path, *, length_mm: float = 680.0, od_mm: float = 50.0) -> Path:
    import ezdxf

    doc = ezdxf.new(units=ezdxf.units.MM)
    msp = doc.modelspace()
    # Unpowered roller side rectangle + text + shaft note
    msp.add_lwpolyline([(0, -od_mm / 2), (length_mm, -od_mm / 2), (length_mm, od_mm / 2), (0, od_mm / 2)], close=True)
    msp.add_text(f"无动力滚筒 Φ{od_mm:g}×{length_mm:g} 轴Φ12 伸出18 壁厚2.0 ×4", dxfattribs={"insert": (50, 60), "height": 10})
    doc.saveas(path)
    return path


def _make_stepped_turned_dxf(path: Path) -> Path:
    import ezdxf

    doc = ezdxf.new(units=ezdxf.units.MM)
    msp = doc.modelspace()
    # Full stepped shaft symmetric around Y=0:
    # Left journal [0..30] OD=20 (R=10), center barrel [30..170] OD=50 (R=25), right journal [170..200] OD=20 (R=10)
    msp.add_line((0, 0), (200, 0), dxfattribs={"layer": "CENTER"})
    pts = [
        (0, -10),
        (30, -10),
        (30, -25),
        (170, -25),
        (170, -10),
        (200, -10),
        (200, 10),
        (170, 10),
        (170, 25),
        (30, 25),
        (30, 10),
        (0, 10),
    ]
    msp.add_lwpolyline(pts, close=True)
    doc.saveas(path)
    return path


class Feature4RollerTurnedWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def _tk(self):
        import tkinter as tk

        try:
            root = tk.Tk()
        except tk.TclError as exc:
            self.skipTest(f"Tk unavailable: {exc}")
        root.withdraw()
        self.addCleanup(root.destroy)
        return root

    def test_roller_baseline_request_and_min_length_refusal(self):
        import roller_turned_workflow as rt

        dxf = _make_roller_dxf(self.root / "roller.dxf", length_mm=680.0, od_mm=50.0)
        info = rt.load_roller_from_dxf(dxf)
        self.assertEqual(info["baseline_length_mm"], 680.0)
        self.assertEqual(info["locked_interfaces"]["outer_diameter_mm"], 50.0)
        self.assertEqual(info["locked_interfaces"]["shaft_diameter_mm"], 12.0)

        req = rt.prepare_roller_turned_request(
            part_kind="roller",
            source_path=dxf,
            target_length_mm=800.0,
            configuration_name="L800",
            quantity=3,
        )
        self.assertEqual(req["delta_mm"], 120.0)
        self.assertEqual(req["barrel_layout"]["barrel_length_before_mm"], 644.0)
        self.assertEqual(req["barrel_layout"]["barrel_length_after_mm"], 764.0)
        self.assertEqual(rt.validate_roller_turned_request(req), req)

        # Tampered request rejected
        bad = dict(req, target_length_mm=999.0)
        with self.assertRaisesRegex(ValueError, "已变化"):
            rt.validate_roller_turned_request(bad)

        # Too-short length refused
        with self.assertRaisesRegex(ValueError, "最小安全总长"):
            rt.prepare_roller_turned_request(
                part_kind="roller", source_path=dxf, target_length_mm=20.0
            )

    def test_turned_stepped_shaft_resize_preserves_shoulders_and_shifts_features(self):
        from dataclasses import replace
        import roller_turned_workflow as rt
        from turned_features import KeywaySpec

        dxf = _make_stepped_turned_dxf(self.root / "shaft.dxf")
        info = rt.load_turned_from_dxf(dxf)
        self.assertEqual(info["baseline_length_mm"], 200.0)
        seg = info["stretch_segment"]
        self.assertEqual(seg["left_locked_mm"], 30.0)
        self.assertEqual(seg["right_locked_mm"], 30.0)
        self.assertAlmostEqual(seg["span_mm"], 140.0)

        # Attach keyway on right end journal [175..195] and test shift
        base_plan = info["_plan"]
        plan_with_kw = replace(
            base_plan,
            keyways=(KeywaySpec(width_mm=6.0, depth_mm=3.5, length_mm=20.0, start_mm=175.0, surface_radius_mm=10.0),),
        )
        resized = rt.resize_turned_plan(plan_with_kw, 280.0)
        self.assertAlmostEqual(resized.length_mm, 280.0)
        self.assertEqual(resized.keyways[0].start_mm, 255.0)
        # Left end [0..30] stayed at x=0..30; right end journal stays 30 mm long [250..280]
        xs = sorted({round(x, 3) for x, _ in resized.profile})
        self.assertEqual(xs, [0.0, 30.0, 250.0, 280.0])

        # Straddling keyway across midpoint (split_local=100) must be refused
        straddling = replace(
            base_plan,
            keyways=(KeywaySpec(width_mm=6.0, depth_mm=3.5, length_mm=40.0, start_mm=80.0, surface_radius_mm=25.0),),
        )
        with self.assertRaisesRegex(ValueError, "跨越拉伸段"):
            rt.resize_turned_plan(straddling, 280.0)

    def test_workbench_cli_dry_run_and_simulated_execution_tamper_checks(self):
        import project_workbench as wb
        import roller_turned_workflow as rt

        dxf = _make_stepped_turned_dxf(self.root / "shaft.dxf")
        req = rt.prepare_roller_turned_request(
            part_kind="turned", source_path=dxf, target_length_mm=260.0, quantity=2
        )
        cmd = [
            sys.executable,
            "-X",
            "utf8",
            str(ROOT / "work" / "roller_turned_parametric.py"),
            "--request-json",
            json.dumps(req, ensure_ascii=False),
        ]
        res = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, check=False)
        self.assertEqual(res.returncode, 0, res.stderr)
        payload = json.loads(res.stdout)
        self.assertFalse(payload["cad_executed"])
        self.assertEqual(payload["request"]["request_sha256"], req["request_sha256"])

        sw = self.root / "SLDWORKS.exe"
        sw.write_text("exe", encoding="utf-8")
        out = self.root / "out1"
        job = wb.confirm_job(
            {
                "kind": "roller_turned_parametric",
                "action": "generate",
                "name": "车件改型",
                "rt_request": req,
                "sw_exe": str(sw),
                "output": str(out),
            }
        )
        self.assertTrue(wb.uses_native_session(job))
        built = wb.build_command(job)
        self.assertIn("--live", built)

        def fake_turn(plan, model_path, *, configuration_name=None):
            Path(model_path).write_bytes(b"fake-turned-sldprt")
            return str(model_path)

        fake_reopen = {
            "status": "reopen_dimensions_verified",
            "reopened": True,
            "rebuilt": True,
            "active_configuration": "默认",
            "dimensions_mm": [50.0, 50.0, 260.0],
        }
        with (
            patch("sw_session.require_model_write", return_value=None),
            patch("turned_part.generate_turned_part", side_effect=fake_turn),
            patch("part_verification.verify_saved_part", return_value=fake_reopen),
        ):
            receipt = rt.execute_roller_turned_request(req, out)

        note_file = out / "改型尺寸与接口核对说明.txt"
        self.assertTrue(note_file.is_file())
        self.assertIn("目标总长：260 mm", note_file.read_text(encoding="utf-8"))
        self.assertEqual(receipt["spec_note_sha256"], hashlib.sha256(note_file.read_bytes()).hexdigest())
        validated = rt.validate_roller_turned_result(req, out)
        self.assertTrue(validated["path"].endswith(".SLDPRT"))

        note_file.write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "篡改"):
            rt.validate_roller_turned_result(req, out)

    def test_ui_preview_invalidation_and_enqueue(self):
        from ui.roller_turned_variant import RollerTurnedVariantWindow

        dxf = _make_roller_dxf(self.root / "roller.dxf", length_mm=680.0, od_mm=50.0)
        sw = self.root / "SLDWORKS.exe"
        sw.write_text("exe", encoding="utf-8")
        queued = []
        win = RollerTurnedVariantWindow(self._tk(), lambda j: queued.append(j) or True, sw_exe=str(sw))
        self.addCleanup(lambda: None if win.closed else win.close())
        win.parent_path.set(str(self.root))
        info = win.load_cad_source(dxf, part_kind="roller", variant_index=0)
        self.assertIsNotNone(info)
        win.target_length_mm.set("800")
        req = win.preview()
        self.assertIsNotNone(req)
        self.assertEqual(req["target_length_mm"], 800.0)
        self.assertFalse(win.confirmed.get())

        # Modifying target invalidates previous preview
        win.target_length_mm.set("850")
        self.assertIsNone(win.request)
        self.assertIn("重新预览", win.summary.get())

        win.preview()
        win.confirmed.set(True)
        win.buttons()
        self.assertTrue(win.enqueue())
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0]["kind"], "roller_turned_parametric")
        self.assertEqual(queued[0]["rt_request"]["target_length_mm"], 850.0)


if __name__ == "__main__":
    unittest.main()
