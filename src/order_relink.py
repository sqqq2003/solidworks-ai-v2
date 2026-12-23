"""Prepare and apply reference repairs to a fresh SolidWorks model copy."""
from collections import Counter
from pathlib import Path
from shutil import copyfile

from cad_checkpoint import digest_file
from drawing_review import atomic_json
from design_review.impact import review_digest

MODEL_SUFFIXES = {'.sldasm', '.sldprt'}


def _allowed(path, roots):
    return any(path.is_relative_to(root) for root in roots)


def propose_order_relink(report, assembly_row, standard_library=None):
    """Pin the selected original and unique name candidates from the order scan."""
    order = Path(report['order_folder']).resolve(strict=True)
    roots = [order]
    if standard_library:
        roots.append(Path(standard_library).resolve(strict=True))
    source = Path(assembly_row['path']).resolve(strict=True)
    if source.suffix.casefold() != '.sldasm' or not source.is_relative_to(order):
        raise ValueError('请选择订单内的总装文件')
    audit = assembly_row.get('reference_audit')
    if (not audit or not audit.get('dependency_count')
            or Path(audit['assembly_path']).resolve() != source):
        raise ValueError('请先读取这份总装的 SolidWorks 引用')
    if assembly_row.get('source_sha256') != digest_file(source):
        raise ValueError('总装在预检之后已变化，请重新预检')
    candidates, unresolved, assembly_hashes = {}, [], {}
    audited = {Path(row['path']).resolve(): row for row in report['files']
               if row.get('reference_audit') and row.get('source_sha256')}
    audited[source] = assembly_row
    pending = [source]
    while pending:
        owner = pending.pop()
        if owner in assembly_hashes:
            continue
        row = audited[owner]
        checksum = row['source_sha256']
        if digest_file(owner) != checksum:
            raise ValueError('子装配在预检后已变化，请重新预检：' + owner.name)
        assembly_hashes[owner] = checksum
        references = row['reference_audit']
        for entry in references['present_references']:
            intact = Path(entry['path']).resolve()
            if intact in audited:
                pending.append(intact)
        for entry in references['missing_references']:
            old = Path(entry['path'])
            if not old.is_absolute() or old.suffix.casefold() not in MODEL_SUFFIXES:
                unresolved.append({'path': str(old), 'owner': str(owner),
                                   'reason': '保存路径或文件类型不明确'})
                continue
            key = str(old).casefold()
            choices = set()
            for name in entry.get('same_name_candidates', []) + entry.get('standard_library_candidates', []):
                path = Path(name).resolve()
                if (_allowed(path, roots) and path.is_file() and path.stat().st_size
                        and path.name.casefold() == old.name.casefold()):
                    choices.add(path)
            if len(choices) != 1:
                unresolved.append({'path': str(old), 'owner': str(owner),
                                   'reason': '存在多个同名候选' if choices else '没有可信候选',
                                   'candidates': sorted(str(path) for path in choices)})
                continue
            candidate = choices.pop()
            if key not in candidates:
                candidates[key] = {'old_path': str(old), 'path': str(candidate),
                                   'sha256': digest_file(candidate), 'owners': []}
            if candidates[key]['path'] != str(candidate):
                raise ValueError('同一保存路径在不同装配中指向不同候选：' + str(old))
            candidates[key]['owners'].append(str(owner))
            if candidate in audited:
                pending.append(candidate)
    proposal = {'schema_version': 1, 'source_assembly': str(source),
                'source_sha256': assembly_row['source_sha256'], 'order_folder': str(order),
                'allowed_roots': [str(root) for root in roots], 'candidates': candidates,
                'audited_assemblies': {str(path): checksum for path, checksum in assembly_hashes.items()},
                'unresolved': unresolved, 'production_approved': False}
    return {**proposal, 'plan_sha256': review_digest(proposal)}


def _stored_paths(app, source):
    values = list(app.GetDocumentDependencies2(str(source), False, False, False) or ())
    if len(values) % 2:
        raise RuntimeError(f'引用读取不完整：{source.name}')
    return tuple(dict.fromkeys(str(value) for value in values[1::2]))


