# -*- coding: utf-8 -*-
"""旧母版订单安全克隆与整单工作副本隔离重链（母版全程只读，结果保持未批准投产）。"""

from __future__ import annotations

import json
from pathlib import Path
import re
from shutil import copyfile
from typing import Any, Callable

from cad_checkpoint import digest_file

MODEL_SUFFIXES = {'.sldasm', '.sldprt'}
_INVALID_PREFIX_RE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


def _sanitize_order_prefix(raw: str) -> str:
    prefix = str(raw or '').strip()
    if not prefix:
        return ''
    if _INVALID_PREFIX_RE.search(prefix) or prefix in {'.', '..'}:
        raise ValueError(f'订单前缀包含非法文件名字符：{prefix!r}')
    return prefix


def _stored_paths(app: Any, source: Path) -> tuple[str, ...]:
    values = list(app.GetDocumentDependencies2(str(source), False, False, False) or ())
    if len(values) % 2:
        raise RuntimeError(f'读取总装引用关系不完整：{source.name}')
    return tuple(dict.fromkeys(str(v) for v in values[1::2]))


def _default_sw_relink_cloned(
    cloned_assemblies: list[Path],
    master_to_dest: dict[str, Path],
    master_root: Path,
    dest_root: Path,
    sw_exe: Path,
) -> dict[str, Any]:
    from solidworks_generator import _as_interface, ensure_solidworks_typelib
    from sw_owned_launch import owned_solidworks
    from sw_session import require_model_write, run_on_task_sta

    by_orig_name: dict[str, list[Path]] = {}
    for orig_key, dst in master_to_dest.items():
        by_orig_name.setdefault(Path(orig_key).name.casefold(), []).append(dst)

    def _job() -> dict[str, Any]:
        replaced: list[dict[str, Any]] = []
        unresolved: list[dict[str, Any]] = []
        with owned_solidworks(sw_exe) as binding:
            lease = require_model_write()
            app = _as_interface(ensure_solidworks_typelib(), binding.app, 'ISldWorks')
            lease.note_bound_application(app)
            for asm in cloned_assemblies:
                for raw in _stored_paths(app, asm):
                    old_p = Path(raw)
                    mapped = master_to_dest.get(str(old_p.resolve()).casefold()) if old_p.is_absolute() else None
                    if mapped is None and old_p.suffix.casefold() in MODEL_SUFFIXES:
                        # 仅当原始母版文件名唯一对应 1 个克隆目标时按文件名兜底匹配
                        cands = by_orig_name.get(old_p.name.casefold(), ())
                        if len(cands) == 1:
                            mapped = cands[0]
                    if mapped is None:
                        if old_p.is_absolute() and old_p.resolve().is_relative_to(dest_root):
                            continue
                        unresolved.append({'assembly': str(asm), 'old_path': raw, 'reason': '母版克隆范围内未匹配到对应新文件'})
                        continue
                    if mapped == (old_p.resolve() if old_p.is_absolute() else None):
                        continue
                    require_model_write(lease)
                    ok = bool(app.ReplaceReferencedDocument(str(asm), raw, str(mapped)))
                    replaced.append({'assembly': str(asm), 'old_path': raw, 'new_path': str(mapped), 'success': ok})
                    if not ok:
                        raise RuntimeError(f'SolidWorks 未接受引用替换：{asm.name} → {old_p.name}')

            # 写后回读检查：绝不允许还留有指向 master_root 的引用
            for asm in cloned_assemblies:
                for raw in _stored_paths(app, asm):
                    p = Path(raw)
                    if p.is_absolute() and p.resolve().is_relative_to(master_root):
                        unresolved.append({'assembly': str(asm), 'old_path': raw, 'reason': '重链回读后仍指向母版目录'})
        return {'replaced': replaced, 'unresolved': unresolved}

    return run_on_task_sta(_job, timeout=600.0, task_name='order-master-clone-relink')


