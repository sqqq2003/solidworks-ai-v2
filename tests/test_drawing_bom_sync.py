# -*- coding: utf-8 -*-
"""图纸/BOM 同步检查器（F5）单元测试。"""

from __future__ import annotations

import sys
from pathlib import Path

# 确保 src 目录在 sys.path 中
_PROJECT_ROOT = Path(__file__).resolve().parents[1]
_SRC = _PROJECT_ROOT / 'src'
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import pytest
from drawing_bom_sync import (
    compare_model_vs_drawing,
    check_bom_vs_assembly,
    find_missing_drawings,
    full_sync_check,
    format_sync_report,
)


# ---------------------------------------------------------------------------
# 辅助工厂
# ---------------------------------------------------------------------------

def _model(part_id='P001', part_number='QL-BEAM-001', dims=None, material='碳钢 Q235',
           modified_at='2026-11-10T10:00:00+08:00'):
    return {
        'part_id': part_id,
        'part_number': part_number,
        'dimensions_mm': dims or {'length': 700, 'width': 200, 'height': 50},
        'material': material,
        'configuration': 'default',
        'modified_at': modified_at,
    }


def _drawing(part_id='P001', part_number='QL-BEAM-001', dims=None, material='碳钢 Q235',
             modified_date='2026-11-19', pn_in_title=None):
    return {
        'part_id': part_id,
        'part_number': part_number,
        'annotated_dimensions_mm': dims or {'length': 700, 'width': 200, 'height': 50},
        'title_block': {
            'material': material,
            'part_number': pn_in_title or part_number,
            'modified_date': modified_date,
            'scale': '1:2',
        },
        'drawing_path': 'C:/drawings/QL-BEAM-001.SLDDRW',
    }


# ===========================================================================
# 1. test_dimensions_in_sync
# ===========================================================================
def test_dimensions_in_sync():
    result = compare_model_vs_drawing(_model(), _drawing())
    assert result['in_sync'] is True
    assert result['status'] == 'in_sync'
    assert result['dimension_mismatches'] == []


# ===========================================================================
# 2. test_dimension_mismatch_detected
# ===========================================================================
def test_dimension_mismatch_detected():
    result = compare_model_vs_drawing(
        _model(dims={'length': 700, 'width': 200, 'height': 50}),
        _drawing(dims={'length': 600, 'width': 200, 'height': 50}),
    )
    assert result['in_sync'] is False
    assert result['status'] == 'mismatch'
    mismatches = result['dimension_mismatches']
    assert len(mismatches) == 1
    assert mismatches[0]['name'] == 'length'
    assert mismatches[0]['model_mm'] == 700
    assert mismatches[0]['drawing_mm'] == 600
    assert mismatches[0]['delta_mm'] == 100


# ===========================================================================
# 3. test_dimension_tolerance
# ===========================================================================
def test_dimension_tolerance():
    """差值在 rel_tol=1e-4 内应视为同步。"""
    result = compare_model_vs_drawing(
        _model(dims={'length': 700.0}, modified_at=None),
        _drawing(dims={'length': 700.05}, modified_date=None),
    )
    assert result['in_sync'] is True
    assert result['dimension_mismatches'] == []


# ===========================================================================
# 4. test_material_match
# ===========================================================================
def test_material_match():
    result = compare_model_vs_drawing(
        _model(material='碳钢 Q235'),
        _drawing(material='碳钢 Q235'),
    )
    assert result['material_match'] is True


# ===========================================================================
# 5. test_title_block_stale_date
# ===========================================================================
def test_title_block_stale_date():
    result = compare_model_vs_drawing(
        _model(modified_at='2026-11-19T10:00:00'),
        _drawing(modified_date='2026-11-10'),
    )
    assert result['in_sync'] is False
    assert any('早于' in issue for issue in result['title_block_issues'])


# ===========================================================================
# 6. test_bom_quantity_mismatch
# ===========================================================================
def test_bom_quantity_mismatch():
    bom = [{'part_number': 'QL-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235'}]
    asm = [{'part_number': 'QL-001', 'description': '横梁', 'quantity': 3, 'material': 'Q235', 'module': 'frame'}]
    result = check_bom_vs_assembly(bom, asm)
    assert result['status'] == 'mismatch'
    assert len(result['quantity_mismatches']) == 1
    qm = result['quantity_mismatches'][0]
    assert qm['bom_qty'] == 2
    assert qm['assembly_qty'] == 3
    assert qm['delta'] == 1


# ===========================================================================
# 7. test_bom_missing_part
# ===========================================================================
def test_bom_missing_part():
    bom = [{'part_number': 'QL-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235'}]
    asm = [
        {'part_number': 'QL-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235', 'module': 'frame'},
        {'part_number': 'QL-002', 'description': '立柱', 'quantity': 4, 'material': 'Q235', 'module': 'frame'},
    ]
    result = check_bom_vs_assembly(bom, asm)
    assert result['status'] == 'mismatch'
    assert len(result['missing_from_bom']) == 1
    assert result['missing_from_bom'][0]['part_number'] == 'QL-002'
    assert '装配体已有但BOM未列' in result['missing_from_bom'][0]['reason']


# ===========================================================================
# 8. test_bom_extra_part
# ===========================================================================
def test_bom_extra_part():
    bom = [
        {'part_number': 'QL-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235'},
        {'part_number': 'QL-999', 'description': '旧件', 'quantity': 1, 'material': 'Q235'},
    ]
    asm = [
        {'part_number': 'QL-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235', 'module': 'frame'},
    ]
    result = check_bom_vs_assembly(bom, asm)
    assert result['status'] == 'mismatch'
    assert len(result['extra_in_bom']) == 1
    assert result['extra_in_bom'][0]['part_number'] == 'QL-999'
    assert 'BOM有但装配体无此零件' in result['extra_in_bom'][0]['reason']


