# -*- coding: utf-8 -*-
"""公司五张套图 DXF 生成、实机只读提取与后验引擎（与桌面 Chutu 版式一致）。

定位与边界：
- 完全兼容桌面 ``Chutu_SW`` / ``D:\\工程\\出图自动化`` 的母图坐标、分张方案、CAXA 字体规则（acadtxt.shx + hztxt.shx）与 AC1021 输出；
- 所有外部目录（模板目录 ``D:\\工程\\出图自动化``、客户总装与零件）保持严格只读，执行前后校验哈希未修改；
- 连接 SolidWorks 2025 仅使用隔离托管会话 ``owned_solidworks`` + STA 线程，并保持 ``production_approved = False``；
- 明确标记 ``views_geometry_from_template = True``（几何/三视图/钣金底图沿用模板母图，动态更新 BOM/下料/红框打孔/三视图总尺/标题栏机名）。
"""

from __future__ import annotations

import copy
from datetime import datetime
import json
import math
import os
from pathlib import Path
import re
from typing import Any
import warnings

from cad_checkpoint import digest_file

warnings.filterwarnings('ignore', category=DeprecationWarning, module=r'ezdxf\.math\._matrix44')

SHEETS_ORDER = ('钣金图', '方管图', '明细图', '总图', '三视图')
VIEW_DIM_LAYER = '三视图标注'
DEFAULT_BANJIN_SHIFT_X = 3000.0
BANJIN_X_MAX = 39000.0

DEFAULT_TEMPLATE_DIRS = (
    Path(__file__).resolve().parents[1] / 'templates' / 'chutu',
    Path(r'D:\工程\出图自动化'),
)
_GENERIC_NAMES = {'总装', '装配体', '总装配体', 'asm', 'assembly', 'sldasm', 'cad'}
_BAD_TTF_NAMES = {
    'simsun', 'simhei', 'simsun.shx', 'simhei.shx',
    '宋体', '黑体', 'nsimsun', 'nsimsun.shx',
    'ms pgothic', 'ms pgothic.shx',
}

DEFAULT_PART_RULES = {
    'bom': {
        'x_min': 38000.0,
        'x_max': 41400.0,
        'y_min': 2000.0,
        'y_max': 6400.0,
        'layers': ['0'],
    },
    'fang': {
        'geom_x_min': 43600.0,
        'text_x_min': 43000.0,
        'y_min': 3700.0,
    },
    'title': {
        'layers': ['细线', '细实线'],
        'y_max': 3700.0,
    },
    'view': {
        'x_min': 41300.0,
        'y_min': 3700.0,
    },
}

DEFAULT_SHEETS_PLAN = [
    {'file': '钣金图', 'parts': ['banjin', 'view', 'title', 'frame']},
    {'file': '方管图', 'parts': ['fang', 'view', 'title', 'frame']},
    {'file': '明细图', 'parts': ['bom', 'view', 'title', 'frame']},
    {'file': '总图', 'parts': ['view', 'fang', 'bom', 'title', 'frame']},
    {'file': '三视图', 'parts': ['view', 'title', 'frame']},
]

DEFAULT_VIEW_DIM_LAYOUT = {
    'front': {'x0': 41928.35, 'y0': 4308.74, 'x1': 42320.07, 'y1': 4614.83},
    'top': {'x0': 41928.35, 'y0': 4749.73, 'x1': 42320.07, 'y1': 5006.96},
    'side': {'x0': 42661.38, 'y0': 4749.73, 'x1': 42966.74, 'y1': 5006.31},
    'offset': 55.0,
    'dimtxt': 42.0,
    'dimasz': 28.0,
}

DEFAULT_CHUTU_CONFIG: dict[str, Any] = {
    'product_title': '1.0米无动力滚筒线明细表（单台数量）',
    'title_block_name': '1.0米无动力滚筒',
    'machine_name': '1.0米无动力滚筒线',
    'pack_folder_suffix': '材料表',
    'font': {
        'style': '宋体',
        'font_file': 'acadtxt.shx',
        'bigfont': 'hztxt.shx',
        'mtext_fmt': '%s',
        'dxfversion': 'AC1021',
    },
    'remark_rules': {
        'allowed': ['外购件', '加工件'],
        'purchased_keywords': ['滚筒', '脚杯', '地脚', '轴承', '螺栓'],
        'machined_keywords': ['方管', '侧板', '连接件', '钣金', '焊接', '槽钢'],
    },
    'bom': [
        {'no': 1, 'name': '无动力滚筒', 'spec': '%%C50-720mm（镀锌）', 'qty': 18, 'remark': '外购件'},
        {'no': 2, 'name': '脚杯', 'spec': 'D100-M16x100', 'qty': 4, 'remark': '外购件'},
        {'no': 3, 'name': '40-60方管', 'spec': '504mm / 3.0mm厚', 'qty': 4, 'remark': '加工件'},
        {'no': 4, 'name': '40-60方管', 'spec': '630mm / 3.0mm厚', 'qty': 1, 'remark': '加工件'},
        {'no': 5, 'name': '40-60方管带孔', 'spec': '640mm / 3.0mm厚', 'qty': 2, 'remark': '加工件'},
        {'no': 6, 'name': '槽钢侧板', 'spec': '电泳 L1000', 'qty': 2, 'remark': '加工件'},
        {'no': 7, 'name': '连接件-2', 'spec': '134x77x67', 'qty': 4, 'remark': '加工件'},
        {'no': 8, 'name': '连接件-3', 'spec': '130x40x4', 'qty': 2, 'remark': '加工件'},
        {'no': 9, 'name': '连接件-4', 'spec': '60x35x4', 'qty': 4, 'remark': '加工件'},
    ],
    'xialiao': {
        'title': '40-60方管-3.0mm厚下料',
        'note': '其中两支打孔',
        'extra_line': '40-60方管-2.0mm厚下料 X 2 件',
        'hint': '方管下料为单台数量',
        'tubes': [
            {'label': '1：504mm  X 4 支', 'len': 504, 'qty': 4},
            {'label': '2：630mm  X 1 支', 'len': 630, 'qty': 1},
            {'label': '3：640mm  X 2 支', 'len': 640, 'qty': 2},
        ],
    },
    'redbox': {
        'total_len': '640',
        'seg_a': '270',
        'seg_b': '100',
        'seg_c': '270',
        'hole_note': '2-%%C10打穿',
    },
    'banjin': {
        'base_dxf': 'banjin_template.dxf',
        'thickness_mm': 4,
        'material_text': '碳钢板  4 mm',
        'bend_note': '红色线为折弯线，折弯90度',
        'weld_note': '打码焊接线，不用折弯',
        'parts': [
            {'name': '槽钢侧板', 'qty_default': 2, 'label': '侧板'},
            {'name': '连接件-2', 'qty_default': 4, 'label': '连接件-2'},
            {'name': '连接件-3', 'qty_default': 2, 'label': '连接件-3'},
            {'name': '连接件-4', 'qty_default': 4, 'label': '连接件-4'},
        ],
        'layout': {
            'bend_note': {'x': 36567.5, 'y': 5860.5, 'h': 40},
            'material': {'x': 36569.2, 'y': 5727.0, 'h': 80},
            'weld_note': {'x': 37030.4, 'y': 4610.1, 'h': 18},
            'qty_positions': [
                {'x': 36757.7, 'y': 5162.1, 'h': 50},
                {'x': 36758.0, 'y': 4806.1, 'h': 50},
                {'x': 36759.2, 'y': 4492.9, 'h': 50},
                {'x': 36754.0, 'y': 4250.2, 'h': 50},
            ],
        },
        'shift_x': 3000,
    },
    'overall_dims': {'length': 1000, 'width': 819, 'height': 661, 'roller_len': 720, 'source': 'config'},
    'layout': {
        'bom_title': {'x': 39066.3, 'y': 6053.1, 'h': 78},
        'bom_headers': [
            {'x': 39134.3, 'y': 5940.0, 'h': 62, 'text': ' 型号'},
            {'x': 39619.0, 'y': 5940.0, 'h': 62, 'text': '规格'},
            {'x': 40208.5, 'y': 5936.2, 'h': 50, 'text': '数量/单台'},
        ],
        'bom_cols': {
            'no_x': 38957.8,
            'name_x': 39075.9,
            'spec_x': 39428.4,
            'qty_x': 40282.9,
            'remark_x': 40491.9,
            'no_h': 78,
            'cell_h': 52,
        },
        'bom_rows_y': [5842.7, 5742.7, 5648.5, 5550.2, 5449.1, 5350.8, 5251.0, 5150.2, 5049.3],
        'xialiao_title': {'x': 44101.4, 'y': 4574.4, 'h': 100},
        'xialiao_lines': [
            {'x': 44175.1, 'y': 4274.2, 'h': 100},
            {'x': 44175.1, 'y': 4103.6, 'h': 100},
            {'x': 44175.1, 'y': 3933.0, 'h': 100},
        ],
        'xialiao_note': {'x': 44650.0, 'y': 4785.0, 'h': 105},
        'xialiao_extra': {'x': 44140.0, 'y': 5620.0, 'h': 78},
        'xialiao_hint': {'x': 43160.8, 'y': 4238.7, 'h': 70},
        'bom_cell_pad': 30,
        'bom_right_limit': 42500,
        'bom_cell_vpad': 36,
        'xialiao_box_pad': 55,
    },
    'view_dim_layout': copy.deepcopy(DEFAULT_VIEW_DIM_LAYOUT),
}


def detect_default_template_dir() -> Path | None:
    """Return the read-only Chutu template directory if both required DXFs exist."""
    import os

    candidates: list[Path] = []
    env_dir = str(os.environ.get('SW_AI_CHUTU_TEMPLATE_DIR') or '').strip()
    if env_dir:
        candidates.append(Path(env_dir).expanduser())
    try:
        from factory_craft_settings import load_craft_config
        saved = str((load_craft_config().get('export_prefs') or {}).get('default_chutu_template_dir') or '').strip()
        if saved:
            candidates.append(Path(saved).expanduser())
    except Exception:
        pass
    candidates.extend(DEFAULT_TEMPLATE_DIRS)

    seen: set[str] = set()
    for cand in candidates:
        key = str(cand).casefold()
        if key in seen:
            continue
        seen.add(key)
        try:
            if not cand.is_dir():
                continue
            has_master = (cand / 'reference_写全.dxf').is_file() or (cand / 'chutu_template.dxf').is_file()
            has_banjin = (cand / 'banjin_template.dxf').is_file()
            if has_master and has_banjin:
                return cand
        except OSError:
            continue
    return None


def resolve_template_bundle(template_dir: str | Path | None = None) -> dict[str, Any]:
    """Resolve read-only master DXF, banjin DXF, optional config JSON, and their SHA256."""
    if template_dir is None:
        resolved_dir = detect_default_template_dir()
        if resolved_dir is None:
            raise FileNotFoundError(
                '未找到公司出图模板目录；请在「⚙ 工艺参数」中配置或在出图页手动选择包含 reference_写全.dxf 与 banjin_template.dxf 的目录。'
            )
    else:
        resolved_dir = Path(template_dir).expanduser().resolve(strict=True)
        if not resolved_dir.is_dir():
            raise ValueError(f'模板目录无效：{resolved_dir}')

    master_dxf = next(
        (resolved_dir / name for name in ('reference_写全.dxf', 'chutu_template.dxf') if (resolved_dir / name).is_file()),
        None,
    )
    banjin_dxf = resolved_dir / 'banjin_template.dxf'
    if master_dxf is None or not banjin_dxf.is_file():
        raise FileNotFoundError(f'模板目录缺少 reference_写全.dxf/chutu_template.dxf 或 banjin_template.dxf：{resolved_dir}')

    config_json = resolved_dir / 'chutu_config.json'
    hashes = {
        'master_dxf': digest_file(master_dxf),
        'banjin_dxf': digest_file(banjin_dxf),
    }
    if config_json.is_file():
        hashes['config_json'] = digest_file(config_json)

    return {
        'template_dir': resolved_dir,
        'master_dxf': master_dxf,
        'banjin_dxf': banjin_dxf,
        'config_json': config_json if config_json.is_file() else None,
        'template_sha256': hashes,
    }


def infer_machine_name(asm_path: str | Path | None, fallback: str = '1.0米无动力滚筒线') -> str:
    """Derive a readable machine name from an assembly path without mutating paths."""
    if not asm_path:
        return fallback
    p = Path(asm_path)
    stem = p.stem.strip()
    if stem and stem.casefold() not in _GENERIC_NAMES:
        cleaned = re.sub(r'[（(][^()（）]*(?:台面|H|宽)[^()（）]*[）)]$', '', stem).strip()
        return cleaned or stem
    for parent in p.parents:
        name = parent.name.strip()
        if not name or name.casefold() in _GENERIC_NAMES:
            continue
        cleaned = re.sub(r'[（(][^()（）]*(?:台面|650H)[^()（）]*[）)]$', '', name).strip()
        return cleaned or name
    return fallback


def _plain(text: Any) -> str:
    if not text:
        return ''
    s = re.sub(r'\{\\f[^;]+;([^}]*)\}', r'\1', str(text))
    s = re.sub(r'\\[A-Za-z][^;]*;', '', s)
    return s.strip()


def _norm_text(text: Any) -> str:
    return re.sub(r'\s+', '', _plain(text))


def _cad_spec_text(text: Any) -> str:
    """Normalize diameter symbols to AutoCAD ``%%C`` so CAXA SHX renders Ø reliably."""
    if not text:
        return '' if text is None else str(text)
    s = str(text)
    s = re.sub(r'[ØøφΦФ⌀￥¥]\s*(?=\d)', '%%C', s)
    for ch in ('Ø', 'ø', 'φ', 'Φ', 'Ф', '⌀'):
        s = s.replace(ch, '%%C')
    return s


def _font_cfg(cfg: dict[str, Any] | None) -> dict[str, str]:
    f = (cfg or {}).get('font') or {}
    return {
        'style': str(f.get('style') or '宋体'),
        'font_file': str(f.get('font_file') or 'acadtxt.shx'),
        'bigfont': str(f.get('bigfont') or 'hztxt.shx'),
        'mtext_fmt': str(f.get('mtext_fmt') or '%s'),
        'dxfversion': str(f.get('dxfversion') or 'AC1021'),
    }


def _fmt_mtext(cfg: dict[str, Any], text: str) -> str:
    tpl = _font_cfg(cfg)['mtext_fmt']
    return tpl % text if '%s' in tpl else str(text)


def _set_style_font(style: Any, font_file: str, bigfont: str) -> None:
    try:
        style.dxf.font = font_file
    except Exception:
        pass
    try:
        if font_file.lower().endswith(('.ttf', '.ttc', '.otf')):
            style.dxf.bigfont = ''
        else:
            style.dxf.bigfont = bigfont or ''
    except Exception:
        pass


def _strip_mtext_forced_fonts(doc: Any) -> int:
    n = 0
    braced = re.compile(r'\{\\f(?:N?SimSun|SimHei|宋体|黑体|MS PGothic)[^;]*;([^}]*)\}', re.I)
    bare = re.compile(r'\\f(?:N?SimSun|SimHei|宋体|黑体|MS PGothic)[^;]*;', re.I)

    def fix_text(s: str) -> tuple[str, int]:
        if not s:
            return s, 0
        total = 0
        cur = s
        for _ in range(30):
            nxt, c1 = braced.subn(r'\1', cur)
            nxt, c2 = bare.subn('', nxt)
            total += c1 + c2
            if c1 == 0 and c2 == 0:
                break
            cur = nxt
        return cur, total

    def iter_entities():
        for layout in doc.layouts:
            for e in layout:
                yield e
        for block in doc.blocks:
            for e in block:
                yield e

    for e in iter_entities():
        try:
            dt = e.dxftype()
        except Exception:
            continue
        if dt == 'MTEXT':
            new, c = fix_text(e.text)
            if c:
                e.text = new
                n += c
        elif dt in ('TEXT', 'ATTRIB', 'ATTDEF'):
            try:
                new, c = fix_text(e.dxf.text)
                if c:
                    e.dxf.text = new
                    n += c
            except Exception:
                pass
        elif dt == 'DIMENSION':
            try:
                ov = e.dxf.get('text') or ''
                new, c = fix_text(ov)
                if c:
                    e.dxf.text = new
                    n += c
            except Exception:
                pass
    return n


