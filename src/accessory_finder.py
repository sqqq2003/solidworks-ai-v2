# -*- coding: utf-8 -*-
"""选型配件查找、本地多源 3D 模型库索引、DXF/BOM 配件抽取、在线检索链接与下载入库工具。"""

from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import threading
from typing import Any, Sequence
import unicodedata
from urllib.parse import quote

from standard_component_mounting import MOUNTING_INTERFACE_CATALOG

INDEX_CACHE_VERSION = 1

SUPPORTED_MODEL_SUFFIXES: frozenset[str] = frozenset({
    '.sldprt', '.sldasm', '.step', '.stp', '.igs', '.iges', '.x_t', '.x_b',
})

_TEMPLATE_SUFFIXES: frozenset[str] = frozenset({'.sldprt', '.sldasm'})

# 本机默认探测的标准件/模板/参数库候选（不存在则跳过，绝不虚构）
DEFAULT_LIBRARY_CANDIDATES: tuple[dict[str, str], ...] = (
    {
        'id': 'factory_standard_lib',
        'label': '本厂标准件库',
        'path': r'D:\工程\滚筒工程\滚筒\标准件',
        'kind': 'local_3d',
        'probe': 'direct',
    },
    {
        'id': 'ican_toolbox',
        'label': 'IcanToolbox 模板库',
        'path': r'D:\IcanToolbox',
        'kind': 'template',
        'probe': 'ican_latest',
    },
    {
        'id': 'solidworks_toolbox',
        'label': 'SolidWorks Toolbox',
        'path': r'D:\SOLIDWORKS Data\browser',
        'kind': 'template',
        'probe': 'sw_toolbox',
    },
    {
        'id': 'airtac_3d',
        'label': 'AirTAC 3D 离线库',
        'path': r'D:\CADLib\AirTAC-3D-2026',
        'kind': 'parametric_app',
        'probe': 'airtac_cdstart',
    },
)

# SolidWorks Toolbox 精选扫描子目录（避免全盘 19 国标重复紧固件耗时与噪音）
_SW_TOOLBOX_CURATED_PATHS: tuple[tuple[str, str, str], ...] = (
    ('DIN', 'power transmission', '链轮/齿轮模板'),
    ('DIN', 'bearings', '轴承模板'),
    ('ISO', 'power transmission', '链轮/齿轮模板'),
    ('ISO', 'bearings', '轴承模板'),
    ('GB', 'power transmission', '齿轮模板'),
    ('GB', 'bearing', '轴承模板'),
    ('GB', 'bolts and studs', '紧固件模板'),
    ('GB', 'nuts', '紧固件模板'),
    ('GB', 'screws', '紧固件模板'),
    ('GB', 'washers and rings', '紧固件模板'),
    ('GB', 'pins and keys', '销键模板'),
    ('GB', 'o-rings', '密封件模板'),
    ('GB', 'seals', '密封件模板'),
    ('GB', 'structural members', '型材模板'),
    ('SKF', 'bearings', '轴承模板'),
    ('PEM Metric', '', '压铆紧固件模板'),
)

# AirTAC 23d-libs 分类与系列中文描述映射
_AIRTAC_SKIP_TOP = frozenset({'imperial_products', 'industry_catalog'})
_AIRTAC_INTERNAL_DIRS = frozenset({
    'parts', 'part', 'assembly', 'assemblies', 'accemblies', 'terminal_part',
    'g_series_bracket', 'g_series_metallic_bowl', 'accessories',
})
_AIRTAC_CONTAINER_DIRS = frozenset({
    'pneumatic_equipment', 'linear_guide', 'cylinders', 'valves', 'f_r_l_combination',
    'accessories', 'sensor', 'magnetic_coupled_rodless_cylinder',
    'aluminum_circularity_barrel', 'b02_b07_series', 'clamp_cylinder',
    'compact_cylinder', 'cylinder_accessory',
    'multi_mounting_twin_rod_and_tri_rod_cylinder', 'other_cylinder',
    'rotary_table_cylinder', 'slide_table_cylinder',
    'stainless_stell_circularity_barrel', 'stopper_cylinder', 'unclamping_cylinder',
    'air_gripper', '2_2_way_solenoid', 'air_valve', 'mechanical_valve',
    'three_above_ports', 'a_b_series', 'a_b-c_series', 'g_series', 'ga_series',
    'gp_series', 'gt_series', 'other_series', 'sm-arh_series',
    'one_touch_fittings_g_thread',
})

_AIRTAC_GROUP_LABELS: dict[str, tuple[str, str]] = {
    'magnetic_coupled_rodless_cylinder': ('无杆气缸', '磁偶无杆气缸'),
    'aluminum_circularity_barrel': ('气缸', '标准气缸'),
    'compact_cylinder': ('气缸', '薄型气缸'),
    'stainless_stell_circularity_barrel': ('气缸', '迷你不锈钢气缸'),
    'multi_mounting_twin_rod_and_tri_rod_cylinder': ('气缸', '双轴/三轴导杆气缸'),
    'slide_table_cylinder': ('气缸', '滑台气缸'),
    'air_gripper': ('气缸', '气动手指夹爪'),
    'clamp_cylinder': ('气缸', '夹紧气缸'),
    'rotary_table_cylinder': ('气缸', '旋转摆动气缸'),
    'stopper_cylinder': ('气缸', '阻挡气缸'),
    'unclamping_cylinder': ('气缸', '松夹气缸'),
    'cylinder_accessory': ('气动附件', '气缸附件'),
    'sensorswitch': ('磁性开关', '气缸磁性开关'),
    'three_above_ports': ('气动阀件', '电磁换向阀'),
    '2_2_way_solenoid': ('气动阀件', '二位二通电磁阀'),
    'air_valve': ('气动阀件', '气控阀'),
    'mechanical_valve': ('气动阀件', '机械阀/手动阀'),
    'f_r_l_combination': ('气源处理', '气源处理二联件/三联件'),
    'sensor': ('传感器', '气动压力/位移传感器'),
    'linear_guide': ('线性滑轨', '直线导轨滑块'),
}

_AIRTAC_LEAF_LABELS: dict[str, tuple[str, str]] = {
    'rmh_series': ('无杆气缸', 'AirTAC 磁偶无杆气缸 RMH 系列'),
    'rms_series': ('无杆气缸', 'AirTAC 磁偶无杆气缸 RMS 系列'),
    'rmt_series': ('无杆气缸', 'AirTAC 磁偶无杆气缸 RMT 系列'),
    'rmtl_series': ('无杆气缸', 'AirTAC 磁偶无杆气缸 RMTL 系列'),
    'sensorswitch': ('磁性开关', 'AirTAC 气缸磁性开关 SensorSwitch'),
    'sensor_switch': ('磁性开关', 'AirTAC 气缸磁性开关'),
    'speed_controllers': ('气动附件', 'AirTAC 调速阀 (ASL/NSC 节流阀)'),
    'speed_controllers_g_thread': ('气动附件', 'AirTAC G螺纹调速阀'),
    'stainless_steel_speed_controllers': ('气动附件', 'AirTAC 不锈钢调速阀'),
    'pu_tube': ('气动附件', 'AirTAC PU 聚氨酯气管'),
    'shock_absorter': ('气动附件', 'AirTAC 液压缓冲器'),
    'silencers': ('气动附件', 'AirTAC 排气消声器'),
    'silencers_g_thread': ('气动附件', 'AirTAC G螺纹消声器'),
    'stainless_steel_silencers': ('气动附件', 'AirTAC 不锈钢消声器'),
    'one_touch_fittings_g_thread': ('气动附件', 'AirTAC 快插气管接头'),
    'tube_connector': ('气动附件', 'AirTAC 气管连接接头'),
    'cylinder_joint': ('气动附件', 'AirTAC 气缸浮动接头/鱼眼接头'),
    '4v200': ('气动阀件', 'AirTAC 4V200/4V210 系列电磁阀'),
    '4v100_series': ('气动阀件', 'AirTAC 4V100 系列电磁阀'),
    '4v300_series': ('气动阀件', 'AirTAC 4V300 系列电磁阀'),
    '4v400_series': ('气动阀件', 'AirTAC 4V400 系列电磁阀'),
    'manifold': ('气动阀件', 'AirTAC 电磁阀汇流板底座'),
    'ac_bc': ('气源处理', 'AirTAC AC/BC 气源处理二联件/三联件'),
    'afc_bfc': ('气源处理', 'AirTAC AFC/BFC 过滤减压二联件'),
    'dist_series': ('传感器', 'AirTAC DIST 位移传感器'),
    'prsu_series': ('传感器', 'AirTAC PRSU 气压传感器'),
}

_STATUS_LABELS: dict[str, str] = {
    'local_ready': '✓ 本地有 3D',
    'template_or_alt': '◈ 参数库 / 模板',
    'missing': '○ 本地缺件',
}

_INVALID_PATH_CHARS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')
_NON_NORM_RE = re.compile(r'[^A-Z0-9\u4e00-\u9fff]+')
_ASCII_TOKEN_RE = re.compile(r'[A-Z0-9]+')
_VERSION_DIR_RE = re.compile(r'^v?(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\.(\d+))?$', re.IGNORECASE)

# 进程级内存索引缓存
_MEM_CACHE_LOCK = threading.Lock()
_MEM_CACHE: dict[str, tuple[str, dict[str, Any]]] = {}


def _index_cache_path() -> Path:
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
    root = Path(base) if base else Path.home()
    return root / 'SolidWorksAI' / 'accessory-index.json'


def invalidate_index_cache() -> None:
    """清空内存索引缓存并移除本地磁盘缓存文件。"""
    with _MEM_CACHE_LOCK:
        _MEM_CACHE.clear()
    try:
        cp = _index_cache_path()
        if cp.is_file():
            cp.unlink()
    except OSError:
        pass


def normalize_model_code(text: str) -> str:
    """统一大写、转换全角并去除空格/连字符/下划线/符号。"""
    raw = unicodedata.normalize('NFKC', str(text or '')).upper()
    return _NON_NORM_RE.sub('', raw)


def _extract_model_tokens(text: str) -> list[str]:
    """从文件名或查询字符串中提取规格化型号切片（如 '铝座直线轴承-SCS-25LUU' -> ['SCS25LUU', 'SCS', '25LUU']）。"""
    nfkc = unicodedata.normalize('NFKC', str(text or '')).upper()
    tokens: list[str] = []
    seen: set[str] = set()

    def _add(tok: str) -> None:
        if len(tok) >= 2 and tok not in seen:
            seen.add(tok)
            tokens.append(tok)

    # 1) 剥离中文与括号分隔后的连续 ASCII 型号段（例如 'SCS-25LUU' -> 'SCS25LUU'）
    for seg in re.findall(r'[A-Z0-9][A-Z0-9\-_]{1,32}', nfkc):
        compact = re.sub(r'[^A-Z0-9]+', '', seg)
        _add(compact)
        # 按连字符/下划线拆出相邻双段组合与单片
        parts = [p for p in re.split(r'[-_]+', seg) if p]
        for idx, p in enumerate(parts):
            _add(p)
            if idx + 1 < len(parts):
                _add(parts[idx] + parts[idx + 1])
    return tokens


def _version_sort_key(name: str) -> tuple[int, ...]:
    m = _VERSION_DIR_RE.match(name.strip())
    if not m:
        return (0,)
    return tuple(int(g) for g in m.groups() if g is not None)


def _probe_ican_root(base: Path) -> Path | None:
    if not base.is_dir():
        return None
    if (base / '标准件').is_dir() or (base / 'datas').is_dir():
        return base
    candidates: list[tuple[tuple[int, ...], str, Path]] = []
    try:
        for child in base.iterdir():
            if not child.is_dir() or child.name.startswith('.'):
                continue
            if (child / '标准件').is_dir() or (child / 'datas').is_dir():
                candidates.append((_version_sort_key(child.name), child.name.casefold(), child))
    except OSError:
        return None
    if not candidates:
        return None
    candidates.sort(key=lambda it: (it[0], it[1]), reverse=True)
    return candidates[0][2]


def _probe_airtac_root(base: Path) -> tuple[Path, Path] | None:
    if not base.is_dir():
        return None
    direct_exe = base / 'cdstart.exe'
    if direct_exe.is_file():
        return base, direct_exe
    matches: list[tuple[str, Path, Path]] = []
    try:
        for child in base.iterdir():
            if not child.is_dir() or child.name.startswith(('.', '_')):
                continue
            exe = child / 'cdstart.exe'
            if exe.is_file():
                matches.append((child.name.casefold(), child, exe))
    except OSError:
        return None
    if not matches:
        return None
    matches.sort(key=lambda it: it[0], reverse=True)
    return matches[0][1], matches[0][2]


def _quick_count_local_3d(root: Path) -> int:
    cnt = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if not d.startswith('.') and d != '__pycache__']
        for fn in filenames:
            if fn.startswith(('~$', '.')):
                continue
            if Path(fn).suffix.casefold() in SUPPORTED_MODEL_SUFFIXES:
                cnt += 1
    return cnt


def _quick_count_ican(root: Path) -> int:
    cnt = 0
    for sub_name in ('标准件', 'datas'):
        sub = root / sub_name
        if not sub.is_dir():
            continue
        for _dp, dirnames, filenames in os.walk(sub):
            dirnames[:] = [d for d in dirnames if not d.startswith('.')]
            for fn in filenames:
                if fn.startswith(('~$', '.')):
                    continue
                if Path(fn).suffix.casefold() in _TEMPLATE_SUFFIXES:
                    cnt += 1
    return cnt


def _quick_count_sw_toolbox(root: Path) -> int:
    cnt = 0
    matched_curated = False
    for std, sub, _cat in _SW_TOOLBOX_CURATED_PATHS:
        target = root / std / sub if sub else root / std
        if not target.is_dir():
            continue
        matched_curated = True
        for _dp, dirnames, filenames in os.walk(target):
            dirnames[:] = [d for d in dirnames if not d.startswith('.')]
            for fn in filenames:
                if not fn.startswith(('~$', '.')) and Path(fn).suffix.casefold() in _TEMPLATE_SUFFIXES:
                    cnt += 1
    if not matched_curated:
        for _dp, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith('.')]
            for fn in filenames:
                if not fn.startswith(('~$', '.')) and Path(fn).suffix.casefold() in _TEMPLATE_SUFFIXES:
                    cnt += 1
                    if cnt >= 400:
                        return cnt
    return cnt


def _iter_airtac_series_dirs(app_root: Path) -> list[tuple[Path, tuple[str, ...]]]:
    libs_root = app_root / 'data' / '23d-libs' / 'airtac'
    if not libs_root.is_dir():
        return []
    results: list[tuple[Path, tuple[str, ...]]] = []

    def _walk(cur: Path, rel_parts: tuple[str, ...]) -> None:
        depth = len(rel_parts)
        if depth > 4:
            return
        try:
            subdirs = sorted(
                (p for p in cur.iterdir() if p.is_dir() and not p.name.startswith('.')),
                key=lambda p: p.name.casefold(),
            )
        except OSError:
            return

        if depth == 0:
            for sd in subdirs:
                if sd.name.casefold() in {'pneumatic_equipment', 'linear_guide'}:
                    _walk(sd, (sd.name,))
            return

        top = rel_parts[0].casefold()
        name_low = cur.name.casefold()
        if top == 'linear_guide':
            if depth == 1:
                for sd in subdirs:
                    _walk(sd, rel_parts + (sd.name,))
            elif depth == 2:
                results.append((cur, rel_parts))
            return

        # pneumatic_equipment
        if depth == 1:
            for sd in subdirs:
                if sd.name.casefold() not in _AIRTAC_SKIP_TOP:
                    _walk(sd, rel_parts + (sd.name,))
            return

        meaningful_children = [
            sd for sd in subdirs
            if sd.name.casefold() not in _AIRTAC_INTERNAL_DIRS
        ]
        if depth == 2:
            for sd in subdirs:
                if sd.name.casefold() not in _AIRTAC_INTERNAL_DIRS:
                    _walk(sd, rel_parts + (sd.name,))
            return

        if depth == 3:
            if name_low in _AIRTAC_CONTAINER_DIRS and meaningful_children:
                for sd in meaningful_children:
                    _walk(sd, rel_parts + (sd.name,))
            else:
                results.append((cur, rel_parts))
            return

        if depth == 4:
            if name_low not in _AIRTAC_INTERNAL_DIRS:
                results.append((cur, rel_parts))

    _walk(libs_root, ())
    return results


def _discover_libraries_internal(
    extra_roots: Sequence[str | Path] = (),
    *,
    with_counts: bool = True,
) -> list[dict[str, Any]]:
    """探测本机真实存在的标准件库、模板库与 AirTAC 离线参数库（不存在则跳过，绝不虚构）。"""
    libraries: list[dict[str, Any]] = []
    seen_paths: set[str] = set()

    def _register(
        *,
        lib_id: str,
        label: str,
        path: Path,
        kind: str,
        file_count_hint: int,
        launcher_path: str = '',
    ) -> None:
        resolved = path.resolve()
        key = str(resolved).casefold()
        if key in seen_paths:
            return
        seen_paths.add(key)
        libraries.append({
            'id': lib_id,
            'label': label,
            'path': str(resolved),
            'kind': kind,
            'file_count_hint': int(file_count_hint),
            'launcher_path': launcher_path,
        })

    for cand in DEFAULT_LIBRARY_CANDIDATES:
        raw_p = Path(cand['path'])
        probe = cand.get('probe', 'direct')
        if probe == 'direct':
            if raw_p.is_dir():
                _register(
                    lib_id=cand['id'],
                    label=cand['label'],
                    path=raw_p,
                    kind=cand['kind'],
                    file_count_hint=_quick_count_local_3d(raw_p) if with_counts else 0,
                )
        elif probe == 'ican_latest':
            ican_dir = _probe_ican_root(raw_p)
            if ican_dir is not None:
                _register(
                    lib_id=cand['id'],
                    label=cand['label'],
                    path=ican_dir,
                    kind='template',
                    file_count_hint=_quick_count_ican(ican_dir) if with_counts else 0,
                )
        elif probe == 'sw_toolbox':
            if raw_p.is_dir():
                _register(
                    lib_id=cand['id'],
                    label=cand['label'],
                    path=raw_p,
                    kind='template',
                    file_count_hint=_quick_count_sw_toolbox(raw_p) if with_counts else 0,
                )
        elif probe == 'airtac_cdstart':
            found = _probe_airtac_root(raw_p)
            if found is not None:
                app_dir, launcher = found
                series_cnt = len(_iter_airtac_series_dirs(app_dir)) if with_counts else 0
                _register(
                    lib_id=cand['id'],
                    label=cand['label'],
                    path=app_dir,
                    kind='parametric_app',
                    file_count_hint=series_cnt,
                    launcher_path=str(launcher.resolve()),
                )

    extra_idx = 0
    for item in extra_roots or ():
        if not item:
            continue
        p = Path(str(item)).expanduser()
        if not p.is_dir():
            continue
        resolved = p.resolve()
        if str(resolved).casefold() in seen_paths:
            continue
        extra_idx += 1
        airtac_found = _probe_airtac_root(resolved)
        if airtac_found is not None and (airtac_found[0] / 'data' / '23d-libs' / 'airtac').is_dir():
            app_dir, launcher = airtac_found
            _register(
                lib_id=f'extra_airtac_{extra_idx}',
                label=f'AirTAC 离线库 ({app_dir.name})',
                path=app_dir,
                kind='parametric_app',
                file_count_hint=len(_iter_airtac_series_dirs(app_dir)) if with_counts else 0,
                launcher_path=str(launcher.resolve()),
            )
            continue
        _register(
            lib_id=f'extra_local_{extra_idx}',
            label=f'本厂标准件库 ({resolved.name})' if resolved.name else '本厂标准件库',
            path=resolved,
            kind='local_3d',
            file_count_hint=_quick_count_local_3d(resolved) if with_counts else 0,
        )

    return libraries


def discover_local_libraries(extra_roots: Sequence[str | Path] = ()) -> list[dict[str, Any]]:
    """自动探测本机真实存在的标准件库、模板库与 AirTAC 离线参数库（不存在则跳过，绝不虚构）。"""
    return _discover_libraries_internal(extra_roots=extra_roots, with_counts=True)


def _infer_local_category(rel_path: Path, stem: str) -> str:
    if len(rel_path.parts) > 1:
        top = rel_path.parts[0].strip()
        if top:
            return top
    low = stem.casefold()
    if any(k in low for k in ('scs', 'lm25', 'lmf', 'hgh', 'hgr', '滑块', '导轨')):
        return '滑块/直线轴承'
    if any(k in low for k in ('轴承', 'ucp', 'ucf', 'kfl', '600', '620', '690', 'na49')):
        return '轴承'
    if any(k in low for k in ('电机', 'gh22', 'cv18', 'p90', '5rk', 'motor')):
        return '电机'
    if any(k in low for k in ('气缸', '无杆', 'my1b', 'cy3b', 'bsc', 'sau', 'mac', 'ma25', 'ma32', 'ma40', 'sc40', 'sc50')):
        return '气缸'
    if any(k in low for k in ('shf', '轴支座')):
        return '轴支座'
    if any(k in low for k in ('链轮', '链条', '06b', '08b', '08a')):
        return '链轮链条'
    if any(k in low for k in ('sensor', '传感器', '光电', '接近开关')):
        return '传感器'
    if any(k in low for k in ('滚筒', 'roller')):
        return '滚筒'
    if any(k in low for k in ('皮带', '同步带', 'htd')):
        return '皮带'
    if any(k in low for k in ('电磁阀', '4v210', '调速阀', 'asl', '二联件')):
        return '气动阀件'
    return '外购标准件'


def _scan_local_3d_entries(lib: dict[str, Any]) -> list[dict[str, Any]]:
    root = Path(lib['path'])
    entries: list[dict[str, Any]] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if not d.startswith('.') and d != '__pycache__')
        dp = Path(dirpath)
        for fn in sorted(filenames):
            if fn.startswith(('~$', '.')):
                continue
            fp = dp / fn
            suf = fp.suffix.casefold()
            if suf not in SUPPORTED_MODEL_SUFFIXES:
                continue
            rel = fp.relative_to(root)
            stem = fp.stem
            # 去掉多重后缀如 .stp.SLDPRT 中的 .stp，让名称更干净同时保留原 path
            clean_stem = re.sub(r'\.(?:stp|step|igs|iges|x_t|x_b)$', '', stem, flags=re.IGNORECASE)
            cat = _infer_local_category(rel, clean_stem)
            entries.append({
                'name': clean_stem,
                'stem': stem,
                'norm_code': normalize_model_code(clean_stem),
                'path': str(fp),
                'suffix': suf,
                'category': cat,
                'library_id': lib['id'],
                'library_label': lib['label'],
                'kind': 'local_3d',
                'launcher_path': '',
            })
    return entries


def _infer_ican_category(rel: Path, stem: str) -> str:
    parts_txt = '/'.join(rel.parts[:-1])
    if '链轮链条' in parts_txt or any(k in stem for k in ('链轮', '链条')):
        return '链轮链条'
    if '齿轮' in parts_txt or '齿轮' in stem or '齿条' in stem:
        return '齿轮模板'
    if '弹簧' in parts_txt or '簧' in stem:
        return '弹簧模板'
    if '导向轴' in parts_txt:
        return '导向轴模板'
    if '角码' in parts_txt or '型材连接件' in parts_txt:
        return '铝型材连接件'
    if any(k in stem for k in ('螺钉', '螺栓', '螺母', '垫', '销')):
        return '紧固件模板'
    return '模板标准件'


def _scan_template_entries(lib: dict[str, Any]) -> list[dict[str, Any]]:
    root = Path(lib['path'])
    entries: list[dict[str, Any]] = []
    lib_id = lib['id']

    if lib_id == 'ican_toolbox' or (root / '标准件').is_dir():
        for sub_name in ('标准件', 'datas'):
            sub = root / sub_name
            if not sub.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(sub):
                dirnames[:] = sorted(d for d in dirnames if not d.startswith('.'))
                dp = Path(dirpath)
                for fn in sorted(filenames):
                    if fn.startswith(('~$', '.')):
                        continue
                    fp = dp / fn
                    suf = fp.suffix.casefold()
                    if suf not in _TEMPLATE_SUFFIXES:
                        continue
                    rel = fp.relative_to(root)
                    cat = _infer_ican_category(rel, fp.stem)
                    entries.append({
                        'name': f'{fp.stem} ({cat})' if cat not in fp.stem else fp.stem,
                        'stem': fp.stem,
                        'norm_code': normalize_model_code(fp.stem),
                        'path': str(fp),
                        'suffix': suf,
                        'category': cat,
                        'library_id': lib_id,
                        'library_label': lib['label'],
                        'kind': 'template',
                        'launcher_path': '',
                    })
        return entries

    # SolidWorks Toolbox 精选扫描
    matched_curated = False
    for std, sub, cat in _SW_TOOLBOX_CURATED_PATHS:
        target = root / std / sub if sub else root / std
        if not target.is_dir():
            continue
        matched_curated = True
        for dirpath, dirnames, filenames in os.walk(target):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith('.'))
            dp = Path(dirpath)
            for fn in sorted(filenames):
                if fn.startswith(('~$', '.')):
                    continue
                fp = dp / fn
                suf = fp.suffix.casefold()
                if suf not in _TEMPLATE_SUFFIXES:
                    continue
                low_stem = fp.stem.casefold()
                if 'chain wheel' in low_stem:
                    item_cat = '链轮链条'
                elif 'gear' in low_stem or 'rack' in low_stem:
                    item_cat = '齿轮模板'
                elif 'bearing' in low_stem:
                    item_cat = '轴承模板'
                else:
                    item_cat = cat
                entries.append({
                    'name': f'{std} · {fp.stem}',
                    'stem': fp.stem,
                    'norm_code': normalize_model_code(fp.stem),
                    'path': str(fp),
                    'suffix': suf,
                    'category': item_cat,
                    'library_id': lib_id,
                    'library_label': lib['label'],
                    'kind': 'template',
                    'launcher_path': '',
                })

    if not matched_curated:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith('.'))
            dp = Path(dirpath)
            if len(dp.relative_to(root).parts) > 3:
                dirnames[:] = []
                continue
            for fn in sorted(filenames):
                if fn.startswith(('~$', '.')):
                    continue
                fp = dp / fn
                suf = fp.suffix.casefold()
                if suf not in _TEMPLATE_SUFFIXES:
                    continue
                entries.append({
                    'name': fp.stem,
                    'stem': fp.stem,
                    'norm_code': normalize_model_code(fp.stem),
                    'path': str(fp),
                    'suffix': suf,
                    'category': '模板标准件',
                    'library_id': lib_id,
                    'library_label': lib['label'],
                    'kind': 'template',
                    'launcher_path': '',
                })
                if len(entries) >= 400:
                    return entries
    return entries


def _scan_airtac_entries(lib: dict[str, Any]) -> list[dict[str, Any]]:
    app_root = Path(lib['path'])
    launcher = str(lib.get('launcher_path') or '')
    entries: list[dict[str, Any]] = []
    for sdir, rel_parts in _iter_airtac_series_dirs(app_root):
        leaf_raw = rel_parts[-1]
        leaf_low = leaf_raw.casefold()
        clean_series = re.sub(r'_series$', '', leaf_raw, flags=re.IGNORECASE).upper()

        if leaf_low in _AIRTAC_LEAF_LABELS:
            cat, display_name = _AIRTAC_LEAF_LABELS[leaf_low]
        else:
            cat = '气动件'
            grp_desc = '气动系列'
            for part in reversed(rel_parts[:-1]):
                pl = part.casefold()
                if pl in _AIRTAC_GROUP_LABELS:
                    cat, grp_desc = _AIRTAC_GROUP_LABELS[pl]
                    break
            display_name = f'AirTAC {grp_desc} {clean_series}'

        entries.append({
            'name': display_name,
            'stem': clean_series,
            'norm_code': normalize_model_code(clean_series),
            'path': str(sdir),
            'suffix': '.3db',
            'category': cat,
            'library_id': lib['id'],
            'library_label': lib['label'],
            'kind': 'parametric_app',
            'launcher_path': launcher,
        })
    return entries


def _compute_libraries_fingerprint(libraries: list[dict[str, Any]]) -> str:
    """计算库路径与目录 mtime 指纹（local_3d 校验两层目录 mtime 以捕捉新导入模型）。"""
    parts: list[str] = [f'v{INDEX_CACHE_VERSION}']
    for lib in libraries:
        p = Path(lib['path'])
        mtimes: list[str] = []
        try:
            mtimes.append(str(p.stat().st_mtime_ns))
            if lib['kind'] == 'local_3d':
                for child in sorted(p.iterdir(), key=lambda c: c.name.casefold()):
                    if child.is_dir() and not child.name.startswith('.'):
                        try:
                            mtimes.append(f'{child.name}:{child.stat().st_mtime_ns}')
                        except OSError:
                            pass
            elif lib['kind'] == 'template':
                for sub_name in ('标准件', 'datas', 'DIN', 'ISO', 'GB'):
                    sd = p / sub_name
                    if sd.is_dir():
                        try:
                            mtimes.append(f'{sub_name}:{sd.stat().st_mtime_ns}')
                        except OSError:
                            pass
        except OSError:
            mtimes.append('missing')
        parts.append(f"{lib['id']}|{lib['kind']}|{lib['path']}|{'/'.join(mtimes)}")
    return '||'.join(parts)


def _cache_key_for(extra_roots: Sequence[str | Path]) -> str:
    norm_extra = tuple(str(Path(str(r)).expanduser().resolve()).casefold() for r in (extra_roots or ()) if str(r).strip())
    cand_sig = tuple(c['path'].casefold() for c in DEFAULT_LIBRARY_CANDIDATES)
    return json.dumps({'c': cand_sig, 'e': norm_extra}, ensure_ascii=False, sort_keys=True)


def build_accessory_index(
    extra_roots: Sequence[str | Path] = (),
    *,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """扫描本机多源标准件/模板/AirTAC 库并构建索引（带内存 + 本地 JSON 缓存，mtime 自动校验）。"""
    libraries = _discover_libraries_internal(extra_roots=extra_roots, with_counts=False)
    fp = _compute_libraries_fingerprint(libraries)
    mem_key = _cache_key_for(extra_roots)

    if not force_refresh:
        with _MEM_CACHE_LOCK:
            cached = _MEM_CACHE.get(mem_key)
            if cached is not None and cached[0] == fp:
                return cached[1]
        cp = _index_cache_path()
        if cp.is_file():
            try:
                disk = json.loads(cp.read_text(encoding='utf-8'))
                if (
                    isinstance(disk, dict)
                    and disk.get('version') == INDEX_CACHE_VERSION
                    and disk.get('fingerprint') == fp
                    and isinstance(disk.get('payload'), dict)
                ):
                    payload = disk['payload']
                    with _MEM_CACHE_LOCK:
                        _MEM_CACHE[mem_key] = (fp, payload)
                    return payload
            except Exception:
                pass

    entries: list[dict[str, Any]] = []
    for lib in libraries:
        kind = lib['kind']
        if kind == 'local_3d':
            lib_entries = _scan_local_3d_entries(lib)
        elif kind == 'template':
            lib_entries = _scan_template_entries(lib)
        elif kind == 'parametric_app':
            lib_entries = _scan_airtac_entries(lib)
        else:
            lib_entries = []
        lib['file_count_hint'] = len(lib_entries)
        entries.extend(lib_entries)

    local_3d_cnt = sum(1 for e in entries if e['kind'] == 'local_3d')
    template_cnt = sum(1 for e in entries if e['kind'] == 'template')
    parametric_cnt = sum(1 for e in entries if e['kind'] == 'parametric_app')

    payload: dict[str, Any] = {
        'libraries': libraries,
        'entries': entries,
        'stats': {
            'total_entries': len(entries),
            'local_3d_count': local_3d_cnt,
            'template_count': template_cnt,
            'parametric_count': parametric_cnt,
        },
    }

    with _MEM_CACHE_LOCK:
        _MEM_CACHE[mem_key] = (fp, payload)
    try:
        cp = _index_cache_path()
        cp.parent.mkdir(parents=True, exist_ok=True)
        cp.write_text(
            json.dumps(
                {'version': INDEX_CACHE_VERSION, 'fingerprint': fp, 'payload': payload},
                ensure_ascii=False,
            ),
            encoding='utf-8',
        )
    except OSError:
        pass

    return payload


# 型号家族与跨品牌替代规则
_EURO_CHAIN_RE = re.compile(r'^(?:06B|08B|10B|12B|16B)\d*$')
_ANSI_CHAIN_RE = re.compile(r'^(?:08A|10A|12A|16A|20A)\d*$')
_RODLESS_CODE_RE = re.compile(r'^(?:MY1[BMH]|CY3[BR])\d*')
_AIRTAC_RODLESS_STEMS = frozenset({'RMH', 'RMS', 'RMT', 'RMTL'})
_SOLENOID_4V_RE = re.compile(r'^4V([1234])\d{2}')
_SPECIFIC_MODEL_RE = re.compile(r'(?:[A-Z]+\d+[A-Z0-9]*|\d+[A-Z]+[A-Z0-9]*)')

# 中文品类同义词 -> (触发词, 匹配 entry category/name 的词条, 说明)
_CATEGORY_SYNONYMS: tuple[tuple[tuple[str, ...], tuple[str, ...], str], ...] = (
    (('电机', '减速机', '马达', 'gearmotor', 'motor'), ('电机', '减速', 'cv18', 'p90', '5rk', 'gh22'), '命中电机分类'),
    (('无杆气缸', '无杆缸', 'rodless'), ('无杆气缸', '无杆', 'rmh', 'rms', 'rmt', 'rmtl', 'my1b', 'cy3b'), '命中无杆气缸分类'),
    (('气缸', 'cylinder'), ('气缸', '无杆气缸', 'bsc', 'sau', 'mac', 'ma25', 'ma32', 'ma40', 'sc'), '命中气缸分类'),
    (('滑块', '直线滑块', '直线轴承', '导轨', '滑轨', 'slider', 'carriage', 'linear'), ('线性滑轨', '滑块', '直线轴承', 'scs', 'hgh', 'hgr', 'lm25', 'lrm', 'lrw', 'lsh', 'lsd', 'lsqh', 'lgc'), '命中直线滑块/导轨分类'),
    (('轴承', 'bearing'), ('轴承', '带座轴承', '圆法兰轴承', '滚针轴承', 'bearing', 'scs', 'lm25', 'lmf', 'kfl', 'ucp'), '命中轴承分类'),
    (('链轮', 'sprocket'), ('链轮', 'chain wheel', '链轮链条'), '命中链轮分类'),
    (('链条', 'chain'), ('链条', '链轮链条', 'chain wheel'), '命中链条/链轮分类'),
    (('滚筒', 'roller'), ('滚筒',), '命中滚筒分类'),
    (('同步带', 'htd'), ('同步带',), '命中同步带分类'),
    (('皮带', '输送带', 'belt'), ('皮带', '输送带'), '命中输送皮带分类'),
    (('调速阀', '节流阀', 'asl', 'speed_controller'), ('调速阀', 'speed_controllers'), '命中气动调速阀分类'),
    (('电磁阀', '阀岛', '汇流板', 'manifold', '4v210'), ('电磁阀', '汇流板', '气动阀件', '4v200', 'manifold'), '命中电磁阀/阀岛分类'),
    (('二联件', '三联件', '气源处理', 'frl', 'ac2010', 'ac3010', 'ac4010'), ('气源处理', '二联件', 'ac_bc', 'afc_bfc', 'gac'), '命中气源处理二联件分类'),
    (('磁性开关', '磁开', 'cs1', 'dms'), ('磁性开关', 'sensorswitch', 'sensor_switch'), '命中气缸磁性开关分类'),
    (('缓冲器', '液压缓冲', 'shock'), ('液压缓冲器', '缓冲器', 'shock_absorter'), '命中液压缓冲器分类'),
    (('pu管', '气管', 'pu_tube'), ('pu 聚氨酯气管', 'pu_tube', '气管'), '命中PU气管分类'),
    (('浮动接头', '鱼眼接头'), ('鱼眼接头', '浮动接头', 'cylinder_joint'), '命中浮动/鱼眼接头分类'),
    (('快插', '三通', '气管接头', 'fitting'), ('快插气管接头', '气管连接接头', 'tube_connector'), '命中气动快插接头分类'),
    (('消声器', 'silencer'), ('消声器', 'silencers'), '命中排气消声器分类'),
    (('铰链', '合页', 'hinge'), ('铰链', '合页'), '命中铰链/合页分类'),
    (('脚杯', '脚轮', '底脚'), ('底脚', '脚杯', '脚轮'), '命中底脚/脚轮分类'),
    (('拖链',), ('拖链',), '命中拖链分类'),
    (('把手', '拉手', '手轮'), ('把手',), '命中把手分类'),
    (('吸盘',), ('吸盘',), '命中吸盘分类'),
    (('角码', '铝型材', '型材连接件'), ('铝型材连接件', '角码'), '命中型材连接件分类'),
    (('压铆', '拉铆', 'pem'), ('压铆', 'pem'), '命中压铆紧固件分类'),
    (('螺栓', '螺钉', '螺母', '垫片', '垫圈', '紧固件'), ('螺丝螺母垫片', '紧固件模板', '螺柱', '活节螺丝'), '命中紧固件分类'),
    (('齿轮', '齿条', 'gear'), ('齿轮', 'gear', 'rack'), '命中齿轮模板分类'),
    (('弹簧', 'spring'), ('弹簧',), '命中弹簧模板分类'),
)


def _is_subpart_noise(entry: dict[str, Any]) -> bool:
    stem = str(entry.get('stem') or '')
    return stem.startswith('_') or stem.startswith('镜向_') or '^' in stem


def _score_entry(
    entry: dict[str, Any],
    *,
    q_raw: str,
    q_low: str,
    q_norm: str,
    q_ascii_codes: list[str],
    q_specific_codes: list[str],
    has_chinese: bool,
) -> tuple[float, str, str] | None:
    kind = entry['kind']
    stem = str(entry.get('stem') or '')
    name = str(entry.get('name') or '')
    name_low = name.casefold()
    cat_low = str(entry.get('category') or '').casefold()
    e_norm = str(entry.get('norm_code') or '')
    e_tokens = _extract_model_tokens(stem)
    if e_norm and e_norm not in e_tokens:
        e_tokens.append(e_norm)
    path_low = str(entry.get('path') or '').casefold()

    # 1) 精确/强型号匹配（优先 local_3d）
    if q_specific_codes:
        primary_code = q_specific_codes[0]
        if kind == 'local_3d':
            # 完全型号相等（如 SCS25LUU == SCS25LUU in '铝座直线轴承-SCS-25LUU'）
            if q_norm == e_norm or primary_code in e_tokens or any(c in e_tokens for c in q_specific_codes if len(c) >= 3):
                score = 99.0 if not _is_subpart_noise(entry) else 91.0
                if entry['suffix'] == '.sldasm':
                    score += 0.5
                return score, 'exact_model', f'型号精确命中本地 3D 模型 ({primary_code})'
            # 长型号包含匹配（如 CV18 命中 CV18-100-25C，BSC40 命中 BSC40X200S，HGH30 命中 HGH30CA）
            for qc in q_specific_codes:
                if len(qc) >= 4 and (qc in e_norm or any(qc in t for t in e_tokens)):
                    # 防止 SCS25LUU 与 SCS25UU 误混，但允许 SCS25 命中 SCS25LUU/SCS25UU
                    score = 90.0 if not _is_subpart_noise(entry) else 82.0
                    return score, 'local_3d', f'型号子串命中本地 3D 模型 ({qc})'
                if len(qc) == 3 and any(t.startswith(qc) for t in e_tokens):
                    score = 86.0 if not _is_subpart_noise(entry) else 78.0
                    return score, 'local_3d', f'系列前缀命中本地 3D 模型 ({qc})'

        # 欧标 06B/08B 链轮/链条模板匹配
        want_chain = '链条' in q_raw and '链轮' not in q_raw
        for qc in q_specific_codes:
            if _EURO_CHAIN_RE.match(qc):
                if kind == 'template':
                    stem_low = stem.casefold()
                    if 'european type roller chain wheel' in name_low:
                        row_bonus = 1.5 if '_s_' in stem_low else (0.8 if '_d_' in stem_low else 0.3)
                        return (84.0 if want_chain else 87.0 + row_bonus), 'parametric_template', f'SolidWorks Toolbox 欧标 B 系链轮模板 (适配 {qc})'
                    if 'short pitch roller chain wheel' in name_low:
                        row_bonus = 1.2 if '_s_' in stem_low else (0.6 if '_d_' in stem_low else 0.2)
                        return (82.0 if want_chain else 85.0 + row_bonus), 'parametric_template', f'SolidWorks Toolbox ISO 606 短节距链轮模板 (适配 {qc})'
                    if stem == '链轮':
                        return (84.0 if want_chain else 89.0), 'parametric_template', f'IcanToolbox 链轮参数模板 (适配 {qc})'
                    if stem.startswith('链条'):
                        row_bonus = 1.5 if '单排' in stem else (0.8 if '双排' in stem else 0.2)
                        return (88.0 + row_bonus if want_chain else 84.0 + row_bonus), 'parametric_template', f'IcanToolbox 滚子链条参数模板 (适配 {qc})'
            if _ANSI_CHAIN_RE.match(qc):
                if kind == 'template':
                    stem_low = stem.casefold()
                    if 'american type roller chain wheel' in name_low:
                        row_bonus = 1.5 if '_s_' in stem_low else (0.8 if '_d_' in stem_low else 0.3)
                        return (84.0 if want_chain else 87.0 + row_bonus), 'parametric_template', f'SolidWorks Toolbox 美标 A 系链轮模板 (适配 {qc})'
                    if 'short pitch roller chain wheel' in name_low:
                        row_bonus = 1.2 if '_s_' in stem_low else (0.6 if '_d_' in stem_low else 0.2)
                        return (82.0 if want_chain else 85.0 + row_bonus), 'parametric_template', f'SolidWorks Toolbox ISO 606 短节距链轮模板 (适配 {qc})'
                    if stem == '链轮':
                        return (84.0 if want_chain else 89.0), 'parametric_template', f'IcanToolbox 链轮参数模板 (适配 {qc})'
                    if stem.startswith('链条'):
                        row_bonus = 1.5 if '单排' in stem else (0.8 if '双排' in stem else 0.2)
                        return (88.0 + row_bonus if want_chain else 84.0 + row_bonus), 'parametric_template', f'IcanToolbox 滚子链条参数模板 (适配 {qc})'

            # SMC MY1B / CY3B 无杆气缸 -> AirTAC RMH/RMS/RMT/RMTL 磁偶无杆气缸替代建议
            if _RODLESS_CODE_RE.match(qc) and kind == 'parametric_app':
                if stem.upper() in _AIRTAC_RODLESS_STEMS:
                    order_bonus = {'RMH': 1.5, 'RMS': 1.0, 'RMT': 0.8, 'RMTL': 0.5}.get(stem.upper(), 0.0)
                    return (
                        80.0 + order_bonus,
                        'parametric_alt',
                        f'{qc} 本地暂无现成 3D；可用 AirTAC 磁偶无杆气缸 {stem.upper()} 系列近似替代（启动离线库导出）',
                    )

            # 4V210 / 4V310 等电磁阀 -> AirTAC 4V200 / 4V300 系列
            m_4v = _SOLENOID_4V_RE.match(qc)
            if m_4v and kind == 'parametric_app':
                series_prefix = f'4V{m_4v.group(1)}00'
                if e_norm == series_prefix:
                    return 84.0, 'parametric_alt', f'命中 AirTAC {series_prefix} 电磁阀系列（覆盖 {qc}）'
                if e_norm == 'MANIFOLD' and ('阀岛' in q_raw or '汇流' in q_raw):
                    return 81.0, 'parametric_alt', '命中 AirTAC 电磁阀汇流板底座'

            # ASL 调速阀 -> AirTAC speed_controllers
            if qc.startswith('ASL') and kind == 'parametric_app' and 'speed_controllers' in path_low:
                return 80.0, 'parametric_alt', f'AirTAC 排气调速阀系列可替代 {qc}'

            # AC2010 / AC3010 / AC4010 二联件 -> AirTAC AC/BC
            if re.match(r'^AC[234]010', qc) and kind == 'parametric_app' and ('ac_bc' in path_low or 'afc_bfc' in path_low):
                return 80.0, 'parametric_alt', f'AirTAC 气源处理二联件可替代 {qc}'

            # AirTAC 原生型号精确/前缀命中（如 RMH32, SC40, BSC40, SDA32, MA32, LSH20, CS1）
            if kind == 'parametric_app' and e_norm:
                e_parts = [p for p in re.split(r'[^A-Z0-9]+', stem.upper()) if len(p) >= 2]
                if qc == e_norm or qc in e_parts:
                    return 84.0, 'parametric_alt', f'命中 AirTAC 离线库 {stem} 系列（启动 cdstart.exe 按规格导出）'
                for ep in e_parts:
                    if len(ep) >= 2 and qc.startswith(ep) and (len(qc) == len(ep) or qc[len(ep):len(ep) + 1].isdigit()):
                        return 82.0, 'parametric_alt', f'命中 AirTAC 离线库 {stem} 系列（覆盖 {qc}）'

            # SW Toolbox / IcanToolbox 型号直接命中（如 TPDB206, 角码）
            if kind == 'template' and len(qc) >= 4 and (qc == e_norm or qc in e_norm):
                return 82.0, 'parametric_template', f'命中模板库型号 ({qc})'

        # 对特定型号查询，若以上均未命中，则绝不用泛化中文词误匹配无关型号（如 GH22 绝不误命中 CV18！）
        return None

    # 2) 纯英文通用型号/关键词查询（如 'SENSOR', 'MOTOR', 'BEARING', 'CHAIN'）
    if not has_chinese and q_ascii_codes:
        # 特殊处理通用 SENSOR：仅命中明确包含 sensor/光电/接近/传感器 的 local_3d 文件，不把 AirTAC 缸筒磁开当作通用光电替代
        if q_norm == 'SENSOR':
            if kind == 'local_3d' and any(k in name_low or k in cat_low for k in ('sensor', '光电', '接近', '传感器')):
                return 85.0, 'local_3d', '命中本地传感器 3D 文件'
            return None

        if kind == 'local_3d':
            if q_norm == e_norm or q_norm in e_tokens:
                return (98.0 if not _is_subpart_noise(entry) else 90.0), 'exact_model', f'精确命中本地 3D ({q_norm})'
            if len(q_norm) >= 3 and q_norm in e_norm:
                return (84.0 if not _is_subpart_noise(entry) else 76.0), 'local_3d', f'名称命中本地 3D ({q_norm})'
        if kind == 'template' and len(q_norm) >= 3 and q_norm in e_norm:
            return 78.0, 'parametric_template', f'名称命中参数模板 ({q_norm})'
        if kind == 'parametric_app' and len(q_norm) >= 2 and (q_norm == e_norm or q_norm in e_norm):
            return 80.0, 'parametric_alt', f'命中 AirTAC 离线库系列 ({stem})'

    # 3) 中文直接名称/目录包含匹配 & 同义词分类匹配
    # 中文「传感器」交互搜索提前拦截，保持与通用 SENSOR 一致的准确语义
    if any(k in q_low for k in ('传感器', '光电', '接近开关')) and '磁' not in q_low:
        if kind == 'local_3d' and any(k in name_low or k in cat_low for k in ('传感器', '光电', '接近', 'sensor')):
            return 86.0, 'local_3d', '命中本地传感器 3D 模型'
        if kind == 'parametric_app' and any(k in path_low for k in ('dist_series', 'prsu_series', 'sensorswitch')):
            return 58.0, 'parametric_alt', 'AirTAC 气动磁开/气压位移传感器参考（通用光电/接近开关建议在线下载）'
        if kind == 'local_3d' and '开关' in name_low:
            return 52.0, 'local_3d', '本地开关类参考件（非光电/接近传感器）'
        return None

    if q_norm and len(q_norm) >= 2:
        direct_target = stem.casefold() if kind == 'template' else name_low
        if q_norm in e_norm or q_low in direct_target:
            if kind == 'local_3d':
                # 搜“链轮”时，带链轮的成品滚筒降权，让专业链轮参数模板排在前面
                if '链轮' in q_low and '滚筒' not in q_low and '滚筒' in cat_low:
                    return 64.0, 'local_3d', '本地带链轮动力滚筒（非独立链轮件）'
                # 搜“气缸”时，法兰座/橡胶垫等附件低于气缸本体装配体
                if q_low == '气缸' and any(k in name_low for k in ('法兰座', '橡胶垫', '缓冲')):
                    return 76.0, 'local_3d', f'气缸附件 ({entry["category"]})'
                score = 88.0 if not _is_subpart_noise(entry) else 76.0
                return score, 'local_3d', f'名称命中本地 3D ({q_raw})'
            if kind == 'template':
                bonus = 5.0 if ('链轮' in q_low and stem == '链轮') or ('链条' in q_low and stem.startswith('链条')) else 0.0
                return 80.0 + bonus, 'parametric_template', f'名称命中参数模板 ({q_raw})'
            return 76.0, 'parametric_alt', f'名称命中 AirTAC 离线库 ({q_raw})'
        if q_low in cat_low:
            if kind == 'local_3d':
                if q_low == '气缸' and entry['suffix'] == '.sldasm' and not _is_subpart_noise(entry) and not name.startswith('镜向'):
                    return 90.0, 'local_3d', f'分类命中本地气缸总成 ({entry["category"]})'
                score = 82.0 if not _is_subpart_noise(entry) else 70.0
                return score, 'local_3d', f'分类命中本地 3D ({entry["category"]})'
            if kind == 'template':
                if '链轮' in q_low and 'chain wheel' in name_low:
                    return 84.0, 'parametric_template', f'SolidWorks Toolbox 链轮参数模板 ({entry["name"]})'
                if '链轮' in q_low and stem.startswith('链条'):
                    return 72.0, 'parametric_template', f'链条配套参数模板 ({entry["name"]})'
                return 76.0, 'parametric_template', f'分类命中参数模板 ({entry["category"]})'
            return 72.0, 'parametric_alt', f'分类命中 AirTAC 离线库 ({entry["category"]})'

    # 中文同义词表（AirTAC 用 name/category/stem 匹配，避免父目录名 one_touch_fittings 误中子目录 silencers）
    combined_target = f'{cat_low} {name_low} {stem.casefold()}' if kind == 'parametric_app' else f'{cat_low} {name_low} {path_low}'
    for triggers, targets, reason in _CATEGORY_SYNONYMS:
        if any(tr in q_low for tr in triggers):
            if any(tg in combined_target for tg in targets):
                if kind == 'local_3d':
                    score = 78.0 if not _is_subpart_noise(entry) else 66.0
                    if '滑块' in q_low and 'scs' in name_low:
                        score = 84.0
                    if '链轮' in q_low and '滚筒' in cat_low:
                        score = 64.0
                    return score, 'local_3d', f'{reason}（本地 3D）'
                if kind == 'template':
                    score = 83.0 if ('链轮' in q_low or '链条' in q_low) and ('chain wheel' in name_low or stem == '链轮' or stem.startswith('链条')) else 72.0
                    return score, 'parametric_template', f'{reason}（参数模板）'
                if kind == 'parametric_app':
                    score = 80.0 if ('无杆' in q_low and stem.upper() in _AIRTAC_RODLESS_STEMS) else 74.0
                    return score, 'parametric_alt', f'{reason}（AirTAC 离线库）'

    return None


def search_local_accessories(
    query: str,
    *,
    index: dict[str, Any] | None = None,
    extra_roots: Sequence[str | Path] = (),
    limit: int = 30,
) -> list[dict[str, Any]]:
    """按型号规范化、子串、中文品类同义词与跨品牌替代规则检索本地多源 3D 库。"""
    q_raw = str(query or '').strip()
    if not q_raw:
        return []
    idx = index if index is not None else build_accessory_index(extra_roots=extra_roots)
    entries = idx.get('entries') or ()

    q_low = q_raw.casefold()
    q_norm = normalize_model_code(q_raw)
    q_ascii_codes = _extract_model_tokens(q_raw)
    # 识别真正的字母+数字组合型号码（如 SCS25LUU, GH22, SHF25, MY1B32, 06B, 4V210, ASL601, CV18, P90）
    q_specific_codes: list[str] = []
    for tok in q_ascii_codes:
        if _SPECIFIC_MODEL_RE.fullmatch(tok) and len(tok) >= 3:
            # 排除纯尺寸/电压/功率描述词（如 380V, 24V, 400W, 200MM, 15T, 037KW）不作为强排他型号码
            if re.fullmatch(r'\d+(?:V|W|KW|MM|CM|KG|HZ|RPM|MPA|T|节|齿|位)', tok):
                continue
            if re.fullmatch(r'DC\d+V|AC\d+V', tok):
                continue
            if tok not in q_specific_codes:
                q_specific_codes.append(tok)

    has_chinese = bool(re.search(r'[\u4e00-\u9fff]', q_raw))

    scored: list[tuple[float, int, str, dict[str, Any]]] = []
    kind_rank = {'local_3d': 0, 'template': 1, 'parametric_app': 2}

    for entry in entries:
        res = _score_entry(
            entry,
            q_raw=q_raw,
            q_low=q_low,
            q_norm=q_norm,
            q_ascii_codes=q_ascii_codes,
            q_specific_codes=q_specific_codes,
            has_chinese=has_chinese,
        )
        if res is None:
            continue
        score, match_level, match_reason = res
        enriched = dict(entry)
        enriched['score'] = round(float(score), 2)
        enriched['match_level'] = match_level
        enriched['match_reason'] = match_reason
        scored.append((enriched['score'], -kind_rank.get(entry['kind'], 9), entry['name'].casefold(), enriched))

    scored.sort(key=lambda it: (-it[0], -it[1], it[2]))
    cap = max(1, int(limit))
    return [it[3] for it in scored[:cap]]


def build_online_lookup_links(query: str, *, category: str = '') -> list[dict[str, str]]:
    """构造主流外购标准件/3D 模型平台的安全搜索链接（纯离线字符串拼接，绝不发网络请求）。"""
    q_clean = re.sub(r'\s+', ' ', str(query or '').strip())
    if not q_clean:
        q_clean = str(category or '标准件').strip() or '标准件'
    encoded = quote(q_clean, safe='')

    links: list[dict[str, str]] = [
        {
            'site': '怡合达 FA',
            'url': f'https://www.yhdfa.com/search?keyword={encoded}',
            'hint': '下载 STEP / 查规格报价',
        },
        {
            'site': '米思米 MISUMI',
            'url': f'https://www.misumi.com.cn/vona2/result/?Keyword={encoded}',
            'hint': '下载 3D CAD (STEP/SLDPRT) / 核对安装孔距',
        },
        {
            'site': '嘉立创 FA',
            'url': f'https://www.jlcfa.com/search?keyword={encoded}',
            'hint': '查规格交期 / 下载 3D 模型',
        },
        {
            'site': 'TraceParts 3D',
            'url': f'https://www.traceparts.com/zh/search/traceparts-classification?Keywords={encoded}',
            'hint': '免费下载 SolidWorks / STEP 原厂 3D',
        },
    ]

    ctx = f'{q_clean} {category}'.casefold()
    pneumatic_markers = (
        '气缸', '无杆', '气动', '电磁阀', '阀岛', '调速阀', '二联件', '三联件', '磁开', '磁性开关',
        '缓冲器', '快插', 'my1b', 'cy3b', 'rmh', 'rms', 'rmt', 'bsc', 'mac', 'sau', 'sda', '4v210', 'asl', 'ac2010', 'ac3010',
    )
    if any(m in ctx for m in pneumatic_markers):
        links.append({
            'site': 'SMC 官方检索',
            'url': f'https://www.smc.com.cn/search?keyword={encoded}',
            'hint': 'SMC 气动选型样本与原厂 3D 下载',
        })
        links.append({
            'site': '亚德客 AirTAC 官方',
            'url': f'https://www.airtac.com/pro_search.aspx?key={encoded}',
            'hint': '亚德客气动样本与型号参数查询',
        })

    return links


def _format_mounting_hint(component_id: str) -> str:
    spec = MOUNTING_INTERFACE_CATALOG.get(component_id)
    if not spec:
        return ''
    name = spec['name']
    dia = spec['hole_diameter_mm']
    fastener = spec['fastener_spec']
    if spec['category'] == 'rodless_cylinder':
        return (
            f"{name}：机身宽 {spec['body_width_mm']:g} mm，两端各 {spec['mounts_per_end']}×Ø{dia:g} mm 通孔"
            f"（Y向孔距 {spec['end_hole_span_y_mm']:g} mm，端距 {spec['end_hole_inset_x_mm']:g} mm），配 {fastener}"
        )
    pts = spec.get('pattern_xy_mm') or ()
    xs = sorted({abs(float(p[0])) for p in pts})
    ys = sorted({abs(float(p[1])) for p in pts})
    span_x = round(2.0 * max(xs), 1) if xs else 0.0
    span_y = round(2.0 * max(ys), 1) if ys else 0.0
    hole_cnt = len(pts)
    if spec.get('slot_length_mm'):
        hole_desc = f"{hole_cnt}×Ø{dia:g}×{spec['slot_length_mm']:g} mm 腰槽"
    else:
        hole_desc = f"{hole_cnt}×Ø{dia:g} mm 通孔"
    span_desc = f'{span_x:g}×{span_y:g} mm' if span_y > 0 else f'{span_x:g} mm'
    extra = f"，主轴过孔 Ø{spec['pass_through_diameter_mm']:g} mm" if spec.get('pass_through_diameter_mm') else ''
    return f'{name}：安装孔距 {span_desc}（{hole_desc}{extra}），配 {fastener}'


def _lookup_mounting_hint(code: str, name: str = '') -> str:
    norm = normalize_model_code(code)
    combined = f'{code} {name}'.upper()
    if norm.startswith('GH22'):
        return _format_mounting_hint('GH22-MOTOR')
    if norm == 'SHF25':
        return _format_mounting_hint('SHF25')
    if norm == 'SCS25LUU':
        return _format_mounting_hint('SCS25LUU')
    if norm == 'HGH15CA' or 'HGH15' in norm:
        return _format_mounting_hint('HGH15CA')
    if norm == 'HGH20CA' or 'HGH20' in norm:
        return _format_mounting_hint('HGH20CA')
    m_rodless = re.search(r'(?:MY1B|CY3B)\s*[-/]?\s*(16|20|25|32|40|50|63)\b', combined)
    if m_rodless:
        cid = f"CY3B/MY1B-{m_rodless.group(1)}"
        if cid in MOUNTING_INTERFACE_CATALOG:
            return _format_mounting_hint(cid)
    if '400W' in norm or '0.37KW' in combined or '0.4KW' in combined:
        return _format_mounting_hint('400W-FOOT-STD')
    return ''


def _classify_item_status(
    code: str,
    category: str,
    matches: list[dict[str, Any]],
) -> tuple[str, dict[str, Any] | None]:
    if not matches:
        return 'missing', None
    best = matches[0]
    best_level = best.get('match_level', '')
    best_score = float(best.get('score', 0.0))

    # 通用光电/接近传感器（非磁开）：仅真正本地 3D 传感器才算 local_ready，不把气缸磁开算作已覆盖
    if code.upper() == 'SENSOR' and category == '传感器':
        local_hits = [m for m in matches if m.get('kind') == 'local_3d' and float(m.get('score', 0.0)) >= 70.0]
        if local_hits:
            return 'local_ready', local_hits[0]
        return 'missing', None

    if best.get('kind') == 'local_3d' and best_level in {'exact_model', 'local_3d'} and best_score >= 68.0:
        return 'local_ready', best
    if best_level in {'parametric_template', 'parametric_alt'} and best_score >= 65.0:
        return 'template_or_alt', best
    return 'missing', None


def _build_resolved_item(
    *,
    code: str,
    name: str,
    category: str,
    quantity: int,
    source_text: str,
    search_query: str,
    online_query: str,
    index: dict[str, Any],
) -> dict[str, Any]:
    matches = search_local_accessories(search_query, index=index, limit=10)
    status, best_match = _classify_item_status(code, category, matches)
    if status == 'missing':
        # 缺件条目仅保留高相关参考候选（若有），避免误导
        matches = [m for m in matches if float(m.get('score', 0.0)) >= 65.0]
    return {
        'code': code,
        'name': name,
        'category': category,
        'quantity': max(1, int(quantity)),
        'source_text': source_text,
        'status': status,
        'status_label': _STATUS_LABELS[status],
        'best_match': best_match,
        'matches': matches,
        'online_links': build_online_lookup_links(online_query, category=category),
        'mounting_hint': _lookup_mounting_hint(code, name),
    }


def _summarize_items(items: list[dict[str, Any]]) -> dict[str, int]:
    return {
        'total': len(items),
        'local_ready': sum(1 for it in items if it['status'] == 'local_ready'),
        'template_or_alt': sum(1 for it in items if it['status'] == 'template_or_alt'),
        'missing': sum(1 for it in items if it['status'] == 'missing'),
    }


# 允许前置数量缩写如 2xSCS25LUU / 4XSHF25 的边界断言
_LB = r'(?:(?<![A-Z0-9])|(?<=\d[xX]))'

# DXF 外购选型配件提取规则：(regex, category, label_prefix)
_DXF_ACCESSORY_PATTERNS: tuple[tuple[re.Pattern[str], str, str], ...] = (
    # 电机系列
    (re.compile(_LB + r'(GH-?\d{2}[A-Z]?)(?![A-Z0-9])', re.IGNORECASE), '电机', '减速电机'),
    (re.compile(_LB + r'(CV-?\d{2}(?:-\d{2,3})?)(?![A-Z0-9])', re.IGNORECASE), '电机', '减速电机'),
    (re.compile(_LB + r'(P90)(?![A-Z0-9=])', re.IGNORECASE), '电机', '减速电机'),
    (re.compile(_LB + r'(5RK\d+[A-Z0-9-]*)(?![A-Z0-9])', re.IGNORECASE), '电机', '调速减速电机'),
    # 轴支座
    (re.compile(_LB + r'(SHF-?\d{1,3})(?![A-Z0-9])', re.IGNORECASE), '轴支座', '法兰轴支座'),
    (re.compile(_LB + r'(SK-?(?:8|10|12|13|16|20|25|30|35|40|50))(?![A-Z0-9])', re.IGNORECASE), '轴支座', '立式轴支座'),
    # 直线滑块 / 轴承
    (re.compile(_LB + r'(SCS-?\d{1,2}L?UU)(?![A-Z0-9])', re.IGNORECASE), '滑块/直线轴承', '直线滑块'),
    (re.compile(_LB + r'(LM[FKH]?-?\d{1,2}L?UU)(?![A-Z0-9])', re.IGNORECASE), '滑块/直线轴承', '直线轴承'),
    (re.compile(_LB + r'(HG[HRW]-?\d{2}[A-Z]{0,2})(?![A-Z0-9])', re.IGNORECASE), '滑块/直线轴承', '直线导轨滑块'),
    (re.compile(_LB + r'(KFL-?0\d{2})(?![A-Z0-9])', re.IGNORECASE), '轴承', '菱形带座轴承'),
    (re.compile(_LB + r'(UC[PF][A-Z]?-?\d{3})(?![A-Z0-9])', re.IGNORECASE), '轴承', '外球面带座轴承'),
    # 无杆气缸 / 气缸
    (re.compile(_LB + r'((?:MY1[BMH]|CY3[BR])-?\d{2}(?:[A-Z]?-\d{2,4})?)(?![A-Z0-9])', re.IGNORECASE), '无杆气缸', '无杆气缸'),
    (re.compile(_LB + r'((?:RMH|RMS|RMT|RMTL)-?\d{2}(?:-\d{2,4})?)(?![A-Z0-9])', re.IGNORECASE), '无杆气缸', '磁偶无杆气缸'),
    (re.compile(_LB + r'((?:BSC|MAC|SAU|MAL|SDA|MGPM)-?\d{2}(?:[xX×*-]\d{2,4}[A-Z]*)?)(?![A-Z0-9])', re.IGNORECASE), '气缸', '标准气缸'),
    (re.compile(_LB + r'(MA-?(?:16|20|25|32|40)(?:[xX×*-]\d{2,4}[A-Z]*)?)(?![A-Z0-9])', re.IGNORECASE), '气缸', '迷你气缸'),
    (re.compile(_LB + r'(SC-?(?:32|40|50|63|80|100|125)(?:[xX×*-]\d{2,4}[A-Z]*)?)(?![A-Z0-9])', re.IGNORECASE), '气缸', '标准气缸'),
    # 链轮 / 链条 / 同步带
    (re.compile(_LB + r'((?:06B|08B|08A|10A|12A|16A)(?:-[123])?)(?![A-Z0-9])', re.IGNORECASE), '链轮链条', '滚子链轮/链条'),
    (re.compile(_LB + r'(HTD-?(?:3M|5M|8M|14M)(?:-\d{3,4})?)(?![A-Z0-9])', re.IGNORECASE), '同步带/皮带', '同步带/带轮'),
    # 气动阀件
    (re.compile(_LB + r'(4V[1234]\d0(?:-\d{2})?)(?![A-Z0-9])', re.IGNORECASE), '气动阀件', '电磁换向阀'),
    (re.compile(_LB + r'(ASL-?\d{1,2}(?:-(?:M5|0[1-4]))?)(?![A-Z0-9])', re.IGNORECASE), '气动附件', '气缸调速阀'),
    # 传感器
    (re.compile(r'(?:(?<![A-Z])|(?<=\d[xX]))(SENSOR)(?![A-Z])|((?:对射|漫反射|槽型)?光电(?:开关|传感器)|接近(?:开关|传感器)|传感器)', re.IGNORECASE), '传感器', '光电/接近传感器'),
)

_LOCAL_QTY_BEFORE_RE = re.compile(r'(?:^|[\s|,;:(（+])(\d{1,3})\s*[xX×*]\s*(?:[DΦφ]?\d+(?:\.\d+)?\s*\+\s*)?$')


def _extract_qty_near(segment: str, match_start: int) -> int | None:
    prefix = segment[max(0, match_start - 20):match_start]
    m = _LOCAL_QTY_BEFORE_RE.search(prefix)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 200:
            return val
    return None


def _collect_dxf_texts(dxf_path: Path) -> list[str]:
    import ezdxf

    doc = ezdxf.readfile(str(dxf_path))
    msp = doc.modelspace()
    texts: list[str] = []
    visited_blocks: set[str] = set()

    def _clean_text(s: str) -> str:
        t = str(s or '').replace('\\P', ' ').replace('\n', ' ').strip()
        return re.sub(r'\s+', ' ', t)

    def _collect_block(blk_name: str, depth: int = 0) -> None:
        if depth > 4 or not blk_name or blk_name in visited_blocks:
            return
        visited_blocks.add(blk_name)
        blk = doc.blocks.get(blk_name)
        if blk is None:
            return
        for ent in blk:
            tp = ent.dxftype()
            if tp == 'TEXT':
                val = _clean_text(getattr(ent.dxf, 'text', ''))
                if val:
                    texts.append(val)
            elif tp == 'MTEXT':
                try:
                    raw = ent.plain_text()
                except Exception:
                    raw = getattr(ent.dxf, 'text', '')
                val = _clean_text(raw)
                if val:
                    texts.append(val)
            elif tp == 'INSERT':
                _collect_block(str(getattr(ent.dxf, 'name', '') or ''), depth + 1)

    for ent in msp:
        tp = ent.dxftype()
        if tp == 'TEXT':
            val = _clean_text(getattr(ent.dxf, 'text', ''))
            if val:
                texts.append(val)
        elif tp == 'MTEXT':
            try:
                raw = ent.plain_text()
            except Exception:
                raw = getattr(ent.dxf, 'text', '')
            val = _clean_text(raw)
            if val:
                texts.append(val)
        elif tp == 'INSERT':
            try:
                for attrib in ent.attribs:
                    val = _clean_text(getattr(attrib.dxf, 'text', ''))
                    if val:
                        texts.append(val)
            except Exception:
                pass
            _collect_block(str(getattr(ent.dxf, 'name', '') or ''), 0)

    return texts


def extract_accessories_from_dxf(
    dxf_path: str | Path,
    *,
    index: dict[str, Any] | None = None,
    extra_roots: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """只读扫描 DXF 文字/块注释，智能提取外购选型配件清单并联动本地 3D 检索、在线链接与安装孔摘要。"""
    src = Path(dxf_path).expanduser().resolve(strict=True)
    if not src.is_file() or src.suffix.casefold() != '.dxf':
        raise ValueError(f'请提供有效的 DXF 文件：{dxf_path}')

    idx = index if index is not None else build_accessory_index(extra_roots=extra_roots)
    raw_texts = _collect_dxf_texts(src)

    # 聚合：{canonical_code: {'code', 'name', 'category', 'explicit_qtys', 'source_texts'}}
    found: dict[str, dict[str, Any]] = {}
    order: list[str] = []

    for full_text in raw_texts:
        # 按 '|' 分段，避免左侧配件的 '2x' 误绑到右侧另一个配件（如 '2xSCS25LUU | MY1B32 SLOTS'）
        segments = [seg.strip() for seg in full_text.split('|') if seg.strip()]
        for seg in segments:
            for pattern, cat, label_prefix in _DXF_ACCESSORY_PATTERNS:
                for m in pattern.finditer(seg):
                    matched_raw = m.group(1) or m.group(2) or m.group(0)
                    if cat == '传感器':
                        canon = 'SENSOR'
                        display_name = '光电/接近传感器' if matched_raw.upper() == 'SENSOR' else matched_raw
                    else:
                        canon = normalize_model_code(matched_raw)
                        display_name = f'{label_prefix} {canon}'

                    qty_val = _extract_qty_near(seg, m.start())
                    if canon not in found:
                        found[canon] = {
                            'code': canon,
                            'name': display_name,
                            'category': cat,
                            'explicit_qtys': [],
                            'source_texts': [],
                        }
                        order.append(canon)
                    rec = found[canon]
                    if qty_val is not None:
                        rec['explicit_qtys'].append(qty_val)
                    if full_text not in rec['source_texts']:
                        rec['source_texts'].append(full_text)

    items: list[dict[str, Any]] = []
    for canon in order:
        rec = found[canon]
        qty = sum(rec['explicit_qtys']) if rec['explicit_qtys'] else 1
        src_excerpt = ' ; '.join(rec['source_texts'][:3])
        cat = rec['category']
        online_q = f'{canon} 光电 接近传感器' if canon == 'SENSOR' else (f'{canon} {cat}' if canon in {'06B', '08B', '08A'} else canon)
        items.append(
            _build_resolved_item(
                code=canon,
                name=rec['name'],
                category=cat,
                quantity=qty,
                source_text=src_excerpt,
                search_query=canon,
                online_query=online_q,
                index=idx,
            )
        )

    return {
        'source': str(src),
        'items': items,
        'summary': _summarize_items(items),
    }


def _infer_bom_item_meta(row: dict[str, Any]) -> tuple[str, str, str, str, str]:
    """从选型工具 BOM 行抽取 (code, display_name, category, search_query, online_query)。"""
    name = str(row.get('name') or row.get('part_name') or row.get('名称') or '').strip()
    spec = str(row.get('spec') or row.get('model') or row.get('code') or row.get('规格') or '').strip()
    combined = f'{name} {spec}'.strip()
    low = combined.casefold()

    # 优先从名称+规格里匹配标准型号（如 CY3B/MY1B-32, 06B-1, 4V210-08, ASL6-01, AC2010-02, HTD 5M, SCS25LUU）
    m_rodless = re.search(r'(CY3B/MY1B-\d{2}|(?:MY1B|CY3B)-?\d{2})', combined, re.IGNORECASE)
    if m_rodless:
        code = m_rodless.group(1).upper()
        norm_search = re.sub(r'^CY3B/', '', code)
        return code, name or f'无杆气缸 {code}', '无杆气缸', norm_search, norm_search

    m_valve = re.search(r'(4V[1234]\d0(?:-\d{2})?)', combined, re.IGNORECASE)
    if m_valve:
        code = m_valve.group(1).upper()
        return code, name or f'电磁阀 {code}', '气动阀件', f'{code} 电磁阀', code

    m_asl = re.search(r'(ASL\d{1,2}-(?:M5|0[1-4]))', combined, re.IGNORECASE)
    if m_asl:
        code = m_asl.group(1).upper()
        return code, name or f'调速阀 {code}', '气动附件', code, code

    m_frl = re.search(r'(AC[234]010-0[234])', combined, re.IGNORECASE)
    if m_frl:
        code = m_frl.group(1).upper()
        return code, name or f'气源处理二联件 {code}', '气源处理', code, code

    m_chain = re.search(r'\b((?:06B|08B|08A|10A|12A|16A)(?:-[123])?)\b', combined, re.IGNORECASE)
    if m_chain:
        chain_base = m_chain.group(1).upper().split('-')[0]
        full_code = m_chain.group(1).upper()
        q = f'{chain_base} 链条' if '链条' in name else f'{chain_base} 链轮'
        return full_code, name or f'{full_code} 链轮/链条', '链轮链条', q, f'{full_code} 链轮' if '链轮' in name else f'{full_code} 链条'

    m_htd = re.search(r'\b(HTD[\s-]?(?:3M|5M|8M|14M)|T(?:5|10))\b', combined, re.IGNORECASE)
    if m_htd:
        code = m_htd.group(1).upper().replace(' ', '-')
        return code, name or f'同步带 {code}', '同步带/皮带', '同步带', f'{code} 同步带'

    # 检查通用 DXF 配件型号模式
    for pattern, cat, _prefix in _DXF_ACCESSORY_PATTERNS:
        m = pattern.search(combined)
        if m:
            matched_raw = m.group(1) or m.group(2) or m.group(0)
            canon = 'SENSOR' if cat == '传感器' else normalize_model_code(matched_raw)
            return canon, name or matched_raw, cat, canon, canon

    # 中文品类回退映射（支持 4 个选型器的全部标准 BOM 行）
    if '减速电机' in low or '电机' in low:
        m_kw = re.search(r'(\d+(?:\.\d+)?)\s*kw', low)
        code = f'MOTOR-{m_kw.group(1)}KW' if m_kw else 'MOTOR'
        return code, name or '齿轮减速电机', '电机', '电机', f'{name} {spec[:24]}'.strip()
    if '变频器' in low:
        return 'INVERTER', name or '变频器', '电气/变频器', '变频器', name or '变频器'
    if '链轮' in low or '同步带轮' in low:
        return 'SPROCKET', name or '链轮', '链轮链条', '链轮', name or '链轮'
    if '链条' in low:
        return 'CHAIN', name or '滚子链条', '链轮链条', '链条', name or '滚子链条'
    if '皮带' in low or '输送带' in low:
        return 'BELT', name or '输送皮带', '同步带/皮带', '皮带', name or '环形输送皮带'
    if '调速阀' in low or '节流阀' in low:
        return 'SPEED-VALVE', name or '气缸调速阀', '气动附件', '调速阀', '气缸调速阀 ASL'
    if '磁性开关' in low or '磁开' in low:
        return 'MAG-SWITCH', name or '气缸磁性开关', '磁性开关', '磁性开关', '气缸磁性开关 CS1'
    if '缓冲器' in low:
        return 'SHOCK-ABSORBER', name or '外置液压缓冲器', '气动附件', '缓冲器', '液压缓冲器'
    if '浮动接头' in low:
        return 'FLOATING-JOINT', name or '气缸浮动接头', '气动附件', '浮动接头', name or '气缸浮动接头'
    if '气管' in low or 'pu管' in low:
        return 'PU-TUBE', name or 'PU气管', '气动附件', 'PU管', '聚氨酯PU气管'
    if '快插' in low or '三通' in low or '接头' in low:
        return 'PNEU-FITTING', name or '气动快插接头', '气动附件', '快插接头', '气动快插接头'
    if '二联件' in low or '三联件' in low or '气源' in low:
        return 'FRL-UNIT', name or '气源处理二联件', '气源处理', '二联件', '气源处理二联件'
    if '电磁阀' in low or '阀岛' in low:
        return 'VALVE-MANIFOLD', name or '电磁阀岛', '气动阀件', '电磁阀', '4V210 电磁阀岛'

    fallback_code = normalize_model_code(spec or name)[:24] or 'ACCESSORY'
    return fallback_code, name or spec or '外购配件', '外购标准件', name or spec, name or spec


def extract_accessories_from_bom_rows(
    rows: Sequence[dict[str, Any]],
    *,
    index: dict[str, Any] | None = None,
    extra_roots: Sequence[str | Path] = (),
) -> dict[str, Any]:
    """将选型工具产出的 BOM 行列表统一映射为配件检索清单（与 extract_accessories_from_dxf 结构完全一致）。"""
    idx = index if index is not None else build_accessory_index(extra_roots=extra_roots)

    merged: dict[tuple[str, str], dict[str, Any]] = {}
    order: list[tuple[str, str]] = []

    for raw in rows or ():
        if not isinstance(raw, dict):
            continue
        code, display_name, category, search_q, online_q = _infer_bom_item_meta(raw)
        try:
            qty = max(1, int(round(float(raw.get('qty', raw.get('quantity', 1)) or 1))))
        except (TypeError, ValueError):
            qty = 1
        spec_txt = str(raw.get('spec') or '').strip()
        src_txt = f'{display_name} | {spec_txt}' if spec_txt else display_name

        key = (code, display_name)
        if key not in merged:
            merged[key] = {
                'code': code,
                'name': display_name,
                'category': category,
                'quantity': qty,
                'source_texts': [src_txt],
                'search_query': search_q,
                'online_query': online_q,
            }
            order.append(key)
        else:
            merged[key]['quantity'] += qty
            if src_txt not in merged[key]['source_texts']:
                merged[key]['source_texts'].append(src_txt)

    items: list[dict[str, Any]] = []
    for key in order:
        rec = merged[key]
        items.append(
            _build_resolved_item(
                code=rec['code'],
                name=rec['name'],
                category=rec['category'],
                quantity=rec['quantity'],
                source_text=' ; '.join(rec['source_texts'][:3]),
                search_query=rec['search_query'],
                online_query=rec['online_query'],
                index=idx,
            )
        )

    return {
        'source': '选型清单',
        'items': items,
        'summary': _summarize_items(items),
    }


def _sanitize_subdir_name(name: str, *, fallback: str = '外购标准件') -> str:
    cleaned = _INVALID_PATH_CHARS_RE.sub('_', str(name or '').strip())
    cleaned = cleaned.replace('..', '_').strip(' ._')
    return cleaned or fallback


def import_model_to_library(
    src_file: str | Path,
    target_library_root: str | Path,
    *,
    category: str = '外购标准件',
    rename_stem: str | None = None,
) -> dict[str, Any]:
    """校验 3D 模型后缀并安全复制到本机标准件库分类目录（绝不覆盖同名文件，并立即失效索引缓存）。"""
    src = Path(src_file).expanduser().resolve(strict=True)
    if not src.is_file():
        raise ValueError(f'源模型文件不存在：{src_file}')
    suf = src.suffix
    if suf.casefold() not in SUPPORTED_MODEL_SUFFIXES:
        raise ValueError(
            f"不支持的 3D 模型后缀 {suf!r}，仅支持：{', '.join(sorted(SUPPORTED_MODEL_SUFFIXES))}"
        )

    root_raw = str(target_library_root or '').strip()
    if not root_raw:
        raise ValueError('目标标准件库根目录 target_library_root 不能为空')
    root_dir = Path(root_raw).expanduser().resolve()
    root_dir.mkdir(parents=True, exist_ok=True)

    safe_cat = _sanitize_subdir_name(category, fallback='外购标准件')
    target_dir = (root_dir / safe_cat).resolve()
    try:
        target_dir.relative_to(root_dir)
    except ValueError as exc:
        raise ValueError(f'非法的分类目录名：{category!r}') from exc
    target_dir.mkdir(parents=True, exist_ok=True)

    if rename_stem is not None and str(rename_stem).strip():
        raw_stem = str(rename_stem).strip()
        if raw_stem.casefold().endswith(suf.casefold()):
            raw_stem = raw_stem[:-len(suf)]
        base_stem = _sanitize_subdir_name(raw_stem, fallback=src.stem)
    else:
        base_stem = _sanitize_subdir_name(src.stem, fallback='imported_model')

    dst = target_dir / f'{base_stem}{suf}'
    counter = 2
    while dst.exists():
        dst = target_dir / f'{base_stem}_{counter}{suf}'
        counter += 1

    shutil.copy2(str(src), str(dst))
    invalidate_index_cache()

    return {
        'saved_path': str(dst),
        'category': safe_cat,
        'filename': dst.name,
    }