# ===========================================================================
# 9. test_missing_drawing
# ===========================================================================
def test_missing_drawing():
    asm = [{'part_number': 'QL-001', 'type': 'part', 'module': 'frame'}]
    drws: list = []
    result = find_missing_drawings(asm, drws)
    assert result['status'] == 'incomplete'
    assert len(result['missing']) == 1
    assert result['missing'][0]['part_number'] == 'QL-001'
    assert result['coverage_pct'] == 0.0


# ===========================================================================
# 10. test_purchased_no_drawing_ok
# ===========================================================================
def test_purchased_no_drawing_ok():
    """外购件无图纸不报错。"""
    asm = [
        {'part_number': 'BRG-6205', 'type': 'purchased', 'module': 'bearing'},
    ]
    drws: list = []
    result = find_missing_drawings(asm, drws)
    assert result['status'] == 'complete'
    assert result['missing'] == []
    assert result['coverage_pct'] == 100.0


# ===========================================================================
# 11. test_full_sync_all_ok
# ===========================================================================
def test_full_sync_all_ok():
    models = [_model()]
    drawings = [_drawing(modified_date='2026-11-19')]
    bom = [{'part_number': 'QL-BEAM-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235'}]
    asm = [{'part_number': 'QL-BEAM-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235', 'module': 'frame'}]
    drws = [{'part_number': 'QL-BEAM-001', 'drawing_path': 'beam.SLDDRW', 'modified_at': '2026-11-19'}]
    result = full_sync_check(models, drawings, bom, asm, drws)
    assert result['status'] == 'synced'
    assert result['production_approved'] is False
    assert result['cad_executed'] is False
    assert result['schema_version'] == 1
    assert result['summary']['dimension_mismatch'] == 0
    assert result['summary']['bom_mismatch'] == 0
    assert result['summary']['missing_drawing'] == 0


# ===========================================================================
# 12. test_full_sync_mixed_issues
# ===========================================================================
def test_full_sync_mixed_issues():
    models = [
        _model(part_id='A', part_number='QL-001', dims={'length': 700}, modified_at=None),
        _model(part_id='B', part_number='QL-002', dims={'length': 500}, modified_at=None),
    ]
    drawings = [
        _drawing(part_id='A', part_number='QL-001', dims={'length': 700}, modified_date=None),
        _drawing(part_id='B', part_number='QL-002', dims={'length': 400}, modified_date=None),  # mismatch
    ]
    bom = [
        {'part_number': 'QL-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235'},
        # QL-002 missing from BOM
    ]
    asm = [
        {'part_number': 'QL-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235', 'module': 'frame'},
        {'part_number': 'QL-002', 'description': '立柱', 'quantity': 4, 'material': 'Q235', 'module': 'frame'},
    ]
    drws = [
        {'part_number': 'QL-001', 'drawing_path': 'a.SLDDRW', 'modified_at': '2026-11-19'},
        # QL-002 missing drawing
    ]
    result = full_sync_check(models, drawings, bom, asm, drws)
    assert result['status'] == 'out_of_sync'
    assert result['summary']['dimension_mismatch'] == 1
    assert result['summary']['bom_mismatch'] >= 1
    assert result['summary']['missing_drawing'] == 1
    assert result['production_approved'] is False


# ===========================================================================
# 13. test_format_report_chinese
# ===========================================================================
def test_format_report_chinese():
    result = full_sync_check(
        [_model()],
        [_drawing(dims={'length': 600})],
        [{'part_number': 'QL-BEAM-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235'}],
        [{'part_number': 'QL-BEAM-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235', 'module': 'frame'}],
        [{'part_number': 'QL-BEAM-001', 'drawing_path': 'x.SLDDRW', 'modified_at': '2026-11-19'}],
    )
    report = format_sync_report(result)
    assert '图纸/BOM 同步检查报告' in report
    assert '尺寸同步' in report
    assert 'BOM 同步' in report
    assert '图纸覆盖率' in report
    assert '生产批准' in report
    assert '否' in report  # production_approved = False


# ===========================================================================
# 14. test_description_mismatch_reported
# ===========================================================================
def test_description_mismatch_reported():
    bom = [{'part_number': 'QL-001', 'description': '横梁 A', 'quantity': 2, 'material': 'Q235'}]
    asm = [{'part_number': 'QL-001', 'description': '横梁 B', 'quantity': 2, 'material': 'Q235', 'module': 'frame'}]
    result = check_bom_vs_assembly(bom, asm)
    assert len(result['description_mismatches']) == 1
    assert result['description_mismatches'][0]['bom_desc'] == '横梁 A'
    assert result['description_mismatches'][0]['assembly_desc'] == '横梁 B'


# ===========================================================================
# 15. test_part_number_case_insensitive
# ===========================================================================
def test_part_number_case_insensitive():
    bom = [{'part_number': 'ql-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235'}]
    asm = [{'part_number': 'QL-001', 'description': '横梁', 'quantity': 2, 'material': 'Q235', 'module': 'frame'}]
    result = check_bom_vs_assembly(bom, asm)
    assert result['status'] == 'in_sync'
    assert result['missing_from_bom'] == []
    assert result['extra_in_bom'] == []


# ===========================================================================
# 16. test_material_fuzzy_match
# ===========================================================================
def test_material_fuzzy_match():
    """材料名称去空格和常见后缀后核心牌号匹配应通过 material_match。"""
    result = compare_model_vs_drawing(
        _model(material='碳钢 Q235板'),
        _drawing(material='碳钢Q235'),
    )
    assert result['material_match'] is True
