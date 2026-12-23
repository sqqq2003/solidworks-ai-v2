# -*- coding: utf-8 -*-
"""后端折弯系数升级回归测试：下置标题修复、四模式闭环、双向互算、非90°换算、行业参考器与精准诊断。"""

from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

import ezdxf

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


class DrawingNotesBottomCaptionTests(unittest.TestCase):
    def test_bottom_captions_bind_to_own_parts_without_cross_row_leak(self) -> None:
        from drawing_notes import annotate_sheet_parts, parse_thickness_value

        class T:
            def __init__(self, text: str, x: float, y: float, height: float) -> None:
                self.text = text
                self.x = x
                self.y = y
                self.height = height

        # 复刻推包模组下料图布局：上排 2 件 + 下排 1 件，标题都在各自正下方
        items = [
            (0, (-10.0, 0.0, 260.0, 240.0)),      # PART 1
            (1, (348.0, 45.0, 630.0, 195.0)),     # PART 2
            (2, (140.0, -330.0, 540.0, -120.0)),  # PART 4 (旧逻辑误挂 PART 1 t=8mm)
        ]
        texts = [
            T("PART 1: SIDE BRACKET (t=8mm Q235B, QTY=2)", 130.0, -24.0, 8.5),
            T("PART 2: CARRIAGE PLATE (t=10mm 6061/Q235B, QTY=1)", 500.0, 21.0, 8.5),
            T("PART 3: PUSHER ARM (t=8mm Q235B, QTY=2)", 780.0, -22.0, 7.5),
            T("PART 4: PUSHER FACE PLATE (t=3mm Q235B/304, QTY=1)", 340.0, -354.0, 8.5),
        ]
        ann = annotate_sheet_parts(items, texts)
        self.assertAlmostEqual(ann[0].thickness_mm or 0.0, 8.0)
        self.assertIn("PART 1", ann[0].thickness_source)
        self.assertAlmostEqual(ann[1].thickness_mm or 0.0, 10.0)
        self.assertIn("PART 2", ann[1].thickness_source)
        self.assertAlmostEqual(ann[2].thickness_mm or 0.0, 3.0)
        self.assertIn("PART 4", ann[2].thickness_source)

        # 显式 t=8mm 即使字号较小也可解析，但裸字母/裸数字仍拒绝
        self.assertEqual(parse_thickness_value("PART 3 (t=8mm)", allow_bare=False)[0], 8.0)
        self.assertEqual(parse_thickness_value("T=3", allow_bare=False)[0], 3.0)
        self.assertIsNone(parse_thickness_value("T2", allow_bare=False))
        self.assertIsNone(parse_thickness_value("4.0", allow_bare=False))

    def test_row_top_header_still_binds_to_lower_row_not_upper_row(self) -> None:
        from drawing_notes import annotate_sheet_parts

        class T:
            def __init__(self, text: str, x: float, y: float, height: float) -> None:
                self.text = text
                self.x = x
                self.y = y
                self.height = height

        # 经典行顶标题：Row 1 顶上 2mm，Row 2 顶上 15mm 处写 3mm（距 Row 1 底边 85mm）
        items = [
            (0, (0.0, 200.0, 100.0, 300.0)),
            (1, (0.0, 0.0, 100.0, 100.0)),
        ]
        texts = [
            T("板厚2mm", 50.0, 315.0, 12.0),
            T("板厚3mm", 50.0, 115.0, 12.0),
        ]
        ann = annotate_sheet_parts(items, texts)
        self.assertAlmostEqual(ann[0].thickness_mm or 0.0, 2.0)
        self.assertAlmostEqual(ann[1].thickness_mm or 0.0, 3.0)


