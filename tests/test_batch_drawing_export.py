# -*- coding: utf-8 -*-
"""Offline unit tests for batch drawing validation, BOM table parsing/CSV escaping, PDF reopen checks, and BOM-aware auto-layout."""

from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from a01_next.drawing_export import drawing_export_skeleton
from a01_parametric.solver import solve_spec
from batch_drawing_export import (
    inspect_pdf_reopen,
    parse_bom_quantities,
    validate_batch_drawing_items,
    write_bom_csv,
)
from ql5050px.auto_layout import LayoutDoesNotFit, first_angle_layout, rectangles_overlap


class BatchDrawingExportOfflineTests(unittest.TestCase):
    def test_bom_parsing_and_csv_formula_escaping(self):
        cells = [
            ["项目号", "零件号", "说明", "数量"],
            ["1", "机架纵梁_方管50x50x3", "", "2"],
            ["2", "动力滚筒_L800", "=SUM(1,2)", "3"],
        ]
        parsed = parse_bom_quantities(cells)
        self.assertEqual(parsed["by_part"]["机架纵梁_方管50x50x3"], 2)
        self.assertEqual(parsed["by_part"]["动力滚筒_L800"], 3)

        with tempfile.TemporaryDirectory() as tmp:
            csv_path = write_bom_csv(cells, Path(tmp) / "bom.csv")
            content = csv_path.read_text(encoding="utf-8-sig")
            self.assertIn("'=SUM(1,2)", content)

    def test_generated_drawing_with_missing_dimensions_stays_in_review(self):
        from batch_drawing_export import drawing_review_issues
        request = {'auto_overall_dimensions': True, 'auto_balloons': True,
                   'populate_bom_descriptions_from_models': True}
        result = {'overall_dimensions': {'inserted_ids': ['overall_depth']},
                  'bom_balloon_sync': {'in_sync': True}}
        self.assertEqual(drawing_review_issues(request, result, {'missing_descriptions': [{}]}),
                         ['overall_dimensions_incomplete', 'source_bom_descriptions_missing'])

    def test_delivery_binding_checks_configuration_and_artifact_hashes(self):
        import hashlib
        from batch_drawing_export import bind_batch_outputs

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            folder = root / 'a'
            folder.mkdir()
            source = root / 'assembly.SLDASM'
            proof = {'id': 'a', 'status': 'passed', 'model_path': str(source),
                     'resolved_configuration': 'Default', 'requested_configuration': 'Default',
                     'model_kind': 'assembly', 'bom': {'configuration': 'Different'}}
            for name in ('slddrw', 'pdf', 'bom_csv'):
                path = folder / name
                path.write_bytes(b'artifact')
                if name == 'bom_csv':
                    proof['bom'][name] = str(path)
                else:
                    proof[name] = str(path)
                    proof[name + '_sha256'] = hashlib.sha256(b'artifact').hexdigest()
            bindings = bind_batch_outputs([proof], root, {str(source): 'digest'})
            self.assertEqual(bindings[0]['issues'], ['bom_configuration_mismatch'])
            proof['bom']['configuration'] = 'Default'
            (folder / 'pdf').write_bytes(b'changed')
            bindings = bind_batch_outputs([proof], root, {str(source): 'digest'})
            self.assertEqual(bindings[0]['issues'], ['artifact_unverified:pdf'])

    def test_validate_batch_items_rejects_duplicates_and_bad_scales(self):
        valid = validate_batch_drawing_items(
            [
                {"id": "part_tube", "model_path": "tube.SLDPRT", "sheet": "A3", "denominator": 5},
                {"id": "asm_main", "model_path": "main.SLDASM", "sheet": "A2", "denominator": 10, "configuration": "默认"},
            ]
        )
        self.assertEqual(len(valid), 2)
        with self.assertRaises(ValueError):
            validate_batch_drawing_items(
                [
                    {"id": "dup", "model_path": "a.SLDPRT", "sheet": "A3", "denominator": 5},
                    {"id": "dup", "model_path": "b.SLDPRT", "sheet": "A3", "denominator": 5},
                ]
            )
        with self.assertRaises(ValueError):
            validate_batch_drawing_items([{"id": "bad", "model_path": "a.SLDPRT", "sheet": "A4", "denominator": 5}])

    def test_pdf_reopen_verifies_sheet_size_mm_and_renders_png(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf_file = Path(tmp) / "a3_sample.pdf"
            pt_w = 420.0 * 72.0 / 25.4
            pt_h = 297.0 * 72.0 / 25.4
            writer = PdfWriter()
            page = writer.add_blank_page(width=pt_w, height=pt_h)
            stream = DecodedStreamObject()
            stream.set_data(b"10 10 m 200 100 l S")
            page[NameObject("/Contents")] = writer._add_object(stream)
            writer.write(str(pdf_file))

            png_file = Path(tmp) / "preview.png"
            info = inspect_pdf_reopen(pdf_file, expected_sheet_mm=(420.0, 297.0), render_png_path=png_file)
            self.assertTrue(info["reopen_verified"])
            self.assertEqual(info["pages"], 1)
            self.assertIn(info.get("text_backend"), ("pdfplumber", "pypdf_fallback"))
            if importlib.util.find_spec("pypdfium2") is not None:
                self.assertTrue(png_file.is_file() and png_file.stat().st_size > 0)
            else:
                self.assertIsNone(info["rendered_png"])

            with self.assertRaisesRegex(ValueError, "不一致"):
                inspect_pdf_reopen(pdf_file, expected_sheet_mm=(594.0, 420.0))

    def test_auto_layout_avoids_bom_reserved_rectangle_or_raises_layout_does_not_fit(self):
        sizes = {"front": [110.0, 25.0], "top": [110.0, 90.0], "right": [90.0, 25.0]}
        bom_rect = [230.0, 210.0, 410.0, 267.0]
        centers = first_angle_layout(420.0, 297.0, sizes, centered=True, extra_reserved=[bom_rect])
        for name, (w, h) in sizes.items():
            cx, cy = centers[name]
            box = [cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2]
            self.assertFalse(rectangles_overlap(box, bom_rect))

        huge_sizes = {"front": [240.0, 140.0], "top": [240.0, 140.0], "right": [140.0, 140.0]}
        with self.assertRaises(LayoutDoesNotFit):
            first_angle_layout(420.0, 297.0, huge_sizes, centered=True, extra_reserved=[bom_rect])

    def test_drawing_export_skeleton_keeps_offline_contract(self):
        plan = solve_spec()
        res = drawing_export_skeleton(plan)
        self.assertEqual(res["status"], "scaffold")
        self.assertFalse(res["slddrw_written"])
        with self.assertRaises(ValueError):
            drawing_export_skeleton(plan, batch_items=[{"id": "x", "model_path": "x.SLDPRT", "sheet": "A3", "denominator": 10}])


if __name__ == "__main__":
    unittest.main()
