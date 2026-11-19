# -*- coding: utf-8 -*-
"""workshop_delivery 与 workshop_manifest 离线打包测试（含 provenance 变量遮蔽回归）。"""
from __future__ import annotations

import json
import sys
import tempfile
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parent.parent
_SRC = str(_ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from cad_checkpoint import digest_file
from workshop_delivery import build_workshop_package
from workshop_manifest import collect_workshop_manifest


def test_build_workshop_package_with_provenance_and_configurations():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        src_root = base / "source"
        src_root.mkdir()
        (src_root / "cfg_a").mkdir()
        (src_root / "cfg_b").mkdir()

        receipt = src_root / "receipt.json"
        receipt.write_text('{"ok": true}', encoding="utf-8")

        pdf_a = src_root / "cfg_a" / "ASM.pdf"
        pdf_a.write_bytes(b"%PDF-1.4 A")
        pdf_b = src_root / "cfg_b" / "ASM.pdf"
        pdf_b.write_bytes(b"%PDF-1.4 B")
        bom_a = src_root / "cfg_a" / "ASM-BOM.csv"
        bom_a.write_text("项目号,零件号,说明,数量\n1,纵梁,方管,2\n", encoding="utf-8")

        manifest = {
            "schema_version": 1,
            "order": "ORD-2026-01",
            "revision": "V1",
            "provenance": [{"path": "receipt.json", "sha256": digest_file(receipt)}],
            "items": [
                {
                    "category": "assembly",
                    "role": "drawing",
                    "part_id": "ASM",
                    "path": "cfg_a/ASM.pdf",
                    "sha256": digest_file(pdf_a),
                    "configuration": "默认",
                    "model_identity": "c:/models/asm.sldasm",
                },
                {
                    "category": "assembly",
                    "role": "drawing",
                    "part_id": "ASM",
                    "path": "cfg_b/ASM.pdf",
                    "sha256": digest_file(pdf_b),
                    "configuration": "带抑制",
                    "model_identity": "c:/models/asm.sldasm",
                },
                {
                    "category": "assembly",
                    "role": "bom",
                    "part_id": "ASM",
                    "path": "cfg_a/ASM-BOM.csv",
                    "sha256": digest_file(bom_a),
                    "configuration": "默认",
                    "model_identity": "c:/models/asm.sldasm",
                },
            ],
        }
        dest = base / "delivered"
        report = build_workshop_package(manifest, src_root, dest)
        assert report["production_approved"] is False
        assert report["status"] == "review_required"
        assert report["counts"]["files"] == 3
        assert (dest / "车间交付清单.json").is_file()
        assert (dest / "车间交付说明.txt").is_file()
        # 验证不同配置被隔离进独立哈希目录，未发生重名覆盖
        pkg_paths = [row["package_path"] for row in report["items"]]
        assert len(set(pkg_paths)) == 3
        for rel in pkg_paths:
            assert (dest / rel).is_file()


def test_build_workshop_package_detects_tampered_file_and_provenance():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        src_root = base / "source"
        src_root.mkdir()
        receipt = src_root / "receipt.json"
        receipt.write_text('{"ok": true}', encoding="utf-8")
        dxf = src_root / "plate.dxf"
        dxf.write_bytes(b"DXF-v1")

        # 1. 来源回执变化拒绝打包
        manifest_bad_prov = {
            "schema_version": 1,
            "order": "ORD-1",
            "revision": "R1",
            "provenance": [{"path": "receipt.json", "sha256": "0" * 64}],
            "items": [{"category": "sheet", "role": "cutting", "part_id": "P1", "path": "plate.dxf", "sha256": digest_file(dxf)}],
        }
        with pytest.raises(ValueError, match="来源回执已变化"):
            build_workshop_package(manifest_bad_prov, src_root, base / "out1")

        # 2. 交付文件内容变化拒绝打包
        manifest_bad_file = {
            "schema_version": 1,
            "order": "ORD-1",
            "revision": "R1",
            "provenance": [{"path": "receipt.json", "sha256": digest_file(receipt)}],
            "items": [{"category": "sheet", "role": "cutting", "part_id": "P1", "path": "plate.dxf", "sha256": "1" * 64}],
        }
        with pytest.raises(ValueError, match="交付文件已变化"):
            build_workshop_package(manifest_bad_file, src_root, base / "out2")


def test_build_workshop_package_keeps_missing_fields_and_missing_cutting_visible():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        src_root = base / "source"
        src_root.mkdir()
        bend_ref = src_root / "折弯参考.DXF"
        bend_ref.write_bytes(b"BEND-REF")
        cut_dxf = src_root / "下料.DXF"
        cut_dxf.write_bytes(b"CUT-DXF")
        manifest = {
            "schema_version": 1,
            "order": "ORD-2",
            "revision": "R1",
            "items": [
                {
                    "category": "sheet",
                    "role": "bend_reference",
                    "part_id": "P01",
                    "path": "折弯参考.DXF",
                    "sha256": digest_file(bend_ref),
                },
                {
                    "category": "sheet",
                    "role": "cutting",
                    "part_id": "P02",
                    "path": "下料.DXF",
                    "sha256": digest_file(cut_dxf),
                },
            ],
        }
        dest = base / "out"
        report = build_workshop_package(manifest, src_root, dest)
        missing_keys = {(i.get("part_id"), i.get("missing")) for i in report["issues"]}
        assert ("P01", "cutting") in missing_keys
        for req_field in ("drawing_number", "material", "tolerance"):
            assert ("P02", req_field) in missing_keys


def test_build_workshop_package_rejects_path_escape_and_existing_destination():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        src_root = base / "source"
        src_root.mkdir()
        outside = base / "outside.dxf"
        outside.write_bytes(b"OUTSIDE")
        dxf = src_root / "ok.dxf"
        dxf.write_bytes(b"OK")

        escaped_manifest = {
            "schema_version": 1,
            "order": "ORD-3",
            "revision": "R1",
            "items": [{"category": "sheet", "role": "cutting", "part_id": "P1", "path": "../outside.dxf", "sha256": digest_file(outside)}],
        }
        with pytest.raises(ValueError, match="来源目录内"):
            build_workshop_package(escaped_manifest, src_root, base / "dest1")

        existing = base / "dest_exists"
        existing.mkdir()
        ok_manifest = {
            "schema_version": 1,
            "order": "ORD-3",
            "revision": "R1",
            "items": [{"category": "sheet", "role": "cutting", "part_id": "P1", "path": "ok.dxf", "sha256": digest_file(dxf)}],
        }
        with pytest.raises(ValueError, match="新的交付目录"):
            build_workshop_package(ok_manifest, src_root, existing)


def test_collect_manifest_to_build_workshop_package_roundtrip():
    with tempfile.TemporaryDirectory() as tmp:
        base = Path(tmp)
        src_root = base / "order_work"
        sheet_dir = src_root / "sheet_01"
        drw_dir = src_root / "drw_01"
        sheet_dir.mkdir(parents=True)
        drw_dir.mkdir(parents=True)

        cutting = sheet_dir / "下料.DXF"
        cutting.write_bytes(b"CUT-DXF")
        notes = sheet_dir / "尺寸与工艺说明.txt"
        notes.write_text("板厚 2mm", encoding="utf-8")
        sheet_manifest = sheet_dir / "manifest.json"
        sheet_manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "order": "650H",
                    "revision": "A",
                    "status": "exported_pending_engineering_review",
                    "model_path": str(sheet_dir / "P01.SLDPRT"),
                    "model_sha256": "a" * 64,
                    "bend_count": 0,
                    "artifacts": {
                        "下料.DXF": digest_file(cutting),
                        "尺寸与工艺说明.txt": digest_file(notes),
                    },
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        slddrw = drw_dir / "ASM.SLDDRW"
        slddrw.write_bytes(b"SLDDRW")
        pdf = drw_dir / "ASM.pdf"
        pdf.write_bytes(b"%PDF")
        bom_csv = drw_dir / "ASM-BOM.csv"
        bom_csv.write_text("项目号,零件号,说明,数量\n1,P01,侧板,2\n", encoding="utf-8")
        batch_manifest = src_root / "batch_drawing_manifest.json"
        batch_manifest.write_text(
            json.dumps(
                {
                    "schema_version": 1,
                    "order": "650H",
                    "revision": "A",
                    "items": [{"id": "ASM", "status": "passed"}],
                    "output_bindings": [
                        {
                            "id": "ASM",
                            "source": str(drw_dir / "ASM.SLDASM"),
                            "source_sha256": "b" * 64,
                            "configuration": "默认",
                            "status": "bound_for_review",
                            "issues": [],
                            "artifacts": {
                                "slddrw": {"path": str(slddrw), "sha256": digest_file(slddrw)},
                                "pdf": {"path": str(pdf), "sha256": digest_file(pdf)},
                                "bom_csv": {"path": str(bom_csv), "sha256": digest_file(bom_csv)},
                            },
                        }
                    ],
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )

        collected = collect_workshop_manifest(
            src_root,
            order="650H",
            revision="A",
            reports=[str(sheet_manifest), str(batch_manifest)],
        )
        assert collected["provenance"]
        dest = base / "workshop_pkg"
        delivered = build_workshop_package(collected, src_root, dest)
        assert delivered["production_approved"] is False
        assert delivered["counts"]["files"] == 5
        assert (dest / "车间交付清单.json").is_file()
