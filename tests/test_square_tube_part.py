# -*- coding: utf-8 -*-
"""Offline unit tests for square tube discovery, validation, CLI plan/analyze, and part delivery bundles."""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ezdxf
from cad_analyzer import analyze_dxf
from project_workbench import build_command, confirm_job
from square_tube_part import (
    SquareTubeHole,
    SquareTubeSpec,
    discover_square_tubes,
    expected_tube_volume_mm3,
    export_part_delivery_bundle,
    spec_from_dict,
    validate_square_tube_spec,
    verify_part_delivery_bundle,
)


class SquareTubePartTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_spec_validation_and_volume_math(self):
        spec = validate_square_tube_spec(
            SquareTubeSpec(
                outer_width_mm=50.0,
                outer_height_mm=50.0,
                wall_thickness_mm=3.0,
                length_mm=600.0,
                miter_start_deg=45.0,
                miter_end_deg=45.0,
                holes=(
                    SquareTubeHole(shape="circle", x_mm=150.0, offset_mm=0.0, diameter_mm=12.0, face="top", through_both_walls=True),
                    SquareTubeHole(shape="rect", x_mm=450.0, offset_mm=0.0, width_mm=20.0, height_mm=10.0, face="side", through_both_walls=False),
                ),
            )
        )
        section_area = 50.0 * 50.0 - 44.0 * 44.0  # 564 mm^2
        # 45° miter at both ends: dz = 50, mean length = 600 - 25 - 25 = 550 mm
        expected = section_area * 550.0 - (math.pi * 6.0**2 * 3.0 * 2.0) - (20.0 * 10.0 * 3.0 * 1.0)
        self.assertAlmostEqual(expected_tube_volume_mm3(spec), expected, places=4)

        # 壁厚过大拒绝
        with self.assertRaisesRegex(ValueError, "壁厚"):
            validate_square_tube_spec(SquareTubeSpec(50.0, 50.0, 25.0, 400.0))
        # 斜切角度过大拒绝
        with self.assertRaisesRegex(ValueError, "斜切角度"):
            validate_square_tube_spec(SquareTubeSpec(50.0, 50.0, 3.0, 400.0, miter_start_deg=80.0))
        # 斜切总长超过管长拒绝
        with self.assertRaisesRegex(ValueError, "斜切投影长度"):
            validate_square_tube_spec(SquareTubeSpec(50.0, 50.0, 3.0, 80.0, miter_start_deg=45.0, miter_end_deg=45.0))
        # 孔侵入端面斜切区拒绝
        with self.assertRaisesRegex(ValueError, "侵入端面或斜切区"):
            validate_square_tube_spec(
                SquareTubeSpec(
                    50.0,
                    50.0,
                    3.0,
                    600.0,
                    miter_start_deg=45.0,
                    holes=(SquareTubeHole(shape="circle", x_mm=40.0, diameter_mm=12.0),),
                )
            )
        # 孔横向超出内壁净空拒绝
        with self.assertRaisesRegex(ValueError, "内壁区"):
            validate_square_tube_spec(
                SquareTubeSpec(
                    50.0,
                    50.0,
                    3.0,
                    600.0,
                    holes=(SquareTubeHole(shape="circle", x_mm=200.0, offset_mm=18.0, diameter_mm=12.0),),
                )
            )

    def test_dxf_discovery_and_refusals(self):
        dxf_path = self.root / "tube_valid.dxf"
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (600, 0), (600, 50), (0, 50)], close=True)
        msp.add_circle((150, 25), 6.0)
        msp.add_lwpolyline([(410, 19), (430, 19), (430, 31), (410, 31)], close=True)
        msp.add_text("方管 50×50×3 L=600 两端斜切45°", dxfattribs={"height": 5.0}).set_placement((20, 70))
        doc.saveas(dxf_path)

        specs = discover_square_tubes(analyze_dxf(dxf_path))
        self.assertEqual(len(specs), 1)
        spec = specs[0]
        self.assertEqual((spec.outer_width_mm, spec.outer_height_mm, spec.wall_thickness_mm), (50.0, 50.0, 3.0))
        self.assertEqual(spec.length_mm, 600.0)
        self.assertEqual((spec.miter_start_deg, spec.miter_end_deg), (45.0, 45.0))
        self.assertEqual(len(spec.holes), 2)

        # 缺少方管截面文字时拒绝猜测
        no_note_path = self.root / "no_note.dxf"
        doc2 = ezdxf.new()
        doc2.units = 4
        doc2.modelspace().add_lwpolyline([(0, 0), (600, 0), (600, 50), (0, 50)], close=True)
        doc2.saveas(no_note_path)
        with self.assertRaisesRegex(ValueError, "未标注明确的方管"):
            discover_square_tubes(analyze_dxf(no_note_path))

        # 长度矛盾时拒绝生成
        conflict_path = self.root / "conflict.dxf"
        doc3 = ezdxf.new()
        doc3.units = 4
        doc3.modelspace().add_lwpolyline([(0, 0), (600, 0), (600, 50), (0, 50)], close=True)
        doc3.modelspace().add_text("方管 50×50×3 L=500", dxfattribs={"height": 5.0}).set_placement((20, 70))
        doc3.saveas(conflict_path)
        with self.assertRaisesRegex(ValueError, "不一致"):
            discover_square_tubes(analyze_dxf(conflict_path))

    def test_cli_tube_plan_and_workbench_command(self):
        dxf_path = self.root / "tube_cli.dxf"
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (500, 0), (500, 40), (0, 40)], close=True)
        msp.add_text("方管 40×40×2.5 L=500 左斜切30°", dxfattribs={"height": 5.0}).set_placement((10, 60))
        doc.saveas(dxf_path)

        proc = subprocess.run(
            [sys.executable, "-X", "utf8", str(ROOT / "src" / "sw_tool_cli.py"), "--mode", "tube", "--input", str(dxf_path), "--plan-only"],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=25,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        events = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
        plan_ev = next(ev for ev in events if ev["event"] == "plan")
        self.assertEqual(plan_ev["kind"], "tube")
        self.assertFalse(plan_ev["cad_executed"])
        self.assertEqual(plan_ev["plan"]["length_mm"], 500.0)

        fake_sw = self.root / "SLDWORKS.exe"
        fake_sw.write_text("fake")
        job = confirm_job(
            {
                "kind": "tube",
                "action": "generate",
                "source": str(dxf_path),
                "output": str(self.root / "out.SLDPRT"),
                "sw_exe": str(fake_sw),
                "variant": 0,
            }
        )
        cmd = build_command(job)
        self.assertIn("tube", cmd)
        self.assertIn("--verify-reopen", cmd)

    def test_part_delivery_bundle_version_and_config_binding(self):
        src_dxf = self.root / "src.dxf"
        src_dxf.write_text("dxf fixture", encoding="utf-8")
        model_prt = self.root / "tube.SLDPRT"
        model_prt.write_bytes(b"SLDPRT-BINARY-V1")
        comp_pdf = self.root / "tube.pdf"
        comp_pdf.write_bytes(b"%PDF-1.4 fixture")

        src_sha = hashlib.sha256(src_dxf.read_bytes()).hexdigest()
        prt_sha = hashlib.sha256(model_prt.read_bytes()).hexdigest()

        bundle_dir = self.root / "delivery_tube"
        manifest = export_part_delivery_bundle(
            model_prt,
            bundle_dir,
            part_kind="tube",
            source_path=src_dxf,
            expected_source_sha256=src_sha,
            expected_model_sha256=prt_sha,
            configuration="默认",
            verified_configuration="默认",
            quantity=4,
            dimensions_summary_mm=[50.0, 50.0, 600.0],
            companion_files={"pdf": comp_pdf, "source_dxf_copy": src_dxf},
            material_value=None,
            material_confirmed=False,
            process_notes=("50×50×3 两端斜切45°",),
        )
        self.assertFalse(manifest["production_approved"])
        self.assertIn("待工程确认", manifest["material"]["display_text"])
        checked = verify_part_delivery_bundle(bundle_dir)
        self.assertEqual(checked["status"], "verified")

        # 配置不一致时拒绝导出
        with self.assertRaisesRegex(ValueError, "配置"):
            export_part_delivery_bundle(
                model_prt,
                self.root / "bad_cfg",
                part_kind="tube",
                source_path=src_dxf,
                configuration="备用配置",
                verified_configuration="默认",
                quantity=2,
                dimensions_summary_mm=[50.0, 50.0, 600.0],
                companion_files={"pdf": comp_pdf},
            )

        # 篡改资料包内模型字节（模拟旧件混入）必须被 verify_part_delivery_bundle 拦截
        (bundle_dir / "tube.SLDPRT").write_bytes(b"STALE-OLD-MODEL")
        with self.assertRaisesRegex(ValueError, "哈希不匹配"):
            verify_part_delivery_bundle(bundle_dir)


if __name__ == "__main__":
    unittest.main()
