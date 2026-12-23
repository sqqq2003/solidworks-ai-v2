# -*- coding: utf-8 -*-
"""交付版次差异引擎（Revision Diff）：BOM、钣金展开、焊件切割与五张套图改动对照及变更单生成。"""

from __future__ import annotations

import json
import math
from pathlib import Path
import re
from typing import Any


def _norm_key(text: str) -> str:
    stem = re.sub(r'\.(sldprt|sldasm|dxf)$', '', str(text or ''), flags=re.I)
    return re.sub(r'[\s\-_()（）]+', '', stem).lower()


def _read_json_obj(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError(f'清单格式不是 JSON 对象：{path}')
    return data


def _load_bundle(source: str | Path | dict[str, Any]) -> dict[str, Any]:
    """Load unified snapshot of (full_manifest, laser_manifest, five_manifest, source_label)."""
    if isinstance(source, dict):
        kind = str(source.get('kind') or '')
        if kind == 'assembly_laser_export' or 'sheet_parts' in source:
            return {
                'source': 'dict:laser_export',
                'order': str(source.get('order') or ''),
                'revision': str(source.get('revision') or ''),
                'full': None,
                'laser': source,
                'five': None,
            }
        if kind == 'company_five_sheets' or 'sheets' in source:
            return {
                'source': 'dict:five_sheets',
                'order': str(source.get('order') or ''),
                'revision': str(source.get('revision') or ''),
                'full': None,
                'laser': None,
                'five': source,
            }
        return {
            'source': f'dict:{kind or "unknown"}',
            'order': str(source.get('order') or ''),
            'revision': str(source.get('revision') or ''),
            'full': source,
            'laser': None,
            'five': None,
        }

    p = Path(source).expanduser().resolve(strict=True)
    full: dict[str, Any] | None = None
    laser: dict[str, Any] | None = None
    five: dict[str, Any] | None = None

    if p.is_file():
        data = _read_json_obj(p)
        kind = str(data.get('kind') or '')
        if kind == 'assembly_laser_export' or p.name == 'laser_export_manifest.json':
            laser = data
        elif kind == 'company_five_sheets' or p.name == 'five_sheets_manifest.json':
            five = data
        else:
            full = data
            st = full.get('stages') or {}
            lm_raw = (st.get('laser_export') or {}).get('manifest_path')
            fm_raw = (st.get('five_sheets') or {}).get('manifest_path')
            if lm_raw and Path(str(lm_raw)).is_file():
                laser = _read_json_obj(Path(str(lm_raw)))
            if fm_raw and Path(str(fm_raw)).is_file():
                five = _read_json_obj(Path(str(fm_raw)))
        return {
            'source': str(p),
            'order': str(data.get('order') or ''),
            'revision': str(data.get('revision') or ''),
            'full': full,
            'laser': laser,
            'five': five,
        }

    # Directory resolution
    full_p = p / 'full_delivery_manifest.json'
    if full_p.is_file():
        full = _read_json_obj(full_p)
    for cand in (p / '01_整机激光下料' / 'laser_export_manifest.json', p / 'laser_export_manifest.json'):
        if cand.is_file():
            laser = _read_json_obj(cand)
            break
    for cand in (p / '02_公司五张套图' / 'five_sheets_manifest.json', p / 'five_sheets_manifest.json'):
        if cand.is_file():
            five = _read_json_obj(cand)
            break

    if full is None and laser is None and five is None:
        raise FileNotFoundError(f'目录下未找到 full_delivery / laser_export / five_sheets 清单：{p}')

    meta = full or five or laser or {}
    return {
        'source': str(p),
        'order': str(meta.get('order') or (laser or {}).get('order') or ''),
        'revision': str(meta.get('revision') or (laser or {}).get('revision') or ''),
        'full': full,
        'laser': laser,
        'five': five,
    }


def _extract_bom_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    five = bundle.get('five')
    laser = bundle.get('laser')
    if five and isinstance(five.get('bom'), list) and five['bom']:
        for raw in five['bom']:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get('name') or '').strip()
            if not name:
                continue
            key = _norm_key(name)
            out[key] = {
                'name': name,
                'spec': str(raw.get('spec') or '').replace('%%C', 'Ø').strip(),
                'qty': int(raw.get('qty') or 1),
                'remark': str(raw.get('remark') or '').strip(),
                'material': '',
                'mass_kg': None,
            }
    if laser:
        for group_k in ('sheet_parts', 'non_sheet_parts'):
            for raw in laser.get(group_k) or ():
                if not isinstance(raw, dict):
                    continue
                name = str(raw.get('name') or '').strip()
                if not name:
                    continue
                key = _norm_key(name)
                if key in out:
                    if raw.get('material') and not out[key]['material']:
                        out[key]['material'] = str(raw['material'])
                    if raw.get('mass_kg') is not None:
                        out[key]['mass_kg'] = float(raw['mass_kg'])
                elif not five:
                    out[key] = {
                        'name': name,
                        'spec': (
                            f"{raw.get('thickness_mm')}T {raw.get('flat_length_mm')}x{raw.get('flat_width_mm')}"
                            if group_k == 'sheet_parts'
                            else str(raw.get('bounds_sorted_mm') or raw.get('category') or '')
                        ),
                        'qty': int(raw.get('unit_qty') or 1),
                        'remark': '加工件' if group_k == 'sheet_parts' or raw.get('category') != 'purchased' else '外购件',
                        'material': str(raw.get('material') or ''),
                        'mass_kg': float(raw['mass_kg']) if raw.get('mass_kg') is not None else None,
                    }
    return out


