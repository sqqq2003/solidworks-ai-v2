# -*- coding: utf-8 -*-
"""通用多机型模板包（Machine Template Packs）注册表、识别、参数校验与五图配置适配器。"""

from __future__ import annotations

import copy
import hashlib
import json
import math
import os
from pathlib import Path
import re
import tempfile
from typing import Any

from cad_checkpoint import json_bytes

_VALID_PACK_ID = re.compile(r'^[a-z0-9][a-z0-9_-]{1,48}$')

BUILTIN_MACHINE_PACKS: dict[str, dict[str, Any]] = {
    'roller_conveyor': {
        'schema_version': 1,
        'artifact_type': 'machine_template_pack',
        'pack_id': 'roller_conveyor',
        'display_name': '无动力/动力滚筒输送线',
        'description': '适用滚筒线、积放滚筒机及支腿机架（默认对齐 5 张 Chutu 套图规范）。',
        'keywords': ['滚筒', '琨管', '无动力', '动力滚筒', 'roller', '输送线'],
        'machine_name': '滚筒输送线',
        'product_title': '滚筒输送线明细表（单台数量）',
        'title_block_name': '滚筒输送线',
        'parameter_schema': {
            'length_mm': {'label': '整机长度', 'unit': 'mm', 'min': 300.0, 'max': 12000.0, 'default': 1000.0, 'required': True},
            'width_mm': {'label': '有效宽度', 'unit': 'mm', 'min': 200.0, 'max': 3000.0, 'default': 720.0, 'required': True},
            'height_mm': {'label': '线体高度', 'unit': 'mm', 'min': 250.0, 'max': 3000.0, 'default': 750.0, 'required': False},
            'thickness_mm': {'label': '主体钣金板厚', 'unit': 'mm', 'min': 1.0, 'max': 12.0, 'default': 4.0, 'required': True},
            'roller_pitch_mm': {'label': '滚筒节距', 'unit': 'mm', 'min': 40.0, 'max': 400.0, 'default': 100.0, 'required': False},
        },
        'default_sheets_plan': [
            {'file': '钣金图', 'parts': ['banjin', 'view', 'title', 'frame']},
            {'file': '方管图', 'parts': ['fang', 'view', 'title', 'frame']},
            {'file': '明细图', 'parts': ['bom', 'view', 'title', 'frame']},
            {'file': '总图', 'parts': ['view', 'fang', 'bom', 'title', 'frame']},
            {'file': '三视图', 'parts': ['view', 'title', 'frame']},
        ],
        'remark_rules': {
            'allowed': ['外购件', '加工件'],
            'purchased_keywords': ['滚筒', '脚杯', '地脚', '轴承', '螺栓', '电机'],
            'machined_keywords': ['方管', '侧板', '连接件', '钣金', '焊接', '槽钢'],
        },
        'default_bom_skeleton': [
            {'no': 1, 'name': '无动力滚筒', 'spec': '%%C50-720mm（镀锌）', 'qty': 10, 'remark': '外购件'},
            {'no': 2, 'name': '脚杯', 'spec': 'D100-M16x100', 'qty': 4, 'remark': '外购件'},
            {'no': 3, 'name': '40-60方管', 'spec': '720mm / 3.0mm厚', 'qty': 4, 'remark': '加工件'},
            {'no': 4, 'name': '两侧挡板', 'spec': 'L1000 碳钢折弯', 'qty': 2, 'remark': '加工件'},
        ],
        'builtin': True,
        'production_approved': False,
    },
    'belt_conveyor': {
        'schema_version': 1,
        'artifact_type': 'machine_template_pack',
        'pack_id': 'belt_conveyor',
        'display_name': '皮带输送线',
        'description': '适用平面/爬坡皮带机，涵盖 PVC 皮带、托辊、改向/驱动滚筒及钣金边梁。',
        'keywords': ['皮带', 'belt', '托辊', '驱动滚筒', '张紧', '输送带'],
        'machine_name': '皮带输送线',
        'product_title': '皮带输送线明细表（单台数量）',
        'title_block_name': '皮带输送线',
        'parameter_schema': {
            'length_mm': {'label': '输送长度', 'unit': 'mm', 'min': 500.0, 'max': 15000.0, 'default': 2000.0, 'required': True},
            'belt_width_mm': {'label': '皮带宽度', 'unit': 'mm', 'min': 150.0, 'max': 2500.0, 'default': 600.0, 'required': True},
            'height_mm': {'label': '线体高度', 'unit': 'mm', 'min': 250.0, 'max': 3000.0, 'default': 750.0, 'required': False},
            'thickness_mm': {'label': '机架折弯板厚', 'unit': 'mm', 'min': 1.5, 'max': 10.0, 'default': 3.0, 'required': True},
        },
        'default_sheets_plan': [
            {'file': '钣金图', 'parts': ['banjin', 'view', 'title', 'frame']},
            {'file': '方管图', 'parts': ['fang', 'view', 'title', 'frame']},
            {'file': '明细图', 'parts': ['bom', 'view', 'title', 'frame']},
            {'file': '总图', 'parts': ['view', 'fang', 'bom', 'title', 'frame']},
            {'file': '三视图', 'parts': ['view', 'title', 'frame']},
        ],
        'remark_rules': {
            'allowed': ['外购件', '加工件'],
            'purchased_keywords': ['皮带', '电机', '减速机', '轴承座', '托辊', '脚杯'],
            'machined_keywords': ['护板', '折弯', '张紧架', '方管', '支腿', '挡边'],
        },
        'default_bom_skeleton': [
            {'no': 1, 'name': 'PVC环形皮带', 'spec': 'B600x4100mm', 'qty': 1, 'remark': '外购件'},
            {'no': 2, 'name': '包胶驱动滚筒', 'spec': '%%C113-650mm', 'qty': 1, 'remark': '外购件'},
            {'no': 3, 'name': '机架边梁', 'spec': 'L2000 3mm碳钢折弯', 'qty': 2, 'remark': '加工件'},
            {'no': 4, 'name': '方管支腿', 'spec': '40x60x720mm', 'qty': 4, 'remark': '加工件'},
        ],
        'builtin': True,
        'production_approved': False,
    },
    'lift_platform': {
        'schema_version': 1,
        'artifact_type': 'machine_template_pack',
        'pack_id': 'lift_platform',
        'display_name': '剪叉/链条提升机架',
        'description': '适用往复提升机、剪叉平台、导轨链条升降机架。',
        'keywords': ['提升', '升降', 'lift', '剪叉', '链条', '导轨', '平台'],
        'machine_name': '提升升降平台',
        'product_title': '提升升降平台明细表（单台数量）',
        'title_block_name': '提升升降平台',
        'parameter_schema': {
            'platform_length_mm': {'label': '台面长度', 'unit': 'mm', 'min': 400.0, 'max': 6000.0, 'default': 1200.0, 'required': True},
            'platform_width_mm': {'label': '台面宽度', 'unit': 'mm', 'min': 400.0, 'max': 4000.0, 'default': 1000.0, 'required': True},
            'stroke_mm': {'label': '提升行程', 'unit': 'mm', 'min': 150.0, 'max': 8000.0, 'default': 1500.0, 'required': True},
            'thickness_mm': {'label': '承重钣金板厚', 'unit': 'mm', 'min': 2.0, 'max': 16.0, 'default': 4.0, 'required': True},
        },
        'default_sheets_plan': [
            {'file': '钣金图', 'parts': ['banjin', 'view', 'title', 'frame']},
            {'file': '方管图', 'parts': ['fang', 'view', 'title', 'frame']},
            {'file': '明细图', 'parts': ['bom', 'view', 'title', 'frame']},
            {'file': '总图', 'parts': ['view', 'fang', 'bom', 'title', 'frame']},
            {'file': '三视图', 'parts': ['view', 'title', 'frame']},
        ],
        'remark_rules': {
            'allowed': ['外购件', '加工件'],
            'purchased_keywords': ['链条', '链轮', '油缸', '导轨', '滑块', '电机', '限位开关'],
            'machined_keywords': ['立柱', '平台', '方管', '加强筋', '连接座'],
        },
        'default_bom_skeleton': [
            {'no': 1, 'name': '链条提升组件', 'spec': '08B双排+链轮', 'qty': 2, 'remark': '外购件'},
            {'no': 2, 'name': '升降台面折弯板', 'spec': '1200x1000 4mm', 'qty': 1, 'remark': '加工件'},
            {'no': 3, 'name': '立柱方管框', 'spec': '60x60x2200mm', 'qty': 4, 'remark': '加工件'},
        ],
        'builtin': True,
        'production_approved': False,
    },
    'sheet_enclosure': {
        'schema_version': 1,
        'artifact_type': 'machine_template_pack',
        'pack_id': 'sheet_enclosure',
        'display_name': '通用钣金机箱/护罩',
        'description': '适用电控柜、设备护罩及全钣金拼焊箱体（4 张套图，不强行拆方管图）。',
        'keywords': ['机箱', '电控柜', '护罩', 'enclosure', '柜体', '壳体', '防护罩'],
        'machine_name': '钣金机箱护罩',
        'product_title': '钣金机箱护罩明细表（单台数量）',
        'title_block_name': '钣金机箱护罩',
        'parameter_schema': {
            'length_mm': {'label': '箱体长', 'unit': 'mm', 'min': 150.0, 'max': 4000.0, 'default': 800.0, 'required': True},
            'width_mm': {'label': '箱体宽', 'unit': 'mm', 'min': 150.0, 'max': 3000.0, 'default': 600.0, 'required': True},
            'height_mm': {'label': '箱体高', 'unit': 'mm', 'min': 150.0, 'max': 3000.0, 'default': 1200.0, 'required': False},
            'thickness_mm': {'label': '板厚', 'unit': 'mm', 'min': 1.0, 'max': 6.0, 'default': 2.0, 'required': True},
        },
        'default_sheets_plan': [
            {'file': '钣金图', 'parts': ['banjin', 'view', 'title', 'frame']},
            {'file': '明细图', 'parts': ['bom', 'view', 'title', 'frame']},
            {'file': '总图', 'parts': ['view', 'bom', 'title', 'frame']},
            {'file': '三视图', 'parts': ['view', 'title', 'frame']},
        ],
        'remark_rules': {
            'allowed': ['外购件', '加工件'],
            'purchased_keywords': ['门锁', '铰链', '密封条', '视窗', '散热风扇'],
            'machined_keywords': ['箱体', '门板', '安装板', '侧封板', '底封板'],
        },
        'default_bom_skeleton': [
            {'no': 1, 'name': '工业铰链', 'spec': '304不锈钢 CL218', 'qty': 4, 'remark': '外购件'},
            {'no': 2, 'name': '柜门折弯板', 'spec': '1180x780 2mm', 'qty': 1, 'remark': '加工件'},
            {'no': 3, 'name': '箱体围板', 'spec': '800x600x1200 2mm', 'qty': 1, 'remark': '加工件'},
        ],
        'builtin': True,
        'production_approved': False,
    },
}