def clone_order_from_master(
    master_dir: str | Path,
    destination_dir: str | Path,
    *,
    order_prefix: str = '',
    sw_exe: str | Path | None = None,
    relink_fn: Callable[[list[Path], dict[str, Path], Path, Path], dict[str, Any]] | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """将旧母版订单整包安全克隆到全新目录，并可选执行隔离引用重链。"""
    master_root = Path(master_dir).expanduser().resolve(strict=True)
    if not master_root.is_dir():
        raise ValueError(f'母版订单目录不存在：{master_dir}')
    dest_root = Path(destination_dir).expanduser().resolve()
    if dest_root == master_root or dest_root.is_relative_to(master_root) or master_root.is_relative_to(dest_root):
        raise ValueError('克隆目标目录必须独立于母版目录之外（不得互为子目录）。')
    if not dry_run and dest_root.exists():
        raise ValueError(f'克隆目标目录已存在，请选择新建目录：{dest_root}')
    if not dest_root.parent.is_dir():
        raise ValueError(f'克隆目标父目录不存在：{dest_root.parent}')

    prefix = _sanitize_order_prefix(order_prefix)
    cad_files = sorted(
        (p for p in master_root.rglob('*') if p.is_file() and p.suffix.casefold() in MODEL_SUFFIXES),
        key=lambda p: p.relative_to(master_root).as_posix().casefold(),
    )
    if not cad_files:
        raise ValueError('母版目录内未找到 .SLDASM 或 .SLDPRT 模型文件。')

    master_hashes: dict[Path, str] = {}
    plan_items: list[dict[str, Any]] = []
    seen_targets: set[str] = set()

    for src in cad_files:
        rel = src.relative_to(master_root)
        new_name = f'{prefix}-{src.name}' if prefix else src.name
        dst = dest_root / rel.parent / new_name
        key = str(dst).casefold()
        if key in seen_targets:
            raise ValueError(f'克隆重命名后目标路径发生冲突：{dst}')
        seen_targets.add(key)
        h = digest_file(src)
        master_hashes[src] = h
        plan_items.append({
            'source': str(src),
            'relative': rel.as_posix(),
            'target': str(dst),
            'format': 'assembly' if src.suffix.casefold() == '.sldasm' else 'part',
            'source_sha256': h,
        })

    if dry_run:
        return {
            'schema_version': 1,
            'status': 'dry_run',
            'master_dir': str(master_root),
            'destination_dir': str(dest_root),
            'order_prefix': prefix,
            'file_count': len(plan_items),
            'assembly_count': sum(1 for r in plan_items if r['format'] == 'assembly'),
            'part_count': sum(1 for r in plan_items if r['format'] == 'part'),
            'items': plan_items,
            'production_approved': False,
        }

    dest_root.mkdir(parents=True, exist_ok=False)
    master_to_dest: dict[str, Path] = {}
    cloned_assemblies: list[Path] = []
    for item in plan_items:
        src = Path(item['source'])
        dst = Path(item['target'])
        dst.parent.mkdir(parents=True, exist_ok=True)
        copyfile(src, dst)
        if digest_file(dst) != item['source_sha256']:
            raise RuntimeError(f'克隆期间文件校验失败：{src.name}')
        item['target_sha256'] = item['source_sha256']
        master_to_dest[str(src.resolve()).casefold()] = dst
        if item['format'] == 'assembly':
            cloned_assemblies.append(dst)

    relink_status = 'not_needed'
    replaced: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []
    if cloned_assemblies:
        if relink_fn is not None:
            relink_res = relink_fn(cloned_assemblies, master_to_dest, master_root, dest_root)
            replaced = list(relink_res.get('replaced') or ())
            unresolved = list(relink_res.get('unresolved') or ())
            relink_status = 'relinked' if not unresolved else 'partial_relink'
        elif sw_exe:
            sw_path = Path(sw_exe).expanduser().resolve(strict=True)
            relink_res = _default_sw_relink_cloned(cloned_assemblies, master_to_dest, master_root, dest_root, sw_path)
            replaced = list(relink_res.get('replaced') or ())
            unresolved = list(relink_res.get('unresolved') or ())
            relink_status = 'relinked' if not unresolved else 'partial_relink'
        else:
            relink_status = 'pending_solidworks_relink'

    master_unchanged = all(digest_file(src) == h for src, h in master_hashes.items())
    if not master_unchanged:
        raise RuntimeError('母版文件哈希在克隆后发生变化，违反只读红线。')

    # 重链后会修改副本 .SLDASM 哈希，重新计算最终哈希写入清单
    for item in plan_items:
        item['target_sha256'] = digest_file(item['target'])

    overall = (
        'ready'
        if relink_status in {'relinked', 'not_needed'}
        else ('pending_relink' if relink_status == 'pending_solidworks_relink' else 'needs_review')
    )
    manifest: dict[str, Any] = {
        'schema_version': 1,
        'status': overall,
        'relink_status': relink_status,
        'master_dir': str(master_root),
        'destination_dir': str(dest_root),
        'order_prefix': prefix,
        'file_count': len(plan_items),
        'assembly_count': len(cloned_assemblies),
        'part_count': len(plan_items) - len(cloned_assemblies),
        'replaced_references': replaced,
        'unresolved_references': unresolved,
        'master_files_unchanged': master_unchanged,
        'items': plan_items,
        'production_approved': False,
    }
    manifest_path = dest_root / 'order_clone_manifest.json'
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    manifest['manifest_path'] = str(manifest_path)
    return manifest
