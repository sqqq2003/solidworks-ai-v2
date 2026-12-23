# -*- coding: utf-8 -*-
"""按机型自动联动的「车间历史踩坑防呆知识库」（支持内置条目与本厂自定义持久化追加）。"""

from __future__ import annotations

from datetime import datetime
import json
import os
from pathlib import Path
import tempfile
import uuid
from typing import Any

BUILTIN_SHOP_LESSONS: dict[str, list[dict[str, Any]]] = {
    'general': [
        {
            'id': 'gen_foot_adjust',
            'pack_key': 'general',
            'severity': 'must_check',
            'title': '脚杯高度调节双向余量与防松',
            'detail': '地脚螺杆须预留 ±30mm 车间地面高低差调节行程，且底部必须配锁紧防松螺母。',
            'builtin': True,
        },
        {
            'id': 'gen_motor_box',
            'pack_key': 'general',
            'severity': 'must_check',
            'title': '减速电机接线盒朝向与穿线空间',
            'detail': '电机接线盒出线口严禁紧贴钣金护罩或朝向积水侧，须预留 ≥60mm 防水接头弯折与拆盖空间。',
            'builtin': True,
        },
        {
            'id': 'gen_ss_weld',
            'pack_key': 'general',
            'severity': 'tip',
            'title': '不锈钢焊缝酸洗钝化/碳钢内腔防积液',
            'detail': '304 不锈钢机架不喷塑时技术要求须注明「焊道酸洗钝化去黑斑」；喷塑方管封口注意留泄气/防爆孔。',
            'builtin': True,
        },
    ],
    'roller_conveyor': [
        {
            'id': 'rc_sensor_reflector',
            'pack_key': 'roller_conveyor',
            'severity': 'must_check',
            'title': '滚筒间光电避反光与对侧反光板支架孔',
            'detail': '滚筒缝隙向上照射的光电须斜装避开镀锌滚筒镜面误触发；镜面反射型光电切记在对面边梁同步开反光板孔！',
            'builtin': True,
        },
        {
            'id': 'rc_chain_guard',
            'pack_key': 'roller_conveyor',
            'severity': 'must_check',
            'title': '链轮护罩内净空与免拆电机检修盖',
            'detail': '双排链条外侧距钣金护罩内壁须 ≥12mm 防擦碰异响，电机张紧滑槽对应护罩开口须覆盖全行程。',
            'builtin': True,
        },
        {
            'id': 'rc_stop_impact',
            'pack_key': 'roller_conveyor',
            'severity': 'tip',
            'title': '阻挡位承冲击滚筒加厚',
            'detail': '气缸阻挡器正上方的 2~3 支滚筒建议壁厚 ≥2.5mm（或实心轴通轴），防重箱急停砸弯弹簧轴。',
            'builtin': True,
        },
    ],
    'belt_conveyor': [
        {
            'id': 'bc_crown_tracking',
            'pack_key': 'belt_conveyor',
            'severity': 'must_check',
            'title': '滚筒防跑偏腰鼓锥度与回程托辊',
            'detail': '主/从动滚筒须标注车防跑偏腰鼓度（中间高两端低约 1‰~1.5‰），输送长 >1.8m 底部须设回程托辊防皮带拖地。',
            'builtin': True,
        },
        {
            'id': 'bc_takeup_wrench',
            'pack_key': 'belt_conveyor',
            'severity': 'must_check',
            'title': '张紧丝杆扳手操作空间',
            'detail': '改向滚筒轴承座张紧螺杆调节螺母处须留呆扳手/套筒回转空间，严禁被侧护板完全包死。',
            'builtin': True,
        },
        {
            'id': 'bc_knife_edge',
            'pack_key': 'belt_conveyor',
            'severity': 'tip',
            'title': '小直径过渡刀口最小带轮直径校核',
            'detail': '若端部采用 ≤Φ25 刀口轴过渡，严禁配 ≥2.0mm 硬底 PVC 带，须改柔韧 PU 刀口带防热接驳口开裂。',
            'builtin': True,
        },
    ],
    'lift_platform': [
        {
            'id': 'lp_fall_arrest',
            'pack_key': 'lift_platform',
            'severity': 'must_check',
            'title': '提升机断链防坠与松链检测微动开关',
            'detail': '链条/同步带垂直提升台必须设计机械防坠卡爪或双链冗余，并配松链切断电源限位开关！',
            'builtin': True,
        },
        {
            'id': 'lp_safety_pin',
            'pack_key': 'lift_platform',
            'severity': 'must_check',
            'title': '立柱检修机械安全插销孔',
            'detail': '升降轿厢底部维修前必须有立柱刚性实心插销支撑孔，严禁仅靠减速机电磁刹车间隙下人检修！',
            'builtin': True,
        },
    ],
    'sheet_enclosure': [
        {
            'id': 'se_powder_gap',
            'pack_key': 'sheet_enclosure',
            'severity': 'must_check',
            'title': '内嵌柜门静电喷塑层四周留缝',
            'detail': '静电喷塑单面增厚约 0.1mm，内嵌门板四周与门框单边须留 ≥2.0~2.5mm 缝隙，否则喷涂后关不上门！',
            'builtin': True,
        },
        {
            'id': 'se_pe_stud',
            'pack_key': 'sheet_enclosure',
            'severity': 'tip',
            'title': '柜门跨接接地螺柱与进出线过线护圈',
            'detail': '活动门板与主柜体须预留 M6 接地黄绿线压铆/种焊柱，进出线开孔须配胶条护边或可拆格兰头盖板。',
            'builtin': True,
        },
    ],
    'carton_sealer': [
        {
            'id': 'cs_tape_clearance',
            'pack_key': 'carton_sealer',
            'severity': 'must_check',
            'title': '上下机芯换胶带空间与两侧夹箱皮带同步',
            'detail': '折盖封箱机上机芯抬升最低位注意防撞小箱，且换大卷胶带拔出轨迹不得被侧护栏立柱遮挡。',
            'builtin': True,
        },
    ],
}