def machine_packs_directory() -> Path:
    """Return user directory for custom JSON machine template packs."""
    return Path(os.environ.get('LOCALAPPDATA') or Path.home()) / 'SolidWorksAI' / 'machine-template-packs'


def validate_machine_template_pack(pack: dict[str, Any]) -> dict[str, Any]:
    """Validate and normalize a machine template pack schema dictionary."""
    if not isinstance(pack, dict):
        raise ValueError('机型模板包必须是 JSON 对象')
    pid = str(pack.get('pack_id') or '').strip().lower()
    if not _VALID_PACK_ID.match(pid):
        raise ValueError(f'pack_id 仅允许小写字母、数字、-_，长度 2..49：{pid!r}')
    dname = str(pack.get('display_name') or '').strip()
    if not dname:
        raise ValueError(f'模板包 {pid} 缺少 display_name')

    raw_kw = pack.get('keywords')
    if not isinstance(raw_kw, list) or not [str(k).strip() for k in raw_kw if str(k).strip()]:
        raise ValueError(f'模板包 {pid} 必须提供至少 1 个 keywords 匹配词')
    keywords = [str(k).strip() for k in raw_kw if str(k).strip()]

    raw_schema = pack.get('parameter_schema') or {}
    if not isinstance(raw_schema, dict):
        raise ValueError(f'模板包 {pid} parameter_schema 必须是对象')
    clean_schema: dict[str, dict[str, Any]] = {}
    for p_key, spec in raw_schema.items():
        if not isinstance(spec, dict):
            raise ValueError(f'参数 {p_key} 规则必须是对象')
        mn = spec.get('min')
        mx = spec.get('max')
        df = spec.get('default')
        for lbl, num in (('min', mn), ('max', mx), ('default', df)):
            if num is None:
                continue
            if isinstance(num, bool) or not isinstance(num, (int, float)) or not math.isfinite(float(num)):
                raise ValueError(f'模板包 {pid} 参数 {p_key}.{lbl} 必须是有限数值')
        if mn is not None and mx is not None and float(mn) >= float(mx):
            raise ValueError(f'模板包 {pid} 参数 {p_key} 范围非法：min >= max')
        clean_schema[str(p_key).strip()] = {
            'label': str(spec.get('label') or p_key).strip(),
            'unit': str(spec.get('unit') or 'mm').strip(),
            'min': float(mn) if mn is not None else None,
            'max': float(mx) if mx is not None else None,
            'default': float(df) if df is not None else None,
            'required': bool(spec.get('required', False)),
        }

    sheets = pack.get('default_sheets_plan') or BUILTIN_MACHINE_PACKS['roller_conveyor']['default_sheets_plan']
    if not isinstance(sheets, list) or not sheets:
        raise ValueError(f'模板包 {pid} default_sheets_plan 不能为空')

    clean = {
        'schema_version': 1,
        'artifact_type': 'machine_template_pack',
        'pack_id': pid,
        'display_name': dname,
        'description': str(pack.get('description') or '').strip(),
        'keywords': keywords,
        'machine_name': str(pack.get('machine_name') or dname).strip(),
        'product_title': str(pack.get('product_title') or f'{dname}明细表（单台数量）').strip(),
        'title_block_name': str(pack.get('title_block_name') or dname).strip(),
        'template_dir': str(pack.get('template_dir') or '').strip(),
        'parameter_schema': clean_schema,
        'default_sheets_plan': copy.deepcopy(list(sheets)),
        'remark_rules': copy.deepcopy(pack.get('remark_rules') or BUILTIN_MACHINE_PACKS['roller_conveyor']['remark_rules']),
        'default_bom_skeleton': copy.deepcopy(pack.get('default_bom_skeleton') or []),
        'builtin': bool(pack.get('builtin', False)),
        'production_approved': False,
    }
    return clean


