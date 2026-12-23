# -*- coding: utf-8 -*-
"""Parse live stderr progress from SolidWorks CAD worker subprocesses.

Design constraints:
- Zero top-level imports of tkinter, PIL, win32com, pythoncom, or solidworks_generator.
- Pure line parsing safe for unit testing without any running CAD process.
"""

from __future__ import annotations

from pathlib import Path
import re
from typing import Any

_BATCH_TOTAL_RE = re.compile(r'一键全部导出：.*?件数=\d+（导出\s*(\d+)\s*）')
_SHEET_START_RE = re.compile(
    r'生成钣金零件：.*?轮廓=#(\d+).*?输出=([^\r\n]+?\.SLDPRT)',
    re.IGNORECASE,
)
_OTHER_START_RE = re.compile(
    r'生成(?:滚筒|车削|车件|方管)零件：.*?输出=([^\r\n]+?\.SLDPRT)',
    re.IGNORECASE,
)
_PART_DONE_RE = re.compile(
    r'导出成功\s+(\S+)\s+path=(.+?\.SLDPRT)\s+.*?([0-9]+(?:\.[0-9]+)?)s',
    re.IGNORECASE,
)
_LABEL_PROFILE_RE = re.compile(r'#(\d+)')

_STAGE_RULES: tuple[tuple[str, str], ...] = (
    ('已连接 SolidWorks', '连接 SolidWorks'),
    ('基体法兰', '创建基体法兰'),
    ('孔/槽切除', '切除孔槽轮廓'),
    ('已写入钣金折弯参数', '三维自动折弯'),
    ('InsertSheetMetal3dBend', '三维自动折弯'),
    ('自动折弯成功', '折弯完成'),
    ('展开验证通过', '展开几何核验'),
    ('钣金零件已保存', '保存模型'),
)

_STAGE_FRACTION: dict[str, float] = {
    '连接 SolidWorks': 0.12,
    '创建基体法兰': 0.28,
    '切除孔槽轮廓': 0.48,
    '三维自动折弯': 0.68,
    '折弯完成': 0.78,
    '展开几何核验': 0.88,
    '保存模型': 0.96,
}


def _new_state(total_parts: int = 0) -> dict[str, Any]:
    return {
        'total_parts': max(0, int(total_parts or 0)),
        'current_index': 0,
        'completed_count': 0,
        'current_profile': None,
        'current_part_name': '',
        'stage': '',
        'completed_profiles': [],
        'last_completed_label': '',
        'last_completed_path': '',
        'last_completed_elapsed_s': None,
        '_seen_done_keys': set(),
    }


def _snapshot(state: dict[str, Any]) -> dict[str, Any]:
    total = int(state.get('total_parts') or 0)
    completed = int(state.get('completed_count') or 0)
    current_idx = int(state.get('current_index') or 0)
    cur_prof = state.get('current_profile')
    part_name = str(state.get('current_part_name') or '')
    stage = str(state.get('stage') or '')
    completed_profiles = list(state.get('completed_profiles') or ())
    last_label = str(state.get('last_completed_label') or '')
    last_path = str(state.get('last_completed_path') or '')
    last_elapsed = state.get('last_completed_elapsed_s')

    if total > 0:
        sub = _STAGE_FRACTION.get(stage, 0.0) if current_idx > completed else 0.0
        fraction = min(1.0, max(0.0, (completed + sub) / float(total)))
    else:
        fraction = _STAGE_FRACTION.get(stage, 0.0)

    if total > 0 and current_idx > 0:
        prefix = f'第 {current_idx}/{total} 件'
        if part_name and stage:
            headline = f'{prefix} · {part_name} · {stage}'
        elif part_name:
            headline = f'{prefix} · {part_name}'
        elif stage:
            headline = f'{prefix} · {stage}'
        else:
            headline = prefix
    elif total > 0 and completed > 0:
        headline = f'已完成 {completed}/{total} 件'
    elif part_name and stage:
        headline = f'{part_name} · {stage}'
    else:
        headline = stage or '正在处理 CAD 任务…'

    return {
        'total_parts': total,
        'current_index': current_idx,
        'completed_count': completed,
        'current_profile': int(cur_prof) if isinstance(cur_prof, int) else None,
        'current_part_name': part_name,
        'stage': stage,
        'fraction': round(fraction, 4),
        'headline': headline,
        'completed_profiles': completed_profiles,
        'last_completed_label': last_label,
        'last_completed_path': last_path,
        'last_completed_elapsed_s': float(last_elapsed) if isinstance(last_elapsed, (int, float)) else None,
    }


def parse_cad_worker_line(line: str, state: dict[str, Any]) -> dict[str, Any] | None:
    """Parse one worker stderr line, mutating ``state`` and returning a snapshot when progress changed."""
    text = str(line or '').strip()
    if not text:
        return None

    changed = False

    m_total = _BATCH_TOTAL_RE.search(text)
    if m_total:
        total = int(m_total.group(1))
        if total > 0 and total != state.get('total_parts'):
            state['total_parts'] = total
            changed = True

    m_sheet = _SHEET_START_RE.search(text)
    if m_sheet:
        prof = int(m_sheet.group(1))
        out_path = m_sheet.group(2).strip()
        state['current_profile'] = prof
        state['current_part_name'] = Path(out_path).name
        state['current_index'] = int(state.get('completed_count') or 0) + 1
        state['stage'] = '连接 SolidWorks'
        return _snapshot(state)

    m_other = _OTHER_START_RE.search(text)
    if m_other:
        out_path = m_other.group(1).strip()
        state['current_profile'] = None
        state['current_part_name'] = Path(out_path).name
        state['current_index'] = int(state.get('completed_count') or 0) + 1
        state['stage'] = '连接 SolidWorks'
        return _snapshot(state)

    m_done = _PART_DONE_RE.search(text)
    if m_done:
        label = m_done.group(1).strip()
        out_path = m_done.group(2).strip()
        elapsed_s = float(m_done.group(3))
        seen = state.setdefault('_seen_done_keys', set())
        done_key = f'{label}|{out_path}'
        if done_key not in seen:
            seen.add(done_key)
            state['completed_count'] = int(state.get('completed_count') or 0) + 1
        prof_match = _LABEL_PROFILE_RE.search(label)
        prof_val = int(prof_match.group(1)) if prof_match else state.get('current_profile')
        if isinstance(prof_val, int):
            done_profs = state.setdefault('completed_profiles', [])
            if prof_val not in done_profs:
                done_profs.append(prof_val)
        state['last_completed_label'] = label
        state['last_completed_path'] = out_path
        state['last_completed_elapsed_s'] = elapsed_s
        state['current_part_name'] = Path(out_path).name
        state['stage'] = '已导出'
        state['current_index'] = max(int(state.get('current_index') or 0), int(state.get('completed_count') or 0))
        return _snapshot(state)

    for needle, stage_label in _STAGE_RULES:
        if needle in text:
            if state.get('stage') != stage_label:
                state['stage'] = stage_label
                changed = True
            break

    return _snapshot(state) if changed else None


class LiveProgressTracker:
    """Stateful line-by-line progress tracker for a single CAD worker run."""

    def __init__(self, *, total_parts: int = 0) -> None:
        self._state = _new_state(total_parts=total_parts)
        self.last_event: dict[str, Any] | None = None

    def feed_line(self, line: str) -> dict[str, Any] | None:
        event = parse_cad_worker_line(line, self._state)
        if event is not None:
            self.last_event = event
        return event

    def snapshot(self) -> dict[str, Any]:
        return _snapshot(self._state)