class BendMathConversionAndAngleTests(unittest.TestCase):
    def test_ba_round_trip_and_resolve_fixed_bend_allowance(self) -> None:
        from bend_allowance import (
            SW_BEND_ALLOWANCE_DIRECT,
            bend_allowance_mm,
            k_factor_from_bend_allowance,
            resolve_fixed_bend_allowance,
        )

        ba = bend_allowance_mm(3.0, 1.0, 90.0, 0.30)
        self.assertAlmostEqual(k_factor_from_bend_allowance(3.0, 1.0, 90.0, ba), 0.30, places=6)

        spec, preview = resolve_fixed_bend_allowance(
            thickness_mm=3.0, radius_mm=1.0, angle_degrees=90.0, allowance_mm=3.0
        )
        self.assertEqual(spec.mode, "bend_allowance")
        self.assertEqual(spec.sw_type, SW_BEND_ALLOWANCE_DIRECT)
        self.assertAlmostEqual(spec.bend_allowance_mm or 0.0, 3.0, places=6)
        self.assertAlmostEqual(preview.bend_deduction_mm, 5.0, places=6)

        for bad in (0, -1.0, True, float("nan")):
            with self.assertRaises(ValueError):
                resolve_fixed_bend_allowance(
                    thickness_mm=3.0, radius_mm=1.0, angle_degrees=90.0, allowance_mm=bad
                )

    def test_convert_bend_parameters_four_way_and_warnings(self) -> None:
        from bend_allowance import convert_bend_parameters

        by_bd = convert_bend_parameters(
            thickness_mm=4.0, radius_mm=1.0, angle_degrees=90.0, bend_deduction_mm=6.8
        )
        self.assertEqual(by_bd["input_mode"], "bend_deduction")
        self.assertAlmostEqual(by_bd["bend_allowance_mm"], 3.2, places=3)
        self.assertAlmostEqual(by_bd["deduction_factor"], 1.7, places=3)
        self.assertEqual(by_bd["physical_warnings"], [])

        by_k = convert_bend_parameters(
            thickness_mm=4.0, radius_mm=1.0, angle_degrees=90.0, k_factor=by_bd["k_factor"]
        )
        self.assertAlmostEqual(by_k["bend_deduction_mm"], 6.8, places=2)

        by_ba = convert_bend_parameters(
            thickness_mm=4.0, radius_mm=1.0, angle_degrees=90.0, bend_allowance_mm=3.2
        )
        self.assertAlmostEqual(by_ba["bend_deduction_mm"], 6.8, places=3)

        by_df = convert_bend_parameters(
            thickness_mm=4.0, radius_mm=1.0, angle_degrees=90.0, deduction_factor=1.7
        )
        self.assertAlmostEqual(by_df["bend_deduction_mm"], 6.8, places=3)

        # 必须恰传一项
        with self.assertRaises(ValueError):
            convert_bend_parameters(thickness_mm=4.0, radius_mm=1.0, angle_degrees=90.0)
        with self.assertRaises(ValueError):
            convert_bend_parameters(
                thickness_mm=4.0, radius_mm=1.0, angle_degrees=90.0, k_factor=0.3, bend_deduction_mm=6.8
            )

        # 物理告警（BD 过大导致 BA <= 0）
        bad_phys = convert_bend_parameters(
            thickness_mm=2.0, radius_mm=1.0, angle_degrees=90.0, bend_deduction_mm=6.5
        )
        self.assertTrue(any("BA=" in w for w in bad_phys["physical_warnings"]))

    def test_convert_90deg_rule_to_non_90_angle_is_reference_only(self) -> None:
        from bend_allowance import convert_90deg_rule_to_angle

        same = convert_90deg_rule_to_angle(
            thickness_mm=3.0, radius_mm=1.0, bd_90_mm=5.0, target_angle_degrees=90.0
        )
        self.assertAlmostEqual(same["bend_deduction_mm"], 5.0, places=3)
        self.assertTrue(same["reference_only"])
        self.assertFalse(same["confirmed"])
        self.assertFalse(same["production_approved"])

        ang135 = convert_90deg_rule_to_angle(
            thickness_mm=3.0, radius_mm=1.0, bd_90_mm=5.0, target_angle_degrees=135.0
        )
        ossb_135 = (3.0 + 1.0) * math.tan(math.radians(135.0 / 2.0))
        ba_135 = math.radians(135.0) * (1.0 + ang135["derived_k_90"] * 3.0)
        self.assertAlmostEqual(ang135["bend_deduction_mm"], 2.0 * ossb_135 - ba_135, places=2)
        self.assertFalse(ang135["confirmed"])

        with self.assertRaises(ValueError):
            convert_90deg_rule_to_angle(
                thickness_mm=2.0, radius_mm=1.0, bd_90_mm=6.5, target_angle_degrees=45.0
            )


class BendReferenceCalcTests(unittest.TestCase):
    def test_recommend_and_presets_are_always_unconfirmed_reference_only(self) -> None:
        from bend_reference_calc import (
            REFERENCE_MATERIALS,
            list_reference_presets,
            recommend_bend_parameters,
        )
        from factory_craft_settings import validate_craft_config

        self.assertGreaterEqual(len(REFERENCE_MATERIALS), 4)
        rec = recommend_bend_parameters(8.0, material="碳钢板 (Q235B)", radius_mm=1.0, angle_degrees=90.0)
        self.assertTrue(rec["reference_only"])
        self.assertFalse(rec["confirmed"])
        self.assertFalse(rec["production_approved"])
        self.assertFalse(rec["suggested_rule"]["confirmed"])
        self.assertGreater(rec["bend_deduction_mm"], 0)
        self.assertLessEqual(rec["k_min"], rec["k_typical"])
        self.assertLessEqual(rec["k_typical"], rec["k_max"])
        self.assertTrue(rec["warnings"])  # 8mm 配 R1 应提示厚板小 R

        alu = recommend_bend_parameters(3.0, material="5052/6061铝合金", radius_mm=1.0, v_die_mm=10.0)
        self.assertTrue(any("开裂" in w for w in alu["warnings"]))
        self.assertTrue(any("5×t" in w for w in alu["warnings"]))

        presets = list_reference_presets(material="304不锈钢")
        self.assertEqual(len(presets), 10)
        self.assertTrue(all(row["confirmed"] is False for row in presets))
        # 所有参考草稿均可直接通过工艺表校验器
        validated = validate_craft_config({"bend_rules": presets})
        self.assertEqual(len(validated["bend_rules"]), 10)

    def test_lexical_redlines_preserved(self) -> None:
        ref_src = (ROOT / "src" / "bend_reference_calc.py").read_text(encoding="utf-8")
        self.assertNotIn("DEFAULT_BEND_K_FACTOR", ref_src)
        self.assertNotIn("DEFAULT_K", ref_src)
        self.assertNotIn("MATERIAL_K_FACTORS", ref_src)


