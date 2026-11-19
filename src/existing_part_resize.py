"""Preview and resize a standalone SolidWorks part through an owned work copy."""
from collections import Counter
from pathlib import Path
import json
import math
import shutil
import subprocess
import sys

from roller_variant.native import sha


def _source(path):
    path = Path(path).expanduser().resolve(strict=True)
    if not path.is_file() or path.suffix.casefold() != '.sldprt':
        raise ValueError('请选择 SolidWorks 零件（.SLDPRT）')
    return path


def _geometry(model, sw, module):
    part = sw._as_interface(module, model, 'IPartDoc')
    bodies = part.GetBodies2(sw.SW_BODY_TYPE_SOLID, False) or ()
    boxes, cylinders = [], []
    rd = sw._com_read
    for raw_body in bodies:
        faces = sw._as_interface(module, raw_body, 'IBody2').GetFaces() or ()
        if not faces:
            raise RuntimeError('实体没有可读取的面')
        for raw_face in faces:
            face = sw._as_interface(module, raw_face, 'IFace2')
            box = tuple(float(v) * 1000 for v in rd(face, 'GetBox'))
            if len(box) != 6 or not all(map(math.isfinite, box)):
                raise RuntimeError('模型包络读取失败')
            boxes.append(box)
            surface = sw._as_interface(module, rd(face, 'GetSurface'), 'ISurface')
            if rd(surface, 'IsCylinder'):
                params = rd(surface, 'CylinderParams')
                cylinders.append((abs(float(params[6])) * 2000, box))
    if not boxes or not cylinders:
        raise RuntimeError('此入口需要可读取的实体和圆柱面，以核对滚筒轴端或方管圆孔')
    lower = tuple(min(box[i] for box in boxes) for i in range(3))
    upper = tuple(max(box[i + 3] for box in boxes) for i in range(3))
    return dict(lower=lower, upper=upper, cylinders=cylinders, bodies=len(bodies), faces=len(boxes))


def _span(snapshot):
    return tuple(round(b - a, 3) for a, b in zip(snapshot['lower'], snapshot['upper']))


def _interface(snapshot, axis, centered):
    lower, upper = snapshot['lower'], snapshot['upper']
    transverse = [i for i in range(3) if i != axis]
    entries = []
    for diameter, box in snapshot['cylinders']:
        start, end = box[axis], box[axis + 3]
        # Longitudinal cylinders may grow with the part. Short faces and holes
        # retain their length and are checked against the selected axial datum.
        span = end - start
        midpoint = (start + end) / 2
        before, after = midpoint - lower[axis], upper[axis] - midpoint
        axial = ('long',) if span > 40 else (
            ('center', round(midpoint - (lower[axis] + upper[axis]) / 2, 3), round(span, 3))
            if centered else ('start' if before <= after else 'end', round(min(before, after), 3), round(span, 3))
        )
        cross = tuple(round(box[j] - lower[j % 3], 3) for i in transverse for j in (i, i + 3))
        entries.append((round(diameter, 3), cross, axial))
    return Counter(entries)


def compare_geometry(before, after, axis, target, centered):
    return {
        'length': math.isclose(_span(after)[axis], target, rel_tol=0, abs_tol=.05),
        'section': all(_span(before)[i] == _span(after)[i] for i in range(3) if i != axis),
        'topology': (before['bodies'], before['faces']) == (after['bodies'], after['faces']),
        'cylindrical_interfaces': _interface(before, axis, centered) == _interface(after, axis, centered),
    }


def resize_comparison(before, after, axis, centered):
    transverse = max((index for index in range(3) if index != axis),
                     key=lambda index: _span(before)[index])

    def project(snapshot):
        low, high = snapshot['lower'], snapshot['upper']
        longitudinal = (low[axis] + high[axis]) / 2 if centered else low[axis]
        lateral = (low[transverse] + high[transverse]) / 2
        markers = set()
        for diameter, bounds in snapshot['cylinders']:
            if bounds[axis + 3] - bounds[axis] > 40:
                continue
            x = (bounds[axis] + bounds[axis + 3]) / 2 - longitudinal
            y = (bounds[transverse] + bounds[transverse + 3]) / 2 - lateral
            markers.add((round(x, 3), round(y, 3), round(diameter, 3)))
        return {
            'bounds_mm': [round(low[axis] - longitudinal, 3), round(low[transverse] - lateral, 3),
                          round(high[axis] - longitudinal, 3), round(high[transverse] - lateral, 3)],
            'cylinder_markers': sorted(markers),
        }

    return {'axis': 'XYZ'[axis], 'transverse': 'XYZ'[transverse],
            'alignment': 'center' if centered else 'start',
            'original': project(before), 'resized': project(after)}


def _capture(model):
    import solidworks_generator as sw
    from roller_variant.native import ensure_configuration
    module = sw.ensure_solidworks_typelib()
    rd = sw._com_read
    config = rd(rd(rd(model, 'ConfigurationManager'), 'ActiveConfiguration'), 'Name')
    ensure_configuration(model, config)
    geometry = _geometry(model, sw, module)
    bounds = _span(geometry)
    axis = max(range(3), key=bounds.__getitem__)
    candidates = {}
    for feature in sw._features(model, module):
        display = rd(feature, 'GetFirstDisplayDimension')
        while display is not None:
            dimension = sw._as_interface(module, display, 'IDisplayDimension').GetDimension2(0)
            if dimension is not None:
                name = '@'.join(rd(dimension, 'FullName').split('@')[:2])
                value = float(rd(dimension, 'SystemValue')) * 1000
                if math.isclose(value, bounds[axis], rel_tol=0, abs_tol=.01):
                    candidates[name] = round(value, 3)
            display = feature.GetNextDisplayDimension(display)
    return dict(configuration=config, span_mm=bounds, axis=axis, candidates=candidates), geometry


def _native(sw_exe, operation):
    from ql5050px.native_machine import NativeMachineDriver
    from sw_owned_launch import attached_solidworks
    from sw_session import current_lease, run_on_task_sta

    def work():
        with attached_solidworks(sw_exe, require_empty=True):
            return operation(NativeMachineDriver(current_lease(), Path.cwd()))

    return run_on_task_sta(work, timeout=240, task_name='existing-part-resize')


def _read(driver, path):
    model = driver.open_document(path, readonly=True)
    try:
        return _capture(model)
    finally:
        driver.close_document(model)


def preview_part(path, sw_exe):
    source = _source(path)
    revision = sha(source)

    def preview(driver):
        if driver.guard().GetDocumentDependencies2(str(source), True, False, False):
            raise ValueError('此零件含外部依赖，请走装配副本改型')
        data, _ = _read(driver, source)
        if sha(source) != revision:
            raise RuntimeError('原件已变化，请重新预览')
        if not data['candidates']:
            raise ValueError('未找到与实体总长一致的原生尺寸，需先人工绑定')
        return {**data, 'source': str(source), 'source_sha256': revision}

    return _native(sw_exe, preview)


def resize_part(preview, dimension, target_mm, centered, output, sw_exe):
    from part_verification import assert_native_save
    from ql5050px.native_machine import read_member
    from roller_variant.native import ensure_configuration

    source = _source(preview['source'])
    target = float(target_mm)
    if not math.isfinite(target) or target <= 0 or dimension not in preview['candidates']:
        raise ValueError('请选择已预览的驱动尺寸并填写有效目标总长')
    if sha(source) != preview['source_sha256']:
        raise ValueError('原件已变化，请重新预览')
    root = Path(output).expanduser().resolve()

    def execute(driver):
        if driver.guard().GetDocumentDependencies2(str(source), True, False, False):
            raise ValueError('此零件含外部依赖，请走装配副本改型')
        root.mkdir(parents=True, exist_ok=False)
        copy = root / (source.stem + '-改长.SLDPRT')
        result = dict(source=str(source), copy=str(copy), dimension=dimension, target_mm=target,
                      source_sha256=preview['source_sha256'], centered=bool(centered), production_approved=False)
        try:
            shutil.copy2(source, copy)
            if sha(copy) != preview['source_sha256']:
                raise RuntimeError('工作副本与预览的原件不一致')
            model = driver.open_document(copy)
            try:
                ensure_configuration(model, preview['configuration'])
                state, before = _capture(model)
                if (state['span_mm'] != tuple(preview['span_mm']) or
                        any(state[key] != preview[key] for key in ('configuration', 'candidates', 'axis'))):
                    raise RuntimeError('模型尺寸或配置与预览不一致')
                parameter = model.Parameter(dimension)
                if parameter is None:
                    raise RuntimeError('驱动尺寸已无法定位')
                driver.guard()
                configurations = read_member(model, 'GetConfigurationNames') or ()
                if tuple(configurations) == (preview['configuration'],):
                    parameter.SystemValue = target / 1000
                elif int(parameter.SetSystemValue3(target / 1000, 3, [preview['configuration']])) != 0:
                    raise RuntimeError('此配置的驱动尺寸写入失败')
                if not read_member(model, 'EditRebuild3'):
                    raise RuntimeError('SolidWorks 重建失败')
                saved, errors, _ = model.Save3(1, 0, 0)
                if not saved:
                    raise RuntimeError(f'保存失败，SolidWorks 错误码 {errors}')
                assert_native_save(copy, errors)
            finally:
                driver.close_document(model)
            reopened, after = _read(driver, copy)
            checks = compare_geometry(before, after, preview['axis'], target, centered)
            checks['configuration'] = reopened['configuration'] == preview['configuration']
            checks['dimension'] = reopened['candidates'].get(dimension) == round(target, 3)
            checks['source_hash'] = sha(source) == preview['source_sha256']
            result.update(before_mm=_span(before), after_mm=_span(after), checks=checks,
                          comparison=resize_comparison(before, after, preview['axis'], centered),
                          status='verified' if all(checks.values()) else 'needs_review')
        except Exception as error:
            result.update(status='failed', error=str(error))
        if copy.exists():
            result['copy_sha256'] = sha(copy)
        (root / '原件改长复验.json').write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf8')
        return result

    return _native(sw_exe, execute)


def call_resize_worker(action, *arguments):
    """Use a fresh process for each native lease, including after preview."""
    completed = subprocess.run(
        [sys.executable, '-X', 'utf8', str(Path(__file__).resolve()), action],
        input=json.dumps(arguments, ensure_ascii=False), encoding='utf-8',
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0),
    )
    for line in reversed(completed.stdout.splitlines()):
        if line.startswith('PART_RESIZE_RESULT '):
            response = json.loads(line.removeprefix('PART_RESIZE_RESULT '))
            if 'error' in response:
                raise RuntimeError(response['error'])
            return response['result']
    raise RuntimeError(completed.stderr.strip() or '原件改型进程未返回结果')


if __name__ == '__main__':
    try:
        action = {'preview': preview_part, 'resize': resize_part}[sys.argv[1]]
        response = {'result': action(*json.load(sys.stdin))}
    except Exception as error:
        response = {'error': str(error)}
    print('PART_RESIZE_RESULT ' + json.dumps(response, ensure_ascii=False), flush=True)