def list_machine_template_packs(
    extra_dirs: list[str | Path] | tuple[str | Path, ...] | None = None,
    *,
    include_user_dir: bool = True,
) -> list[dict[str, Any]]:
    """Return built-in starter packs merged with validated custom packs from disk."""
    by_id: dict[str, dict[str, Any]] = {
        k: validate_machine_template_pack(v)
        for k, v in BUILTIN_MACHINE_PACKS.items()
    }
    dirs: list[Path] = []
    if include_user_dir:
        dirs.append(machine_packs_directory())
    for d in extra_dirs or ():
        dirs.append(Path(d).expanduser().resolve())

    for folder in dirs:
        if not folder.is_dir():
            continue
        for fp in sorted(folder.glob('*.json')):
            try:
                raw = json.loads(fp.read_text(encoding='utf-8-sig'))
                if not isinstance(raw, dict):
                    continue
                rec_sha = raw.pop('record_sha256', None)
                if rec_sha is not None:
                    calc = hashlib.sha256(json_bytes(raw)).hexdigest()
                    if calc != rec_sha:
                        continue
                norm = validate_machine_template_pack(raw)
                norm['source_path'] = str(fp.resolve())
                by_id[norm['pack_id']] = norm
            except (OSError, ValueError, KeyError, TypeError):
                continue
    return sorted(by_id.values(), key=lambda x: (not x.get('builtin', False), x['pack_id']))


