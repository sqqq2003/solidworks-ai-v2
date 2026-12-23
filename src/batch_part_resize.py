# -*- coding: utf-8 -*-
"""多零件联动批量等增量改长规划与隔离执行（原件全程只读）。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Callable

from existing_part_resize import call_resize_worker, compute_target_dimension_value
from roller_variant.native import sha


def _resolve_driving_dim(preview: dict[str, Any], dim_overrides: dict[str, str] | None) -> tuple[str | None, str]:
    src = str(preview.get('source') or '')
    overrides = dim_overrides or {}
    if src in overrides and str(overrides[src]).strip():
        return str(overrides[src]).strip(), 'override'
    name = Path(src).name if src else ''
    if name in overrides and str(overrides[name]).strip():
        return str(overrides[name]).strip(), 'override'

    candidates = dict(preview.get('candidates') or {})
    if len(candidates) == 1:
        return next(iter(candidates)), 'unique_candidate'
    if len(candidates) > 1:
        return None, f'存在 {len(candidates)} 个等长候选尺寸，请人工指定驱动尺寸'
    all_linear = dict(preview.get('all_linear_dimensions') or {})
    if len(all_linear) == 1:
        return next(iter(all_linear)), 'unique_linear'
    return None, '未命中唯一驱动尺寸，请手动从线性尺寸列表中指定'


def plan_batch_delta_resize(
    previews: list[dict[str, Any]],
    *,
    delta_mm: float | None = None,
    target_length_mm: float | None = None,
    dim_overrides: dict[str, str] | None = None,
    keep_holes_centered: bool = False,
) -> dict[str, Any]:
    """为多份 .SLDPRT 预览结果生成统一改长执行方案（不触碰 CAD 与原文件）。"""
    if (delta_mm is None) == (target_length_mm is None):
        raise ValueError('请二选一提供长度增量 delta_mm 或统一目标总长 target_length_mm。')
    if delta_mm is not None:
        if isinstance(delta_mm, bool) or not math.isfinite(float(delta_mm)):
            raise ValueError('长度增量 delta_mm 必须是有限数值。')
        delta_val: float | None = float(delta_mm)
        target_fixed: float | None = None
    else:
        if isinstance(target_length_mm, bool) or not math.isfinite(float(target_length_mm)) or float(target_length_mm) <= 0:
            raise ValueError('统一目标总长 target_length_mm 必须 > 0。')
        delta_val = None
        target_fixed = float(target_length_mm)

    if not previews:
        raise ValueError('请至少提供 1 个已预览的零件。')

    items: list[dict[str, Any]] = []
    ready_count = 0
    blocked_count = 0

    for idx, preview in enumerate(previews, start=1):
        if not isinstance(preview, dict) or 'span_mm' not in preview or 'axis' not in preview:
            raise ValueError(f'第 {idx} 项预览数据格式不完整。')
        src = str(preview.get('source') or f'part_{idx}')
        before_total = round(float(preview['span_mm'][preview['axis']]), 3)
        target_total = round(before_total + delta_val, 3) if delta_val is not None else round(float(target_fixed), 3)

        dim_name, dim_source = _resolve_driving_dim(preview, dim_overrides)
        if dim_name is None:
            blocked_count += 1
            items.append({
                'index': idx,
                'source': src,
                'part_name': Path(src).name,
                'before_total_mm': before_total,
                'target_total_mm': target_total,
                'dimension': '',
                'dimension_source': dim_source,
                'status': 'needs_manual_dim',
                'reason': dim_source,
                'preview': preview,
            })
            continue

        if not math.isfinite(target_total) or target_total <= 0:
            blocked_count += 1
            items.append({
                'index': idx,
                'source': src,
                'part_name': Path(src).name,
                'before_total_mm': before_total,
                'target_total_mm': target_total,
                'dimension': dim_name,
                'dimension_source': dim_source,
                'status': 'invalid',
                'reason': f'目标总长 {target_total:g} mm 必须大于 0',
                'preview': preview,
            })
            continue

        if math.isclose(target_total, before_total, rel_tol=0.0, abs_tol=1e-6):
            blocked_count += 1
            items.append({
                'index': idx,
                'source': src,
                'part_name': Path(src).name,
                'before_total_mm': before_total,
                'target_total_mm': target_total,
                'dimension': dim_name,
                'dimension_source': dim_source,
                'status': 'unchanged',
                'reason': '目标总长与原总长一致，无需修改',
                'preview': preview,
            })
            continue

        try:
            dim_plan = compute_target_dimension_value(preview, dim_name, target_total)
        except (ValueError, TypeError) as exc:
            blocked_count += 1
            items.append({
                'index': idx,
                'source': src,
                'part_name': Path(src).name,
                'before_total_mm': before_total,
                'target_total_mm': target_total,
                'dimension': dim_name,
                'dimension_source': dim_source,
                'status': 'invalid',
                'reason': str(exc),
                'preview': preview,
            })
            continue

        ready_count += 1
        items.append({
            'index': idx,
            'source': src,
            'part_name': Path(src).name,
            'before_total_mm': before_total,
            'target_total_mm': target_total,
            'delta_mm': round(target_total - before_total, 3),
            'dimension': dim_name,
            'dimension_source': dim_source,
            'dim_before_mm': dim_plan['dim_before_mm'],
            'dim_target_mm': dim_plan['dim_target_mm'],
            'mode': dim_plan['mode'],
            'status': 'ready',
            'reason': f"{dim_plan['dim_before_mm']:g} → {dim_plan['dim_target_mm']:g} mm",
            'preview': preview,
        })

    return {
        'schema_version': 1,
        'delta_mm': delta_val,
        'target_length_mm': target_fixed,
        'keep_holes_centered': bool(keep_holes_centered),
        'total_count': len(items),
        'ready_count': ready_count,
        'blocked_count': blocked_count,
        'items': items,
        'production_approved': False,
    }


def execute_batch_delta_resize(
    plan: dict[str, Any],
    out_dir: str | Path,
    *,
    sw_exe: str | Path | None = None,
    worker_fn: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """按规划依次在独立工作子进程执行多件改长副本生成与 7 项复验（原件只读）。"""
    out_root = Path(out_dir).expanduser().resolve()
    if out_root.exists():
        raise ValueError(f'批量输出目录已存在，请选择新建目录：{out_root}')

    items = list(plan.get('items') or ())
    source_parents = {
        Path(str(it['source'])).expanduser().resolve().parent
        for it in items
        if it.get('source')
    }
    if out_root in source_parents:
        raise ValueError('批量输出目录不能与原件目录相同，请选择隔离输出目录。')

    exec_fn = worker_fn or call_resize_worker
    sw_str = str(sw_exe or '').strip()
    if worker_fn is None and not sw_str:
        raise ValueError('请指定本机 SLDWORKS.exe 以执行多件联动改长。')

    keep_centered = bool(plan.get('keep_holes_centered', False))
    out_root.mkdir(parents=True, exist_ok=False)

    results: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    verified_count = 0
    needs_review_count = 0
    failed_count = 0

    for item in items:
        if item.get('status') != 'ready':
            skipped.append({
                'part_name': item.get('part_name', ''),
                'source': item.get('source', ''),
                'status': item.get('status', 'blocked'),
                'reason': item.get('reason', ''),
            })
            continue

        preview = item['preview']
        src_path = Path(str(item['source'])).expanduser().resolve(strict=True)
        part_out = out_root / f"{int(item['index']):02d}-{src_path.stem}"
        try:
            res = exec_fn(
                'resize',
                preview,
                item['dimension'],
                float(item['target_total_mm']),
                keep_centered,
                str(part_out),
                sw_str,
            )
            src_unchanged = sha(src_path) == str(preview.get('source_sha256') or '')
            if not src_unchanged:
                raise RuntimeError(f'源零件在改型期间哈希发生变化：{src_path.name}')
            st = str((res or {}).get('status') or 'failed')
            if st == 'verified':
                verified_count += 1
            elif st == 'needs_review':
                needs_review_count += 1
            else:
                failed_count += 1
            results.append({
                'part_name': src_path.name,
                'source': str(src_path),
                'dimension': item['dimension'],
                'before_total_mm': item['before_total_mm'],
                'target_total_mm': item['target_total_mm'],
                'copy': (res or {}).get('copy'),
                'status': st,
                'checks': (res or {}).get('checks') or {},
                'deviations': (res or {}).get('deviations') or [],
                'error': (res or {}).get('error'),
                'source_unchanged': src_unchanged,
            })
        except Exception as exc:
            failed_count += 1
            results.append({
                'part_name': src_path.name,
                'source': str(src_path),
                'dimension': item['dimension'],
                'before_total_mm': item['before_total_mm'],
                'target_total_mm': item['target_total_mm'],
                'copy': None,
                'status': 'failed',
                'checks': {},
                'deviations': [],
                'error': str(exc),
                'source_unchanged': True,
            })

    overall_status = (
        'no_ready_items'
        if not results
        else ('verified' if verified_count == len(results) else ('partial' if verified_count > 0 or needs_review_count > 0 else 'failed'))
    )
    manifest: dict[str, Any] = {
        'schema_version': 1,
        'status': overall_status,
        'out_dir': str(out_root),
        'delta_mm': plan.get('delta_mm'),
        'target_length_mm': plan.get('target_length_mm'),
        'keep_holes_centered': keep_centered,
        'executed_count': len(results),
        'verified_count': verified_count,
        'needs_review_count': needs_review_count,
        'failed_count': failed_count,
        'skipped_count': len(skipped),
        'results': results,
        'skipped': skipped,
        'production_approved': False,
    }
    manifest_path = out_root / 'batch_resize_manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    manifest['manifest_path'] = str(manifest_path)
    return manifest