def _extract_sheet_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    laser = bundle.get('laser')
    if not isinstance(laser, dict):
        return out
    for raw in laser.get('sheet_parts') or ():
        if not isinstance(raw, dict):
            continue
        name = str(raw.get('name') or '').strip()
        body = str(raw.get('body_name') or '').strip()
        key = _norm_key(f'{name}__{body}' if body else name)
        be = raw.get('bend_evaluation') if isinstance(raw.get('bend_evaluation'), dict) else {}
        angles = raw.get('bend_angles_deg') or be.get('angles_deg') or []
        out[key] = {
            'name': name,
            'body_name': body,
            'thickness_mm': float(raw['thickness_mm']) if raw.get('thickness_mm') is not None else None,
            'flat_length_mm': float(raw['flat_length_mm']) if raw.get('flat_length_mm') is not None else None,
            'flat_width_mm': float(raw['flat_width_mm']) if raw.get('flat_width_mm') is not None else None,
            'bend_count': int(raw.get('bend_count') or 0),
            'bend_angles_deg': [round(float(a), 2) for a in angles],
            'unit_qty': int(raw.get('unit_qty') or 1),
            'dxf_sha256': str(raw.get('dxf_sha256') or ''),
            'dxf_relpath': str(raw.get('dxf_relpath') or ''),
        }
    return out


def _extract_weldment_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    laser = bundle.get('laser')
    if not isinstance(laser, dict):
        return out
    for raw in laser.get('weldment_cut_list') or ():
        if not isinstance(raw, dict):
            continue
        item_name = str(raw.get('item_name') or '').strip()
        prof = str(raw.get('profile_spec') or '').strip()
        parent = str(raw.get('parent_part') or '').strip()
        key = _norm_key(f'{parent}_{item_name}_{prof}')
        out[key] = {
            'parent_part': parent,
            'item_name': item_name,
            'profile_spec': prof,
            'length_mm': float(raw.get('length_mm') or 0.0),
            'angle1_deg': float(raw.get('angle1_deg', 90.0)),
            'angle2_deg': float(raw.get('angle2_deg', 90.0)),
            'unit_qty': int(raw.get('unit_qty') or 1),
        }
    return out


