"""Read-only inventory and triage of an engineering order directory."""
from collections import Counter
from pathlib import Path

FORMATS = {'.dxf': 'dxf', '.dwg': 'dwg', '.sldprt': 'part', '.sldasm': 'assembly', '.slddrw': 'drawing'}
FOLDERS = {'钣金': 'sheet', '车件': 'turned', '车削件': 'turned', '方管': 'tube', '滚筒': 'roller',
           '焊件': 'weldment', '总装': 'assembly'}


def inspect_order(directory, converted_directory=None, *, check_native=False, standard_directory=None,
                  sw_exe=None):
    from dxf_overview import inspect_dxf

    root = Path(directory).expanduser().resolve(strict=True)
    if not root.is_dir():
        raise ValueError('请选择订单文件夹')
    converted = {}
    if converted_directory:
        support = Path(converted_directory).expanduser().resolve(strict=True)
        if not support.is_dir():
            raise ValueError('请选择已转换的 DXF 文件夹')
        for path in sorted(support.glob('*.dxf')):
            if path.is_file():
                converted.setdefault(path.stem.casefold(), []).append(path.resolve())

    files = []
    for path in sorted(root.rglob('*')):
        kind = FORMATS.get(path.suffix.casefold())
        if not kind or path.name.startswith('~$') or not path.is_file():
            continue
        relative = path.relative_to(root)
        category = next((FOLDERS[name] for name in reversed(relative.parts[:-1]) if name in FOLDERS), None)
        row = {'path': str(path), 'relative': str(relative), 'format': kind, 'category_hint': category,
               'issues': [], 'preview_dxf': None, 'status': 'inventory_only'}
        files.append(row)
        if not path.resolve().is_relative_to(root):
            row.update(status='needs_review', issues=['文件链接指向订单目录外'])
            continue
        if kind == 'assembly':
            row.update(status='needs_review', issues=['需要 SolidWorks 核对配置和引用'])
        if kind not in {'dwg', 'dxf'}:
            continue
        if kind == 'dxf':
            candidate = path
        else:
            matches = converted.get(path.stem.casefold(), [])
            if len(matches) != 1:
                row.update(status='needs_review', issues=['需关联已转换 DXF' if not matches else '同名 DXF 有多份，需选择'])
                continue
            candidate = matches[0]
            row['issues'].append('按同名匹配到转换副本，转换来源待人工核对')
        row['preview_dxf'] = str(candidate)
        try:
            evidence = inspect_dxf(candidate)
            understanding = evidence['understanding']
            row['dxf_sha256'] = evidence['sha256']
            row['detectors'] = evidence['detectors']
            if evidence['unit_label'] != 'mm':
                row['issues'].append('毫米单位未确认')
            regions = understanding.get('region_summary', {})
            if regions.get('thickness_conflict_count'):
                row['issues'].append(f"{regions['thickness_conflict_count']} 个区域存在板厚冲突")
            if evidence['recognition_errors']:
                row['issues'].append('部分类型识别失败')
            row['notes'] = evidence.get('unresolved_process_notes', [])
            if row['notes']:
                row['issues'].append('存在需要定位的焊接或折弯注记')
            row['status'] = 'needs_review' if row['issues'] else 'dxf_review_available'
        except Exception as error:
            row.update(status='needs_review')
            row['issues'].append('DXF 读取失败：' + str(error))

    assemblies = [row for row in files if row['format'] == 'assembly' and
                  '文件链接指向订单目录外' not in row['issues']]
    if check_native and assemblies:
        if sw_exe:
            _inspect_assembly_owned(root, assemblies, sw_exe)
        else:
            _inspect_assembly_files(root, assemblies)
        local_models = {}
        for row in files:
            if row['format'] in {'part', 'assembly'} and Path(row['path']).resolve().is_relative_to(root):
                local_models.setdefault(Path(row['path']).name.casefold(), []).append(row['path'])
        missing = [item for row in assemblies
                   for item in row.get('reference_audit', {}).get('missing_references', [])]
        library_matches = {}
        if standard_directory:
            library = Path(standard_directory).expanduser().resolve(strict=True)
            if not library.is_dir():
                raise ValueError('请选择标准件库文件夹')
            names = {Path(item['path']).name.casefold() for item in missing}
            for file in sorted(library.rglob('*')):
                name = file.name.casefold()
                if name in names and file.is_file() and file.resolve().is_relative_to(library):
                    library_matches.setdefault(name, []).append(str(file.resolve()))
        for item in missing:
            name = Path(item['path']).name.casefold()
            item['same_name_candidates'] = local_models.get(name, [])
            item['standard_library_candidates'] = library_matches.get(name, [])

    return {
        'schema_version': 1, 'order_folder': str(root),
        'format_counts': dict(Counter(row['format'] for row in files)),
        'folder_category_counts': dict(Counter(row['category_hint'] for row in files
                                               if row['format'] in {'part', 'assembly'} and row['category_hint'])),
        'review_count': sum(row['status'] == 'needs_review' for row in files),
        'files': files, 'native_references_verified': bool(assemblies) and all(
            row.get('reference_audit', {}).get('status') == 'all_references_present'
            and row['reference_audit']['dependency_count'] > 0 for row in assemblies
        ), 'production_approved': False,
    }


def _read_assembly_rows(app, root, rows):
    from cad_checkpoint import digest_file
    from native_assembly_acceptance import audit_assembly_references_native

    for row in rows:
        try:
            before = digest_file(row['path'])
            audit = audit_assembly_references_native(app, None, row['path'], expected_root=root)
            if digest_file(row['path']) != before:
                raise ValueError('读取引用期间总装发生变化')
            row['source_sha256'] = before
            row['reference_audit'] = audit
            row['issues'] = ['装配配置尚待核对']
            if not audit['dependency_count']:
                row['issues'].append('未读到已保存的引用清单')
            if audit['missing_count']:
                row['issues'].append(f"{audit['missing_count']} 个保存路径找不到对应文件")
            if audit['external_count']:
                row['issues'].append(f"{audit['external_count']} 个引用位于订单目录外")
        except Exception as error:
            row['issues'].append('装配引用读取失败：' + str(error))


def _inspect_assembly_owned(root, rows, executable):
    from solidworks_generator import _as_interface, ensure_solidworks_typelib
    from sw_owned_launch import owned_solidworks
    from sw_session import run_on_task_sta

    def job():
        with owned_solidworks(Path(executable)) as binding:
            app = _as_interface(ensure_solidworks_typelib(), binding.app, 'ISldWorks')
            _read_assembly_rows(app, root, rows)

    run_on_task_sta(job, timeout=300, task_name='order-dependencies-readonly')


def _inspect_assembly_files(root, rows):
    """Read stored dependencies through a running SolidWorks application."""
    try:
        import pythoncom
        import win32com.client
    except ImportError:
        for row in rows:
            row['issues'].append('本机缺少 SolidWorks 接口，未读取装配引用')
        return
    from solidworks_generator import _as_interface, ensure_solidworks_typelib

    pythoncom.CoInitialize()
    app = raw = None
    try:
        try:
            raw = win32com.client.GetActiveObject('SldWorks.Application')
            app = _as_interface(ensure_solidworks_typelib(), raw, 'ISldWorks')
        except Exception:
            for row in rows:
                row['issues'].append('未连接到运行中的 SolidWorks，未读取装配引用')
            return
        _read_assembly_rows(app, root, rows)
    finally:
        app = raw = None
        pythoncom.CoUninitialize()