def get_machine_template_pack(
    pack_id_or_path: str | Path | dict[str, Any],
    *,
    extra_dirs: list[str | Path] | tuple[str | Path, ...] | None = None,
) -> dict[str, Any]:
    """Resolve a pack by pack_id, JSON file path, or dict."""
    if isinstance(pack_id_or_path, dict):
        return validate_machine_template_pack(pack_id_or_path)
    raw_str = str(pack_id_or_path or '').strip()
    if not raw_str:
        raise ValueError('pack_id_or_path 不能为空')
    cand = Path(raw_str).expanduser()
    if cand.is_file():
        data = json.loads(cand.resolve().read_text(encoding='utf-8-sig'))
        data.pop('record_sha256', None)
        return validate_machine_template_pack(data)

    want = raw_str.lower()
    for pack in list_machine_template_packs(extra_dirs=extra_dirs):
        if pack['pack_id'].lower() == want:
            return pack
    raise FileNotFoundError(f'未找到机型模板包：{pack_id_or_path}')


def register_machine_template_pack(
    pack: dict[str, Any],
    dest_dir: str | Path | None = None,
) -> dict[str, Any]:
    """Validate and atomically persist a custom machine template pack JSON."""
    clean = validate_machine_template_pack({**pack, 'builtin': False})
    target_dir = Path(dest_dir).expanduser().resolve() if dest_dir else machine_packs_directory()
    target_dir.mkdir(parents=True, exist_ok=True)
    record = dict(clean)
    record['record_sha256'] = hashlib.sha256(json_bytes(clean)).hexdigest()

    out_path = target_dir / f"{clean['pack_id']}.json"
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=target_dir,
            prefix='.pack_',
            suffix='.tmp',
            delete=False,
        ) as stream:
            tmp_path = Path(stream.name)
            json.dump(record, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, out_path)
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass
    return {
        **record,
        'path': str(out_path),
        'production_approved': False,
    }


def detect_machine_template_pack(
    asm_name: str = '',
    part_names: list[str] | tuple[str, ...] = (),
    *,
    extra_dirs: list[str | Path] | tuple[str | Path, ...] | None = None,
) -> dict[str, Any]:
    """Score machine template packs against assembly and part names; never guesses ties."""
    asm_text = str(asm_name or '').casefold()
    part_texts = [str(p or '').casefold() for p in part_names if str(p or '').strip()]
    scored: list[dict[str, Any]] = []

    for pack in list_machine_template_packs(extra_dirs=extra_dirs):
        score = 0
        hits: list[str] = []
        for kw in pack['keywords']:
            kl = kw.casefold()
            if kl in asm_text:
                score += 2
                hits.append(f'总装:{kw}')
            part_hits = sum(1 for pt in part_texts if kl in pt)
            if part_hits:
                score += min(part_hits, 3)
                hits.append(f'零件:{kw}×{part_hits}')
        if score > 0:
            scored.append({
                'pack_id': pack['pack_id'],
                'display_name': pack['display_name'],
                'score': score,
                'hits': hits,
            })

    scored.sort(key=lambda r: (-r['score'], r['pack_id']))
    if not scored:
        return {
            'schema_version': 1,
            'status': 'fallback_generic',
            'selected_pack_id': None,
            'candidates': [],
            'note': '未命中特定机型关键词，保持默认模板或请人工手动选择机型包',
            'production_approved': False,
        }
    top_score = scored[0]['score']
    top_group = [c for c in scored if c['score'] == top_score]
    if len(top_group) > 1:
        return {
            'schema_version': 1,
            'status': 'ambiguous',
            'selected_pack_id': None,
            'candidates': scored,
            'note': f"多个机型包并列最高分（{', '.join(c['pack_id'] for c in top_group)}），拒绝自动猜测，请人工确认",
            'production_approved': False,
        }
    winner = scored[0]
    return {
        'schema_version': 1,
        'status': 'matched',
        'selected_pack_id': winner['pack_id'],
        'display_name': winner['display_name'],
        'score': winner['score'],
        'candidates': scored,
        'production_approved': False,
    }