def _build_work_copy(app, lease, plan, output):
    from sw_session import require_model_write

    source = Path(plan['source_assembly'])
    roots = [Path(value) for value in plan['allowed_roots']]
    selected = plan['candidates']
    models = {source: plan['source_sha256']}
    refs, unresolved, replacements, copies = {}, [], [], {}
    pending = [source]
    while pending:
        owner = pending.pop()
        audited_checksum = plan['audited_assemblies'].get(str(owner))
        if audited_checksum and models[owner] != audited_checksum:
            raise ValueError('装配已变化，请重新生成重链方案：' + owner.name)
        refs[owner] = {}
        for raw in _stored_paths(app, owner):
            old = Path(raw)
            approved = selected.get(str(old).casefold())
            if approved and str(owner) not in approved['owners']:
                approved = None
            target = old.resolve() if old.is_absolute() else None
            if not target or not target.is_file():
                target = Path(approved['path']).resolve(strict=True) if approved else None
            if (not target or old.suffix.casefold() not in MODEL_SUFFIXES
                    or target.suffix.casefold() != old.suffix.casefold() or not _allowed(target, roots)):
                unresolved.append({'owner': str(owner), 'old_path': raw,
                                   'reason': '缺件、路径不在选定范围内或文件类型未支持'})
                continue
            if target not in models:
                models[target] = digest_file(target)
                pending.append(target)
            if approved and (target != Path(approved['path']) or models[target] != approved['sha256']):
                raise RuntimeError(f'获确认的引用候选已变化：{old}')
            refs[owner][raw] = target

    same_names = Counter(path.name.casefold() for path in models)
    output.mkdir(exist_ok=False)
    receipt = {'schema_version': 1, 'status': 'copy_in_progress', 'plan_sha256': plan['plan_sha256'],
               'source_assembly': str(source), 'remaining_references': unresolved,
               'approval_scope': 'work_copy_only', 'changes': replacements, 'production_approved': False}
    receipt_path = output / '重链回执.json'
    atomic_json(receipt_path, receipt, exclusive=True)
    try:
        for index, (path, baseline) in enumerate(models.items(), 1):
            directory = output / f'{index:04d}' if same_names[path.name.casefold()] > 1 else output
            directory.mkdir(exist_ok=True)
            copy = directory / path.name
            copyfile(path, copy)
            if digest_file(copy) != baseline:
                raise RuntimeError(f'复制期间来源已变化：{path.name}')
            copies[path] = copy
        for owner, bindings in refs.items():
            for old, target in bindings.items():
                require_model_write(lease)
                succeeded = bool(app.ReplaceReferencedDocument(str(copies[owner]), old, str(copies[target])))
                replacements.append({'owner': str(copies[owner]), 'old_path': old,
                                     'target': str(copies[target]), 'api_returned_success': succeeded})
                if not succeeded:
                    raise RuntimeError(f'SolidWorks 未接受重链：{owner.name} → {Path(old).name}')
        copied_paths = set(copies.values())
        for owner, bindings in refs.items():
            saved = set()
            for raw in _stored_paths(app, copies[owner]):
                path = Path(raw)
                if path.is_absolute():
                    saved.add(path.resolve())
                    if path.resolve() in copied_paths:
                        continue
                if not any(row['owner'] == str(owner) and row['old_path'] == raw for row in unresolved):
                    unresolved.append({'owner': str(owner), 'old_path': raw,
                                       'reason': '副本读回发现未隔离引用'})
            for old, target in bindings.items():
                if copies[target] not in saved or Path(old).resolve() in saved:
                    raise RuntimeError(f'重链保存路径读回不一致：{owner.name} → {Path(old).name}')
        for path, baseline in models.items():
            if digest_file(path) != baseline:
                raise RuntimeError(f'来源哈希变化：{path.name}')
        collisions = sorted(name for name, count in same_names.items() if count > 1)
        if collisions:
            receipt['duplicate_model_names'] = collisions
        copy_assembly = copies[source]
        complete = not unresolved and not collisions and bool(refs[source])
        copy_inventory = {str(path): digest_file(path) for path in copies.values()}
        receipt.update(status='ready_for_master_review' if complete else 'partial_copy_requires_review',
                       copy_assembly=str(copy_assembly), source_sha256=plan['source_sha256'],
                       copy_sha256=copy_inventory[str(copy_assembly)], copy_inventory=copy_inventory,
                       original_files_unchanged=True,
                       source_inventory={str(path): checksum for path, checksum in models.items()},
                       master_registration={'status': 'pending_review', 'configuration': None,
                                            'parameters': [], 'native_mates_verified': False})
    except Exception as error:
        receipt.update(status='copy_failed', error=str(error))
        atomic_json(receipt_path, receipt)
        raise
    atomic_json(receipt_path, receipt)
    return receipt


def run_order_relink(plan, directory, sw_exe, *, approved_sha256):
    from sw_owned_launch import owned_solidworks
    from sw_session import require_model_write, run_on_task_sta
    from solidworks_generator import _as_interface, ensure_solidworks_typelib

    body = {key: value for key, value in plan.items() if key != 'plan_sha256'}
    if review_digest(body) != approved_sha256 or plan['plan_sha256'] != approved_sha256:
        raise ValueError('请确认当前重链方案')
    if not directory or not sw_exe:
        raise ValueError('请选择新副本目录和 SolidWorks 程序')
    output = Path(directory).resolve()
    roots = [Path(value) for value in plan['allowed_roots']]
    if _allowed(output, roots) or output.exists() or not output.parent.is_dir():
        raise ValueError('请选择订单与标准件库以外的新副本目录')

    def job():
        with owned_solidworks(Path(sw_exe)) as binding:
            lease = require_model_write()
            app = _as_interface(ensure_solidworks_typelib(), binding.app, 'ISldWorks')
            lease.note_bound_application(app)
            return _build_work_copy(app, lease, plan, output)

    return run_on_task_sta(job, timeout=600, task_name='order-work-copy-relink')


def verify_relinked_master(receipt):
    if receipt['status'] != 'ready_for_master_review':
        raise ValueError('副本仍有未隔离引用或重名件')
    for model, checksum in receipt['copy_inventory'].items():
        if digest_file(model) != checksum:
            raise ValueError('副本文件已变化，请重新核对引用：' + Path(model).name)
    return receipt['copy_assembly']
