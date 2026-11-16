# -*- coding: utf-8 -*-
"""Regression tests for Round 3 functional review supplements and bugfixes."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import ezdxf
from ai_assistant.tools import call_readonly_tool, tool_definitions
from app import job_from_form
from cad_analyzer import DrawingAnalysis, analyze_dxf
from capability_registry import build_capability_report
from desktop_jobs import MODES, STATUS_LABELS, build_desktop_job
from desktop_ui import explain_task_result
from drawing_understanding import inspect_drawing
from dxf_overview import format_overview, inspect_dxf
from project_workbench import build_command, capabilities, confirm_job, execute_job
from roller_spec import RollerSpec
from solidworks_generator import (
    compute_roller_layout,
    roller_expected_dims_mm,
    sprocket_envelope_spans_mm,
)
from square_tube_part import (
    discover_square_tubes,
    export_part_delivery_bundle,
    part_delivery_directory,
    verify_part_delivery_bundle,
)


class SprocketEnvelopeTests(unittest.TestCase):
    def _powered_spec(self, teeth: int) -> RollerSpec:
        return RollerSpec(
            roller_type="动力滚筒",
            overall_length_mm=420.0,
            outer_diameter_mm=50.0,
            wall_thickness_mm=3.0,
            shaft_diameter_mm=15.0,
            shaft_projection_mm=20.0,
            shaft_thread_designation="M8",
            sprocket_teeth=teeth,
            chain_pitch_mm=12.7,
        )

    def test_even_4k_plus_2_matches_sw2025_live_envelope(self):
        spec = self._powered_spec(14)
        spans = sprocket_envelope_spans_mm(spec)
        self.assertAlmostEqual(spans[0], 65.151, places=3)
        self.assertAlmostEqual(spans[1], 66.500, places=3)
        self.assertEqual(
            tuple(round(v, 3) for v in roller_expected_dims_mm(spec)),
            (65.151, 66.5, 420.0),
        )

    def test_odd_and_multiple_of_4_teeth_compute_true_spans_below_tip_circle(self):
        for teeth in (11, 12, 13, 15, 16, 17):
            spec = self._powered_spec(teeth)
            layout = compute_roller_layout(spec)
            tip_d = float(layout.sprocket_outer_diameter_mm)
            root_d = float(layout.sprocket_root_diameter_mm)
            s_min, s_max = sprocket_envelope_spans_mm(spec, layout)
            self.assertGreater(s_min, root_d)
            self.assertLess(s_max, tip_d)
            if teeth % 4 == 0:
                self.assertAlmostEqual(s_min, s_max, places=6)
            else:
                self.assertLess(s_min, s_max)

    def test_unpowered_roller_expected_dims_match_tip_to_tip_overall_length(self):
        spec = RollerSpec(
            roller_type="无动力滚筒",
            overall_length_mm=500.0,
            outer_diameter_mm=60.0,
            wall_thickness_mm=3.0,
            shaft_diameter_mm=15.0,
            shaft_projection_mm=18.0,
            shaft_thread_designation="M8",
            shaft_step_diameter_mm=12.0,
        )
        self.assertEqual(compute_roller_layout(spec).barrel_length_mm, 464.0)
        self.assertEqual(roller_expected_dims_mm(spec), (60.0, 60.0, 500.0))


class SquareTubeDiscoverySupplementTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_trapezoid_geometric_miter_extraction_and_conflict_guard(self):
        # 1) 纯几何梯形（无文字斜切角）：底边 0..600，顶边 50..550，高 50 -> (-45°, -45°)
        trap_path = self.root / "trap_45.dxf"
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (600, 0), (550, 50), (50, 50)], close=True)
        msp.add_circle((200, 25), 6.0)
        msp.add_text("方管 50×50×3", dxfattribs={"height": 5.0}).set_placement((20, 70))
        doc.saveas(trap_path)

        spec = discover_square_tubes(analyze_dxf(trap_path))[0]
        self.assertEqual(spec.length_mm, 600.0)
        self.assertAlmostEqual(spec.miter_start_deg, -45.0, places=3)
        self.assertAlmostEqual(spec.miter_end_deg, -45.0, places=3)
        self.assertEqual(len(spec.holes), 1)

        # 2) 一致的无符号文字（两端斜切45°）+ 梯形轮廓 -> 通过并保留梯形朝向符号
        consistent_path = self.root / "trap_consistent.dxf"
        msp.add_text("两端斜切45° 侧面穿孔", dxfattribs={"height": 5.0}).set_placement((20, 82))
        doc.saveas(consistent_path)
        spec2 = discover_square_tubes(analyze_dxf(consistent_path))[0]
        self.assertAlmostEqual(spec2.miter_start_deg, -45.0, places=3)
        self.assertEqual(spec2.holes[0].face, "side")

        # 3) 梯形实测 45° 但文字写 两端斜切30° -> 冲突拦截
        conflict_path = self.root / "trap_conflict.dxf"
        doc_bad = ezdxf.new()
        doc_bad.units = 4
        msp_bad = doc_bad.modelspace()
        msp_bad.add_lwpolyline([(0, 0), (600, 0), (550, 50), (50, 50)], close=True)
        msp_bad.add_text("方管 50×50×3 两端斜切30°", dxfattribs={"height": 5.0}).set_placement((20, 70))
        doc_bad.saveas(conflict_path)
        with self.assertRaisesRegex(ValueError, "不一致"):
            discover_square_tubes(analyze_dxf(conflict_path))

        # 4) 同时写顶面孔与侧面孔 -> 歧义拦截
        ambig_path = self.root / "hole_face_ambig.dxf"
        doc_amb = ezdxf.new()
        doc_amb.units = 4
        doc_amb.modelspace().add_lwpolyline([(0, 0), (500, 0), (500, 50), (0, 50)], close=True)
        doc_amb.modelspace().add_circle((250, 25), 5.0)
        doc_amb.modelspace().add_text("方管 50×50×3 顶面孔 侧面孔", dxfattribs={"height": 5.0}).set_placement((20, 70))
        doc_amb.saveas(ambig_path)
        with self.assertRaisesRegex(ValueError, "不唯一"):
            discover_square_tubes(analyze_dxf(ambig_path))

    def test_linear_dimension_length_fallback_and_conflict(self):
        # 无 L= 文字、无侧视外框，仅有唯一线性尺寸 750 mm -> 正常识别
        syn = SimpleNamespace(
            path=self.root / "dim_only.dxf",
            profiles=(),
            bend_lines=(),
            dimensions=(SimpleNamespace(kind="linear", value=750.0, text=""),),
            texts=("矩管 60×40×3 Q235",),
        )
        spec = discover_square_tubes(syn)[0]
        self.assertEqual((spec.outer_width_mm, spec.outer_height_mm, spec.wall_thickness_mm), (60.0, 40.0, 3.0))
        self.assertEqual(spec.length_mm, 750.0)

        # 多个候选线性尺寸且无 L=、无外框 -> 拒绝猜测
        syn_multi = SimpleNamespace(
            path=self.root / "dim_multi.dxf",
            profiles=(),
            bend_lines=(),
            dimensions=(
                SimpleNamespace(kind="linear", value=750.0, text=""),
                SimpleNamespace(kind="linear", value=320.0, text=""),
            ),
            texts=("矩管 60×40×3",),
        )
        with self.assertRaisesRegex(ValueError, "多个候选线性尺寸"):
            discover_square_tubes(syn_multi)

    def test_dxf_overview_and_ai_tools_surface_square_tube(self):
        dxf_path = self.root / "tube_overview.dxf"
        doc = ezdxf.new()
        doc.units = 4
        doc.modelspace().add_lwpolyline([(0, 0), (480, 0), (480, 40), (0, 40)], close=True)
        doc.modelspace().add_text("方管 40×40×3 L=480", dxfattribs={"height": 5.0}).set_placement((10, 55))
        doc.saveas(dxf_path)

        evidence = inspect_drawing(dxf_path)
        families = {h["family"] for h in evidence["hypotheses"]}
        self.assertIn("square_tube_candidate", families)
        overview_txt = format_overview(inspect_dxf(dxf_path))
        self.assertIn("方管或型材", overview_txt)

        # AI Assistant 只读工具与草稿构建支持 tube
        schemas = {s["name"]: s for s in tool_definitions()}
        self.assertIn(
            "tube",
            schemas["prepare_selected_dxf_task"]["parameters"]["properties"]["kind"]["enum"],
        )
        analyzed = call_readonly_tool("analyze_selected_dxf", {}, selected_drawing=str(dxf_path))
        self.assertEqual(analyzed["square_tube_candidate_count"], 1)
        self.assertFalse(analyzed["cad_executed"])

        draft = call_readonly_tool(
            "prepare_selected_dxf_task",
            {"kind": "tube"},
            selected_drawing=str(dxf_path),
        )
        self.assertEqual(draft["kind"], "tube")
        self.assertEqual(draft["source_sha256"], hashlib.sha256(dxf_path.read_bytes()).hexdigest())
        self.assertFalse(draft["native_write_allowed"])


class DesktopAndWorkbenchIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.dxf = self.root / "tube_job.dxf"
        self.dxf.write_text("synthetic dxf bytes", encoding="utf-8")
        self.exe = self.root / "SLDWORKS.exe"
        self.exe.write_text("fake sw", encoding="utf-8")

    def test_desktop_job_legacy_form_and_part_delivery_verification(self):
        self.assertIn("tube", MODES)
        self.assertIn("reopen_dimensions_verified", STATUS_LABELS)
        self.assertIn("reopened_rebuilt", STATUS_LABELS)

        out_part = self.root / "tube_out.SLDPRT"
        values = {
            "kind": "tube",
            "source": str(self.dxf),
            "output": str(out_part),
            "sw_exe": str(self.exe),
            "profile": "1",
            "variant": "0",
            "thickness": "",
            "radius": "",
            "angle": "",
            "k_factor": "",
            "machine": "QL-5050PX",
            "ql_action": "plan",
            "length": "1800",
            "width": "900",
            "height": "1500",
        }
        legacy_job = job_from_form(values, "plan")
        self.assertEqual(legacy_job["kind"], "tube")
        self.assertEqual(legacy_job["variant"], 0)
        self.assertIn("--plan-only", build_command(legacy_job))

        gen_job = build_desktop_job(values, "generate", confirmed=True, part_delivery=True)
        cmd = build_command(gen_job)
        self.assertIn("--mode", cmd)
        self.assertIn("tube", cmd)
        self.assertIn("--part-delivery", cmd)
        self.assertIn("--verify-reopen", cmd)

        # 模拟 CLI 完成重开尺寸核验 + 写出单件资料包，验证 execute_job 的完整回执链
        def fake_runner(*args, **kwargs):
            out_part.write_bytes(b"mock sldprt bytes")
            bundle = export_part_delivery_bundle(
                out_part,
                part_delivery_directory(out_part),
                part_kind="tube",
                source_path=self.dxf,
                configuration="默认",
                verified_configuration="默认",
                quantity=1,
                dimensions_summary_mm=[50.0, 50.0, 600.0],
                companion_files={"source_dxf_copy": self.dxf},
                material_value="Q235",
                material_confirmed=False,
                process_notes=("方管 50×50×3 L=600",),
            )
            done = {
                "event": "done",
                "kind": "tube",
                "path": str(out_part),
                "section": "50×50×3",
                "expected_volume_mm3": 338400.0,
                "measured_volume_mm3": 338400.0,
                "configuration": "默认",
                "part_delivery": bundle,
                "reopen": {
                    "status": "reopen_dimensions_verified",
                    "active_configuration": "默认",
                    "dimensions_mm": [50.0, 50.0, 600.0],
                    "geometry_verified": False,
                },
                "status": "reopen_dimensions_verified",
            }
            return SimpleNamespace(returncode=0, stdout=json.dumps(done, ensure_ascii=False), stderr="")

        result = execute_job(gen_job, runner=fake_runner)
        self.assertEqual(result["status"], "reopen_dimensions_verified")
        self.assertFalse(result["cad_verified"])
        self.assertTrue(result["part_delivery_verified"])
        self.assertEqual(result["output_dir"], str(part_delivery_directory(out_part)))

        summary_txt = explain_task_result(result)
        self.assertIn("已重开 · 尺寸通过", summary_txt)
        self.assertIn("50×50×3", summary_txt)
        self.assertIn("零件资料包目录", summary_txt)
        self.assertIn("未批准生产", summary_txt)

        # 来源哈希不匹配时 verify_part_delivery_bundle 必须拒绝
        with self.assertRaisesRegex(ValueError, "来源图纸哈希"):
            verify_part_delivery_bundle(
                part_delivery_directory(out_part),
                expected_source_sha256="0" * 64,
            )

    def test_capabilities_and_project_cli_help_expose_new_entrypoints(self):
        mods = {m["id"]: m for m in capabilities()["modules"]}
        self.assertIn("tube", mods)
        self.assertIn("batch_drawing_export", mods)
        self.assertIn("native_assembly_acceptance", mods)

        cap_report = build_capability_report(root=ROOT)
        cap_ids = {c["id"] for c in cap_report["capabilities"]}
        self.assertIn("square_tube", cap_ids)
        self.assertFalse(cap_report["production_approved"])

        for subcmd in ("batch-drawings", "assembly-audit"):
            proc = subprocess.run(
                [sys.executable, "-X", "utf8", str(ROOT / "work" / "project.py"), subcmd, "--help"],
                cwd=ROOT,
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=15,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)

    @unittest.skipUnless(os.name == "nt" or os.environ.get("DISPLAY"), "desktop display unavailable")
    def test_workbench_ui_supports_tube_mode_and_part_delivery_reset(self):
        import tkinter as tk
        from desktop_ui import Workbench

        root = tk.Tk()
        view = Workbench(root)
        self.addCleanup(view.close)

        view.switch_mode("tube")
        view.action.set("原生生成")
        root.update()
        self.assertEqual(view.part_selector.get(), "方管零件")
        self.assertTrue(view.part_delivery_check.winfo_ismapped())
        self.assertFalse(view.flip_check.winfo_ismapped())

        view.confirmed.set(True)
        view.part_delivery.set(True)
        root.update()
        self.assertFalse(view.confirmed.get())

        view.new_task()
        root.update()
        self.assertFalse(view.part_delivery.get())


if __name__ == "__main__":
    unittest.main()