class FactoryCoverageAndUpsertTests(unittest.TestCase):
    def setUp(self) -> None:
        import user_settings

        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.cfg_path = Path(self._tmp.name) / "settings.json"
        self._patch = patch.object(user_settings, "settings_path", return_value=self.cfg_path)
        self._patch.start()
        self.addCleanup(self._patch.stop)

    def test_coverage_diagnostics_and_upsert_lifecycle(self) -> None:
        from factory_bend_rules import inspect_shop_bend_coverage, shop_bend_spec
        from factory_craft_settings import DEFAULT_RULES_JSON, upsert_craft_bend_rule

        base_sha_before = hashlib.sha256(DEFAULT_RULES_JSON.read_bytes()).hexdigest()

        cov4 = inspect_shop_bend_coverage(4.0, 1.0, 90.0)
        self.assertEqual(cov4["status"], "ready")
        self.assertAlmostEqual(cov4["deduction_mm"], 6.8)
        self.assertAlmostEqual(cov4["bend_allowance_mm"], 3.2, places=3)

        cov8 = inspect_shop_bend_coverage(8.0, 1.0, 90.0)
        self.assertEqual(cov8["status"], "missing_rule")
        self.assertIn("8mm", cov8["message"])
        self.assertIn("4T/R1/90°", cov8["covered_summary"])
        with self.assertRaisesRegex(ValueError, "板厚 8mm"):
            shop_bend_spec(8.0, 1.0, 90.0)

        # 1) 默认 confirm=False 写入草稿，依然不可放行
        draft = upsert_craft_bend_rule(
            {"thickness_mm": 8.0, "radius_mm": 1.0, "angle_degrees": 90.0, "deduction_mm": 13.5}
        )
        self.assertFalse(draft["rule"]["confirmed"])
        cov8_unconf = inspect_shop_bend_coverage(8.0, 1.0, 90.0)
        self.assertEqual(cov8_unconf["status"], "unconfirmed_rule")
        with self.assertRaisesRegex(ValueError, "未确认规则"):
            shop_bend_spec(8.0, 1.0, 90.0)

        # 2) confirm=True 覆盖同几何键（去重更新）后立即可用
        confirmed = upsert_craft_bend_rule(
            {
                "thickness_mm": 8.0,
                "radius_mm": 1.0,
                "angle_degrees": 90.0,
                "deduction_mm": 13.6,
                "material": "碳钢板 (Q235B)",
            },
            confirm=True,
        )
        self.assertTrue(confirmed["rule"]["confirmed"])
        self.assertIn("ba_crosscheck_mm", confirmed["rule"])
        self.assertIn("k_crosscheck_approx", confirmed["rule"])
        spec8, sel8 = shop_bend_spec(8.0, 1.0, 90.0)
        self.assertAlmostEqual(spec8.bend_deduction_mm, 13.6)
        self.assertEqual(sel8["table_file_sha256"], confirmed["table_sha256"])

        # 只读基底 JSON 绝不能被修改
        self.assertEqual(hashlib.sha256(DEFAULT_RULES_JSON.read_bytes()).hexdigest(), base_sha_before)


class BatchDiagnosticsAndFourModeTests(unittest.TestCase):
    def _make_dxf(self, folder: Path) -> Path:
        path = folder / "part.dxf"
        doc = ezdxf.new()
        doc.units = 4
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (120, 0), (120, 60), (0, 60)], close=True)
        msp.add_line((60, 0), (60, 60), dxfattribs={"color": 1})
        doc.saveas(path)
        return path

    def test_batch_pending_row_contains_exact_thickness_source_and_origin(self) -> None:
        from batch_export import SheetPartJob, batch_process_plan, require_batch_process_ready
        from factory_bend_rules import invalidate_shop_table_cache
        import user_settings

        job = SheetPartJob(
            profile_index=45,
            bend_indices=(2, 3),
            area_mm2=84000.0,
            label="件10_#46",
            thickness_mm=8.0,
            thickness_source="PART 1: SIDE BRACKET (t=8mm Q235B, QTY=2)",
        )
        with tempfile.TemporaryDirectory() as tmp:
            cfg = Path(tmp) / "settings.json"
            with patch.object(user_settings, "settings_path", return_value=cfg):
                invalidate_shop_table_cache()
                try:
                    rows = batch_process_plan([job], 4.0, 1.0, 90.0)
                finally:
                    invalidate_shop_table_cache()
        self.assertEqual(rows[0]["status"], "pending_confirmation")
        self.assertEqual(rows[0]["thickness_mm"], 8.0)
        self.assertEqual(rows[0]["thickness_origin"], "drawing_note")
        self.assertEqual(rows[0]["rule_status"], "missing_rule")
        self.assertEqual(rows[0]["bend_count"], 2)

        with self.assertRaises(ValueError) as ctx:
            require_batch_process_ready(rows)
        msg = str(ctx.exception)
        self.assertIn("批量工艺待确认", msg)
        self.assertIn("8mm", msg)
        self.assertIn("PART 1: SIDE BRACKET", msg)

    def test_confirm_sheet_batch_and_cli_support_all_four_modes(self) -> None:
        from batch_export import SheetPartJob, _export_jobs
        from bend_allowance import BendAllowanceSpec
        from desktop_jobs import confirm_sheet_batch, read_sheet_batch
        from project_workbench import build_command
        import sw_tool_cli as cli

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dxf = self._make_dxf(root)
            exe = root / "SLDWORKS.exe"
            exe.touch()
            prepared = read_sheet_batch(dxf, None)
            label = prepared[2][0].label

            # 1) 显式 K 因子
            job_k, plan_k = confirm_sheet_batch(
                dxf, prepared, [label],
                sw_exe=str(exe), output_dir=root / "out_k",
                thickness=5.0, radius=1.0, angle=90.0, delivery=False,
                bend_mode="k_factor", k_factor=0.33, flip=True,
            )
            self.assertEqual(plan_k[0]["status"], "ready")
            cmd_k = build_command(job_k)
            self.assertIn("--k-factor", cmd_k)
            self.assertIn("--flip", cmd_k)
            args_k = cli.build_parser().parse_args(cmd_k[cmd_k.index("--mode"):])
            self.assertAlmostEqual(cli.batch_explicit_allowance(args_k).k_factor, 0.33)

            # 2) 显式每弯扣除 BD
            job_bd, _ = confirm_sheet_batch(
                dxf, prepared, [label],
                sw_exe=str(exe), output_dir=root / "out_bd",
                thickness=5.0, radius=1.0, angle=90.0, delivery=False,
                bend_mode="bend_deduction", bend_deduction_mm=8.5,
            )
            cmd_bd = build_command(job_bd)
            self.assertIn("--bend-deduction", cmd_bd)
            args_bd = cli.build_parser().parse_args(cmd_bd[cmd_bd.index("--mode"):])
            self.assertAlmostEqual(cli.batch_explicit_allowance(args_bd).bend_deduction_mm, 8.5)

            # 3) 显式折弯补偿 BA (SW Type=3) + 批量读回校验
            job_ba, _ = confirm_sheet_batch(
                dxf, prepared, [label],
                sw_exe=str(exe), output_dir=root / "out_ba",
                thickness=5.0, radius=1.0, angle=90.0, delivery=False,
                bend_mode="bend_allowance", bend_allowance_mm=3.5,
            )
            cmd_ba = build_command(job_ba)
            self.assertIn("--bend-allowance", cmd_ba)
            args_ba = cli.build_parser().parse_args(cmd_ba[cmd_ba.index("--mode"):])
            ba_spec = cli.batch_explicit_allowance(args_ba)
            self.assertEqual(ba_spec.mode, "bend_allowance")
            self.assertAlmostEqual(ba_spec.bend_allowance_mm, 3.5)

            # 校验 _export_jobs 对 bend_allowance 读回一致才通过、不一致必失败
            analysis_stub = NS(path=dxf, primitives=(), profiles=(), bend_lines=())
            part_job = SheetPartJob(0, (0,), 100.0, label)

            def fake_gen(readback_ba):
                def _run(*args, **kwargs):
                    out = args[6]
                    out.parent.mkdir(parents=True, exist_ok=True)
                    out.write_bytes(b"synthetic")
                    return NS(
                        path=out, auto_bent=True, auto_bend_abandoned=False, auto_bend_attempts=1,
                        bend_count=1, auto_bend_failed_count=0, cad_imported=False, bend_sketch_line_count=1,
                        k_factor_readback=None, bend_allowance_verified=True,
                        bend_deduction_readback_mm=None, bend_allowance_readback_mm=readback_ba,
                    )
                return _run

            with patch("batch_export._recycle_solidworks_if_heavy"), patch(
                "batch_export.generate_sheet_metal_with_relief_retries", side_effect=fake_gen(3.5)
            ):
                res_ok = _export_jobs(
                    analysis_stub, [(1, part_job)], root / "ba_ok", 5.0, 1.0, 90.0, False, ba_spec, True, None
                )
            self.assertTrue(res_ok[0].ok)
            self.assertAlmostEqual(res_ok[0].bend_allowance_readback_mm, 3.5)

            with patch("batch_export._recycle_solidworks_if_heavy"), patch(
                "batch_export.generate_sheet_metal_with_relief_retries", side_effect=fake_gen(4.1)
            ):
                res_bad = _export_jobs(
                    analysis_stub, [(1, part_job)], root / "ba_bad", 5.0, 1.0, 90.0, False, ba_spec, True, None
                )
            self.assertFalse(res_bad[0].ok)

            # 4) 互斥与 --sheet-delivery 红线仍严格生效
            with self.assertRaises(ValueError):
                confirm_sheet_batch(
                    dxf, prepared, [label],
                    sw_exe=str(exe), output_dir=root / "bad_mix",
                    thickness=4.0, radius=1.0, angle=90.0, delivery=False,
                    bend_mode="factory_table", k_factor=0.35,
                )
            with self.assertRaises(ValueError):
                confirm_sheet_batch(
                    dxf, prepared, [label],
                    sw_exe=str(exe), output_dir=root / "bad_deliv",
                    thickness=4.0, radius=1.0, angle=90.0, delivery=True,
                    bend_mode="bend_allowance", bend_allowance_mm=3.2,
                )

    def test_pipeline_build_plan_and_validate_native_for_bend_allowance(self) -> None:
        from cad_analyzer import analyze_dxf
        from sheet_metal_pipeline import build_plan, validate_native

        with tempfile.TemporaryDirectory() as tmp:
            dxf = self._make_dxf(Path(tmp))
            analysis = analyze_dxf(dxf)
            plan = build_plan(
                analysis, profile_index=0, thickness_mm=3.0, radius_mm=1.0,
                angle_degrees=90.0, flip_direction=False, bends_confirmed=True,
                bend_allowance_mm=3.0,
            )
            self.assertEqual(plan["status"], "ready_for_windows")
            self.assertEqual(plan["bend_allowance"]["spec"]["mode"], "bend_allowance")
            evidence = {
                "reopened": True, "rebuilt": True, "editable": True,
                "feature_types": ["SheetMetal", "FlatPattern", "SMBaseFlange"],
                "bend_feature_count": 1, "completed_bend_count": 1,
                "thickness_mm": 3.0, "radius_mm": 1.0,
                "bend_allowance_type": 3, "bend_allowance_mm": 3.0,
                "sketched_bend_parameters": [{"radius_mm": 1.0, "angle_degrees": 90.0}],
            }
            validate_native(plan, evidence)
            with self.assertRaises(RuntimeError):
                validate_native(plan, {**evidence, "bend_allowance_type": 2})
            with self.assertRaises(RuntimeError):
                validate_native(plan, {**evidence, "bend_allowance_mm": 3.5})
            with self.assertRaises(ValueError):
                build_plan(
                    analysis, profile_index=0, thickness_mm=3.0, radius_mm=1.0,
                    angle_degrees=90.0, flip_direction=False, bends_confirmed=True,
                    bend_allowance_mm=3.0, k_factor=0.35,
                )

    def test_single_sheet_bend_allowance_reopen_through_project_workbench(self) -> None:
        from project_workbench import build_command, confirm_job, execute_job

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dxf = self._make_dxf(root)
            exe = root / "SLDWORKS.exe"
            exe.write_bytes(b"fake")
            out = root / "ba_part.SLDPRT"
            job = confirm_job(
                dict(
                    kind="sheet", action="generate", source=str(dxf), output=str(out),
                    sw_exe=str(exe), profile=1, thickness=3.0, radius=1.0, angle=90.0,
                    bend_allowance_mm=3.0,
                )
            )
            cmd = build_command(job)
            self.assertIn("--bend-allowance", cmd)
            evidence = {
                "reopened": True, "rebuilt": True, "editable": True,
                "feature_types": ["SheetMetal", "FlatPattern", "SMBaseFlange", "SM3dBend"],
                "bend_feature_count": 1, "completed_bend_count": 1,
                "thickness_mm": 3.0, "radius_mm": 1.0,
                "bend_allowance_type": 3, "bend_allowance_mm": 3.0,
                "sketched_bend_parameters": [{"radius_mm": 1.0, "angle_degrees": 90.0}],
            }

            def runner(*args, **kwargs):
                out.write_bytes(b"synthetic")
                done = {
                    "event": "done", "kind": "sheet", "status": "passed", "bend_count": 1,
                    "reopen": {
                        "status": "reopened_rebuilt", "geometry_verified": False,
                        "sheet_parameters_verified": True, "sheet_native": evidence,
                    },
                }
                return NS(returncode=0, stdout=json.dumps(done), stderr="")

            row = execute_job(job, runner=runner)
            self.assertEqual(row["status"], "reopen_sheet_parameters_verified")
            self.assertTrue(row["native_parameters_verified"])