def validate_pack_parameters(pack: dict[str, Any], params: dict[str, Any]) -> dict[str, Any]:
    """Validate runtime numeric parameters against a pack's parameter_schema."""
    norm_pack = validate_machine_template_pack(pack)
    schema = norm_pack.get('parameter_schema') or {}
    issues: list[dict[str, Any]] = []
    normalized: dict[str, float] = {}
    supplied = params if isinstance(params, dict) else {}

    for key, spec in schema.items():
        if key not in supplied or supplied[key] is None or supplied[key] == '':
            if spec.get('default') is not None:
                normalized[key] = float(spec['default'])
            elif spec.get('required'):
                issues.append({'parameter': key, 'code': 'missing_required_parameter', 'message': f'缺少必填参数 {spec["label"]} ({key})'})
            continue
        raw_v = supplied[key]
        if isinstance(raw_v, bool) or not isinstance(raw_v, (int, float)) or not math.isfinite(float(raw_v)):
            issues.append({'parameter': key, 'code': 'invalid_numeric_value', 'message': f'参数 {spec["label"]} 必须为有限数字'})
            continue
        val = float(raw_v)
        mn = spec.get('min')
        mx = spec.get('max')
        if mn is not None and val < float(mn):
            issues.append({'parameter': key, 'code': 'below_minimum', 'message': f'{spec["label"]}={val:g} 小于下限 {mn:g}{spec["unit"]}'})
            continue
        if mx is not None and val > float(mx):
            issues.append({'parameter': key, 'code': 'above_maximum', 'message': f'{spec["label"]}={val:g} 大于上限 {mx:g}{spec["unit"]}'})
            continue
        normalized[key] = val

    return {
        'schema_version': 1,
        'pack_id': norm_pack['pack_id'],
        'valid': len(issues) == 0,
        'normalized_params': normalized,
        'issues': issues,
        'production_approved': False,
    }


def build_five_sheet_config_from_pack(
    pack: dict[str, Any],
    *,
    base_cfg: dict[str, Any] | None = None,
    machine_name: str = '',
    params: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge a validated machine template pack onto base five-sheet config non-destructively."""
    norm_pack = validate_machine_template_pack(pack)
    merged = copy.deepcopy(base_cfg) if isinstance(base_cfg, dict) else {}

    if params is not None:
        p_check = validate_pack_parameters(norm_pack, params)
        if not p_check['valid']:
            raise ValueError(f"机型参数校验失败：{p_check['issues'][0]['message']}")
        norm_params = p_check['normalized_params']
    else:
        norm_params = {
            k: float(v['default'])
            for k, v in (norm_pack.get('parameter_schema') or {}).items()
            if v.get('default') is not None
        }

    mname = str(machine_name or '').strip() or norm_pack['machine_name']
    merged['machine_name'] = mname
    merged['product_title'] = norm_pack['product_title'] if not machine_name else f'{mname}明细表（单台数量）'
    merged['title_block_name'] = norm_pack['title_block_name'] if not machine_name else mname
    merged['remark_rules'] = copy.deepcopy(norm_pack['remark_rules'])
    if norm_pack.get('default_bom_skeleton') and 'bom' not in merged:
        merged['bom'] = copy.deepcopy(norm_pack['default_bom_skeleton'])
    if 'thickness_mm' in norm_params:
        bj = merged.setdefault('banjin', {})
        bj['thickness_mm'] = norm_params['thickness_mm']
    merged['machine_pack_id'] = norm_pack['pack_id']
    return merged
