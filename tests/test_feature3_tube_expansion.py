"""Feature 3 tests: extra circle/slot holes, anchors, fabrication note, and cut-list batch UI."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))


class Feature3TubeExpansionTests(unittest.TestCase):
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

    def test_slot_area_and_extra_hole_anchor_resize_math(self):
        from square_tube_parametric import (
            ParametricSquareTubeSpec,
            SquareTubeExtraHoleSpec,
            SquareTubeHolePatternSpec,
            compute_resized_parametric_tube_spec,
            expand_parametric_tube_spec,
        )
        from square_tube_part import SquareTubeHole

        slot = SquareTubeHole(
            shape="slot", x_mm=300.0, offset_mm=0.0, diameter_mm=10.0, slot_length_mm=30.0
        )
        expected_area = 3.141592653589793 * 25.0 + 10.0 * 20.0
        self.assertAlmostEqual(slot.area_mm2(), expected_area, places=6)

        pspec = ParametricSquareTubeSpec(
            outer_width_mm=50.0,
            outer_height_mm=50.0,
            wall_thickness_mm=3.0,
            length_mm=600.0,
            miter_start_deg=45.0,
            miter_end_deg=45.0,
            hole_pattern=SquareTubeHolePatternSpec(
                seed_x_mm=100.0,
                diameter_mm=10.0,
                count=2,
                pitch_mm=120.0,
                policy="preserve_end_margins",
            ),
            extra_holes=(
                SquareTubeExtraHoleSpec(
                    shape="circle",
                    x_anchor="from_end",
                    anchor_offset_mm=60.0,
                    diameter_mm=12.0,
                    face="side",
                ),
                SquareTubeExtraHoleSpec(
                    shape="slot",
                    x_anchor="center_ratio",
                    anchor_offset_mm=0.5,
                    diameter_mm=10.0,
                    slot_length_mm=28.0,
                    face="top",
                ),
            ),
        )
        exp600 = expand_parametric_tube_spec(pspec)
        self.assertEqual([round(h.x_mm, 3) for h in exp600.holes], [100.0, 220.0, 540.0, 300.0])

        resized = compute_resized_parametric_tube_spec(pspec, length_mm=800.0)
        exp800 = expand_parametric_tube_spec(resized)
        # Preserve pattern end margin: new_pitch = (800 - 100 - (600 - 220)) / 1 = 320
        self.assertEqual([round(h.x_mm, 3) for h in exp800.holes], [100.0, 420.0, 740.0, 400.0])
        self.assertEqual(exp800.holes[-1].shape, "slot")
        self.assertEqual(exp800.holes[-1].slot_length_mm, 28.0)

        with self.assertRaises(ValueError):
            expand_parametric_tube_spec(
                ParametricSquareTubeSpec(
                    50.0,
                    50.0,
                    3.0,
                    600.0,
                    extra_holes=(
                        SquareTubeExtraHoleSpec(
                            shape="slot",
                            x_anchor="center_ratio",
                            anchor_offset_mm=1.2,
                            diameter_mm=10.0,
                            slot_length_mm=24.0,
                        ),
                    ),
                )
            )
        with self.assertRaises(ValueError):
            expand_parametric_tube_spec(
                ParametricSquareTubeSpec(
                    50.0,
                    50.0,
                    3.0,
                    600.0,
                    extra_holes=(
                        SquareTubeExtraHoleSpec(
                            shape="slot",
                            x_anchor="from_start",
                            anchor_offset_mm=300.0,
                            diameter_mm=12.0,
                            slot_length_mm=10.0,
                        ),
                    ),
                )
            )

    def test_compare_readback_slot_and_fabrication_note(self):
        from square_tube_parametric import (
            ParametricSquareTubeSpec,
            SquareTubeExtraHoleSpec,
            compare_square_tube_readback,
            expand_parametric_tube_spec,
            expected_tube_volume_mm3,
            write_tube_fabrication_note,
        )

        pspec = ParametricSquareTubeSpec(
            50.0,
            50.0,
            3.0,
            600.0,
            miter_start_deg=45.0,
            miter_end_deg=45.0,
            extra_holes=(
                SquareTubeExtraHoleSpec(
                    shape="slot",
                    x_anchor="center_ratio",
                    anchor_offset_mm=0.5,
                    diameter_mm=10.0,
                    slot_length_mm=30.0,
                    face="top",
                    through_both_walls=True,
                ),
            ),
        )
        expanded = expand_parametric_tube_spec(pspec)
        exp_vol = expected_tube_volume_mm3(expanded)
        observed = {
            "outer_width_mm": 50.0,
            "outer_height_mm": 50.0,
            "wall_thickness_mm": 3.0,
            "length_mm": 600.0,
            "miter_start_deg": 45.0,
            "miter_end_deg": 45.0,
            "volume_mm3": exp_vol,
            "holes": [
                {
                    "face": "top",
                    "shape": "slot",
                    "x_mm": 300.0,
                    "offset_mm": 0.0,
                    "diameter_mm": 10.0,
                    "slot_length_mm": 30.0,
                    "through_both_walls": True,
                }
            ],
        }
        cmp_ok = compare_square_tube_readback(expanded, observed)
        self.assertTrue(cmp_ok["matched"])

        bad_slot = {
            **observed,
            "holes": [{**observed["holes"][0], "slot_length_mm": 20.0}],
        }
        cmp_bad = compare_square_tube_readback(expanded, bad_slot)
        self.assertFalse(cmp_bad["matched"])

        note_path = self.root / "方管下料与工艺说明.txt"
        write_tube_fabrication_note(
            note_path,
            pspec,
            expanded,
            {"configuration": "默认", "observed": {**observed, "sketch_constraints": {"s1": 3}}, "comparison": cmp_ok},
            quantity=6,
            model_sha256="abc123",
            source_info={"dxf": "cutlist.dxf"},
        )
        content = note_path.read_text(encoding="utf-8")
        self.assertIn("计划支数：6 支", content)
        self.assertIn("长圆槽孔", content)
        self.assertIn("槽总长=30", content)
        self.assertIn("production_approved = false", content)

    def test_workflow_json_roundtrip_and_spec_note_tamper_detection(self):
        import tube_workflow as flow

        spec = {
            "outer_width_mm": 50.0,
            "outer_height_mm": 50.0,
            "wall_thickness_mm": 3.0,
            "length_mm": 600.0,
            "miter_start_deg": 0.0,
            "miter_end_deg": 0.0,
            "hole_pattern": None,
            "extra_holes": [
                {
                    "shape": "slot",
                    "x_anchor": "center_ratio",
                    "anchor_offset_mm": 0.5,
                    "offset_mm": 0.0,
                    "diameter_mm": 10.0,
                    "slot_length_mm": 24.0,
                    "face": "top",
                    "through_both_walls": True,
                }
            ],
        }
        req = flow.prepare_request(spec=spec, quantity=4, source_info={"dxf": "sample.dxf"})
        roundtripped = json.loads(json.dumps(req, ensure_ascii=False))
        self.assertEqual(flow.validate_request(roundtripped), roundtripped)

        out = self.root / "run1"
        from square_tube_parametric import expand_parametric_tube_spec, expected_tube_volume_mm3

        expanded = expand_parametric_tube_spec(flow.parse_spec(req["spec"]))
        fake_reopened = {
            "configuration": "CFG1",
            "observed": {
                "equations": {"W": "=50"},
                "sketch_constraints": {"section": 3, "extra_slot": 3},
                "volume_mm3": expected_tube_volume_mm3(expanded),
            },
            "comparison": {"matched": True, "expected_volume_mm3": expected_tube_volume_mm3(expanded), "observed_volume_mm3": expected_tube_volume_mm3(expanded)},
        }

        def fake_create(pspec, model_path):
            Path(model_path).write_bytes(b"fake-sldprt-tube")
            return {"binding": {"schema_version": 1, "configuration": "CFG1"}}

        with (
            patch("sw_session.require_model_write", return_value=None),
            patch("square_tube_parametric.create_parametric_square_tube_native", side_effect=fake_create),
            patch("square_tube_parametric.inspect_saved_square_tube_native", return_value=fake_reopened),
        ):
            receipt = flow.execute_request(roundtripped, out)

        note_file = out / "方管下料与工艺说明.txt"
        self.assertTrue(note_file.is_file())
        self.assertEqual(receipt["spec_note_file"], "方管下料与工艺说明.txt")
        self.assertEqual(receipt["spec_note_sha256"], hashlib.sha256(note_file.read_bytes()).hexdigest())
        self.assertIn("计划支数：4 支", note_file.read_text(encoding="utf-8"))
        validated = flow.validate_job_result(roundtripped, out)
        self.assertTrue(validated["sha256"])

        note_file.write_text("tampered", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "篡改"):
            flow.validate_job_result(roundtripped, out)

    def test_cutlist_batch_discovery_and_window_extra_hole_ui(self):
        import ezdxf
        from ui.tube_variant import TubeVariantWindow, discover_all_cad_tube_parametric_specs

        dxf = self.root / "cutlist.dxf"
        doc = ezdxf.new()
        msp = doc.modelspace()
        # Two boxed cutlist frames so _discover_boxed_cutlist_tubes extracts both
        msp.add_lwpolyline([(0, 0), (1000, 0), (1000, 300), (0, 300)], close=True)
        msp.add_text("方管 50×50×3", dxfattribs={"insert": (50, 200), "height": 10})
        msp.add_text("1：530mm X 2 支", dxfattribs={"insert": (50, 120), "height": 10})
        msp.add_lwpolyline([(0, 400), (1000, 400), (1000, 700), (0, 700)], close=True)
        msp.add_text("方管 40×40×2", dxfattribs={"insert": (50, 600), "height": 10})
        msp.add_text("2：820mm X 6 支", dxfattribs={"insert": (50, 520), "height": 10})
        doc.saveas(dxf)

        items = discover_all_cad_tube_parametric_specs(dxf)
        self.assertEqual(len(items), 2)
        self.assertEqual([it["spec"]["length_mm"] for it in items], [820.0, 530.0])
        self.assertEqual([it["quantity"] for it in items], [6, 2])

        queued = []
        sw = self.root / "SLDWORKS.exe"
        sw.write_text("exe", encoding="utf-8")
        win = TubeVariantWindow(self._tk(), lambda j: queued.append(j) or True, sw_exe=str(sw))
        self.addCleanup(lambda: None if win.closed else win.close())
        win.parent_path.set(str(self.root))
        win.values["outer_width_mm"].set("50")
        win.values["outer_height_mm"].set("50")
        win.values["wall_thickness_mm"].set("3")
        win.values["length_mm"].set("600")
        win.eh_shape.set("slot")
        win.eh_anchor.set("center_ratio")
        win.eh_val.set("0.5")
        win.eh_dia.set("10")
        win.eh_slot_len.set("26")
        win.add_extra_hole()
        win.quantity.set("5")
        win.preview()
        self.assertIsNotNone(win.request)
        self.assertEqual(win.request["quantity"], 5)
        self.assertEqual(len(win.request["spec"]["extra_holes"]), 1)

        win.enqueue_batch_items(dxf, items)
        self.assertEqual(len(queued), 2)
        self.assertEqual(queued[0]["tube_request"]["quantity"], 6)
        self.assertEqual(queued[1]["tube_request"]["quantity"], 2)
        self.assertNotEqual(queued[0]["output"], queued[1]["output"])


if __name__ == "__main__":
    unittest.main()