def normalize_machine_pack_key(pack_id_or_name: str | None) -> str:
    """将机型模板包 ID、下拉框显示文本或设备名称归一为标准知识库分组键。"""
    raw = str(pack_id_or_name or '').strip()
    if not raw:
        return 'general'
    head = raw.split('·', 1)[0].strip().lower()
    if head in BUILTIN_SHOP_LESSONS:
        return head
    low = raw.casefold()
    if any(k in low for k in ('滚筒', 'roller', '琨管')):
        return 'roller_conveyor'
    if any(k in low for k in ('皮带', 'belt', '输送带')):
        return 'belt_conveyor'
    if any(k in low for k in ('提升', '升降', '剪叉', 'lift')):
        return 'lift_platform'
    if any(k in low for k in ('机箱', '电控柜', '护罩', 'enclosure')):
        return 'sheet_enclosure'
    if any(k in low for k in ('封箱', '开箱', 'sealer', 'carton')):
        return 'carton_sealer'
    return head if head.isidentifier() else 'general'


def _read_custom_store(settings_file: str | Path | None = None) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if settings_file is not None:
        p = Path(settings_file).expanduser().resolve()
        if p.is_file():
            try:
                root = json.loads(p.read_text(encoding='utf-8-sig'))
            except Exception:
                root = {}
        else:
            root = {}
    else:
        from user_settings import load_settings

        root = load_settings()
    if not isinstance(root, dict):
        root = {}
    wb = root.get('workbench')
    if not isinstance(wb, dict):
        wb = {}
    raw_list = wb.get('shop_lessons')
    clean_list = [dict(x) for x in raw_list if isinstance(x, dict)] if isinstance(raw_list, list) else []
    return root, clean_list


def _write_custom_store(root: dict[str, Any], lessons: list[dict[str, Any]], settings_file: str | Path | None = None) -> bool:
    wb = dict(root.get('workbench') or {}) if isinstance(root.get('workbench'), dict) else {}
    wb['shop_lessons'] = lessons
    root['workbench'] = wb
    if settings_file is not None:
        p = Path(settings_file).expanduser().resolve()
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=str(p.parent), prefix='lessons-', suffix='.tmp', delete=False)
        try:
            json.dump(root, tmp, ensure_ascii=False, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        finally:
            tmp.close()
        os.replace(tmp.name, p)
        return True
    from user_settings import save_settings

    return save_settings(root)


def get_lessons_for_machine(
    pack_id_or_name: str | None = None,
    *,
    include_general: bool = True,
    settings_file: str | Path | None = None,
) -> dict[str, Any]:
    """返回指定机型的内置防呆条目 + 本厂自定义踩坑记录（默认合并通用防呆项）。"""
    pack_key = normalize_machine_pack_key(pack_id_or_name)
    merged: list[dict[str, Any]] = []
    if pack_key != 'general' and pack_key in BUILTIN_SHOP_LESSONS:
        merged.extend(dict(item) for item in BUILTIN_SHOP_LESSONS[pack_key])
    if include_general or pack_key == 'general':
        merged.extend(dict(item) for item in BUILTIN_SHOP_LESSONS['general'])

    _root, custom_all = _read_custom_store(settings_file=settings_file)
    custom_matched: list[dict[str, Any]] = []
    for item in custom_all:
        item_key = normalize_machine_pack_key(item.get('pack_key'))
        if item_key == pack_key or (include_general and item_key == 'general'):
            rec = {
                'id': str(item.get('id') or ''),
                'pack_key': item_key,
                'severity': str(item.get('severity') or 'must_check'),
                'title': str(item.get('title') or ''),
                'detail': str(item.get('detail') or ''),
                'created_at': str(item.get('created_at') or ''),
                'builtin': False,
            }
            custom_matched.append(rec)

    all_lessons = custom_matched + merged
    return {
        'pack_key': pack_key,
        'lesson_count': len(all_lessons),
        'builtin_count': len(merged),
        'custom_count': len(custom_matched),
        'lessons': all_lessons,
        'production_approved': False,
    }


def add_custom_shop_lesson(
    pack_id_or_name: str,
    title: str,
    detail: str,
    *,
    severity: str = 'must_check',
    settings_file: str | Path | None = None,
) -> dict[str, Any]:
    """向本厂车间防呆知识库追加一条历史踩坑经验，后续同机型放行时自动弹出提醒。"""
    t_clean = str(title or '').strip()
    d_clean = str(detail or '').strip()
    if not t_clean:
        raise ValueError('防呆条目标题不能为空')
    if not d_clean:
        d_clean = t_clean
    sev = str(severity or 'must_check').strip().lower()
    if sev not in {'must_check', 'tip'}:
        sev = 'must_check'

    pack_key = normalize_machine_pack_key(pack_id_or_name)
    root, custom_all = _read_custom_store(settings_file=settings_file)
    entry = {
        'id': f'usr_{uuid.uuid4().hex[:8]}',
        'pack_key': pack_key,
        'severity': sev,
        'title': t_clean,
        'detail': d_clean,
        'created_at': datetime.now().strftime('%Y-%m-%d %H:%M'),
        'builtin': False,
    }
    custom_all.insert(0, entry)
    saved = _write_custom_store(root, custom_all, settings_file=settings_file)
    return {
        'saved': saved,
        'lesson': entry,
        'pack_key': pack_key,
        'production_approved': False,
    }


def delete_custom_shop_lesson(
    lesson_id: str,
    *,
    settings_file: str | Path | None = None,
) -> dict[str, Any]:
    """删除一条自定义防呆记录（内置标准防呆项不可删除）。"""
    lid = str(lesson_id or '').strip()
    if not lid:
        raise ValueError('请指定要删除的 lesson_id')
    root, custom_all = _read_custom_store(settings_file=settings_file)
    kept = [x for x in custom_all if str(x.get('id') or '') != lid]
    removed = len(custom_all) - len(kept)
    saved = _write_custom_store(root, kept, settings_file=settings_file) if removed > 0 else True
    return {
        'saved': saved,
        'removed_count': removed,
        'lesson_id': lid,
        'production_approved': False,
    }
