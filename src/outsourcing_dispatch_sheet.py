# -*- coding: utf-8 -*-
"""可离线打印外协发包图文交接单 (HTML) 与带完整 SHA256 快照的工程师签认审计回执。"""

from __future__ import annotations

import base64
from datetime import datetime, timezone
import html
import json
from pathlib import Path
from typing import Any

from cad_checkpoint import digest_file
from excel_summary_export import build_summary_tables

REQUIRED_SIGNOFF_CHECKS = (
    'geometry_checked',
    'bend_rules_checked',
    'bom_checked',
    'drawings_checked',
)
_HASHED_SUFFIXES = {'.json', '.dxf', '.pdf', '.xlsx', '.csv', '.html', '.md', '.png'}


def _load_source_manifests(src_dir: Path) -> tuple[dict[str, Any] | None, dict[str, Any] | None, list[Path]]:
    five_m: dict[str, Any] | None = None
    laser_m: dict[str, Any] | None = None
    previews: list[Path] = []

    full_p = src_dir / 'full_delivery_manifest.json'
    if full_p.is_file():
        full = json.loads(full_p.read_text(encoding='utf-8-sig'))
        st = full.get('stages') or {}
        lm = str(((st.get('laser_export') or {}).get('manifest_path')) or '')
        fm = str(((st.get('five_sheets') or {}).get('manifest_path')) or '')
        if lm and Path(lm).is_file():
            laser_m = json.loads(Path(lm).read_text(encoding='utf-8-sig'))
        if fm and Path(fm).is_file():
            five_m = json.loads(Path(fm).read_text(encoding='utf-8-sig'))

    if laser_m is None:
        for cand in (src_dir / 'laser_export_manifest.json', src_dir / '01_整机激光下料' / 'laser_export_manifest.json'):
            if cand.is_file():
                laser_m = json.loads(cand.read_text(encoding='utf-8-sig'))
                break
    if five_m is None:
        for cand in (src_dir / 'five_sheets_manifest.json', src_dir / '02_公司五张套图' / 'five_sheets_manifest.json'):
            if cand.is_file():
                five_m = json.loads(cand.read_text(encoding='utf-8-sig'))
                break

    for p in sorted(src_dir.rglob('*.png')):
        if p.is_file():
            previews.append(p)
        if len(previews) >= 6:
            break
    return five_m, laser_m, previews


def generate_outsourcing_dispatch_html(
    source_dir: str | Path,
    output_html: str | Path | None = None,
    *,
    order: str = '',
    revision: str = '',
    sets_qty: int = 1,
    craft_cfg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """生成单页免联网、支持 A4 打印的外协激光/折弯图文发包交接单 HTML（源目录只读）。"""
    src_root = Path(source_dir).expanduser().resolve(strict=True)
    if not src_root.is_dir():
        raise ValueError(f'来源交付目录不存在：{source_dir}')

    five_m, laser_m, preview_pngs = _load_source_manifests(src_root)
    if five_m is None and laser_m is None:
        raise ValueError(f'目录下未找到 five_sheets_manifest.json 或 laser_export_manifest.json：{src_root}')

    tables = build_summary_tables(
        five_sheets_manifest=five_m,
        laser_manifest=laser_m,
        sets_qty=sets_qty,
        order=order,
        revision=revision,
        craft_cfg=craft_cfg,
    )
    resolved_order = tables['order'] or src_root.name
    resolved_rev = tables['revision'] or 'R01'
    out_file = (
        Path(output_html).expanduser().resolve()
        if output_html is not None
        else (src_root / f'{resolved_order}-{resolved_rev}-外协发包单.html')
    )
    if out_file.exists():
        raise FileExistsError(f'目标发包单 HTML 已存在，拒绝覆盖：{out_file}')
    out_file.parent.mkdir(parents=True, exist_ok=True)

    ce = tables['cost_estimate']
    cost_groups = ce.get('groups') or []
    totals = ce.get('totals') or {}

    def _td(val: Any) -> str:
        return f'<td>{html.escape(str("-" if val is None or val == "" else val))}</td>'

    group_rows_html = '\n'.join(
        '<tr>'
        + _td(g['material']) + _td(g['thickness_tag']) + _td(g['sheet_spec_label'])
        + _td(g['sheets_needed']) + _td(f"{g['utilization_pct']}%")
        + _td(g['net_weight_kg']) + _td(g['gross_sheet_weight_kg'])
        + _td(g['cut_length_m']) + _td(g['pierce_count']) + _td(g['bend_hits'])
        + _td(g['total_cost_rmb'])
        + '</tr>'
        for g in cost_groups
    ) or '<tr><td colspan="11">尚无实测展开尺寸分组</td></tr>'

    sheet_rows_html = '\n'.join(
        '<tr>'
        + _td(r['thickness_tag']) + _td(r['name'])
        + _td(r['flat_length_mm'] if r['flat_length_mm'] is not None else '待测')
        + _td(r['flat_width_mm'] if r['flat_width_mm'] is not None else '待测')
        + _td(r['bend_count'] if r['bend_count'] is not None else '待测')
        + _td(r['total_qty'])
        + _td(r['total_weight_kg'] if r['total_weight_kg'] is not None else '待核算')
        + _td(r['bend_rule_label'])
        + _td(r['dxf_relpath'])
        + '</tr>'
        for r in tables['sheet_rows']
    ) or '<tr><td colspan="9">无钣金下料项</td></tr>'

    tube_rows_html = '\n'.join(
        '<tr>'
        + _td(r['no']) + _td(r['section']) + _td(r['length_mm'])
        + _td(r['drilled']) + _td(r['total_pcs']) + _td(r['total_meters']) + _td(r['stock_bars']) + _td(r['note'])
        + '</tr>'
        for r in tables['tube_rows']
    ) or '<tr><td colspan="8">无型材下料项</td></tr>'

    bc_plan = tables.get('bar_cutting_plan') or {}
    bc_groups = bc_plan.get('groups') or ()
    bc_totals = bc_plan.get('totals') or {}
    bar_plan_section_html = ''
    if bc_groups:
        bc_rows_html = '\n'.join(
            '<tr>'
            + _td(g['section']) + _td(g['bars_needed']) + _td(g['piece_count'])
            + _td(f"{g['utilization_pct']}%") + _td(g['reusable_remnants_count'])
            + _td(g['compact_summary'])
            + '</tr>'
            for g in bc_groups
        )
        bar_plan_section_html = (
            f"\n  <h2>3B. 型材定尺锯切排料方案（共 {bc_totals.get('bars_needed', 0)} 根 "
            f"{bc_plan.get('stock_length_mm', 6000):g} mm 原材 · 综合利用率 {bc_totals.get('overall_utilization_pct', 0):g}% · "
            f"可复用余料 {bc_totals.get('reusable_remnants_count', 0)} 根）</h2>\n"
            '  <table>\n'
            '    <thead><tr><th>型材规格</th><th>实买定尺(根)</th><th>切出总支数</th><th>利用率</th><th>可复用余料(根)</th><th>推荐锯切排料组合（锯缝3mm/端头20mm）</th></tr></thead>\n'
            f'    <tbody>{bc_rows_html}</tbody>\n'
            '  </table>'
        )

    from weldment_frame_estimator import estimate_weldment_frame

    wf_est = estimate_weldment_frame(tables['tube_rows'], sets_qty=sets_qty)
    wf_totals = wf_est.get('totals') or {}
    weldment_section_html = ''
    if wf_est.get('items'):
        wf_rows_html = '\n'.join(
            '<tr>'
            + _td(it['section']) + _td(it['length_mm']) + _td(it['qty'])
            + _td(it['weight_kg']) + _td(it['outer_area_m2'])
            + _td(it['weld_length_m']) + _td(it['weld_wire_kg'])
            + '</tr>'
            for it in wf_est['items']
        )
        weldment_section_html = (
            f"\n  <h2>3C. 机架焊接焊材工时与外表面喷塑估算（估算参考：净重 {wf_totals.get('total_weight_kg', 0):g} kg · "
            f"喷塑外表面积 {wf_totals.get('outer_surface_area_m2', 0):g} m² · 焊缝 {wf_totals.get('estimated_weld_length_m', 0):g} m · "
            f"组焊打磨 {wf_totals.get('welding_grinding_hours', 0):g} h · 参考小计 ￥{wf_totals.get('total_estimated_cost_rmb', 0):g}）</h2>\n"
            '  <table>\n'
            '    <thead><tr><th>解析截面</th><th>单支长(mm)</th><th>合计支数</th><th>理论净重(kg)</th><th>外表面积(m²)</th><th>估算角焊缝(m)</th><th>焊丝消耗(kg)</th></tr></thead>\n'
            f'    <tbody>{wf_rows_html}</tbody>\n'
            '  </table>'
        )

    pur_rows_html = '\n'.join(
        '<tr>' + _td(r['no']) + _td(r['name']) + _td(r['spec']) + _td(r['total_qty']) + _td(r['remark']) + '</tr>'
        for r in tables['purchased_rows']
    ) or '<tr><td colspan="5">无外购件项</td></tr>'

    thumb_blocks: list[str] = []
    for png in preview_pngs:
        try:
            raw_bytes = png.read_bytes()
            if len(raw_bytes) <= 750 * 1024:
                b64 = base64.b64encode(raw_bytes).decode('ascii')
                thumb_blocks.append(
                    f'<div class="thumb"><div class="thumb-cap">{html.escape(png.name)}</div>'
                    f'<img src="data:image/png;base64,{b64}" alt="{html.escape(png.name)}"/></div>'
                )
        except OSError:
            continue
    thumbs_html = '\n'.join(thumb_blocks) if thumb_blocks else '<p class="muted">暂无可内嵌预览 PNG 图（请查阅随包 DXF/PDF）。</p>'

    now_str = datetime.now().strftime('%Y-%m-%d %H:%M')
    doc_html = f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<title>{html.escape(resolved_order)}-{html.escape(resolved_rev)} 外协发包单</title>
<style>
  body {{ font-family: "Microsoft YaHei UI", "Segoe UI", sans-serif; color: #1c211e; margin: 20px; background: #fff; font-size: 12px; }}
  h1 {{ margin: 0 0 6px; font-size: 20px; }}
  h2 {{ margin: 16px 0 6px; font-size: 14px; border-left: 4px solid #2f6e5f; padding-left: 8px; }}
  .warn-bar {{ background: #fff3cd; border: 1px solid #d39e00; padding: 8px 12px; margin-bottom: 12px; font-weight: bold; color: #664d03; }}
  .meta {{ display: flex; gap: 20px; flex-wrap: wrap; color: #444; margin-bottom: 10px; }}
  table {{ width: 100%; border-collapse: collapse; margin-bottom: 10px; }}
  th, td {{ border: 1px solid #cfcbc0; padding: 5px 6px; text-align: left; vertical-align: middle; }}
  th {{ background: #2f6e5f; color: #fff; font-weight: 600; }}
  tr:nth-child(even) td {{ background: #f7f5ef; }}
  .thumbs {{ display: grid; grid-template-columns: repeat(2, 1fr); gap: 10px; }}
  .thumb {{ border: 1px solid #cfcbc0; padding: 6px; page-break-inside: avoid; }}
  .thumb-cap {{ font-size: 11px; font-weight: bold; margin-bottom: 4px; }}
  .thumb img {{ max-width: 100%; max-height: 240px; object-fit: contain; display: block; margin: auto; }}
  .signoff {{ display: grid; grid-template-columns: repeat(4, 1fr); gap: 12px; margin-top: 16px; border: 1px solid #999; padding: 10px; page-break-inside: avoid; }}
  .muted {{ color: #666; }}
  @media print {{ body {{ margin: 8mm; }} .warn-bar {{ -webkit-print-color-adjust: exact; print-color-adjust: exact; }} }}
</style>
</head>
<body>
  <div class="warn-bar">放行提示（production_approved = False）：本发包单由系统自动汇总，仅供技术与报价核对；须工程师与生产审核签字后方可外协投产！</div>
  <h1>外协激光 / 折弯 / 采购图文发包交接单</h1>
  <div class="meta">
    <span><strong>订单号：</strong>{html.escape(resolved_order)}</span>
    <span><strong>版次：</strong>{html.escape(resolved_rev)}</span>
    <span><strong>生产套数：</strong>{sets_qty} 台/套</span>
    <span><strong>生成时间：</strong>{html.escape(now_str)}</span>
    <span><strong>来源目录：</strong>{html.escape(str(src_root))}</span>
  </div>

  <h2>1. 按板厚整板套料与加工成本估算汇总（估算参考：共 {totals.get('sheets_needed', 0)} 张整板 · 总估算 ￥{totals.get('total_cost_rmb', 0):g}）</h2>
  <table>
    <thead><tr><th>材料</th><th>板厚</th><th>整板规格(mm)</th><th>整板(张)</th><th>利用率</th><th>净重(kg)</th><th>整板毛重(kg)</th><th>切割(m)</th><th>穿孔</th><th>折弯(刀)</th><th>估算小计(元)</th></tr></thead>
    <tbody>{group_rows_html}</tbody>
  </table>

  <h2>2. 钣金激光下料与折弯明细（{len(tables['sheet_rows'])} 项）</h2>
  <table>
    <thead><tr><th>板厚</th><th>零件名称</th><th>展开长(mm)</th><th>展开宽(mm)</th><th>折弯刀数</th><th>合计件数</th><th>合计重量(kg)</th><th>折弯扣除规则</th><th>DXF 文件路径</th></tr></thead>
    <tbody>{sheet_rows_html}</tbody>
  </table>

  <h2>3. 型材 / 方管下料汇总（{len(tables['tube_rows'])} 项 · 按 {tables['bar_stock_length_mm']:g} mm 定尺估算）</h2>
  <table>
    <thead><tr><th>序号</th><th>型材规格</th><th>单支长(mm)</th><th>打孔</th><th>合计支数</th><th>合计米数(m)</th><th>估算定尺(根)</th><th>备注</th></tr></thead>
    <tbody>{tube_rows_html}</tbody>
  </table>{bar_plan_section_html}{weldment_section_html}

  <h2>4. 外购标准件采购清单（{len(tables['purchased_rows'])} 项）</h2>
  <table>
    <thead><tr><th>序号</th><th>名称</th><th>规格参数</th><th>采购总数量</th><th>备注</th></tr></thead>
    <tbody>{pur_rows_html}</tbody>
  </table>

  <h2>5. 随包图纸视觉缩略预览</h2>
  <div class="thumbs">{thumbs_html}</div>

  <div class="signoff">
    <div><strong>设计确认：</strong>_______________<br/><span class="muted">日期：____/____/____</span></div>
    <div><strong>工艺/折弯确认：</strong>___________<br/><span class="muted">日期：____/____/____</span></div>
    <div><strong>采购下单：</strong>_______________<br/><span class="muted">日期：____/____/____</span></div>
    <div><strong>车间接收：</strong>_______________<br/><span class="muted">日期：____/____/____</span></div>
  </div>
</body>
</html>
"""
    out_file.write_text(doc_html, encoding='utf-8')
    return {
        'schema_version': 1,
        'html_path': str(out_file),
        'sha256': digest_file(out_file),
        'order': resolved_order,
        'revision': resolved_rev,
        'sets_qty': sets_qty,
        'sheet_part_count': len(tables['sheet_rows']),
        'tube_count': len(tables['tube_rows']),
        'purchased_count': len(tables['purchased_rows']),
        'embedded_preview_count': len(thumb_blocks),
        'weldment_totals': wf_totals,
        'production_approved': False,
    }


def _collect_package_hashes(pkg_root: Path) -> dict[str, str]:
    files: dict[str, str] = {}
    for p in sorted(pkg_root.rglob('*'), key=lambda item: item.relative_to(pkg_root).as_posix()):
        if not p.is_file():
            continue
        if p.name == 'release_signoff.json' or p.name.startswith('release_signoff_v'):
            continue
        if p.suffix.lower() not in _HASHED_SUFFIXES:
            continue
        files[p.relative_to(pkg_root).as_posix()] = digest_file(p)
    return files


def record_engineering_release_signoff(
    package_dir: str | Path,
    *,
    reviewer_name: str,
    checklist_confirmed: dict[str, bool],
    notes: str = '',
    allow_overwrite: bool = False,
) -> dict[str, Any]:
    """记录人工工程师放行签认回执并固化交付包所有产出文件 SHA256（禁止勾选不完整时签发）。"""
    pkg_root = Path(package_dir).expanduser().resolve(strict=True)
    if not pkg_root.is_dir():
        raise ValueError(f'交付包目录不存在：{package_dir}')

    reviewer = str(reviewer_name or '').strip()
    if not reviewer:
        raise ValueError('工程师签认必须填写真实签认人姓名。')
    if not isinstance(checklist_confirmed, dict):
        raise ValueError('checklist_confirmed 必须是核验项布尔字典。')
    missing_or_unchecked = [k for k in REQUIRED_SIGNOFF_CHECKS if checklist_confirmed.get(k) is not True]
    if missing_or_unchecked:
        raise ValueError('以下人工复核项尚未全部确认勾选，拒绝生成签认回执：' + ', '.join(missing_or_unchecked))

    signoff_file = pkg_root / 'release_signoff.json'
    if signoff_file.exists() and not allow_overwrite:
        raise FileExistsError(f'签认审计回执已存在，拒绝静默覆盖：{signoff_file}')

    file_hashes = _collect_package_hashes(pkg_root)
    if not file_hashes:
        raise ValueError('交付包内未发现可封存哈希的图纸或清单文件。')

    now_utc = datetime.now(timezone.utc).isoformat(timespec='seconds')
    now_local = datetime.now().astimezone().isoformat(timespec='seconds')
    receipt = {
        'schema_version': 1,
        'artifact_type': 'engineering_release_signoff',
        'package_dir': str(pkg_root),
        'reviewer_name': reviewer,
        'checklist': {k: True for k in REQUIRED_SIGNOFF_CHECKS},
        'notes': str(notes or '').strip(),
        'signed_at_local': now_local,
        'signed_at_utc': now_utc,
        'file_count': len(file_hashes),
        'file_sha256_manifest': file_hashes,
        'human_release_decision': 'approved_by_reviewer',
        'automated_checks_require_human_judgment': True,
        'production_approved': True,
    }
    signoff_file.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    receipt['signoff_path'] = str(signoff_file)
    return receipt


def verify_release_signoff(package_dir: str | Path) -> dict[str, Any]:
    """校验交付包内当前文件与 release_signoff.json 签认封存时的 SHA256 是否完全一致。"""
    pkg_root = Path(package_dir).expanduser().resolve(strict=True)
    signoff_file = pkg_root / 'release_signoff.json'
    if not signoff_file.is_file():
        raise FileNotFoundError(f'目录中未找到签认回执 release_signoff.json：{pkg_root}')
    data = json.loads(signoff_file.read_text(encoding='utf-8-sig'))
    recorded = dict(data.get('file_sha256_manifest') or {})

    missing_files: list[str] = []
    tampered_files: list[dict[str, str]] = []
    for rel, expected_sha in recorded.items():
        fp = pkg_root / rel
        if not fp.is_file():
            missing_files.append(rel)
            continue
        actual = digest_file(fp)
        if actual != expected_sha:
            tampered_files.append({'relpath': rel, 'expected': expected_sha, 'actual': actual})

    current_files = _collect_package_hashes(pkg_root)
    added_files = sorted(k for k in current_files if k not in recorded)
    intact = not missing_files and not tampered_files and not added_files
    return {
        'schema_version': 1,
        'package_dir': str(pkg_root),
        'reviewer_name': data.get('reviewer_name', ''),
        'signed_at_local': data.get('signed_at_local', ''),
        'intact': intact,
        'verified_file_count': len(recorded) - len(missing_files) - len(tampered_files),
        'missing_files': missing_files,
        'tampered_files': tampered_files,
        'added_unsealed_files': added_files,
    }