def _ensure_caxa_fonts(doc: Any, cfg: dict[str, Any]) -> None:
    """Configure SHX + bigfont styles and remove bare SimSun/SimHei references."""
    fc = _font_cfg(cfg)
    style_name = fc['style']
    font_file = fc['font_file']
    bigfont = fc['bigfont']

    if style_name not in doc.styles:
        attrs = {'font': font_file}
        if bigfont and not font_file.lower().endswith(('.ttf', '.ttc', '.otf')):
            attrs['bigfont'] = bigfont
        doc.styles.new(style_name, dxfattribs=attrs)
    else:
        _set_style_font(doc.styles.get(style_name), font_file, bigfont)

    for style in doc.styles:
        try:
            font = (style.dxf.get('font') or '').strip()
        except Exception:
            continue
        key = font.lower()
        if key in _BAD_TTF_NAMES or key.replace('.shx', '') in {'simsun', 'simhei', 'nsimsun'}:
            _set_style_font(style, font_file, bigfont)
        elif key in {'txt', 'romans', 'simplex', 'isocp', 'acadtxt'}:
            try:
                style.dxf.font = font + '.shx'
            except Exception:
                pass

    try:
        if 'Standard' in doc.styles:
            _set_style_font(doc.styles.get('Standard'), font_file, bigfont)
    except Exception:
        pass
    _strip_mtext_forced_fonts(doc)


def _save_dxf_ac1021(doc: Any, path: Path, cfg: dict[str, Any] | None = None) -> None:
    ver = _font_cfg(cfg).get('dxfversion', 'AC1021')
    try:
        doc.dxfversion = ver
    except Exception:
        try:
            doc.dxfversion = 'AC1021'
        except Exception:
            pass
    try:
        doc.units = 4
    except Exception:
        pass
    doc.saveas(str(path))


def _normalize_remark(cfg: dict[str, Any], remark: Any) -> str:
    allowed = set((cfg.get('remark_rules') or {}).get('allowed') or ('外购件', '加工件'))
    r = str(remark or '').strip()
    if '现货' in r:
        return '外购件'
    if r in allowed:
        return r
    purchased_kw = (cfg.get('remark_rules') or {}).get('purchased_keywords') or ()
    for kw in purchased_kw:
        if kw in r:
            return '外购件'
    return '加工件'