def _extract_five_sheets_map(bundle: dict[str, Any]) -> dict[str, dict[str, Any]]:
    five = bundle.get('five')
    if not isinstance(five, dict):
        return {}
    out: dict[str, dict[str, Any]] = {}
    for row in five.get('sheets') or ():
        if not isinstance(row, dict):
            continue
        name = str(row.get('name') or '').strip()
        if name:
            out[name] = {
                'name': name,
                'sha256': str(row.get('sha256') or ''),
                'path': str(row.get('path') or ''),
            }
    return out


def compare_delivery_revisions(
    old_source: str | Path | dict[str, Any],
    new_source: str | Path | dict[str, Any],
    *,
    size_tol_mm: float = 0.05,
    weight_tol_kg: float = 0.01,
    write_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Compare two delivery snapshots and emit a deterministic engineering revision diff."""
    old_b = _load_bundle(old_source)
    new_b = _load_bundle(new_source)

    # 1) BOM changes
    old_bom = _extract_bom_map(old_b)
    new_bom = _extract_bom_map(new_b)
    bom_changes: list[dict[str, Any]] = []
    for k in sorted(old_bom.keys() | new_bom.keys()):
        o = old_bom.get(k)
        n = new_bom.get(k)
        if o is None and n is not None:
            bom_changes.append({'change_type': 'added', 'name': n['name'], 'new': n})
            continue
        if n is None and o is not None:
            bom_changes.append({'change_type': 'removed', 'name': o['name'], 'old': o})
            continue
        assert o is not None and n is not None
        diffs: dict[str, Any] = {}
        if o['qty'] != n['qty']:
            diffs['qty'] = {'old': o['qty'], 'new': n['qty'], 'delta': n['qty'] - o['qty']}
        if o['spec'] != n['spec']:
            diffs['spec'] = {'old': o['spec'], 'new': n['spec']}
        if o['material'] and n['material'] and o['material'] != n['material']:
            diffs['material'] = {'old': o['material'], 'new': n['material']}
        if o['remark'] != n['remark']:
            diffs['remark'] = {'old': o['remark'], 'new': n['remark']}
        if o['mass_kg'] is not None and n['mass_kg'] is not None:
            if abs(n['mass_kg'] - o['mass_kg']) > float(weight_tol_kg):
                diffs['mass_kg'] = {
                    'old': o['mass_kg'],
                    'new': n['mass_kg'],
                    'delta_kg': round(n['mass_kg'] - o['mass_kg'], 4),
                }
        if diffs:
            ctype = 'qty_changed' if list(diffs.keys()) == ['qty'] else 'modified'
            bom_changes.append({'change_type': ctype, 'name': n['name'], 'fields': diffs})

    # 2) Sheet-metal flat & DXF changes
    old_sheets = _extract_sheet_map(old_b)
    new_sheets = _extract_sheet_map(new_b)
    sheet_changes: list[dict[str, Any]] = []
    for k in sorted(old_sheets.keys() | new_sheets.keys()):
        o = old_sheets.get(k)
        n = new_sheets.get(k)
        if o is None and n is not None:
            sheet_changes.append({'change_type': 'added', 'name': n['name'], 'new': n})
            continue
        if n is None and o is not None:
            sheet_changes.append({'change_type': 'removed', 'name': o['name'], 'old': o})
            continue
        assert o is not None and n is not None
        diffs = {}
        if o['thickness_mm'] != n['thickness_mm']:
            diffs['thickness_mm'] = {'old': o['thickness_mm'], 'new': n['thickness_mm']}
        if o['flat_length_mm'] is not None and n['flat_length_mm'] is not None and o['flat_width_mm'] is not None and n['flat_width_mm'] is not None:
            dl = round(n['flat_length_mm'] - o['flat_length_mm'], 3)
            dw = round(n['flat_width_mm'] - o['flat_width_mm'], 3)
            if abs(dl) > float(size_tol_mm) or abs(dw) > float(size_tol_mm):
                diffs['flat_size_mm'] = {
                    'old': [o['flat_length_mm'], o['flat_width_mm']],
                    'new': [n['flat_length_mm'], n['flat_width_mm']],
                    'delta_length_mm': dl,
                    'delta_width_mm': dw,
                }
        if o['bend_count'] != n['bend_count']:
            diffs['bend_count'] = {'old': o['bend_count'], 'new': n['bend_count']}
        if o['bend_angles_deg'] != n['bend_angles_deg']:
            diffs['bend_angles_deg'] = {'old': o['bend_angles_deg'], 'new': n['bend_angles_deg']}
        if o['unit_qty'] != n['unit_qty']:
            diffs['unit_qty'] = {'old': o['unit_qty'], 'new': n['unit_qty']}
        if o['dxf_sha256'] and n['dxf_sha256'] and o['dxf_sha256'] != n['dxf_sha256']:
            diffs['dxf_geometry_changed'] = True
        if diffs:
            sheet_changes.append({
                'change_type': 'modified',
                'name': n['name'],
                'new_dxf_relpath': n.get('dxf_relpath', ''),
                'fields': diffs,
            })

    # 3) Weldment cut-list changes
    old_weld = _extract_weldment_map(old_b)
    new_weld = _extract_weldment_map(new_b)
    weldment_changes: list[dict[str, Any]] = []
    for k in sorted(old_weld.keys() | new_weld.keys()):
        o = old_weld.get(k)
        n = new_weld.get(k)
        if o is None and n is not None:
            weldment_changes.append({'change_type': 'added', 'item_name': n['item_name'], 'new': n})
        elif n is None and o is not None:
            weldment_changes.append({'change_type': 'removed', 'item_name': o['item_name'], 'old': o})
        else:
            assert o is not None and n is not None
            diffs = {}
            if abs(n['length_mm'] - o['length_mm']) > float(size_tol_mm):
                diffs['length_mm'] = {'old': o['length_mm'], 'new': n['length_mm'], 'delta_mm': round(n['length_mm'] - o['length_mm'], 2)}
            if o['angle1_deg'] != n['angle1_deg'] or o['angle2_deg'] != n['angle2_deg']:
                diffs['miter_angles_deg'] = {'old': [o['angle1_deg'], o['angle2_deg']], 'new': [n['angle1_deg'], n['angle2_deg']]}
            if o['unit_qty'] != n['unit_qty']:
                diffs['unit_qty'] = {'old': o['unit_qty'], 'new': n['unit_qty']}
            if diffs:
                weldment_changes.append({'change_type': 'modified', 'item_name': n['item_name'], 'fields': diffs})

    # 4) Five-sheets DXF diffs
    old_five = _extract_five_sheets_map(old_b)
    new_five = _extract_five_sheets_map(new_b)
    five_sheet_changes: list[dict[str, Any]] = []
    for k in sorted(old_five.keys() | new_five.keys()):
        o = old_five.get(k)
        n = new_five.get(k)
        if o is None and n is not None:
            five_sheet_changes.append({'sheet': k, 'change_type': 'added'})
        elif n is None and o is not None:
            five_sheet_changes.append({'sheet': k, 'change_type': 'removed'})
        elif o is not None and n is not None and o['sha256'] != n['sha256']:
            five_sheet_changes.append({'sheet': k, 'change_type': 'content_changed', 'old_sha256': o['sha256'], 'new_sha256': n['sha256']})

    impact_summary: list[str] = []
    for c in sheet_changes:
        ct = c['change_type']
        nm = c['name']
        if ct == 'added':
            impact_summary.append(f'新增钣金激光件：{nm}，需重新排版切割')
        elif ct == 'removed':
            impact_summary.append(f'取消钣金件：{nm}，停切旧下料图')
        else:
            f = c['fields']
            parts_msg = []
            if 'flat_size_mm' in f:
                fs = f['flat_size_mm']
                parts_msg.append(f"展开尺寸变更 ΔL={fs['delta_length_mm']:+g}mm / ΔW={fs['delta_width_mm']:+g}mm")
            if 'thickness_mm' in f:
                parts_msg.append(f"板厚 {f['thickness_mm']['old']}T -> {f['thickness_mm']['new']}T")
            if 'bend_count' in f:
                parts_msg.append(f"折弯刀数 {f['bend_count']['old']} -> {f['bend_count']['new']}")
            if 'unit_qty' in f:
                parts_msg.append(f"单台数量 {f['unit_qty']['old']} -> {f['unit_qty']['new']}")
            if f.get('dxf_geometry_changed') and not parts_msg:
                parts_msg.append('DXF 孔位/轮廓几何已变化')
            impact_summary.append(f"重切/更新钣金：{nm}（{'；'.join(parts_msg)}）")
    for c in bom_changes:
        if c['change_type'] == 'added':
            impact_summary.append(f"BOM 新增：{c['name']} x{c['new']['qty']}")
        elif c['change_type'] == 'removed':
            impact_summary.append(f"BOM 取消：{c['name']}")
        elif 'qty' in c.get('fields', {}):
            q = c['fields']['qty']
            impact_summary.append(f"BOM 数量变化：{c['name']} {q['old']} -> {q['new']} ({q['delta']:+d})")
        elif 'spec' in c.get('fields', {}):
            sp = c['fields']['spec']
            impact_summary.append(f"BOM 规格变更：{c['name']} {sp['old']} -> {sp['new']}")
    for c in weldment_changes:
        impact_summary.append(f"焊件切割清单变化：{c['item_name']} ({c['change_type']})")

    total_changes = len(bom_changes) + len(sheet_changes) + len(weldment_changes) + len(five_sheet_changes)
    report: dict[str, Any] = {
        'schema_version': 1,
        'artifact_type': 'revision_diff_report',
        'kind': 'delivery_revision_diff',
        'old_source': old_b['source'],
        'new_source': new_b['source'],
        'old_revision': old_b['revision'],
        'new_revision': new_b['revision'],
        'has_changes': total_changes > 0,
        'counts': {
            'bom_changes': len(bom_changes),
            'sheet_changes': len(sheet_changes),
            'weldment_changes': len(weldment_changes),
            'five_sheet_changes': len(five_sheet_changes),
            'total_changes': total_changes,
        },
        'bom_changes': bom_changes,
        'sheet_changes': sheet_changes,
        'weldment_changes': weldment_changes,
        'five_sheet_changes': five_sheet_changes,
        'impact_summary': impact_summary,
        'engineering_defects_auto_closed': False,
        'production_approved': False,
        'status': 'review_required',
    }

    if write_dir is not None:
        dest = Path(write_dir).expanduser().resolve()
        dest.mkdir(parents=True, exist_ok=True)
        json_p = dest / 'revision_diff_report.json'
        md_p = dest / '改版变更清单.md'
        report['json_report_path'] = str(json_p)
        report['markdown_report_path'] = str(md_p)
        json_p.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
        md_p.write_text(render_revision_diff_markdown(report), encoding='utf-8')
    return report


def render_revision_diff_markdown(diff_report: dict[str, Any]) -> str:
    """Render a clean workshop & engineering revision change summary in Markdown."""
    cnt = diff_report.get('counts') or {}
    lines = [
        f"# 改版工程变更对照清单 ({diff_report.get('old_revision') or '旧版'} → {diff_report.get('new_revision') or '新版'})",
        '',
        f"- 旧版来源：`{diff_report.get('old_source', '')}`",
        f"- 新版来源：`{diff_report.get('new_source', '')}`",
        f"- 变更总计：{cnt.get('total_changes', 0)} 项（BOM {cnt.get('bom_changes', 0)} / 钣金展开 {cnt.get('sheet_changes', 0)} / 焊件 {cnt.get('weldment_changes', 0)} / 五张套图 {cnt.get('five_sheet_changes', 0)}）",
        '- 工程状态：**待人工复核放行（`production_approved = False`）**',
        '',
        '## 车间与采购重点影响提示',
    ]
    impacts = diff_report.get('impact_summary') or []
    if not impacts:
        lines.append('- 两个版次之间未检测到清单或几何字段变化。')
    else:
        for row in impacts:
            lines.append(f'- {row}')

    if diff_report.get('sheet_changes'):
        lines.extend(['', '## 钣金展开明细差异'])
        for c in diff_report['sheet_changes']:
            lines.append(f"- `{c.get('name', '')}` [{c.get('change_type', '')}]: {json.dumps(c.get('fields') or c.get('new') or c.get('old'), ensure_ascii=False)}")

    if diff_report.get('bom_changes'):
        lines.extend(['', '## BOM 清单差异'])
        for c in diff_report['bom_changes']:
            lines.append(f"- `{c.get('name', '')}` [{c.get('change_type', '')}]: {json.dumps(c.get('fields') or c.get('new') or c.get('old'), ensure_ascii=False)}")

    if diff_report.get('weldment_changes'):
        lines.extend(['', '## 焊件切割清单差异'])
        for c in diff_report['weldment_changes']:
            lines.append(f"- `{c.get('item_name', '')}` [{c.get('change_type', '')}]: {json.dumps(c.get('fields') or c.get('new') or c.get('old'), ensure_ascii=False)}")

    return '\n'.join(lines) + '\n'


def _locate_rel_file(rel_str: str, roots: list[Path]) -> Path | None:
    if not rel_str:
        return None
    rel = Path(rel_str)
    for root in roots:
        cand = root / rel
        if cand.is_file():
            return cand
    fname = rel.name
    if fname:
        for root in roots:
            hits = [p for p in root.rglob(fname) if p.is_file()]
            if len(hits) == 1:
                return hits[0]
    return None


def build_delta_rework_package(
    old_source: str | Path,
    new_source: str | Path,
    destination_dir: str | Path,
    *,
    order: str = '',
    new_revision: str = '',
) -> dict[str, Any]:
    """根据版次差异仅打包新增与修改的 DXF 图纸，并单独列出废止停切件清单（原目录只读）。"""
    from shutil import copyfile
    from cad_checkpoint import digest_file

    old_root = Path(old_source).expanduser().resolve(strict=True)
    new_root = Path(new_source).expanduser().resolve(strict=True)
    dest_root = Path(destination_dir).expanduser().resolve()

    if dest_root.exists():
        raise FileExistsError(f'补下料包目标目录已存在，拒绝覆盖：{dest_root}')
    for parent in (old_root, new_root):
        if parent.is_dir() and (dest_root == parent or dest_root.is_relative_to(parent) or parent.is_relative_to(dest_root)):
            raise ValueError('补下料包必须输出到旧版与新版目录之外的新文件夹。')

    diff = compare_delivery_revisions(old_root, new_root)
    new_bundle = _load_bundle(new_root)
    new_base_dir = new_root if new_root.is_dir() else new_root.parent
    search_roots = [
        p for p in (
            new_base_dir / '01_整机激光下料',
            new_base_dir,
        )
        if p.is_dir()
    ]
    five_map_new = _extract_five_sheets_map(new_bundle)

    dest_root.mkdir(parents=True, exist_ok=False)
    laser_out_dir = dest_root / '01_新增与重切激光DXF'
    five_out_dir = dest_root / '02_更新五张套图'

    copied_laser: list[dict[str, str]] = []
    missing_dxfs: list[dict[str, str]] = []
    obsolete_parts: list[dict[str, str]] = []

    for ch in diff.get('sheet_changes') or ():
        ctype = ch.get('change_type')
        name = str(ch.get('name') or '')
        if ctype == 'removed':
            old_info = ch.get('old') or {}
            obsolete_parts.append({
                'name': name,
                'source': 'sheet_metal',
                'reason': f"新版已删除此钣金件（原规格：{old_info.get('thickness_mm', '?')}T，{old_info.get('dxf_relpath', '')}）",
            })
            continue
        rel_str = str(ch.get('new_dxf_relpath') or (ch.get('new') or {}).get('dxf_relpath') or '').strip()
        src_dxf = _locate_rel_file(rel_str, search_roots)
        if src_dxf is None:
            missing_dxfs.append({'name': name, 'dxf_relpath': rel_str or '(未标注路径)'})
            continue
        rel_target = Path(rel_str) if rel_str and not Path(rel_str).is_absolute() else Path(src_dxf.name)
        dst_dxf = laser_out_dir / rel_target
        dst_dxf.parent.mkdir(parents=True, exist_ok=True)
        copyfile(src_dxf, dst_dxf)
        sha = digest_file(dst_dxf)
        copied_laser.append({
            'name': name,
            'change_type': str(ctype),
            'source_dxf': str(src_dxf),
            'package_relpath': dst_dxf.relative_to(dest_root).as_posix(),
            'sha256': sha,
        })

    for ch in diff.get('bom_changes') or ():
        if ch.get('change_type') == 'removed':
            obsolete_parts.append({
                'name': str(ch.get('name') or ''),
                'source': 'bom',
                'reason': '新版 BOM 已取消此物料（停切/停购）',
            })

    copied_five: list[dict[str, str]] = []
    for fch in diff.get('five_sheet_changes') or ():
        if fch.get('change_type') not in {'added', 'content_changed'}:
            continue
        sname = str(fch.get('sheet') or '')
        info = five_map_new.get(sname) or {}
        sp_raw = str(info.get('path') or '').strip()
        src_p = Path(sp_raw) if sp_raw and Path(sp_raw).is_file() else _locate_rel_file(f'{sname}_latest.dxf', [new_base_dir / '02_公司五张套图', new_base_dir])
        if src_p is not None and src_p.is_file():
            dst_p = five_out_dir / src_p.name
            dst_p.parent.mkdir(parents=True, exist_ok=True)
            copyfile(src_p, dst_p)
            copied_five.append({
                'sheet': sname,
                'change_type': str(fch.get('change_type')),
                'package_relpath': dst_p.relative_to(dest_root).as_posix(),
                'sha256': digest_file(dst_p),
            })

    diff_md_path = dest_root / '改版补加工说明.md'
    diff_md_path.write_text(render_revision_diff_markdown(diff), encoding='utf-8')

    obs_lines = [
        '# 废止 / 停切 / 停购清单（务必通知车间撤销旧图）',
        '',
        f"- 订单：{order or diff.get('new_source', '')}",
        f"- 版次：{diff.get('old_revision') or '旧版'} → {new_revision or diff.get('new_revision') or '新版'}",
        '',
    ]
    if obsolete_parts:
        for item in obsolete_parts:
            obs_lines.append(f"- **停切/取消**：`{item['name']}` ({item['source']}) — {item['reason']}")
    else:
        obs_lines.append('- 本次改版无废止停切件。')
    obs_path = dest_root / '废止停切件清单.md'
    obs_path.write_text('\n'.join(obs_lines) + '\n', encoding='utf-8')

    manifest: dict[str, Any] = {
        'schema_version': 1,
        'kind': 'delta_rework_package',
        'order': order or new_bundle.get('order', ''),
        'old_revision': diff.get('old_revision', ''),
        'new_revision': new_revision or diff.get('new_revision', ''),
        'old_source': diff['old_source'],
        'new_source': diff['new_source'],
        'destination_dir': str(dest_root),
        'copied_dxf_count': len(copied_laser),
        'copied_five_sheet_count': len(copied_five),
        'obsolete_part_count': len(obsolete_parts),
        'missing_dxf_count': len(missing_dxfs),
        'copied_laser_dxfs': copied_laser,
        'copied_five_sheets': copied_five,
        'obsolete_parts': obsolete_parts,
        'missing_dxfs': missing_dxfs,
        'diff_markdown_path': str(diff_md_path),
        'obsolete_markdown_path': str(obs_path),
        'diff_summary': diff.get('impact_summary') or [],
        'production_approved': False,
    }
    manifest_path = dest_root / 'delta_rework_manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    manifest['manifest_path'] = str(manifest_path)
    return manifest