class MultiThicknessPartBendOverrideTests(unittest.TestCase):
    """实机 4 件多板厚（P01=8mm/1弯, P02=10mm/平板, P03=8mm/1弯, P04=3mm/2弯）逐件显式折弯覆写全链路回归。"""

    def _make_tuibao_4part_dxf(self, folder: Path) -> Path:
        path = folder / "推包模组下料图_720滚筒.dxf"
        doc = ezdxf.new("R2010")
        doc.units = 4
        msp = doc.modelspace()
        # P01: t=8mm, 1 bend (top-left)
        msp.add_lwpolyline([(0, 200), (260, 200), (260, 440), (0, 440)], close=True)
        msp.add_line((130, 200), (130, 440), dxfattribs={"color": 1})
        msp.add_text("PART 1: SIDE BRACKET (t=8mm Q235B, QTY=2)", dxfattribs={"insert": (130, 176), "height": 8.5})
        # P02: t=10mm, flat (top-middle)
        msp.add_lwpolyline([(340, 245), (600, 245), (600, 395), (340, 395)], close=True)
        msp.add_text("PART 2: CARRIAGE PLATE (t=10mm Q235B, QTY=1)", dxfattribs={"insert": (470, 221), "height": 8.5})
        # P03: t=8mm, 1 bend (top-right)
        msp.add_lwpolyline([(700, 210), (780, 210), (780, 430), (700, 430)], close=True)
        msp.add_line((700, 320), (780, 320), dxfattribs={"color": 1})
        msp.add_text("PART 3: PUSHER ARM (t=8mm Q235B, QTY=2)", dxfattribs={"insert": (740, 186), "height": 8.5})
        # P04: t=3mm, 2 bends (bottom)
        msp.add_lwpolyline([(140, -130), (540, -130), (540, 80), (140, 80)], close=True)
        msp.add_line((240, -130), (240, 80), dxfattribs={"color": 1})
        msp.add_line((440, -130), (440, 80), dxfattribs={"color": 1})
        msp.add_text("PART 4: PUSHER FACE PLATE (t=3mm Q235B, QTY=1)", dxfattribs={"insert": (340, -154), "height": 8.5})
        doc.saveas(path)
        return path

    def test_tuibao_4part_per_part_bend_override_end_to_end_cli_and_export(self) -> None:
        from batch_export import SheetPartResult
        from desktop_jobs import confirm_sheet_batch, confirm_sheet_retry, read_sheet_batch, retryable_sheet_labels
        from project_workbench import build_command, execute_job
        from subprocess import CompletedProcess
        import sw_tool_cli as cli

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dxf = self._make_tuibao_4part_dxf(root)
            exe = root / "SLDWORKS.exe"
            exe.touch()
            prepared = read_sheet_batch(dxf, None)
            jobs = [j for j in prepared[2] if not j.text_frame]
            self.assertEqual(len(jobs), 4)

            p8_jobs = [j for j in jobs if j.thickness_mm == 8.0]
            p10_job = next(j for j in jobs if j.thickness_mm == 10.0)
            p3_job = next(j for j in jobs if j.thickness_mm == 3.0)
            self.assertEqual(len(p8_jobs), 2)
            self.assertEqual(len(p10_job.bend_indices), 0)
            self.assertEqual(len(p3_job.bend_indices), 2)

            labels = [j.label for j in jobs]
            overrides = {
                j.label: {"mode": "bend_deduction", "bend_deduction_mm": 12.66}
                for j in p8_jobs
            }

            # Bottom default thickness=4.0 MUST NOT blow up when P01/P03 are 8mm (BD=12.66) and P04 is 3mm (shop BD=5.0)
            job, plan = confirm_sheet_batch(
                dxf,
                prepared,
                labels,
                sw_exe=str(exe),
                output_dir=root / "out_tuibao",
                thickness=4.0,
                radius=1.0,
                angle=90.0,
                delivery=False,
                part_bend_overrides=overrides,
            )
            by_label = {row["label"]: row for row in plan}
            for j8 in p8_jobs:
                self.assertEqual(by_label[j8.label]["status"], "ready")
                self.assertAlmostEqual(by_label[j8.label]["bend_allowance"]["bend_deduction_mm"], 12.66, places=4)
                self.assertAlmostEqual(by_label[j8.label]["bend_allowance"]["bend_allowance_mm"], 5.34, places=4)
                self.assertIsNone(by_label[j8.label]["factory_selection"])
            self.assertIsNone(by_label[p10_job.label]["bend_allowance"])
            self.assertEqual(by_label[p10_job.label]["rule_status"], "flat_only")
            self.assertAlmostEqual(by_label[p3_job.label]["bend_allowance"]["bend_deduction_mm"], 5.0, places=4)
            self.assertIsNotNone(by_label[p3_job.label]["factory_selection"])
            # Factory table sha256 MUST still be preserved because P04 uses the shop table!
            self.assertTrue(bool(job.get("factory_bend_table_sha256")))
            self.assertEqual(job["part_bend_overrides"], overrides)

            cmd = build_command(job)
            self.assertIn("--part-bend-overrides-json", cmd)
            idx_flag = cmd.index("--part-bend-overrides-json")
            self.assertEqual(json.loads(cmd[idx_flag + 1]), overrides)

            # Tampering part_bend_overrides breaks confirmation_digest
            tampered = json.loads(json.dumps(job))
            tampered["part_bend_overrides"][p8_jobs[0].label]["bend_deduction_mm"] = 13.0
            with self.assertRaises(ValueError):
                build_command(tampered)

            # CLI parses --part-bend-overrides-json (both inline JSON and JSON file) and routes exact per-part specs to generator
            args = cli.build_parser().parse_args(cmd[cmd.index("--mode"):])
            seen_specs: dict[int, tuple[float, object]] = {}

            def fake_gen(analysis_arg, prof_idx, bend_idxs, thk_mm, rad_mm, ang_deg, out_path, **kwargs):
                ba_spec = kwargs.get("bend_allowance")
                seen_specs[prof_idx] = (thk_mm, ba_spec)
                out_path.parent.mkdir(parents=True, exist_ok=True)
                out_path.write_bytes(f"model:{prof_idx}".encode("utf-8"))
                return NS(
                    path=out_path,
                    auto_bent=bool(bend_idxs),
                    auto_bend_abandoned=False,
                    auto_bend_attempts=1 if bend_idxs else 0,
                    bend_count=len(bend_idxs),
                    auto_bend_failed_count=0,
                    cad_imported=False,
                    bend_sketch_line_count=len(bend_idxs),
                    k_factor_readback=(ba_spec.k_factor if ba_spec and ba_spec.mode == "k_factor" else None),
                    bend_allowance_verified=bool(ba_spec),
                    bend_deduction_readback_mm=(ba_spec.bend_deduction_mm if ba_spec and ba_spec.mode == "bend_deduction" else None),
                    bend_allowance_readback_mm=(ba_spec.bend_allowance_mm if ba_spec and ba_spec.mode == "bend_allowance" else None),
                )

            emitted: list[dict] = []
            with patch("batch_export._recycle_solidworks_if_heavy"), patch(
                "batch_export.generate_sheet_metal_with_relief_retries", side_effect=fake_gen
            ), patch.object(cli, "emit", side_effect=lambda ev, **kw: emitted.append({"event": ev, **kw})):
                rc = cli.run_sheet_batch(args)

            self.assertEqual(rc, 0)
            for j8 in p8_jobs:
                thk, spec = seen_specs[j8.profile_index]
                self.assertAlmostEqual(thk, 8.0)
                self.assertAlmostEqual(spec.bend_deduction_mm, 12.66, places=4)
                self.assertAlmostEqual(spec.bend_allowance_mm, 5.34, places=4)
            thk10, spec10 = seen_specs[p10_job.profile_index]
            self.assertAlmostEqual(thk10, 10.0)
            self.assertIsNone(spec10)
            thk3, spec3 = seen_specs[p3_job.profile_index]
            self.assertAlmostEqual(thk3, 3.0)
            self.assertAlmostEqual(spec3.bend_deduction_mm, 5.0, places=4)

            # Also verify --part-bend-overrides-json accepts a JSON file path
            ov_file = root / "bend_overrides.json"
            ov_file.write_text(json.dumps(overrides, ensure_ascii=False), encoding="utf-8")
            cmd_file = list(cmd)
            cmd_file[cmd_file.index("--part-bend-overrides-json") + 1] = str(ov_file)
            cmd_file[cmd_file.index("--batch-out-dir") + 1] = str(root / "out_tuibao_file")
            args_file = cli.build_parser().parse_args(cmd_file[cmd_file.index("--mode"):])
            seen_specs.clear()
            with patch("batch_export._recycle_solidworks_if_heavy"), patch(
                "batch_export.generate_sheet_metal_with_relief_retries", side_effect=fake_gen
            ), patch.object(cli, "emit"):
                rc_file = cli.run_sheet_batch(args_file)
            self.assertEqual(rc_file, 0)
            self.assertAlmostEqual(seen_specs[p8_jobs[0].profile_index][1].bend_deduction_mm, 12.66, places=4)
            self.assertAlmostEqual(seen_specs[p3_job.profile_index][1].bend_deduction_mm, 5.0, places=4)

            # Retry filtering keeps only failed labels' part_bend_overrides
            retry_out = root / "retry_src"
            job_r, _ = confirm_sheet_batch(
                dxf, prepared, labels, sw_exe=str(exe), output_dir=retry_out,
                thickness=4.0, radius=1.0, angle=90.0, delivery=False,
                part_bend_overrides=overrides,
            )
            from batch_export import summarize_sheet_batch_accounting
            kept_models = []
            part_rows = []
            res_objs = []
            failed_target = p8_jobs[0]
            for j in jobs:
                if j.label == failed_target.label:
                    part_rows.append({"label": j.label, "profile": j.profile_index + 1, "status": "failed"})
                    res_objs.append(SheetPartResult(j, False, retryable=True, error="synthetic"))
                else:
                    mp = retry_out / f"{j.label}.SLDPRT"
                    kept_models.append(mp)
                    part_rows.append({"label": j.label, "profile": j.profile_index + 1, "status": "passed", "path": str(mp)})
                    res_objs.append(SheetPartResult(j, True, path=mp))
            fake_done = dict(
                event="done", kind="sheet_batch", status="degraded", selected_labels=labels,
                ok=3, failed=1, not_run=[], output_dir=str(retry_out), parts=part_rows,
                accounting=summarize_sheet_batch_accounting(jobs, res_objs),
            )
            def fake_retry_runner(*a, **kw):
                retry_out.mkdir(parents=True, exist_ok=True)
                for mp in kept_models:
                    mp.write_bytes(b"ok")
                return CompletedProcess([], 3, json.dumps(fake_done), "")
            with patch("project_workbench.uses_native_session", return_value=False):
                row_r = execute_job(job_r, runner=fake_retry_runner)
            self.assertEqual(retryable_sheet_labels(job_r, row_r), [failed_target.label])
            retry_job = confirm_sheet_retry(job_r, row_r, [failed_target.label], root / "retry_dst")
            self.assertEqual(retry_job["part_bend_overrides"], {failed_target.label: overrides[failed_target.label]})

    def test_multi_missing_specs_per_part_overrides_and_delivery_redline(self) -> None:
        from batch_export import SheetPartJob, batch_process_plan
        from desktop_jobs import confirm_sheet_batch, read_sheet_batch
        from project_workbench import build_command

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dxf = root / "multi_missing.dxf"
            doc = ezdxf.new("R2010")
            doc.units = 4
            msp = doc.modelspace()
            # 5mm bent
            msp.add_lwpolyline([(0, 0), (150, 0), (150, 80), (0, 80)], close=True)
            msp.add_line((75, 0), (75, 80), dxfattribs={"color": 1})
            msp.add_text("PART 1 (t=5mm)", dxfattribs={"insert": (75, -22), "height": 8})
            # 8mm bent
            msp.add_lwpolyline([(220, 0), (370, 0), (370, 80), (220, 80)], close=True)
            msp.add_line((295, 0), (295, 80), dxfattribs={"color": 1})
            msp.add_text("PART 2 (t=8mm)", dxfattribs={"insert": (295, -22), "height": 8})
            # 3mm bent (covered by shop table BD=5.0)
            msp.add_lwpolyline([(440, 0), (590, 0), (590, 80), (440, 80)], close=True)
            msp.add_line((515, 0), (515, 80), dxfattribs={"color": 1})
            msp.add_text("PART 3 (t=3mm)", dxfattribs={"insert": (515, -22), "height": 8})
            doc.saveas(dxf)

            exe = root / "SLDWORKS.exe"
            exe.touch()
            prepared = read_sheet_batch(dxf, None)
            jobs = [j for j in prepared[2] if not j.text_frame]
            j5 = next(j for j in jobs if j.thickness_mm == 5.0)
            j8 = next(j for j in jobs if j.thickness_mm == 8.0)
            j3 = next(j for j in jobs if j.thickness_mm == 3.0)
            labels = [j.label for j in jobs]

            # 5mm uses K=0.35, 8mm uses BD=12.66, 3mm uses factory table BD=5.0
            overrides = {
                j5.label: {"mode": "k_factor", "k_factor": 0.35},
                j8.label: {"mode": "bend_deduction", "bend_deduction_mm": 12.66},
            }
            job, plan = confirm_sheet_batch(
                dxf, prepared, labels, sw_exe=str(exe), output_dir=root / "out_multi",
                thickness=4.0, radius=1.0, angle=90.0, delivery=False,
                part_bend_overrides=overrides,
            )
            by_label = {r["label"]: r for r in plan}
            self.assertEqual(by_label[j5.label]["bend_allowance"]["mode"], "k_factor")
            self.assertAlmostEqual(by_label[j5.label]["bend_allowance"]["k_factor"], 0.35, places=4)
            self.assertEqual(by_label[j8.label]["bend_allowance"]["mode"], "bend_deduction")
            self.assertAlmostEqual(by_label[j8.label]["bend_allowance"]["bend_deduction_mm"], 12.66, places=4)
            self.assertAlmostEqual(by_label[j3.label]["bend_allowance"]["bend_deduction_mm"], 5.0, places=4)
            self.assertIsNotNone(by_label[j3.label]["factory_selection"])
            cmd = build_command(job)
            self.assertIn("--part-bend-overrides-json", cmd)

            # delivery=True MUST reject k_factor or bend_allowance inside part_bend_overrides
            with self.assertRaisesRegex(ValueError, "不支持K或BA模式"):
                confirm_sheet_batch(
                    dxf, prepared, labels, sw_exe=str(exe), output_dir=root / "out_bad_deliv_k",
                    thickness=4.0, radius=1.0, angle=90.0, delivery=True,
                    part_bend_overrides=overrides,
                )
            with self.assertRaisesRegex(ValueError, "不支持K或BA模式"):
                confirm_sheet_batch(
                    dxf, prepared, labels, sw_exe=str(exe), output_dir=root / "out_bad_deliv_ba",
                    thickness=4.0, radius=1.0, angle=90.0, delivery=True,
                    part_bend_overrides={
                        j5.label: {"mode": "bend_allowance", "bend_allowance_mm": 4.2},
                        j8.label: {"mode": "bend_deduction", "bend_deduction_mm": 12.66},
                    },
                )

            # Malformed overrides rejected strictly
            for bad in (
                {"not_selected": {"mode": "bend_deduction", "bend_deduction_mm": 5.0}},
                {j8.label: {"mode": "bend_deduction", "bend_deduction_mm": -1.0}},
                {j8.label: {"mode": "bend_deduction", "bend_deduction_mm": True}},
                {j8.label: {"mode": "bend_deduction", "bend_deduction_mm": float("nan")}},
                {j8.label: {"mode": "k_factor", "k_factor": 1.5}},
                {j8.label: {"mode": "bend_allowance", "bend_allowance_mm": 0.0}},
                {j8.label: {"mode": "bend_deduction", "bend_deduction_mm": 12.66, "k_factor": 0.3}},
            ):
                with self.assertRaises(ValueError):
                    confirm_sheet_batch(
                        dxf, prepared, labels, sw_exe=str(exe), output_dir=root / "out_bad",
                        thickness=4.0, radius=1.0, angle=90.0, delivery=False,
                        part_bend_overrides=bad,
                    )

            # CLI main() rejects invalid --part-bend-overrides-json / --sheet-delivery K before any STA launch
            import sw_tool_cli as cli
            src_sha = hashlib.sha256(dxf.read_bytes()).hexdigest()
            bad_cli_cases = [
                # Missing --batch-label
                [
                    "--mode", "sheet", "--batch", "--input", str(dxf),
                    "--batch-out-dir", str(root / "cli_never_1"),
                    "--thickness", "4", "--radius", "1", "--angle", "90",
                    "--sw-exe", str(exe),
                    "--part-bend-overrides-json", json.dumps(overrides),
                ],
                # Invalid JSON
                [
                    "--mode", "sheet", "--batch", "--input", str(dxf),
                    "--batch-out-dir", str(root / "cli_never_2"),
                    "--thickness", "4", "--radius", "1", "--angle", "90",
                    "--sw-exe", str(exe),
                    "--batch-label", j8.label,
                    "--part-bend-overrides-json", "{bad json",
                ],
                # --sheet-delivery with k_factor override
                [
                    "--mode", "sheet", "--batch", "--input", str(dxf),
                    "--batch-out-dir", str(root / "cli_never_3"),
                    "--thickness", "4", "--radius", "1", "--angle", "90",
                    "--sw-exe", str(exe),
                    "--batch-label", j5.label, "--batch-source-sha256", src_sha,
                    "--sheet-delivery", "--verify-reopen",
                    "--part-bend-overrides-json", json.dumps({j5.label: {"mode": "k_factor", "k_factor": 0.35}}),
                ],
            ]
            for argv in bad_cli_cases:
                with patch("sw_session.run_on_task_sta") as sta, patch.object(cli, "emit") as emit:
                    rc = cli.main(argv)
                self.assertEqual(rc, 2)
                sta.assert_not_called()
                self.assertTrue(any(c.kwargs.get("cad_executed") is False for c in emit.call_args_list))

    def test_global_explicit_bd_validates_against_each_part_real_thickness_with_chinese_msg(self) -> None:
        from desktop_jobs import confirm_sheet_batch, read_sheet_batch

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            dxf = self._make_tuibao_4part_dxf(root)
            exe = root / "SLDWORKS.exe"
            exe.touch()
            prepared = read_sheet_batch(dxf, None)
            jobs = [j for j in prepared[2] if not j.text_frame]
            p8_labels = [j.label for j in jobs if j.thickness_mm == 8.0]
            p3_job = next(j for j in jobs if j.thickness_mm == 3.0)

            # 1) Only 8mm parts selected + bottom default thickness=4.0 + global explicit BD=12.66 -> MUST SUCCEED
            job_ok, plan_ok = confirm_sheet_batch(
                dxf, prepared, p8_labels, sw_exe=str(exe), output_dir=root / "out_8only",
                thickness=4.0, radius=1.0, angle=90.0, delivery=False,
                bend_mode="bend_deduction", bend_deduction_mm=12.66,
            )
            self.assertEqual(len(plan_ok), 2)
            for row in plan_ok:
                self.assertEqual(row["status"], "ready")
                self.assertAlmostEqual(row["bend_allowance"]["bend_deduction_mm"], 12.66, places=4)
                self.assertAlmostEqual(row["bend_allowance"]["bend_allowance_mm"], 5.34, places=4)

            # 2) Global explicit BD=12.66 applied to a batch including 3mm P04 -> fails specifically on P04 with clear Chinese explanation + 2*OSSB upper bound
            with self.assertRaises(ValueError) as ctx:
                confirm_sheet_batch(
                    dxf, prepared, [j.label for j in jobs], sw_exe=str(exe), output_dir=root / "out_fail_p04",
                    thickness=4.0, radius=1.0, angle=90.0, delivery=False,
                    bend_mode="bend_deduction", bend_deduction_mm=12.66,
                )
            err = str(ctx.exception)
            self.assertIn(p3_job.label, err)
            self.assertIn("3mm", err)
            self.assertIn("2×OSSB=8.00mm", err)
            self.assertIn("2×外侧回退", err)
            self.assertIn("deduction leaves no positive bend allowance", err)


if __name__ == "__main__":
    unittest.main()