def _validate_bom(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    rows = []
    for item in cfg.get('bom') or ():
        row = dict(item)
        row['remark'] = _normalize_remark(cfg, row.get('remark', '加工件'))
        row['spec'] = _cad_spec_text(row.get('spec', '')).strip()
        if not row['spec']:
            raise ValueError(f"BOM 第 {row.get('no')} 行缺少规格尺寸，已拒绝去除规格出图")
        rows.append(row)
    return rows


def _asm_box(asm_doc: Any) -> tuple[float, ...] | None:
    for arg in (0, False, True):
        try:
            box = asm_doc.GetBox(arg)
            if box and len(box) == 6:
                return tuple(float(v) for v in box)
        except Exception:
            pass
    return None


def _comp_box(comp: Any, c_doc: Any, sw: Any, module: Any) -> tuple[float, ...] | None:
    if c_doc is not None:
        try:
            part_doc = sw._as_interface(module, c_doc, 'IPartDoc')
            box = part_doc.GetPartBox(True)
            if box and len(box) == 6:
                return tuple(float(v) for v in box)
        except Exception:
            pass
    for args in ((False, False), (False,)):
        try:
            box = comp.GetBox(*args)
            if box and len(box) == 6:
                return tuple(float(v) for v in box)
        except Exception:
            pass
    return None


def read_assembly_for_five_sheets(asm_path: str | Path, sw_exe: str | Path, *, reuse_existing: bool = False) -> dict[str, Any]:
    """Open assembly read-only in an isolated owned SolidWorks session and extract BOM/envelope."""
    import solidworks_generator as sw
    from sw_owned_launch import select_sw_session
    from sw_session import close_owned_document, require_model_write, run_on_task_sta

    target = Path(asm_path).expanduser().resolve(strict=True)
    if target.suffix.casefold() != '.sldasm':
        raise ValueError(f'需要总装 .SLDASM 文件：{target}')
    exe = Path(sw_exe).expanduser().resolve(strict=True)
    before_sha = digest_file(target)

    def _job() -> dict[str, Any]:
        with select_sw_session(exe, reuse_existing=reuse_existing) as binding:
            lease = require_model_write()
            module = sw.ensure_solidworks_typelib()
            app = sw._as_interface(module, binding.app, 'ISldWorks')
            lease.note_bound_application(binding.app)
            lease.note_bound_application(app)
            opened = app.OpenDoc6(str(target), 2, 1, '', 0, 0)
            raw_doc = opened[0] if isinstance(opened, tuple) else opened
            if raw_doc is None:
                raise RuntimeError(f'SolidWorks 无法只读打开总装：{target}')
            model = sw._as_interface(module, raw_doc, 'IModelDoc2')
            asm_doc = sw._as_interface(module, raw_doc, 'IAssemblyDoc')
            title = str(sw._com_read(model, 'GetTitle'))
            lease.note_owned_document(title, handle_id=id(raw_doc))
            try:
                cfg_name = ''
                try:
                    cfg_mgr = sw._com_read(model, 'ConfigurationManager')
                    act_cfg = sw._com_read(cfg_mgr, 'ActiveConfiguration')
                    cfg_name = str(sw._com_read(act_cfg, 'Name') or '')
                except Exception:
                    cfg_name = ''

                box = _asm_box(asm_doc)
                if not box:
                    raise RuntimeError('未能读取总装包围盒尺寸（GetBox）')
                ext_mm = [abs(box[3] - box[0]) * 1000.0, abs(box[4] - box[1]) * 1000.0, abs(box[5] - box[2]) * 1000.0]

                top_counts: dict[str, int] = {}
                for raw_c in list(asm_doc.GetComponents(True) or ()):
                    comp = sw._as_interface(module, raw_c, 'IComponent2')
                    try:
                        if bool(comp.IsSuppressed()):
                            continue
                    except Exception:
                        pass
                    raw_name = str(sw._com_read(comp, 'Name2') or '').split('/')[-1]
                    base = re.sub(r'-\d+$', '', raw_name).strip()
                    if base:
                        top_counts[base] = top_counts.get(base, 0) + 1

                leaf_parts: dict[str, dict[str, Any]] = {}
                for raw_c in list(asm_doc.GetComponents(False) or ()):
                    comp = sw._as_interface(module, raw_c, 'IComponent2')
                    try:
                        if bool(comp.IsSuppressed()):
                            continue
                    except Exception:
                        continue
                    c_path = str(sw._com_read(comp, 'GetPathName') or '')
                    if c_path.lower().endswith('.sldasm'):
                        continue
                    c_doc = None
                    try:
                        c_doc = comp.GetModelDoc2()
                        if c_doc is not None:
                            doc_iface = sw._as_interface(module, c_doc, 'IModelDoc2')
                            if int(sw._com_read(doc_iface, 'GetType')) == 2:
                                continue
                    except Exception:
                        c_doc = None

                    raw_name = str(sw._com_read(comp, 'Name2') or '').split('/')[-1]
                    base = re.sub(r'-\d+$', '', raw_name).strip()
                    stem = Path(c_path).stem if c_path else base
                    key = stem or base
                    if not key:
                        continue

                    cbox = _comp_box(comp, c_doc, sw, module)
                    spans = sorted(
                        [abs(cbox[3] - cbox[0]) * 1000.0, abs(cbox[4] - cbox[1]) * 1000.0, abs(cbox[5] - cbox[2]) * 1000.0]
                    ) if cbox else None

                    rec = leaf_parts.get(key)
                    if rec is None:
                        rec = {
                            'name': key,
                            'base_name': base,
                            'path': c_path,
                            'count': 0,
                            'sorted_spans_mm': [round(v, 3) for v in spans] if spans else None,
                            'max_span_mm': round(spans[2], 3) if spans else None,
                        }
                        leaf_parts[key] = rec
                    elif rec['max_span_mm'] is None and spans:
                        rec['sorted_spans_mm'] = [round(v, 3) for v in spans]
                        rec['max_span_mm'] = round(spans[2], 3)
                    rec['count'] += 1

                roller_len = None
                best_roller = 0.0
                for rec in leaf_parts.values():
                    nm = rec['name']
                    if not (any(k in nm for k in ('滚筒', '辊', '琨管', 'roller', 'Roller')) or '720' in nm):
                        continue
                    span = rec.get('max_span_mm')
                    if span is not None and span >= 200.0 and span > best_roller:
                        best_roller = span
                if best_roller > 0.0:
                    roller_len = int(round(best_roller))

                detected_tubes = []
                for rec in leaf_parts.values():
                    nm = rec['name']
                    if '方管' not in nm and '方管' not in rec.get('base_name', ''):
                        continue
                    span = rec.get('max_span_mm')
                    if span is None or span <= 0:
                        m = re.search(r'(\d{3,4})', nm)
                        span = float(m.group(1)) if m else 0.0
                    if span > 0:
                        detected_tubes.append({
                            'name': nm,
                            'len': int(round(span)),
                            'qty': int(rec['count']),
                            'drilled': ('打孔' in nm or '孔' in nm),
                        })
                detected_tubes.sort(key=lambda t: (t['len'], t['name']))

                payload = {
                    'asm': str(target),
                    'source_sha256': before_sha,
                    'configuration': cfg_name,
                    'overall': {
                        'length': int(round(ext_mm[0])),
                        'height': int(round(ext_mm[1])),
                        'width': int(round(ext_mm[2])),
                        'roller_len': roller_len,
                        'source': 'sw_getbox',
                        'raw_mm': [round(v, 2) for v in ext_mm],
                    },
                    'counts': top_counts,
                    'leaf_parts': leaf_parts,
                    'detected_tubes': detected_tubes,
                }
            finally:
                close_owned_document(lease, app, title)
                for child_t in list(lease.owned_docs):
                    close_owned_document(lease, app, child_t)
        payload['popup_events'] = list(getattr(binding, 'popup_events', ()) or ())
        return payload

    result = run_on_task_sta(_job, timeout=240, task_name='five-sheet-sw-read')
    after_sha = digest_file(target)
    if after_sha != before_sha:
        raise RuntimeError(f'只读提取期间装配体原件哈希发生变化：{target}')
    return result


def sync_xialiao_from_bom(cfg: dict[str, Any], bom: list[dict[str, Any]]) -> None:
    tubes_cfg = cfg.setdefault('xialiao', {}).setdefault('tubes', [])
    for t in tubes_cfg:
        length = t['len']
        for row in bom:
            if f"{length}mm" in row.get('spec', '') and '方管' in row.get('name', ''):
                t['qty'] = int(row['qty'])
                break
    for i, t in enumerate(tubes_cfg):
        t['label'] = f"{i + 1}：{t['len']}mm  X {t['qty']} 支"


def _apply_sw_data_to_config(cfg: dict[str, Any], sw_data: dict[str, Any]) -> None:
    ov = sw_data.get('overall') or {}
    od = cfg.setdefault('overall_dims', {})
    for k in ('length', 'width', 'height', 'roller_len'):
        if ov.get(k) is not None:
            od[k] = int(ov[k])
    od['source'] = ov.get('source') or 'sw_getbox'
    if ov.get('raw_mm'):
        od['raw_mm'] = list(ov['raw_mm'])

    top_counts = sw_data.get('counts') or {}
    leaf_parts = sw_data.get('leaf_parts') or {}
    leaf_counts = {k: int(v.get('count', 0)) for k, v in leaf_parts.items()}

    def match_count(keys: tuple[str, ...], exact_leaf: tuple[str, ...] = ()) -> int:
        for ek in exact_leaf:
            if ek in leaf_counts and leaf_counts[ek] > 0:
                return leaf_counts[ek]
        if leaf_counts:
            total = sum(v for k, v in leaf_counts.items() if any(kw.lower() in k.lower() for kw in keys))
            if total > 0:
                return total
        return sum(int(v) for k, v in top_counts.items() if any(kw.lower() in k.lower() for kw in keys))

    bom = cfg.get('bom') or []
    roller_len = od.get('roller_len')
    for row in bom:
        nm = str(row.get('name') or '')
        if '方管' in nm:
            continue
        if nm == '无动力滚筒':
            cnt = match_count(('滚筒', '辊管', '琨管', 'roller', '720'))
            if cnt > 0:
                row['qty'] = cnt
            if roller_len:
                row['spec'] = re.sub(r'(\d{3,4})\s*mm', f'{int(roller_len)}mm', str(row.get('spec') or ''))
        elif nm == '脚杯':
            cnt = match_count(('脚杯', '地脚'))
            if cnt > 0:
                row['qty'] = cnt
        elif nm == '槽钢侧板':
            cnt = match_count(('侧板', '槽钢', '两侧挡板'))
            if cnt > 0:
                row['qty'] = cnt
        elif nm == '连接件-2':
            cnt = match_count(('连接件-2', '连接件2', '下连接'), exact_leaf=('2', '连接件-2', '下连接'))
            if cnt > 0:
                row['qty'] = cnt
        elif nm == '连接件-3':
            cnt = match_count(('连接件-3', '连接件3'), exact_leaf=('3', '连接件-3'))
            if cnt > 0:
                row['qty'] = cnt
        elif nm == '连接件-4':
            cnt = match_count(('连接件-4', '连接件4'), exact_leaf=('4', '连接件-4'))
            if cnt > 0:
                row['qty'] = cnt

    detected_tubes = sw_data.get('detected_tubes') or []
    if detected_tubes:
        non_tubes = [dict(r) for r in bom if '方管' not in str(r.get('name') or '')]
        insert_at = next((idx for idx, r in enumerate(bom) if '方管' in str(r.get('name') or '')), len(non_tubes))
        new_tube_rows = []
        new_xialiao_tubes = []
        drilled_len = None
        for idx, t in enumerate(detected_tubes, start=1):
            t_len = int(t['len'])
            t_qty = int(t['qty'])
            is_drilled = bool(t.get('drilled'))
            new_tube_rows.append({
                'no': 0,
                'name': '40-60方管带孔' if is_drilled else '40-60方管',
                'spec': f'{t_len}mm / 3.0mm厚',
                'qty': t_qty,
                'remark': '加工件',
            })
            new_xialiao_tubes.append({
                'label': f'{idx}：{t_len}mm  X {t_qty} 支',
                'len': t_len,
                'qty': t_qty,
            })
            if is_drilled:
                drilled_len = t_len
        combined = non_tubes[:insert_at] + new_tube_rows + non_tubes[insert_at:]
        for idx, r in enumerate(combined, start=1):
            r['no'] = idx
        cfg['bom'] = combined
        cfg.setdefault('xialiao', {})['tubes'] = new_xialiao_tubes
        if drilled_len:
            rb = cfg.setdefault('redbox', {})
            rb['total_len'] = str(drilled_len)
            if drilled_len != 640:
                hole_span = 100
                side = int(round((drilled_len - hole_span) / 2.0))
                if side > 0:
                    rb['seg_a'] = str(side)
                    rb['seg_b'] = str(hole_span)
                    rb['seg_c'] = str(side)


def build_five_sheet_config(
    base_cfg: dict[str, Any] | None = None,
    *,
    sw_data: dict[str, Any] | None = None,
    machine_name: str | None = None,
    product_title: str | None = None,
    title_block_name: str | None = None,
    thickness_mm: float | None = None,
    config_override: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Merge template config, optional user overrides, and live SolidWorks assembly readback."""
    cfg = copy.deepcopy(base_cfg or DEFAULT_CHUTU_CONFIG)
    if config_override:
        for k, v in config_override.items():
            if isinstance(v, dict) and isinstance(cfg.get(k), dict):
                cfg[k].update(v)
            else:
                cfg[k] = copy.deepcopy(v)

    if machine_name and machine_name.strip():
        clean_name = machine_name.strip()
        cfg['machine_name'] = clean_name
        if not product_title and not (config_override and 'product_title' in config_override):
            cfg['product_title'] = f'{clean_name}明细表（单台数量）'
        if not title_block_name and not (config_override and 'title_block_name' in config_override):
            cfg['title_block_name'] = clean_name

    if product_title and product_title.strip():
        cfg['product_title'] = product_title.strip()
    if title_block_name and title_block_name.strip():
        cfg['title_block_name'] = title_block_name.strip()

    if thickness_mm is not None:
        if not math.isfinite(float(thickness_mm)) or float(thickness_mm) <= 0:
            raise ValueError('钣金板厚必须大于 0 mm')
        bj = cfg.setdefault('banjin', {})
        t_val = int(thickness_mm) if float(thickness_mm).is_integer() else float(thickness_mm)
        bj['thickness_mm'] = t_val
        bj['material_text'] = f'碳钢板  {t_val} mm'

    if sw_data:
        _apply_sw_data_to_config(cfg, sw_data)

    cfg['bom'] = _validate_bom(cfg)
    sync_xialiao_from_bom(cfg, cfg['bom'])
    return cfg


def _iter_mtext(msp: Any):
    for e in msp.query('MTEXT'):
        yield e


def _iter_texts_all(msp: Any):
    for e in msp.query('MTEXT'):
        yield e
    for e in msp.query('TEXT'):
        yield e


def _find_mtext_near(msp: Any, x: float, y: float, tol: float = 40.0):
    best = None
    best_d = 1e18
    for e in _iter_mtext(msp):
        ex, ey, _ = e.dxf.insert
        d = (ex - x) ** 2 + (ey - y) ** 2
        if d < best_d and d < tol * tol:
            best_d = d
            best = e
    return best


def _est_text_width(text: str, height: float) -> float:
    if not text:
        return 0.0
    w = 0.0
    h = float(height)
    for ch in text:
        o = ord(ch)
        if o > 0x2E80 or ch in '（）【】—…℃Øøφ×％°':
            w += h * 1.28
        elif ch.isdigit() or ch in '.:;/+-_=*#@%~':
            w += h * 0.62
        elif ch == ' ':
            w += h * 0.42
        elif ch.isascii() and ch.isalpha():
            w += h * 0.68
        else:
            w += h * 0.72
    return w * 1.18


def _set_mtext(e: Any, cfg: dict[str, Any], text: str, height: float | None = None,
               layer: str | None = None, attachment: int = 4) -> None:
    e.text = _fmt_mtext(cfg, text)
    style = _font_cfg(cfg)['style']
    try:
        e.dxf.style = style
    except Exception:
        pass
    if height is not None:
        e.dxf.char_height = float(height)
    if layer is not None:
        e.dxf.layer = layer
    try:
        e.dxf.attachment_point = int(attachment)
    except Exception:
        pass


def _add_mtext(msp: Any, cfg: dict[str, Any], x: float, y: float, text: str,
               height: float, layer: str = '0', attachment: int = 4):
    return msp.add_mtext(
        _fmt_mtext(cfg, text),
        dxfattribs={
            'insert': (float(x), float(y), 0.0),
            'char_height': float(height),
            'style': _font_cfg(cfg)['style'],
            'layer': layer,
            'attachment_point': int(attachment),
        },
    )


def _upsert_mtext(
    msp: Any,
    cfg: dict[str, Any],
    x: float,
    y: float,
    text: str,
    height: float,
    layer: str = '0',
    tol: float = 50.0,
    box_width: float | None = None,
    keep_y: bool = False,
    nowrap: bool = False,
):
    e = _find_mtext_near(msp, x, y, tol=tol)
    if e is not None:
        _set_mtext(e, cfg, text, height=height, layer=layer, attachment=4)
        try:
            old_y = e.dxf.insert[1]
            z = e.dxf.insert[2] if len(e.dxf.insert) > 2 else 0
            e.dxf.insert = (float(x), old_y if keep_y else float(y), z)
        except Exception:
            pass
    else:
        e = _add_mtext(msp, cfg, x, y, text, height, layer=layer, attachment=4)
    try:
        if nowrap:
            e.dxf.width = 0.0
        elif box_width is not None:
            e.dxf.width = float(max(box_width, _est_text_width(text, height) + 4.0))
    except Exception:
        pass
    return e


def _detect_bom_grid(msp: Any) -> dict[str, Any] | None:
    expect = [38885.9, 39052.1, 39410.7, 40177.8, 40416.5, 40885.9]
    found = []
    for target in expect:
        best = None
        best_d = 1e9
        for e in msp.query('LINE'):
            x1, y1, _ = e.dxf.start
            x2, y2, _ = e.dxf.end
            if abs(x1 - x2) > 1.0:
                continue
            d = abs(x1 - target)
            if d < best_d and d < 80 and abs(y1 - y2) > 500:
                best_d = d
                best = e
        if best is None:
            found = []
            break
        found.append(best)

    if found:
        left0 = found[0].dxf.start[0]
        right0 = found[-1].dxf.start[0]
        h_lines = []
        for e in msp.query('LINE'):
            x1, y1, _ = e.dxf.start
            x2, y2, _ = e.dxf.end
            if abs(y1 - y2) > 0.5:
                continue
            a, b = min(x1, x2), max(x1, x2)
            if abs(a - left0) < 3 and abs(b - right0) < 3:
                h_lines.append(e)
        return {'verticals': found, 'horizontals': h_lines, 'xs': [float(v.dxf.start[0]) for v in found]}

    # Fallback for fitted/expanded BOM grids shifted beyond 80mm from template Xs
    left_cand: list[tuple[int, float, Any]] = []
    for e in msp.query('LINE'):
        x1, y1, _ = e.dxf.start
        x2, y2, _ = e.dxf.end
        if abs(x1 - x2) <= 1.0 and abs(y1 - y2) > 500.0 and abs(x1 - 38885.9) < 80.0:
            layer_rank = 0 if (getattr(e.dxf, 'layer', None) or '0') == '0' else 1
            left_cand.append((layer_rank, abs(x1 - 38885.9), e))
    if not left_cand:
        return None
    left_cand.sort(key=lambda item: (item[0], item[1]))
    left0 = float(left_cand[0][2].dxf.start[0])

    h_cands = []
    buckets: dict[float, list[Any]] = {}
    for e in msp.query('LINE'):
        x1, y1, _ = e.dxf.start
        x2, y2, _ = e.dxf.end
        if abs(y1 - y2) > 0.5 or not (3000.0 <= y1 <= 6300.0):
            continue
        a, b = min(x1, x2), max(x1, x2)
        if abs(a - left0) < 3.0 and (b - a) >= 1000.0:
            h_cands.append(e)
            bkey = round(b * 2.0) / 2.0
            buckets.setdefault(bkey, []).append(e)
    if not buckets:
        return None
    dom_bucket_key = max(buckets.keys(), key=lambda k: (len(buckets[k]), k))
    right_vals = [max(float(e.dxf.start[0]), float(e.dxf.end[0])) for e in buckets[dom_bucket_key]]
    right0 = sum(right_vals) / len(right_vals)
    h_lines = [
        e for e in h_cands
        if abs(min(float(e.dxf.start[0]), float(e.dxf.end[0])) - left0) < 3.0
        and abs(max(float(e.dxf.start[0]), float(e.dxf.end[0])) - right0) < 3.0
    ]

    v_layer0: list[Any] = []
    v_all: list[Any] = []
    for e in msp.query('LINE'):
        x1, y1, _ = e.dxf.start
        x2, y2, _ = e.dxf.end
        if abs(x1 - x2) > 1.0 or abs(y1 - y2) <= 500.0:
            continue
        ym, yM = min(y1, y2), max(y1, y2)
        if (left0 - 2.0) <= x1 <= (right0 + 2.0) and ym >= 3000.0 and yM <= 6400.0:
            v_all.append(e)
            if (getattr(e.dxf, 'layer', None) or '0') == '0':
                v_layer0.append(e)

    def _dedup_verts(verts: list[Any]) -> list[Any]:
        verts_sorted = sorted(verts, key=lambda v: float(v.dxf.start[0]))
        cols_out: list[Any] = []
        for v in verts_sorted:
            vx = float(v.dxf.start[0])
            vh = abs(float(v.dxf.start[1]) - float(v.dxf.end[1]))
            if cols_out and abs(vx - float(cols_out[-1].dxf.start[0])) < 5.0:
                prev_h = abs(float(cols_out[-1].dxf.start[1]) - float(cols_out[-1].dxf.end[1]))
                if vh > prev_h:
                    cols_out[-1] = v
            else:
                cols_out.append(v)
        return cols_out

    cols_v = _dedup_verts(v_layer0)
    if len(cols_v) < 6:
        cols_all = _dedup_verts(v_all)
        if len(cols_all) > len(cols_v):
            cols_v = cols_all
    if (
        len(cols_v) < 2
        or abs(float(cols_v[0].dxf.start[0]) - left0) >= 3.0
        or abs(float(cols_v[-1].dxf.start[0]) - right0) >= 3.0
    ):
        return None
    return {'verticals': cols_v, 'horizontals': h_lines, 'xs': [float(v.dxf.start[0]) for v in cols_v]}


def _shift_line_x(e: Any, which: str, new_x: float) -> None:
    x1, y1, z1 = e.dxf.start
    x2, y2, z2 = e.dxf.end
    if which == 'both':
        e.dxf.start = (new_x, y1, z1)
        e.dxf.end = (new_x, y2, z2)
    elif which == 'right':
        if x1 >= x2:
            e.dxf.start = (new_x, y1, z1)
        else:
            e.dxf.end = (new_x, y2, z2)
    elif which == 'left':
        if x1 <= x2:
            e.dxf.start = (new_x, y1, z1)
        else:
            e.dxf.end = (new_x, y2, z2)


def _delete_entity(msp: Any, e: Any) -> bool:
    try:
        msp.delete_entity(e)
        return True
    except Exception:
        try:
            e.destroy()
            return True
        except Exception:
            return False


def _detect_green_frame_left(msp: Any) -> float | None:
    """Detect the left X coordinate of the outer green drawing frame."""
    best_x: float | None = None
    allowed_layers = ('标注线', '图框', '0', '细线', '细实线')
    for e in msp.query('LWPOLYLINE'):
        layer = str(getattr(e.dxf, 'layer', '') or '')
        if layer and layer not in allowed_layers:
            continue
        try:
            pts = list(e.get_points('xy'))
        except Exception:
            continue
        if len(pts) < 3:
            continue
        xs = [float(p[0]) for p in pts]
        ys = [float(p[1]) for p in pts]
        min_x, max_x = min(xs), max(xs)
        min_y, max_y = min(ys), max(ys)
        if 41100.0 <= min_x <= 42500.0 and (max_x - min_x) >= 2500.0 and (max_y - min_y) >= 1800.0:
            if best_x is None or min_x < best_x:
                best_x = min_x
    if best_x is not None:
        return best_x
    for e in msp.query('LINE'):
        layer = str(getattr(e.dxf, 'layer', '') or '')
        if layer not in ('标注线', '图框'):
            continue
        x1, y1, _ = e.dxf.start
        x2, y2, _ = e.dxf.end
        if abs(x1 - x2) <= 1.0 and 41100.0 <= x1 <= 42500.0 and abs(y1 - y2) >= 2000.0:
            if best_x is None or x1 < best_x:
                best_x = float(x1)
    return best_x


def fit_bom_table(msp: Any, cfg: dict[str, Any], bom: list[dict[str, Any]]) -> dict[str, float]:
    lay = cfg['layout']
    cols = lay['bom_cols']
    cell_h = float(cols.get('cell_h', 52))
    no_h = float(cols.get('no_h', 78))
    pad = float(lay.get('bom_cell_pad', max(28.0, cell_h * 0.42)))
    vpad = float(lay.get('bom_cell_vpad', max(32.0, cell_h * 0.45)))

    grid = _detect_bom_grid(msp)
    if grid is None:
        return {
            'no_x': cols['no_x'], 'name_x': cols['name_x'], 'spec_x': cols['spec_x'],
            'qty_x': cols['qty_x'], 'remark_x': cols['remark_x'],
            'no_w': 80.0, 'name_w': 300.0, 'spec_w': 700.0, 'qty_w': 150.0, 'remark_w': 300.0,
            'left': 38885.9, 'right': 40885.9, 'vpad': vpad, 'pad': pad,
        }

    old_xs = list(grid['xs'])
    col_keys = ['no', 'name', 'spec', 'qty', 'remark']
    anchors = {k: float(cols[f'{k}_x']) for k in col_keys}
    insets = {k: anchors[k] - old_xs[i] for i, k in enumerate(col_keys)}

    need = {
        'no': _est_text_width('10', no_h),
        'name': 0.0,
        'spec': 0.0,
        'qty': _est_text_width('999', cell_h),
        'remark': _est_text_width('外购件', cell_h),
    }
    for h in lay.get('bom_headers') or ():
        t = (h.get('text') or '').strip()
        hh = float(h.get('h', cell_h))
        tw = _est_text_width(t, hh)
        if '规格' in t:
            need['spec'] = max(need['spec'], tw)
        elif '数量' in t:
            need['qty'] = max(need['qty'], tw)
        elif '备注' in t:
            need['remark'] = max(need['remark'], tw)
        else:
            need['name'] = max(need['name'], tw)
    for row in bom:
        need['no'] = max(need['no'], _est_text_width(str(row['no']), no_h))
        need['name'] = max(need['name'], _est_text_width(row['name'], cell_h))
        need['spec'] = max(need['spec'], _est_text_width(_cad_spec_text(row['spec']), cell_h))
        need['qty'] = max(need['qty'], _est_text_width(str(row['qty']), cell_h))
        need['remark'] = max(need['remark'], _est_text_width(row['remark'], cell_h))

    title = lay['bom_title']
    frame_left = _detect_green_frame_left(msp)
    right_lim = float(lay.get('bom_right_limit', 42200))
    view_xmin = float((DEFAULT_PART_RULES.get('view') or {}).get('x_min', 41300.0))
    if frame_left is not None:
        right_lim = min(right_lim, float(frame_left) - 115.0, view_xmin - 15.0)
    else:
        right_lim = min(right_lim, view_xmin - 15.0)
    max_total_w = max(400.0, right_lim - old_xs[0])

    req_w = [max(pad, insets[k]) + need[k] + pad for k in col_keys]
    cur_w = [old_xs[i + 1] - old_xs[i] for i in range(5)]
    new_w = [max(cur_w[i], req_w[i]) for i in range(5)]
    title_text = str(cfg.get('product_title', '') or '')
    title_left_offset = max(pad, float(title['x']) - old_xs[0])
    title_need = title_left_offset + _est_text_width(title_text, float(title['h'])) + pad
    if title_need > sum(new_w) and sum(new_w) < max_total_w:
        extra = min(title_need - sum(new_w), max_total_w - sum(new_w))
        new_w[1] += extra * 0.35
        new_w[2] += extra * 0.65

    if old_xs[0] + sum(new_w) > right_lim:
        overflow = (old_xs[0] + sum(new_w)) - right_lim
        for i in (2, 1, 4, 3, 0):
            if overflow <= 0:
                break
            room = new_w[i] - req_w[i]
            if room > 0:
                cut = min(room, overflow)
                new_w[i] -= cut
                overflow -= cut
        if (old_xs[0] + sum(new_w)) > right_lim:
            scale = max(0.50, max_total_w / max(1.0, sum(new_w)))
            new_w = [w * scale for w in new_w]
            if old_xs[0] + sum(new_w) > right_lim:
                exact_scale = max_total_w / max(1.0, sum(new_w))
                new_w = [w * exact_scale for w in new_w]
                scale = scale * exact_scale
            cell_h = max(36.0, round(cell_h * scale, 1))
            no_h = max(42.0, round(no_h * scale, 1))
            cols['cell_h'] = cell_h
            cols['no_h'] = no_h
            pad = max(16.0, round(pad * scale, 1))
            insets = {k: max(12.0, insets[k] * scale) for k in col_keys}
            for h in lay.get('bom_headers') or ():
                h['h'] = max(36.0, round(float(h.get('h', cell_h)) * scale, 1))

    new_xs = [old_xs[0]]
    for w in new_w:
        new_xs.append(new_xs[-1] + w)

    if len(new_xs) > 1 and float(title['x']) >= old_xs[1] - 0.5 and abs(new_xs[1] - old_xs[1]) > 0.5:
        title['x'] = new_xs[1] + (float(title['x']) - old_xs[1])
    avail_title_w = max(200.0, new_xs[-1] - float(title['x']) - pad)
    est_title_w = _est_text_width(title_text, float(title['h']))
    if est_title_w > avail_title_w and est_title_w > 0:
        title_scale = (avail_title_w / est_title_w) * 0.96
        title['h'] = max(42.0, round(float(title['h']) * title_scale, 1))

    if any(abs(new_xs[i] - old_xs[i]) > 0.5 for i in range(6)):
        for e in list(_iter_mtext(msp)):
            try:
                x, y, z = e.dxf.insert
            except Exception:
                continue
            if not (3200.0 <= y <= 6200.0 and old_xs[0] - 5 <= x <= old_xs[-1] + 5):
                continue
            col_i = next(
                (i for i in range(5) if old_xs[i] - 0.5 <= x < old_xs[i + 1] + (0.5 if i < 4 else 5.0)),
                None,
            )
            if col_i is not None:
                try:
                    e.dxf.insert = (new_xs[col_i] + (x - old_xs[col_i]), y, z if isinstance(z, (int, float)) else 0)
                except Exception:
                    pass
        for i, v in enumerate(grid['verticals']):
            _shift_line_x(v, 'both', new_xs[i])
        for h in grid['horizontals']:
            _shift_line_x(h, 'left', new_xs[0])
            _shift_line_x(h, 'right', new_xs[-1])

    title_bot = None
    header_bot = None
    if grid.get('horizontals'):
        all_h = sorted({round(e.dxf.start[1], 3) for e in grid['horizontals'] if 4800 <= e.dxf.start[1] <= 6200}, reverse=True)
        by_y: dict[float, list] = {}
        for e in grid['horizontals']:
            by_y.setdefault(round(e.dxf.start[1], 3), []).append(e)
        title_h = float(title['h'])
        hdr_h = max((float(h.get('h', cell_h)) for h in lay.get('bom_headers') or ()), default=cell_h)
        need_title = title_h * 1.30 + 2 * vpad + max(24.0, title_h * 0.25)
        need_hdr = hdr_h * 1.30 + 2 * vpad + max(24.0, hdr_h * 0.30)
        if len(all_h) >= 3:
            y0, y1, y2 = all_h[0], all_h[1], all_h[2]
            new_y1 = min(y1, y0 - need_title)
            new_y2 = min(y2, new_y1 - need_hdr)
            for old_hy, new_hy in ((y1, new_y1), (y2, new_y2)):
                if abs(new_hy - old_hy) > 0.5:
                    for e in by_y.get(round(old_hy, 3), ()):
                        x1, _, z1 = e.dxf.start
                        x2, _, z2 = e.dxf.end
                        e.dxf.start = (x1, new_hy, z1)
                        e.dxf.end = (x2, new_hy, z2)
            title_bot, header_bot = new_y1, new_y2
            lay['_bom_title_bot'] = title_bot
            lay['_bom_header_bot'] = header_bot
            lay['_bom_outer_top'] = y0
            keep_y = {round(y0, 3), round(new_y1, 3), round(new_y2, 3)}
            cleaned = []
            for e in list(grid['horizontals']):
                hy = round(float(e.dxf.start[1]), 3)
                x1, _, _ = e.dxf.start
                x2, _, _ = e.dxf.end
                if (
                    hy not in keep_y
                    and new_y2 - 0.5 < hy < y0 + 0.5
                    and abs(min(x1, x2) - new_xs[0]) <= 8
                    and abs(max(x1, x2) - new_xs[-1]) <= 8
                    and _delete_entity(msp, e)
                ):
                    continue
                cleaned.append(e)
            grid['horizontals'] = cleaned

    ys = list(lay.get('bom_rows_y') or ())
    tallest = max(cell_h, no_h)
    need_pitch = tallest * 1.30 + 2 * vpad
    if len(ys) >= 2 and grid.get('horizontals'):
        pitches = [abs(ys[i] - ys[i + 1]) for i in range(len(ys) - 1)]
        pitch = sorted(pitches)[len(pitches) // 2] if pitches else 100.0
        data_band_bot = min(ys) - 120.0
        if header_bot is None:
            cand = sorted({round(e.dxf.start[1], 3) for e in grid['horizontals'] if data_band_bot <= e.dxf.start[1] <= 6200}, reverse=True)
            if len(cand) >= 3:
                header_bot, title_bot = cand[2], cand[1]
            elif len(cand) >= 2:
                header_bot = cand[1]
            elif cand:
                header_bot = cand[0]
        top_h = float(header_bot)
        by_y = {}
        for e in grid['horizontals']:
            by_y.setdefault(round(e.dxf.start[1], 3), []).append(e)
        seps = sorted({round(e.dxf.start[1], 3) for e in grid['horizontals'] if data_band_bot <= e.dxf.start[1] <= top_h + 0.5}, reverse=True)
        if not seps or abs(seps[0] - top_h) > 1.0:
            seps = [round(top_h, 3)] + [s for s in seps if s < top_h - 0.5]
        n_rows = max(len(ys), len(bom))
        if len(seps) >= n_rows + 1:
            use_old = seps[:n_rows + 1]
            step = need_pitch if need_pitch > pitch * 0.98 else max(pitch, need_pitch)
            new_seps = [top_h - i * step for i in range(n_rows + 1)]
            new_seps[0] = top_h
            old_row_mids = [(use_old[i] + use_old[i + 1]) / 2.0 for i in range(len(ys))]
            for old_hy, new_hy in zip(use_old, new_seps):
                for e in by_y.get(round(old_hy, 3), ()):
                    x1, _, z1 = e.dxf.start
                    x2, _, z2 = e.dxf.end
                    e.dxf.start = (x1, new_hy, z1)
                    e.dxf.end = (x2, new_hy, z2)
            band_top, band_bot = new_seps[0] + 1.0, new_seps[-1] - 1.0
            kept = {round(y, 3) for y in new_seps}
            if title_bot is not None:
                kept.add(round(float(title_bot), 3))
            if lay.get('_bom_outer_top') is not None:
                kept.add(round(float(lay['_bom_outer_top']), 3))
            survivors = []
            for e in list(grid['horizontals']):
                hy = round(e.dxf.start[1], 3)
                yv = float(e.dxf.start[1])
                x1, _, _ = e.dxf.start
                x2, _, _ = e.dxf.end
                if (
                    hy not in kept
                    and yv <= top_h + 0.5
                    and band_bot <= yv <= band_top
                    and abs(min(x1, x2) - new_xs[0]) <= 5
                    and abs(max(x1, x2) - new_xs[-1]) <= 5
                ):
                    if not _delete_entity(msp, e):
                        e.dxf.start = (x1, band_bot - 50, 0)
                        e.dxf.end = (x2, band_bot - 50, 0)
                        survivors.append(e)
                else:
                    survivors.append(e)
            grid['horizontals'] = survivors
            new_row_ys = [(new_seps[i] + new_seps[i + 1]) / 2.0 for i in range(n_rows)]
            old_data_top = use_old[0] + 1.0
            for e in list(_iter_mtext(msp)):
                try:
                    x, y, z = e.dxf.insert
                except Exception:
                    continue
                if not (new_xs[0] - 5 <= x <= new_xs[-1] + 5 and y <= old_data_top):
                    continue
                best_i = min(range(len(old_row_mids)), key=lambda i: abs(y - old_row_mids[i]))
                if abs(y - old_row_mids[best_i]) <= max(pitch, need_pitch) * 0.75:
                    try:
                        e.dxf.insert = (x, new_row_ys[best_i], z if isinstance(z, (int, float)) else 0)
                    except Exception:
                        pass
            lay['bom_rows_y'] = new_row_ys[:max(len(ys), len(bom))]
        else:
            pitch_use = max(need_pitch, pitch if pitch > 1 else need_pitch)
            invent = [float(top_h) - i * pitch_use for i in range(n_rows + 1)]
            new_row_ys = [(invent[i] + invent[i + 1]) / 2.0 for i in range(n_rows)]
            protect = {round(float(top_h), 3)}
            if title_bot is not None:
                protect.add(round(float(title_bot), 3))
            if lay.get('_bom_outer_top') is not None:
                protect.add(round(float(lay['_bom_outer_top']), 3))
            band_bot = min(invent) - 2.0
            survivors = []
            for e in list(grid['horizontals']):
                hy = round(float(e.dxf.start[1]), 3)
                x1, _, _ = e.dxf.start
                x2, _, _ = e.dxf.end
                if (
                    hy not in protect
                    and hy <= float(top_h) + 0.5
                    and hy >= band_bot
                    and abs(min(x1, x2) - new_xs[0]) <= 8
                    and abs(max(x1, x2) - new_xs[-1]) <= 8
                ):
                    if not _delete_entity(msp, e):
                        survivors.append(e)
                else:
                    survivors.append(e)
            new_h = [
                msp.add_line((new_xs[0], float(hy), 0), (new_xs[-1], float(hy), 0), dxfattribs={'layer': '0'})
                for hy in invent
            ]
            grid['horizontals'] = survivors + new_h
            for e in list(_iter_mtext(msp)):
                try:
                    x, y, z = e.dxf.insert
                except Exception:
                    continue
                if not (new_xs[0] - 5 <= x <= new_xs[-1] + 5 and y <= max(ys) + 40):
                    continue
                best_i = min(range(len(ys)), key=lambda i: abs(y - ys[i]))
                if abs(y - ys[best_i]) <= max(pitch_use, 80.0) * 0.8:
                    try:
                        e.dxf.insert = (x, new_row_ys[best_i], z if isinstance(z, (int, float)) else 0)
                        e.dxf.attachment_point = 4
                    except Exception:
                        pass
            lay['bom_rows_y'] = new_row_ys[:max(len(ys), len(bom))]

    if lay.get('bom_headers') and title_bot is not None and header_bot is not None:
        mid = (float(title_bot) + float(header_bot)) / 2.0
        for h in lay['bom_headers']:
            h['y'] = mid
    if grid.get('horizontals'):
        tops = sorted({round(float(e.dxf.start[1]), 3) for e in grid['horizontals']}, reverse=True)
        if tops:
            outer_top = float(lay.get('_bom_outer_top', tops[0]))
            title['y'] = (outer_top + float(title_bot)) / 2.0 if title_bot is not None else outer_top - (float(title['h']) * 1.30) / 2.0 - vpad

    out = {
        'no_x': new_xs[0] + max(pad, insets['no']),
        'name_x': new_xs[1] + max(pad, insets['name']),
        'spec_x': new_xs[2] + max(pad, insets['spec']),
        'qty_x': new_xs[3] + max(pad, insets['qty']),
        'remark_x': new_xs[4] + max(pad, insets['remark']),
        'left': new_xs[0],
        'right': new_xs[-1],
        'vpad': vpad,
        'pad': pad,
    }
    for i, k in enumerate(col_keys):
        out[f'{k}_w'] = max(20.0, new_xs[i + 1] - out[f'{k}_x'] - pad)
        cols[f'{k}_x'] = out[f'{k}_x']
    for h in lay.get('bom_headers') or ():
        t = (h.get('text') or '').strip()
        if '规格' in t:
            h['x'] = out['spec_x']
        elif '数量' in t:
            h['x'] = out['qty_x']
        elif '备注' in t:
            h['x'] = out['remark_x']
        else:
            h['x'] = out['name_x']
    return out


def update_bom(msp: Any, cfg: dict[str, Any], bom: list[dict[str, Any]]) -> dict[str, float]:
    lay = cfg['layout']
    fitted = fit_bom_table(msp, cfg, bom)
    title = lay['bom_title']
    title_w = max(100.0, fitted['right'] - title['x'] - 20.0)

    header_bot = lay.get('_bom_header_bot')
    first_row_y = (lay.get('bom_rows_y') or [None])[0]
    band_hi = float(lay.get('_bom_outer_top') or 6200.0)
    title_plain = (cfg.get('product_title') or '').strip().replace(' ', '')
    header_labels = {(h.get('text') or '').strip().replace(' ', '') for h in lay.get('bom_headers') or ()}
    stale_note_keys = ('数据来源', 'X1台', 'X1臺', '写全', '已写全', '单台数量已', 'SW总装', '650H')
    for e in list(_iter_mtext(msp)):
        try:
            x, y, _ = e.dxf.insert
        except Exception:
            continue
        if not (min(38500.0, fitted['left'] - 5) <= x <= 43000.0 and 2000.0 <= y <= max(6400.0, band_hi + 20.0)):
            continue
        raw = e.text or ''
        pl = _plain(raw).strip().replace(' ', '').replace('\u3000', '')
        pl2 = pl.replace('\\P', '').replace('\\\\P', '')
        in_bom_x = fitted['left'] - 5 <= x <= fitted['right'] + 5
        is_title_hdr = in_bom_x and (pl2 == title_plain or pl2 in header_labels)
        is_stale = any(k.replace(' ', '') in pl2 for k in stale_note_keys)
        if not is_stale:
            plain_sp = _plain(raw).strip()
            if re.match(r'^[Xx×]\s*\d+\s*台', plain_sp) or re.match(r'^X\d+台', pl2):
                is_stale = True
        # Always remove old title/header entities before upserting into relocated bands
        if is_title_hdr or is_stale:
            _delete_entity(msp, e)

    # Always write product title (fixed outside the purge loop).
    _upsert_mtext(msp, cfg, title['x'], title['y'], cfg['product_title'], title['h'], layer='0', tol=120.0, box_width=title_w, nowrap=True)

    cols = lay['bom_cols']
    ys = lay['bom_rows_y']
    hdr_gap = min((abs(float(h['y']) - float(ys[0])) for h in lay.get('bom_headers') or ()), default=80.0) if ys else 80.0
    hdr_tol = max(12.0, min(45.0, hdr_gap * 0.45))
    for h in lay.get('bom_headers') or ():
        _upsert_mtext(msp, cfg, h['x'], h['y'], h['text'], h['h'], layer='0', tol=hdr_tol, nowrap=True)

    cell_tol = 55.0
    if lay.get('bom_headers') and ys:
        cell_tol = max(18.0, min(cell_tol, abs(float(lay['bom_headers'][0]['y']) - float(ys[0])) * 0.45))
    if len(ys) >= 2:
        cell_tol = max(18.0, min(cell_tol, abs(float(ys[0]) - float(ys[1])) * 0.45))

    for i, row in enumerate(bom):
        if i >= len(ys):
            break
        y = ys[i]
        e_no = _find_mtext_near(msp, cols['no_x'], y, tol=cell_tol) or _find_mtext_near(msp, cols['no_x'], y + 8, tol=cell_tol)
        if e_no is not None:
            _set_mtext(e_no, cfg, str(row['no']), height=cols['no_h'], attachment=4)
            e_no.dxf.insert = (cols['no_x'], y, 0.0)
            e_no.dxf.width = 0.0
        else:
            e_no = _add_mtext(msp, cfg, cols['no_x'], y, str(row['no']), cols['no_h'])
            e_no.dxf.width = 0.0

        spec_txt = _cad_spec_text(str(row.get('spec') or ''))
        qty_txt = str(0 if row.get('qty') is None else row['qty']).strip()
        _upsert_mtext(msp, cfg, cols['name_x'], y, row['name'], cols['cell_h'], tol=cell_tol, box_width=fitted['name_w'], nowrap=True)
        _upsert_mtext(msp, cfg, cols['spec_x'], y, spec_txt, cols['cell_h'], tol=cell_tol, box_width=fitted['spec_w'], nowrap=True)
        _upsert_mtext(msp, cfg, cols['qty_x'], y, qty_txt, cols['cell_h'], tol=cell_tol, box_width=fitted['qty_w'], nowrap=True)
        _upsert_mtext(msp, cfg, cols['remark_x'], y, row['remark'], cols['cell_h'], tol=cell_tol, box_width=fitted['remark_w'], nowrap=True)

    keep_ys = [float(title['y'])] + [float(h['y']) for h in lay.get('bom_headers') or ()] + [float(y) for y in ys]
    pitch = abs(float(ys[0]) - float(ys[1])) if len(ys) >= 2 else 100.0
    orphan_tol = max(22.0, pitch * 0.32)
    last_y = min(ys[:len(bom)]) - float(fitted.get('vpad', 20.0)) * 0.5 if ys and bom else None
    no_x = float(cols.get('no_x', 0.0))

    for e in list(_iter_mtext(msp)):
        try:
            x, y, _ = e.dxf.insert
        except Exception:
            continue
        if not (fitted['left'] - 5 <= x <= fitted['right'] + 5 and 2000.0 <= y <= 6200.0):
            continue
        try:
            e.dxf.width = 0.0
            e.dxf.attachment_point = 4
        except Exception:
            pass
        pl = _plain(e.text).strip()
        pl_no_sp = pl.replace(' ', '')
        if last_y is not None and y < last_y:
            if (pl.isdigit() and abs(x - no_x) <= 60) or pl in ('外购件', '加工件') or len(pl) <= 40:
                _delete_entity(msp, e)
                continue
        if pl.isdigit() and abs(x - no_x) <= 60 and int(pl) > len(bom):
            _delete_entity(msp, e)
            continue
        if 4500.0 <= y <= 6200.0 and pl_no_sp != title_plain and pl_no_sp not in header_labels:
            if min(abs(y - ky) for ky in keep_ys) > orphan_tol:
                _delete_entity(msp, e)
                continue
        if '现货' in pl:
            _set_mtext(e, cfg, '外购件', height=cols['cell_h'])

    for tx in (cols['no_x'], cols['name_x'], cols['spec_x'], cols['qty_x'], cols['remark_x']):
        bucket: dict[tuple[int, str], list[tuple[float, Any]]] = {}
        for e in list(_iter_mtext(msp)):
            try:
                x, y, _ = e.dxf.insert
            except Exception:
                continue
            if abs(x - tx) > 80 or not (fitted['left'] - 5 <= x <= fitted['right'] + 5):
                continue
            if not ys:
                continue
            best_i = min(range(len(ys)), key=lambda i: abs(y - ys[i]))
            d = abs(y - ys[best_i])
            if d <= pitch * 0.45:
                bucket.setdefault((best_i, _plain(e.text).strip()), []).append((d, e))
        for cands in bucket.values():
            if len(cands) > 1:
                cands.sort(key=lambda t: t[0])
                for _, extra_e in cands[1:]:
                    _delete_entity(msp, extra_e)
    return fitted


def _update_title_block_name(msp: Any, cfg: dict[str, Any]) -> None:
    tb_name = str(cfg.get('title_block_name') or '').strip()
    if not tb_name:
        return
    best = None
    best_d = 1e18
    for e in _iter_texts_all(msp):
        try:
            layer = e.dxf.layer or ''
            ex, ey, _ = e.dxf.insert
        except Exception:
            continue
        if layer not in ('细线', '细实线') or ey > 3700.0 or ex < 44000.0:
            continue
        d = (ex - 44454.9) ** 2 + (ey - 3553.7) ** 2
        if d < best_d and d < 250.0 ** 2:
            best_d = d
            best = e
    if best is not None:
        cur_h = float(getattr(best.dxf, 'char_height', getattr(best.dxf, 'height', 64.8)) or 64.8)
        need_w = _est_text_width(tb_name, cur_h)
        max_cell_w = 540.0
        fit_h = max(32.0, round(cur_h * (max_cell_w / need_w), 1)) if need_w > max_cell_w else cur_h
        if best.dxftype() == 'MTEXT':
            best.text = _fmt_mtext(cfg, tb_name)
            try:
                best.dxf.char_height = fit_h
                best.dxf.attachment_point = 5
            except Exception:
                pass
        else:
            best.dxf.text = tb_name
            try:
                best.dxf.height = fit_h
            except Exception:
                pass


def _expand_rect_lwpoly(e: Any, left: float, bottom: float, right: float, top: float) -> None:
    pts = list(e.get_points('xy'))
    if len(pts) < 4:
        return
    try:
        e.set_points([(left, bottom), (right, bottom), (right, top), (left, top)])
        e.closed = True
    except Exception:
        pass


def fit_xialiao_frames(msp: Any, cfg: dict[str, Any]) -> None:
    lay = cfg['layout']
    xl = cfg['xialiao']
    pad = float(lay.get('xialiao_box_pad', 40.0))
    labels = []
    t = lay['xialiao_title']
    labels.append((t['x'], t['y'], float(t['h']), xl['title']))
    tubes = xl.get('tubes') or ()
    for i, line in enumerate(lay.get('xialiao_lines') or ()):
        if not tubes:
            break
        tub = tubes[i] if i < len(tubes) else tubes[-1]
        labels.append((line['x'], line['y'], float(line['h']), tub['label']))
    for k_lay, k_xl in (('xialiao_note', 'note'), ('xialiao_extra', 'extra_line'), ('xialiao_hint', 'hint')):
        if k_lay in lay and xl.get(k_xl):
            item = lay[k_lay]
            labels.append((item['x'], item['y'], float(item['h']), xl[k_xl]))

    frames = []
    for e in msp.query('LWPOLYLINE'):
        try:
            pts = list(e.get_points('xy'))
        except Exception:
            continue
        if len(pts) < 4:
            continue
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        L, R, B, T = min(xs), max(xs), min(ys), max(ys)
        if R < 42000 or R - L < 200 or T - B < 150:
            continue
        layer = e.dxf.layer or ''
        color = int(e.dxf.color or 0)
        score = (2 if (color == 1 or '红' in layer) else 0) + (1 if ('标注' in layer or '文字' in layer) else 0)
        frames.append((score, L, B, R, T, e))
    if not frames:
        return

    used = {}
    for x, y, h, text in labels:
        tw = _est_text_width(text, h)
        need_L, need_R = x - pad, x + tw + pad
        need_B, need_T = y - h * 1.12 - pad, y + pad * 0.35
        best_e, best_box, best_d = None, None, 1e18
        for score, L, B, R, T, e in frames:
            cx = (L + R) / 2.0
            area = max(1.0, (R - L) * (T - B))
            v_grow = max(0.0, B - need_B) + max(0.0, need_T - T)
            h_grow = max(0.0, need_L - L) + max(0.0, need_R - R)
            d = v_grow * 3.0 + h_grow + area * 0.00001 + abs(x - cx) * 0.05 - score * 200
            if not (L - 120 <= x <= R + 120):
                d += 9000
            if (R - L) < 2500:
                d -= 1200
            if d < best_d:
                best_d, best_e, best_box = d, e, (L, B, R, T)
        if best_e is not None and best_box is not None:
            key = id(best_e)
            L, B, R, T = used[key][:4] if key in used else best_box
            used[key] = (min(L, need_L), min(B, need_B), max(R, need_R), max(T, need_T), best_e)

    for nL, nB, nR, nT, e in used.values():
        pts = list(e.get_points('xy'))
        oL, oR = min(p[0] for p in pts), max(p[0] for p in pts)
        oB, oT = min(p[1] for p in pts), max(p[1] for p in pts)
        if abs(nL - oL) > 1 or abs(nR - oR) > 1 or abs(nB - oB) > 1 or abs(nT - oT) > 1:
            _expand_rect_lwpoly(e, nL, nB, nR, nT)


def update_xialiao(msp: Any, cfg: dict[str, Any]) -> None:
    lay = cfg['layout']
    xl = cfg['xialiao']
    t = lay['xialiao_title']
    _upsert_mtext(msp, cfg, t['x'], t['y'], xl['title'], t['h'], layer='标注', tol=80, nowrap=True)
    tubes = xl.get('tubes') or ()
    lines = lay.get('xialiao_lines') or ()
    for i, line in enumerate(lines):
        if i < len(tubes):
            _upsert_mtext(msp, cfg, line['x'], line['y'], tubes[i]['label'], line['h'], layer='标注', tol=60, nowrap=True)
        else:
            old_e = _find_mtext_near(msp, line['x'], line['y'], tol=60)
            if old_e is not None:
                _delete_entity(msp, old_e)
    for idx in range(len(lines), len(tubes)):
        base_line = lines[-1] if lines else {'x': 44175.1, 'y': 4274.2, 'h': 100}
        step_y = (lines[-2]['y'] - lines[-1]['y']) if len(lines) >= 2 else 170.6
        ny = float(base_line['y']) - step_y * (idx - len(lines) + 1)
        _upsert_mtext(msp, cfg, base_line['x'], ny, tubes[idx]['label'], base_line['h'], layer='标注', tol=60, nowrap=True)

    for k_lay, k_xl in (('xialiao_note', 'note'), ('xialiao_extra', 'extra_line'), ('xialiao_hint', 'hint')):
        if k_lay in lay and xl.get(k_xl):
            item = lay[k_lay]
            _upsert_mtext(msp, cfg, item['x'], item['y'], xl[k_xl], item['h'], layer='标注', tol=80, nowrap=True)
    fit_xialiao_frames(msp, cfg)


def dedupe_xialiao_texts(msp: Any, cfg: dict[str, Any]) -> int:
    lay = cfg.get('layout') or {}
    xl = cfg.get('xialiao') or {}
    expected = []
    if lay.get('xialiao_title') and xl.get('title'):
        expected.append((float(lay['xialiao_title']['x']), float(lay['xialiao_title']['y']), xl['title']))
    tubes = xl.get('tubes') or ()
    for i, line in enumerate(lay.get('xialiao_lines') or ()):
        if i < len(tubes):
            expected.append((float(line['x']), float(line['y']), tubes[i]['label']))
    for k_lay, k_xl in (('xialiao_note', 'note'), ('xialiao_extra', 'extra_line'), ('xialiao_hint', 'hint')):
        if lay.get(k_lay) and xl.get(k_xl):
            expected.append((float(lay[k_lay]['x']), float(lay[k_lay]['y']), xl[k_xl]))
    removed = 0
    for x, y, text in expected:
        want = _norm_text(text)
        if not want:
            continue
        hits = [e for e in _iter_mtext(msp) if _norm_text(e.text) == want]
        if len(hits) < 2:
            continue
        hits.sort(key=lambda e: (e.dxf.insert[0] - x) ** 2 + (e.dxf.insert[1] - y) ** 2)
        for extra in hits[1:]:
            if _delete_entity(msp, extra):
                removed += 1
    return removed


def _set_dim_override_and_block(dim_entity: Any, cfg: dict[str, Any], new_text: str) -> None:
    """Update both a DIMENSION's override text and its cached *D geometry block."""
    text_str = str(new_text)
    dim_entity.dxf.text = text_str
    try:
        blk = dim_entity.get_geometry_block()
    except Exception:
        blk = None
    if blk is None:
        return
    formatted = _fmt_mtext(cfg, text_str)
    for sub in blk:
        dxft = sub.dxftype()
        if dxft == 'MTEXT':
            sub.text = formatted
        elif dxft == 'TEXT':
            sub.dxf.text = text_str


def update_redbox_dims(msp: Any, cfg: dict[str, Any]) -> None:
    rb = cfg['redbox']
    seg_dims: list[tuple[float, Any]] = []
    for e in msp.query('DIMENSION'):
        if (getattr(e.dxf, 'layer', None) or '') == VIEW_DIM_LAYER:
            continue
        ov = e.dxf.get('text', '') or ''
        try:
            meas = float(e.get_measurement())
        except Exception:
            meas = None
        if ov == '640' or (meas is not None and meas >= 600 and '打穿' not in ov and ov != '270'):
            if ov in ('640', '') and meas is not None and meas >= 650:
                _set_dim_override_and_block(e, cfg, str(rb['total_len']))
        elif ov == '270' or (meas is not None and 250 <= meas <= 320 and ov != '640'):
            if ov == '270':
                try:
                    dx = float(e.dxf.defpoint[0])
                except Exception:
                    dx = 0.0
                seg_dims.append((dx, e))
        elif rb.get('seg_b') is not None and meas is not None and abs(meas - 100.0) <= 5.0 and ov in ('', '100'):
            _set_dim_override_and_block(e, cfg, str(rb['seg_b']))
        if any(k in ov for k in ('打穿', '%%C10', 'Ø10', 'φ10')):
            _set_dim_override_and_block(e, cfg, _cad_spec_text(rb['hole_note']))

    seg_dims.sort(key=lambda item: item[0])
    if len(seg_dims) == 1:
        _set_dim_override_and_block(seg_dims[0][1], cfg, str(rb['seg_a']))
    elif len(seg_dims) >= 2:
        _set_dim_override_and_block(seg_dims[0][1], cfg, str(rb['seg_a']))
        for _, dim_e in seg_dims[1:]:
            _set_dim_override_and_block(dim_e, cfg, str(rb.get('seg_c', rb['seg_a'])))


def _clear_view_dims(msp: Any) -> int:
    n = 0
    for e in list(msp):
        if (getattr(e.dxf, 'layer', None) or '') != VIEW_DIM_LAYER:
            continue
        if e.dxftype() in ('DIMENSION', 'MTEXT', 'TEXT') and _delete_entity(msp, e):
            n += 1
    return n


def _add_linear_dim(msp: Any, cfg: dict[str, Any], p1, p2, base, text: str,
                    *, angle: float = 0.0, dimtxt: float = 42.0, dimasz: float = 28.0) -> None:
    is_vert = abs(float(angle) - 90.0) < 1e-6
    dimstyle = '标注' if '标注' in msp.doc.dimstyles else 'Standard'
    ov = msp.add_linear_dim(
        base=base,
        p1=p1,
        p2=p2,
        angle=angle,
        dimstyle=dimstyle,
        override={
            'dimtxt': float(dimtxt),
            'dimasz': float(dimasz),
            'dimexe': 12.0,
            'dimexo': 10.0,
            'dimtad': 1,
            'dimgap': max(12.0, float(dimtxt) * 0.35),
            'dimtih': 1 if is_vert else 0,
            'dimtoh': 1 if is_vert else 0,
        },
        dxfattribs={'layer': VIEW_DIM_LAYER},
    )
    try:
        ov.dimension.dxf.text = ' ' if is_vert else str(text)
    except Exception:
        pass
    ov.render()
    try:
        ov.dimension.dxf.layer = VIEW_DIM_LAYER
        ov.dimension.dxf.text = ' ' if is_vert else str(text)
    except Exception:
        pass
    if is_vert:
        bx = float(base[0])
        by = (float(p1[1]) + float(p2[1])) / 2.0
        mid = (bx - max(6.0, float(dimtxt) * 0.15), by, 0.0)
        try:
            ov.dimension.dxf.text_midpoint = mid
        except Exception:
            pass
        style = _font_cfg(cfg)['style']
        if style not in msp.doc.styles:
            style = 'Standard'
        msp.add_mtext(
            str(text),
            dxfattribs={
                'insert': mid,
                'char_height': float(dimtxt),
                'style': style,
                'layer': VIEW_DIM_LAYER,
                'color': 3,
                'attachment_point': 6,
                'rotation': 0.0,
            },
        )


def add_three_view_dims(msp: Any, cfg: dict[str, Any], dims: dict[str, Any]) -> None:
    layout = dict(DEFAULT_VIEW_DIM_LAYOUT)
    layout.update(cfg.get('view_dim_layout') or {})
    front = layout['front']
    top = layout.get('top') or front
    side = layout['side']
    off = float(layout.get('offset', 55.0))
    dimtxt = float(layout.get('dimtxt', 42.0))
    dimasz = float(layout.get('dimasz', 28.0))

    if VIEW_DIM_LAYER not in msp.doc.layers:
        msp.doc.layers.add(VIEW_DIM_LAYER, color=3)
    _clear_view_dims(msp)

    fx0, fy0, fx1, fy1 = front['x0'], front['y0'], front['x1'], front['y1']
    tx0, ty0, _tx1, ty1 = top['x0'], top['y0'], top['x1'], top['y1']
    sx0, sy0, sx1, sy1 = side['x0'], side['y0'], side['x1'], side['y1']

    _add_linear_dim(msp, cfg, (fx0, fy0), (fx1, fy0), ((fx0 + fx1) / 2.0, fy0 - off), str(dims['length']), angle=0.0, dimtxt=dimtxt, dimasz=dimasz)
    _add_linear_dim(msp, cfg, (fx0, fy0), (fx0, fy1), (fx0 - off, (fy0 + fy1) / 2.0), str(dims['width']), angle=90.0, dimtxt=dimtxt, dimasz=dimasz)
    _add_linear_dim(msp, cfg, (tx0, ty0), (tx0, ty1), (tx0 - off, (ty0 + ty1) / 2.0), str(dims['height']), angle=90.0, dimtxt=dimtxt, dimasz=dimasz)
    _add_linear_dim(msp, cfg, (sx0, sy0), (sx1, sy0), ((sx0 + sx1) / 2.0, sy0 - off), str(dims['width']), angle=0.0, dimtxt=dimtxt, dimasz=dimasz)
    inset = (sx1 - sx0) * 0.12
    _add_linear_dim(msp, cfg, (sx0 + inset, sy1), (sx1 - inset, sy1), ((sx0 + sx1) / 2.0, sy1 + off), str(dims['roller_len']), angle=0.0, dimtxt=dimtxt, dimasz=dimasz)


def _extents(entities) -> tuple[float, float, float, float] | None:
    from ezdxf import bbox
    try:
        xt = bbox.extents(entities, fast=True)
    except Exception:
        return None
    if not xt.has_data:
        return None
    return (float(xt.extmin.x), float(xt.extmin.y), float(xt.extmax.x), float(xt.extmax.y))


def _in_bom_band(layer: str, ax: float, ay: float, bb_right, rules: dict[str, Any]) -> bool:
    b = rules['bom']
    if not (float(b['y_min']) <= ay <= float(b['y_max'])) or ax < float(b['x_min']):
        return False
    if layer in b['layers']:
        return ax < float(b['x_max'])
    return bb_right is not None and float(bb_right) <= float(b['x_max'])


def classify_part(e: Any, rules: dict[str, Any]) -> str:
    dt = e.dxftype()
    layer = getattr(e.dxf, 'layer', None) or '0'
    if layer in (VIEW_DIM_LAYER, 'VIEW_DIM', 'overall_dims'):
        return 'view'
    bb = _extents([e])
    if dt == 'LWPOLYLINE' and bb and (bb[2] - bb[0]) > 3000.0 and (bb[3] - bb[1]) > 2000.0:
        return 'frame'
    tr = rules['title']
    if layer in tr['layers'] and (bb is None or bb[3] <= float(tr['y_max'])):
        return 'title'
    bom_xmin = float(rules['bom']['x_min'])
    if bb and bb[2] < bom_xmin:
        return 'banjin'
    if dt in ('MTEXT', 'TEXT'):
        try:
            ax, ay = float(e.dxf.insert[0]), float(e.dxf.insert[1])
        except Exception:
            return 'extra'
        if ax < bom_xmin:
            return 'banjin'
        if _in_bom_band(layer, ax, ay, None, rules):
            return 'bom'
        if ax >= float(rules['fang']['text_x_min']):
            return 'fang'
        if ax >= float(rules['view']['x_min']) and ay >= float(rules['view']['y_min']):
            return 'view'
        return 'extra'
    if layer.startswith('SW') or layer in ('中心线', '虚线', '粗实线', '细实线', '轮廓线'):
        if bb and bb[0] >= float(rules['view']['x_min']) and bb[1] >= float(rules['view']['y_min']):
            return 'view'
    if bb:
        if bb[0] >= float(rules['view']['x_min']) and bb[1] >= float(rules['view']['y_min']):
            if bb[0] >= float(rules['fang']['geom_x_min']) and bb[1] >= float(rules['fang']['y_min']):
                return 'fang'
            if _in_bom_band(layer, bb[0], bb[1], bb[2], rules) and bb[2] < float(rules['view']['x_min']):
                return 'bom'
            return 'view'
        if _in_bom_band(layer, bb[0], bb[1], bb[2], rules):
            return 'bom'
        if bb[0] >= float(rules['fang']['geom_x_min']) and bb[1] >= float(rules['fang']['y_min']):
            return 'fang'
    return 'extra'


def _entity_shift_x(e: Any, dx: float) -> None:
    if abs(dx) < 1e-9:
        return
    dt = e.dxftype()
    try:
        if dt == 'LINE':
            s, endp = e.dxf.start, e.dxf.end
            e.dxf.start = (s[0] + dx, s[1], s[2] if len(s) > 2 else 0)
            e.dxf.end = (endp[0] + dx, endp[1], endp[2] if len(endp) > 2 else 0)
        elif dt in ('MTEXT', 'TEXT', 'INSERT', 'POINT'):
            cur = e.dxf.insert
            e.dxf.insert = (cur[0] + dx, cur[1], cur[2] if len(cur) > 2 else 0)
        elif dt in ('CIRCLE', 'ARC'):
            cur = e.dxf.center
            e.dxf.center = (cur[0] + dx, cur[1], cur[2] if len(cur) > 2 else 0)
        elif hasattr(e, 'translate'):
            e.translate(dx, 0, 0)
    except Exception:
        pass


def shift_banjin_entities(msp: Any, dx: float, x_max: float = BANJIN_X_MAX) -> int:
    if abs(dx) < 1e-9:
        return 0
    n = 0
    for e in list(msp):
        try:
            dt = e.dxftype()
            x = None
            if hasattr(e.dxf, 'insert'):
                x = float(e.dxf.insert[0])
            elif dt == 'LINE':
                x = min(float(e.dxf.start[0]), float(e.dxf.end[0]))
            elif dt == 'LWPOLYLINE':
                xs = [float(v[0]) for v in e.get_points('xy')]
                x = min(xs) if xs else None
            elif hasattr(e.dxf, 'center'):
                x = float(e.dxf.center[0])
            if x is None or x >= x_max:
                continue
            _entity_shift_x(e, dx)
            n += 1
        except Exception:
            continue
    return n


def import_banjin_geometry(target_doc: Any, src_path: Path, shift_x: float = 0.0) -> None:
    import ezdxf
    from ezdxf.addons import Importer

    src = ezdxf.readfile(str(src_path))
    src_msp = src.modelspace()
    for e in list(src_msp.query('INSERT')):
        try:
            if e.dxf.name == 'PCCAD_TEMPLATE':
                src_msp.delete_entity(e)
        except Exception:
            pass
    if shift_x:
        shift_banjin_entities(src_msp, shift_x)
    importer = Importer(src, target_doc)
    importer.import_modelspace()
    importer.finalize()


def resolve_banjin_parts(cfg: dict[str, Any]) -> list[dict[str, Any]]:
    bj = cfg.get('banjin') or {}
    bom = cfg.get('bom') or []
    defaults = bj.get('parts') or DEFAULT_CHUTU_CONFIG['banjin']['parts']
    out = []
    for p in defaults:
        qty = next((int(r['qty']) for r in bom if r.get('name') == p['name']), None)
        if qty is None:
            qty = next((int(r['qty']) for r in bom if p['name'] in str(r.get('name', ''))), int(p.get('qty_default', 1)))
        out.append({'name': p['name'], 'label': p.get('label', p['name']), 'qty': qty, 'text': f' X {qty} 件'})
    return out


def update_banjin_texts(msp: Any, cfg: dict[str, Any], parts: list[dict[str, Any]]) -> None:
    bj = cfg.get('banjin') or {}
    lay = bj.get('layout') or {}
    style = _font_cfg(cfg)['style']
    note = bj.get('bend_note', '红色线为折弯线，折弯90度')
    thick = bj.get('thickness_mm', 4)
    material = bj.get('material_text', f'碳钢板  {thick} mm')
    weld_note = bj.get('weld_note', '打码焊接线，不用折弯')
    pos = {
        'bend_note': lay.get('bend_note', {'x': 36567.5, 'y': 5860.5, 'h': 40}),
        'material': lay.get('material', {'x': 36569.2, 'y': 5727.0, 'h': 80}),
        'weld_note': lay.get('weld_note', {'x': 37030.4, 'y': 4610.1, 'h': 18}),
        'qty': lay.get('qty_positions', DEFAULT_CHUTU_CONFIG['banjin']['layout']['qty_positions']),
    }

    def set_near(x, y, text, h, tol=80.0):
        best = None
        best_d = 1e18
        for e in _iter_texts_all(msp):
            try:
                ex, ey = e.dxf.insert[0], e.dxf.insert[1]
            except Exception:
                continue
            d = (ex - x) ** 2 + (ey - y) ** 2
            if d < best_d and d < tol * tol:
                best_d, best = d, e
        if best is None:
            _add_mtext(msp, cfg, x, y, text, h, layer='标注', attachment=1)
        elif best.dxftype() == 'MTEXT':
            _set_mtext(best, cfg, text, height=h, attachment=getattr(best.dxf, 'attachment_point', 1))
        else:
            best.dxf.text = text
            best.dxf.style = style
            best.dxf.height = float(h)

    set_near(pos['bend_note']['x'], pos['bend_note']['y'], note, pos['bend_note']['h'])
    set_near(pos['material']['x'], pos['material']['y'], material, pos['material']['h'])
    set_near(pos['weld_note']['x'], pos['weld_note']['y'], weld_note, pos['weld_note']['h'], tol=60.0)

    qty_entities = [e for e in _iter_texts_all(msp) if re.search(r'X\s*\d+\s*件', _plain(e.text if e.dxftype() == 'MTEXT' else e.dxf.text))]
    qty_entities.sort(key=lambda e: -e.dxf.insert[1])
    for i, part in enumerate(parts):
        if i < len(qty_entities):
            e = qty_entities[i]
            h = float(pos['qty'][i]['h']) if i < len(pos['qty']) else 50.0
            if e.dxftype() == 'MTEXT':
                _set_mtext(e, cfg, part['text'], height=h, attachment=getattr(e.dxf, 'attachment_point', 1))
            else:
                e.dxf.text = part['text']
        elif i < len(pos['qty']):
            q = pos['qty'][i]
            set_near(q['x'], q['y'], part['text'], q['h'])


def render_sheet_preview(
    dxf_path: Path,
    png_path: Path,
    *,
    doc: Any = None,
    use_cache: bool = True,
) -> bool:
    """Render an overview preview PNG matching Chutu's dark CAD visual style."""
    try:
        from dxf_preview_fast import render_dxf_preview_fast

        fast_res = render_dxf_preview_fast(dxf_path, png_path, doc=doc, use_cache=use_cache)
        if isinstance(fast_res, dict) and fast_res.get('ok') and Path(png_path).is_file():
            return True
    except Exception:
        pass
    try:
        import ezdxf
        from ezdxf import bbox
        from ezdxf.addons.drawing import Frontend, RenderContext
        from ezdxf.addons.drawing.matplotlib import MatplotlibBackend
        import matplotlib
        matplotlib.use('Agg')
        import matplotlib.pyplot as plt

        with warnings.catch_warnings():
            warnings.filterwarnings('ignore', category=DeprecationWarning, module=r'ezdxf(\.|$)')
            dxf_doc = doc if doc is not None else ezdxf.readfile(str(dxf_path))
            msp = dxf_doc.modelspace()
            xt = bbox.extents(msp, fast=True)
            fig = plt.figure(figsize=(14, 8), facecolor='#212830')
            ax = fig.add_axes([0, 0, 1, 1], facecolor='#212830')
            ctx = RenderContext(dxf_doc)
            out = MatplotlibBackend(ax)
            Frontend(ctx, out).draw_layout(msp, finalize=True)
            if xt.has_data:
                w = max(100.0, float(xt.extmax.x - xt.extmin.x))
                h = max(100.0, float(xt.extmax.y - xt.extmin.y))
                pad_x, pad_y = w * 0.03, h * 0.04
                ax.set_xlim(float(xt.extmin.x) - pad_x, float(xt.extmax.x) + pad_x)
                ax.set_ylim(float(xt.extmin.y) - pad_y, float(xt.extmax.y) + pad_y)
            ax.set_aspect('equal', adjustable='box')
            ax.axis('off')
            fig.savefig(str(png_path), dpi=130, facecolor='#212830')
            plt.close(fig)
        return True
    except Exception:
        return False


def validate_five_sheets_pack(sheets: list[dict[str, Any]], cfg: dict[str, Any]) -> dict[str, Any]:
    """Re-open every generated DXF and verify version, CAXA fonts, BOM clearance, and content."""
    import ezdxf

    issues: list[dict[str, Any]] = []
    bom_clearance_issues: list[dict[str, Any]] = []
    checked_hashes: set[str] = set()
    tube_lens = [str(t['len']) for t in (cfg.get('xialiao') or {}).get('tubes') or ()]

    for row in sheets:
        name = row['name']
        p = Path(row['path'])
        if not p.is_file():
            issues.append({'sheet': name, 'code': 'missing_file'})
            continue
        digest = digest_file(p)
        if digest != row.get('sha256'):
            issues.append({'sheet': name, 'code': 'sha256_mismatch'})
        if digest in checked_hashes:
            issues.append({'sheet': name, 'code': 'duplicate_sheet_content'})
        checked_hashes.add(digest)

        doc = ezdxf.readfile(str(p))
        if doc.dxfversion != 'AC1021':
            issues.append({'sheet': name, 'code': 'bad_dxfversion', 'actual': doc.dxfversion})
        if int(doc.units) != 4:
            issues.append({'sheet': name, 'code': 'bad_units', 'actual': int(doc.units)})

        for st in doc.styles:
            font_low = (st.dxf.get('font') or '').strip().lower()
            if font_low in _BAD_TTF_NAMES or font_low.replace('.shx', '') in {'simsun', 'simhei', 'nsimsun'}:
                issues.append({'sheet': name, 'code': 'unsafe_style_font', 'style': st.dxf.name, 'font': font_low})

        msp = doc.modelspace()
        view_dims = [e for e in msp.query('DIMENSION') if (e.dxf.layer or '') == VIEW_DIM_LAYER]
        if len(view_dims) < 5:
            issues.append({'sheet': name, 'code': 'missing_view_dims', 'count': len(view_dims)})
        for vd in view_dims:
            try:
                defp_x = float(vd.dxf.defpoint[0])
                if not (38500.0 <= defp_x <= 43800.0):
                    issues.append({'sheet': name, 'code': 'shifted_view_dim', 'defpoint_x': round(defp_x, 2)})
            except Exception:
                pass

        texts_all = [_plain(e.text if e.dxftype() == 'MTEXT' else e.dxf.text) for e in _iter_texts_all(msp)]
        for e in _iter_texts_all(msp):
            raw_s = e.text if e.dxftype() == 'MTEXT' else e.dxf.text
            if re.search(r'\\f(?:N?SimSun|SimHei|宋体|黑体)', raw_s or '', re.I):
                issues.append({'sheet': name, 'code': 'forced_ttf_escape', 'text': _plain(raw_s)[:30]})
                break

        if name in ('明细图', '总图'):
            for t in texts_all:
                if '现货' in t:
                    issues.append({'sheet': name, 'code': 'forbidden_remark_xianhuo'})
                    break
            hs = sorted({
                round(float(e.dxf.start[1]), 2)
                for e in msp.query('LINE')
                if abs(e.dxf.start[1] - e.dxf.end[1]) < 0.8
                and abs(e.dxf.end[0] - e.dxf.start[0]) > 1200
                and 38000 <= min(e.dxf.start[0], e.dxf.end[0]) <= 43000
                and 3500 <= e.dxf.start[1] <= 6500
            }, reverse=True)
            grid = _detect_bom_grid(msp)
            bom_left = min(grid['xs']) - 5.0 if grid else 38800.0
            bom_right = max(grid['xs']) + 5.0 if grid else 42500.0
            no_x = float((cfg.get('layout') or {}).get('bom_cols', {}).get('no_x', 38957.8))
            n_bom = len(cfg.get('bom') or ())
            title_bot_y = hs[1] if len(hs) >= 3 else 5850.0
            hdr_counts: dict[str, int] = {'型号': 0, '规格': 0, '数量/单台': 0}
            for e in msp.query('MTEXT'):
                x, y, _ = e.dxf.insert
                layer = e.dxf.layer or '0'
                if layer in (VIEW_DIM_LAYER, '细线', '细实线'):
                    continue
                if not (bom_left <= x <= bom_right and 2000.0 <= y <= 6400.0):
                    continue
                pl = _plain(e.text).strip()
                pl_key = pl.replace(' ', '')
                if pl_key in hdr_counts:
                    hdr_counts[pl_key] += 1
                    if y >= title_bot_y:
                        issues.append({'sheet': name, 'code': 'bom_header_in_title_band', 'text': pl, 'y': round(y, 1)})
                if pl.isdigit() and abs(x - no_x) <= 60.0 and int(pl) > n_bom:
                    issues.append({'sheet': name, 'code': 'leftover_bom_row_number', 'no': int(pl), 'y': round(y, 1)})
                if y < 4000.0:
                    continue
                ap = int(e.dxf.attachment_point)
                ch = float(e.dxf.char_height)
                tops = [hy for hy in hs if hy >= y]
                bots = [hy for hy in hs if hy <= y]
                if ap != 4:
                    bom_clearance_issues.append({'sheet': name, 'status': 'BAD_ATTACH', 'y': round(y, 1), 'text': pl[:24]})
                elif tops and bots:
                    y_top, y_bot = min(tops), max(bots)
                    half = ch * 1.30 / 2.0
                    if (y_top - (y + half)) < 8.0 or ((y - half) - y_bot) < 8.0:
                        bom_clearance_issues.append({'sheet': name, 'status': 'PRESS', 'y': round(y, 1), 'text': pl[:24]})
            for hk, hcnt in hdr_counts.items():
                if hcnt != 1:
                    issues.append({'sheet': name, 'code': 'bom_header_count_mismatch', 'header': hk, 'count': hcnt})
            frame_left = _detect_green_frame_left(msp)
            if grid is not None and frame_left is not None and max(grid['xs']) > frame_left - 20.0:
                issues.append({
                    'sheet': name,
                    'code': 'bom_overlaps_frame',
                    'bom_right': round(float(max(grid['xs'])), 1),
                    'frame_left': round(float(frame_left), 1),
                })

        if name in ('方管图', '总图'):
            for tl in tube_lens:
                if not any(tl in t for t in texts_all):
                    issues.append({'sheet': name, 'code': 'missing_tube_length', 'len': tl})
            rb_cfg = cfg.get('redbox') or {}
            want_tot = str(rb_cfg.get('total_len') or '').strip()
            want_seg = str(rb_cfg.get('seg_a') or '').strip()
            rb_block_texts: list[str] = []
            has_total_dim = False
            has_seg_dim = False

            def _norm_cad_sym(s: str) -> str:
                return _plain(s).replace('%%C', 'Ø').replace('%%c', 'Ø').replace('φ', 'Ø').strip()

            for dim in msp.query('DIMENSION'):
                if (getattr(dim.dxf, 'layer', None) or '') == VIEW_DIM_LAYER:
                    continue
                ov_raw = str(dim.dxf.get('text', '') or '').strip()
                try:
                    meas = float(dim.get_measurement())
                except Exception:
                    meas = None
                if (meas is not None and meas >= 600.0) or ov_raw == '640':
                    has_total_dim = True
                if (meas is not None and 250.0 <= meas <= 320.0) or ov_raw == '270':
                    has_seg_dim = True
                try:
                    blk = dim.get_geometry_block()
                except Exception:
                    blk = None
                if blk is None:
                    continue
                dim_blk_texts: list[str] = []
                for sub in blk:
                    if sub.dxftype() == 'MTEXT':
                        dim_blk_texts.append(_plain(sub.text))
                    elif sub.dxftype() == 'TEXT':
                        dim_blk_texts.append(_plain(getattr(sub.dxf, 'text', '') or ''))
                rb_block_texts.extend(dim_blk_texts)
                if ov_raw and dim_blk_texts:
                    ov_norm = _norm_cad_sym(ov_raw)
                    if ov_norm and not any(ov_norm in _norm_cad_sym(bt) for bt in dim_blk_texts):
                        issues.append({
                            'sheet': name,
                            'code': 'redbox_block_stale',
                            'field': 'dim_override',
                            'expected': ov_raw,
                        })
            if rb_block_texts:
                if has_total_dim and want_tot and not any(want_tot in bt for bt in rb_block_texts):
                    issues.append({
                        'sheet': name,
                        'code': 'redbox_block_stale',
                        'field': 'total_len',
                        'expected': want_tot,
                    })
                if has_seg_dim and want_seg and not any(want_seg in bt for bt in rb_block_texts):
                    issues.append({
                        'sheet': name,
                        'code': 'redbox_block_stale',
                        'field': 'seg_a',
                        'expected': want_seg,
                    })
        if name == '钣金图':
            if not any(re.search(r'X\s*\d+\s*件', t) for t in texts_all):
                issues.append({'sheet': name, 'code': 'missing_banjin_qty_text'})

    all_issues = issues + bom_clearance_issues
    return {
        'passed': len(all_issues) == 0,
        'checked_sheets': len(sheets),
        'issues': issues,
        'bom_clearance_issues': bom_clearance_issues,
    }


def _is_bend_entity(e: Any) -> bool:
    lt = str(getattr(e.dxf, 'linetype', '') or '').upper()
    if lt in {'HIDDEN', 'HIDDEN2', 'DASHED', 'DASHED2', 'CENTER', 'BEND'}:
        return True
    layer = str(getattr(e.dxf, 'layer', '') or '').lower()
    return any(k in layer for k in ('bend', '折弯'))


def _resolve_laser_manifest_and_root(laser_manifest: dict[str, Any] | str | Path) -> tuple[dict[str, Any], Path | None]:
    if isinstance(laser_manifest, dict):
        raw_out = laser_manifest.get('out_dir')
        if raw_out:
            try:
                p_out = Path(str(raw_out)).expanduser().resolve()
                if p_out.is_dir():
                    return laser_manifest, p_out
            except Exception:
                pass
        return laser_manifest, None
    p = Path(laser_manifest).expanduser().resolve(strict=True)
    data = json.loads(p.read_text(encoding='utf-8-sig'))
    if not isinstance(data, dict):
        raise ValueError(f'激光导出清单不是合法 JSON 对象：{p}')
    return data, p.parent


def _resolve_laser_part_dxf(srow: dict[str, Any], base_dir: Path | None) -> Path | None:
    root = base_dir
    if root is None and srow.get('dxf_path') and srow.get('dxf_relpath'):
        try:
            dxf_p = Path(str(srow['dxf_path'])).resolve()
            rel_parts = len(Path(str(srow['dxf_relpath'])).parts)
            if rel_parts >= 1 and len(dxf_p.parents) >= rel_parts:
                root = dxf_p.parents[rel_parts - 1]
        except Exception:
            root = None

    bend_rel = srow.get('bend_reference_relpath')
    if bend_rel and root is not None:
        cand_ref = (root / str(bend_rel)).resolve()
        if cand_ref.is_file():
            return cand_ref

    if srow.get('dxf_path'):
        cand_cut = Path(str(srow['dxf_path'])).resolve()
        if cand_cut.is_file():
            return cand_cut
    if srow.get('dxf_relpath') and root is not None:
        cand_rel = (root / str(srow['dxf_relpath'])).resolve()
        if cand_rel.is_file():
            return cand_rel
    return None


def import_live_banjin_from_laser(
    target_doc: Any,
    laser_manifest: dict[str, Any] | str | Path,
    cfg: dict[str, Any],
    *,
    slot_left: float = 39200.0,
    slot_right: float = 41180.0,
    slot_top: float = 5880.0,
    slot_bottom: float = 3300.0,
) -> dict[str, Any]:
    """Nest real assembly sheet-metal flat-pattern DXFs into the left `钣金图` slot."""
    import ezdxf
    from ezdxf import bbox

    laser_data, base_dir = _resolve_laser_manifest_and_root(laser_manifest)
    raw_parts = [r for r in (laser_data.get('sheet_parts') or ()) if isinstance(r, dict)]
    loaded_parts: list[dict[str, Any]] = []
    for srow in raw_parts:
        dxf_file = _resolve_laser_part_dxf(srow, base_dir)
        if dxf_file is None:
            continue
        src_doc = ezdxf.readfile(str(dxf_file))
        src_msp = src_doc.modelspace()
        xt = bbox.extents(src_msp, fast=True)
        if not xt.has_data:
            continue
        raw_w = max(1.0, float(xt.extmax.x - xt.extmin.x))
        raw_h = max(1.0, float(xt.extmax.y - xt.extmin.y))
        t_mm = float(srow.get('thickness_mm') or 0.0)
        loaded_parts.append({
            'srow': srow,
            'dxf_file': dxf_file,
            'src_msp': src_msp,
            'extmin': (float(xt.extmin.x), float(xt.extmin.y)),
            'raw_w': raw_w,
            'raw_h': raw_h,
            'thickness_mm': t_mm,
            'area': raw_w * raw_h,
        })

    if not loaded_parts:
        raise ValueError('激光清单中无可用的钣金展开件，无法替换钣金图几何')

    loaded_parts.sort(key=lambda item: (-item['thickness_mm'], -item['area'], str(item['srow'].get('name') or '')))

    label_band = 560.0
    geom_max_w = max(400.0, (slot_right - slot_left) - label_band)
    header_h = 220.0
    gap_y = 95.0
    avail_h = max(300.0, (slot_top - slot_bottom) - header_h)

    scale = 1.0
    for item in loaded_parts:
        if item['raw_w'] > geom_max_w:
            scale = min(scale, geom_max_w / item['raw_w'])

    # Refine vertical scale iteratively so row min-height spacing still fits slot_bottom..slot_top
    for _ in range(4):
        total_h = sum(max(85.0, item['raw_h'] * scale) for item in loaded_parts) + gap_y * max(0, len(loaded_parts) - 1)
        if total_h <= avail_h + 1e-6:
            break
        raw_h_sum = sum(item['raw_h'] for item in loaded_parts)
        fixed_overhead = gap_y * max(0, len(loaded_parts) - 1)
        if raw_h_sum > 0 and avail_h > fixed_overhead + 50.0:
            scale = min(scale, ((avail_h - fixed_overhead) / raw_h_sum) * 0.96)
        else:
            scale *= 0.85

    target_msp = target_doc.modelspace()
    if 'HIDDEN' not in target_doc.linetypes:
        try:
            target_doc.linetypes.add('HIDDEN', pattern=[20.0, 12.0, -8.0], description='Dashed hidden bend line')
        except Exception:
            pass

    bj = cfg.get('banjin') or {}
    bend_note = str(bj.get('bend_note') or '红色线为折弯线，折弯90度')
    tags = []
    for item in loaded_parts:
        tg = str(item['srow'].get('thickness_tag') or f"{item['thickness_mm']:g}T")
        if tg not in tags:
            tags.append(tg)
    scale_tag = '1:1' if abs(scale - 1.0) < 0.01 else f'{scale:.2f}'
    if len(tags) == 1 and tags[0].endswith('T'):
        t_clean = tags[0][:-1]
        mat_hdr = f'碳钢板  {t_clean} mm（实机展开 {scale_tag}）'
    else:
        mat_hdr = f"碳钢板 {'/'.join(tags)}（实机展开 {scale_tag}）"

    _add_mtext(target_msp, cfg, slot_left, slot_top - 40.0, bend_note, 40.0, layer='标注', attachment=1)
    _add_mtext(target_msp, cfg, slot_left, slot_top - 135.0, mat_hdr, 66.0, layer='标注', attachment=1)

    y_cursor = slot_top - header_h
    nested_records: list[dict[str, Any]] = []
    red_bend_count = 0

    for item in loaded_parts:
        srow = item['srow']
        min_x, min_y = item['extmin']
        raw_w, raw_h = item['raw_w'], item['raw_h']
        scaled_w = raw_w * scale
        scaled_h = raw_h * scale
        row_bottom = y_cursor - scaled_h

        def _tx(x: float) -> float:
            return slot_left + (float(x) - min_x) * scale

        def _ty(y: float) -> float:
            return row_bottom + (float(y) - min_y) * scale

        for e in item['src_msp']:
            dt = e.dxftype()
            is_bend = _is_bend_entity(e)
            attrs: dict[str, Any] = {'layer': '标注', 'color': 1 if is_bend else 7}
            if is_bend:
                red_bend_count += 1
                if 'HIDDEN' in target_doc.linetypes:
                    attrs['linetype'] = 'HIDDEN'
            try:
                if dt == 'LINE':
                    sx, sy = e.dxf.start[0], e.dxf.start[1]
                    ex, ey = e.dxf.end[0], e.dxf.end[1]
                    target_msp.add_line((_tx(sx), _ty(sy), 0.0), (_tx(ex), _ty(ey), 0.0), dxfattribs=attrs)
                elif dt == 'ARC':
                    cx, cy = e.dxf.center[0], e.dxf.center[1]
                    r = float(e.dxf.radius) * scale
                    target_msp.add_arc(
                        (_tx(cx), _ty(cy), 0.0),
                        r,
                        float(e.dxf.start_angle),
                        float(e.dxf.end_angle),
                        dxfattribs=attrs,
                    )
                elif dt == 'CIRCLE':
                    cx, cy = e.dxf.center[0], e.dxf.center[1]
                    r = float(e.dxf.radius) * scale
                    target_msp.add_circle((_tx(cx), _ty(cy), 0.0), r, dxfattribs=attrs)
                elif dt == 'LWPOLYLINE':
                    pts = [
                        (_tx(px), _ty(py), float(sw) * scale, float(ew) * scale, float(blg))
                        for px, py, sw, ew, blg in e.get_points('xyseb')
                    ]
                    target_msp.add_lwpolyline(pts, format='xyseb', close=bool(e.closed), dxfattribs=attrs)
                elif dt == 'POLYLINE':
                    pts = [(_tx(v.dxf.location[0]), _ty(v.dxf.location[1])) for v in e.vertices]
                    if pts:
                        target_msp.add_lwpolyline(pts, close=bool(e.is_closed), dxfattribs=attrs)
                elif dt == 'SPLINE':
                    pts = [(_tx(p[0]), _ty(p[1])) for p in e.flattening(1.0)]
                    if pts:
                        target_msp.add_lwpolyline(pts, close=bool(e.closed), dxfattribs=attrs)
            except Exception:
                continue

        fl = srow.get('flat_length_mm') or raw_w
        fw = srow.get('flat_width_mm') or raw_h
        t_tag = str(srow.get('thickness_tag') or f"{item['thickness_mm']:g}T")
        qty = int(srow.get('unit_qty') or 1)
        part_label = f"{srow.get('name', '')} ({float(fl):g}×{float(fw):g}, {t_tag})  X {qty} 件"
        lx = min(slot_left + scaled_w + 55.0, slot_right - 460.0)
        ly = y_cursor - scaled_h / 2.0
        _add_mtext(target_msp, cfg, lx, ly, part_label, 42.0, layer='标注', attachment=4)

        nested_records.append({
            'name': str(srow.get('name') or ''),
            'thickness_mm': item['thickness_mm'],
            'flat_length_mm': round(float(fl), 2),
            'flat_width_mm': round(float(fw), 2),
            'unit_qty': qty,
            'source_dxf': str(item['dxf_file']),
            'box': [round(slot_left, 1), round(row_bottom, 1), round(slot_left + scaled_w, 1), round(y_cursor, 1)],
        })
        y_cursor -= max(85.0, scaled_h) + gap_y

    manifest_file_path = ''
    if isinstance(laser_manifest, (str, Path)) and Path(laser_manifest).expanduser().is_file():
        manifest_file_path = str(Path(laser_manifest).expanduser().resolve())
    elif base_dir is not None and (base_dir / 'laser_export_manifest.json').is_file():
        manifest_file_path = str((base_dir / 'laser_export_manifest.json').resolve())

    return {
        'parts': nested_records,
        'scale': round(scale, 4),
        'slot': [slot_left, slot_bottom, slot_right, slot_top],
        'bend_lines_colored_red': red_bend_count,
        'laser_manifest_path': manifest_file_path,
    }


def render_five_sheets_pdf_booklet(
    sheets_out: list[dict[str, Any]],
    pdf_path: str | Path,
) -> dict[str, Any] | None:
    """Bundle generated 5-sheet preview PNGs into one reviewable multi-page PDF booklet."""
    from PIL import Image

    png_paths = [
        Path(str(row['preview_png'])).expanduser().resolve()
        for row in sheets_out
        if isinstance(row, dict) and row.get('preview_png') and Path(str(row['preview_png'])).is_file()
    ]
    if not png_paths:
        return None

    pdf_p = Path(pdf_path).expanduser().resolve()
    pdf_p.parent.mkdir(parents=True, exist_ok=True)
    imgs: list[Any] = []
    try:
        for p in png_paths:
            with Image.open(p) as raw_im:
                imgs.append(raw_im.convert('RGB'))
        first, rest = imgs[0], imgs[1:]
        first.save(str(pdf_p), 'PDF', resolution=130.0, save_all=True, append_images=rest)
    finally:
        for im in imgs:
            try:
                im.close()
            except Exception:
                pass
    return {
        'path': str(pdf_p),
        'sha256': digest_file(pdf_p),
        'page_count': len(png_paths),
    }


def generate_five_sheets(
    out_dir: str | Path,
    *,
    asm_path: str | Path | None = None,
    sw_exe: str | Path | None = None,
    template_dir: str | Path | None = None,
    machine_name: str | None = None,
    product_title: str | None = None,
    title_block_name: str | None = None,
    thickness_mm: float | None = None,
    order: str = '',
    revision: str = '',
    config_override: dict[str, Any] | None = None,
    offline: bool = False,
    render_preview: bool = True,
    render_pdf: bool | None = None,
    laser_manifest: dict[str, Any] | str | Path | None = None,
    live_banjin: bool = False,
    reuse_existing: bool = False,
    machine_pack: str | Path | dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate the Chutu-consistent 5-sheet DXF pack into a fresh output directory."""
    import ezdxf

    dest = Path(out_dir).expanduser().resolve()
    if dest.exists():
        raise FileExistsError(f'输出目录已存在，拒绝覆盖已有图纸：{dest}')

    pack_obj: dict[str, Any] | None = None
    if machine_pack is not None:
        from machine_template_packs import build_five_sheet_config_from_pack, get_machine_template_pack

        pack_obj = get_machine_template_pack(machine_pack)
        if template_dir is None and pack_obj.get('template_dir'):
            cand_tpl = Path(str(pack_obj['template_dir'])).expanduser()
            if cand_tpl.is_dir():
                template_dir = cand_tpl

    bundle = resolve_template_bundle(template_dir)

    base_cfg = (
        json.loads(bundle['config_json'].read_text(encoding='utf-8-sig'))
        if bundle['config_json'] is not None
        else copy.deepcopy(DEFAULT_CHUTU_CONFIG)
    )
    if pack_obj is not None:
        base_cfg = build_five_sheet_config_from_pack(
            pack_obj,
            base_cfg=base_cfg,
            machine_name=(machine_name or '').strip(),
        )
    resolved_machine = (
        machine_name.strip()
        if machine_name and machine_name.strip()
        else infer_machine_name(asm_path, fallback=str(base_cfg.get('machine_name') or '1.0米无动力滚筒线'))
    )

    sw_data = None
    if not offline and asm_path:
        if not sw_exe:
            raise ValueError('实机读取总装模式需要提供 --sw-exe')
        sw_data = read_assembly_for_five_sheets(asm_path, sw_exe, reuse_existing=reuse_existing)
    elif asm_path:
        p = Path(asm_path).expanduser().resolve(strict=True)
        sw_data = {'asm': str(p), 'source_sha256': digest_file(p), 'offline_path_only': True}

    if live_banjin and laser_manifest is None:
        if offline or not asm_path or not sw_exe:
            raise ValueError('启用 --live-banjin 且未提供 --laser-manifest 时，需要实机总装 --asm 与 --sw-exe')

    cfg = build_five_sheet_config(
        base_cfg,
        sw_data=sw_data if (sw_data and not sw_data.get('offline_path_only')) else None,
        machine_name=resolved_machine,
        product_title=product_title,
        title_block_name=title_block_name,
        thickness_mm=thickness_mm,
        config_override=config_override,
    )

    master_doc = ezdxf.readfile(str(bundle['master_dxf']))
    master_msp = master_doc.modelspace()
    _ensure_caxa_fonts(master_doc, cfg)
    update_bom(master_msp, cfg, cfg['bom'])
    _update_title_block_name(master_msp, cfg)
    update_xialiao(master_msp, cfg)
    dedupe_xialiao_texts(master_msp, cfg)
    update_redbox_dims(master_msp, cfg)
    overall = dict(cfg['overall_dims'])
    add_three_view_dims(master_msp, cfg, overall)

    plains = [_plain(e.text) for e in _iter_mtext(master_msp)]
    for t in (cfg.get('xialiao') or {}).get('tubes') or ():
        if not any(str(t['len']) in p for p in plains):
            raise RuntimeError(f"校验失败：下料缺少 {t['len']} 行")
    for e in _iter_texts_all(master_msp):
        x, y, _ = e.dxf.insert
        if 38800 <= x <= 42500 and 1900 <= y <= 6400 and '现货' in _plain(e.text if e.dxftype() == 'MTEXT' else e.dxf.text):
            raise RuntimeError('校验失败：BOM 备注仍含「现货」')

    dest.mkdir(parents=True, exist_ok=False)
    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    master_tmp = dest / f'_母图_{ts}.dxf'
    _save_dxf_ac1021(master_doc, master_tmp, cfg)

    active_laser_manifest: dict[str, Any] | str | Path | None = laser_manifest
    if active_laser_manifest is None and live_banjin:
        from full_delivery_pipeline import run_isolated_sw_call
        active_laser_manifest = run_isolated_sw_call(
            'assembly_laser_export',
            'export_assembly_laser_dxfs',
            {
                'asm_path': str(asm_path),
                'out_dir': str(dest / '_live_laser'),
                'sw_exe': str(sw_exe) if sw_exe else None,
                'sets_qty': 1,
                'order': order,
                'revision': revision,
                'generate_excel': False,
                'render_preview': False,
                'reuse_existing': reuse_existing,
            },
        )

    sheets_out: list[dict[str, Any]] = []
    last_run_sheets: list[dict[str, Any]] = []
    shift_x = float((cfg.get('banjin') or {}).get('shift_x', DEFAULT_BANJIN_SHIFT_X))
    banjin_parts = resolve_banjin_parts(cfg)
    banjin_live_info: dict[str, Any] | None = None

    try:
        for spec in DEFAULT_SHEETS_PLAN:
            sheet_name = spec['file']
            keep = set(spec['parts'])
            doc = ezdxf.readfile(str(master_tmp))
            msp = doc.modelspace()
            buckets: dict[str, list[Any]] = {}
            for e in list(msp):
                buckets.setdefault(classify_part(e, DEFAULT_PART_RULES), []).append(e)

            sx = shift_x if 'banjin' in keep else 0.0
            drop = [e for part, ents in buckets.items() if part not in keep for e in ents]
            for e in drop:
                _delete_entity(msp, e)

            if 'banjin' in keep:
                if active_laser_manifest is not None:
                    banjin_live_info = import_live_banjin_from_laser(doc, active_laser_manifest, cfg)
                else:
                    import_banjin_geometry(doc, bundle['banjin_dxf'], shift_x=sx)
                    cfg_bj = copy.deepcopy(cfg)
                    if sx:
                        bj_lay = cfg_bj.setdefault('banjin', {}).setdefault('layout', {})
                        for key in ('bend_note', 'material', 'weld_note'):
                            if isinstance(bj_lay.get(key), dict) and 'x' in bj_lay[key]:
                                bj_lay[key]['x'] = float(bj_lay[key]['x']) + sx
                        for q in bj_lay.get('qty_positions') or ():
                            if isinstance(q, dict) and 'x' in q:
                                q['x'] = float(q['x']) + sx
                    update_banjin_texts(msp, cfg_bj, banjin_parts)

            _ensure_caxa_fonts(doc, cfg)
            stem = f'{resolved_machine}_{sheet_name}'
            primary = dest / f'{stem}_{ts}.dxf'
            latest = dest / f'{stem}.dxf'
            alias = dest / f'{sheet_name}_latest.dxf'
            _save_dxf_ac1021(doc, primary, cfg)
            _save_dxf_ac1021(doc, latest, cfg)
            _save_dxf_ac1021(doc, alias, cfg)

            preview_png = dest / f'{sheet_name}_preview.png'
            png_ok = render_sheet_preview(primary, preview_png, doc=doc) if render_preview else False

            primary_sha = digest_file(primary)
            sheets_out.append({
                'name': sheet_name,
                'parts': sorted(keep),
                'path': str(primary),
                'sha256': primary_sha,
                'latest': str(latest),
                'latest_alias': str(alias),
                'preview_png': str(preview_png) if png_ok else None,
            })
            last_run_sheets.append({
                'name': sheet_name,
                'parts': sorted(keep),
                'dxf': str(primary),
                'latest': str(latest),
            })
    finally:
        try:
            master_tmp.unlink(missing_ok=True)
        except Exception:
            pass

    do_pdf = render_preview if render_pdf is None else bool(render_pdf)
    pdf_booklet = (
        render_five_sheets_pdf_booklet(sheets_out, dest / f'{resolved_machine}_五张套图合订本.pdf')
        if do_pdf
        else None
    )

    validation = validate_five_sheets_pack(sheets_out, cfg)
    after_template_hashes = {
        k: digest_file(p)
        for k, p in (
            ('master_dxf', bundle['master_dxf']),
            ('banjin_dxf', bundle['banjin_dxf']),
            ('config_json', bundle['config_json']),
        )
        if p is not None
    }
    if after_template_hashes != bundle['template_sha256']:
        raise RuntimeError('出图过程中检测到模板文件哈希变化，已终止')

    last_run_payload = {
        'time': ts,
        'mode': 'sw_owned_read' if (sw_data and not sw_data.get('offline_path_only')) else 'offline_config',
        'master': str(bundle['master_dxf']),
        'pack_dir': str(dest),
        'machine_name': resolved_machine,
        'banjin_shift_x': shift_x,
        'sheets': last_run_sheets,
        'bom': cfg['bom'],
        'xialiao': cfg['xialiao'],
        'redbox': cfg['redbox'],
        'overall_dims': overall,
        'sw': bool(sw_data and not sw_data.get('offline_path_only')),
    }
    (dest / 'last_run.json').write_text(json.dumps(last_run_payload, ensure_ascii=False, indent=2), encoding='utf-8')

    manifest = {
        'schema_version': 1,
        'kind': 'company_five_sheets',
        'order': str(order or '').strip(),
        'revision': str(revision or '').strip(),
        'status': 'review_required' if validation['passed'] else 'failed',
        'machine_pack_id': pack_obj['pack_id'] if pack_obj else None,
        'machine_name': resolved_machine,
        'product_title': cfg['product_title'],
        'title_block_name': cfg['title_block_name'],
        'source': {
            'path': str(Path(asm_path).expanduser().resolve()) if asm_path else '',
            'sha256': sw_data.get('source_sha256', '') if sw_data else '',
            'configuration': sw_data.get('configuration', '') if sw_data else '',
        },
        'template_sources': {
            'template_dir': str(bundle['template_dir']),
            'master_dxf': str(bundle['master_dxf']),
            'banjin_dxf': str(bundle['banjin_dxf']),
            'sha256': bundle['template_sha256'],
        },
        'views_geometry_from_template': True,
        'banjin_geometry_from_template': banjin_live_info is None,
        'banjin_live_info': banjin_live_info,
        'overall_dims': overall,
        'bom': cfg['bom'],
        'xialiao': cfg['xialiao'],
        'redbox': cfg['redbox'],
        'banjin': {'thickness_mm': cfg['banjin'].get('thickness_mm'), 'material_text': cfg['banjin'].get('material_text')},
        'sheets': sheets_out,
        'pdf_booklet': pdf_booklet,
        'validation': validation,
        'production_approved': False,
    }
    (dest / 'five_sheets_manifest.json').write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest
