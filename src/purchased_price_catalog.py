# -*- coding: utf-8 -*-
"""本厂外购件历史采购价与供应商物料库（原子 JSON 存储，联动整机总报价自动带价，过期价格自动提示复核）。"""

from __future__ import annotations

from datetime import date, datetime
import json
import os
from pathlib import Path
import tempfile
import uuid
from typing import Any


def default_price_catalog_path() -> Path:
    base = os.environ.get('LOCALAPPDATA') or os.environ.get('APPDATA')
    root = Path(base) if base else Path.home()
    return root / 'SolidWorksAI' / 'purchased-price-catalog' / 'catalog.json'


def _read_catalog_entries(catalog_file: str | Path | None = None) -> tuple[Path, list[dict[str, Any]]]:
    p = Path(catalog_file).expanduser().resolve() if catalog_file is not None else default_price_catalog_path()
    if not p.is_file():
        return p, []
    try:
        data = json.loads(p.read_text(encoding='utf-8-sig'))
    except Exception:
        return p, []
    raw = data.get('entries') if isinstance(data, dict) else []
    if not isinstance(raw, list):
        return p, []
    return p, [dict(x) for x in raw if isinstance(x, dict)]


def _write_catalog_entries(path: Path, entries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = tempfile.NamedTemporaryFile('w', encoding='utf-8', dir=str(path.parent), prefix='prc-', suffix='.tmp', delete=False)
    try:
        json.dump({'schema_version': 1, 'entries': entries}, tmp, ensure_ascii=False, indent=2)
        tmp.flush()
        os.fsync(tmp.fileno())
    finally:
        tmp.close()
    os.replace(tmp.name, path)


def _compute_age_days(quoted_date: str | None) -> int | None:
    raw = str(quoted_date or '').strip()[:10]
    if not raw:
        return None
    try:
        qd = datetime.strptime(raw, '%Y-%m-%d').date()
        return max(0, (date.today() - qd).days)
    except ValueError:
        return None


def list_price_catalog(
    *,
    keyword: str = '',
    catalog_file: str | Path | None = None,
    expiry_days: int = 180,
) -> dict[str, Any]:
    """列出并筛选本厂外购件历史采购价库（含报价天数与是否超期标记）。"""
    path, entries = _read_catalog_entries(catalog_file)
    kw = str(keyword or '').strip().casefold()
    max_days = max(1, int(expiry_days))

    out_entries: list[dict[str, Any]] = []
    for raw in entries:
        age = _compute_age_days(raw.get('quoted_date'))
        stale = (age is not None and age > max_days)
        item = {
            'id': str(raw.get('id') or ''),
            'name': str(raw.get('name') or ''),
            'spec': str(raw.get('spec') or ''),
            'brand': str(raw.get('brand') or ''),
            'supplier': str(raw.get('supplier') or ''),
            'sku': str(raw.get('sku') or ''),
            'unit': str(raw.get('unit') or '件'),
            'unit_price_rmb': round(float(raw.get('unit_price_rmb', 0.0)), 2),
            'quoted_date': str(raw.get('quoted_date') or ''),
            'age_days': age,
            'is_stale': stale,
        }
        if not kw or kw in json.dumps(item, ensure_ascii=False).casefold():
            out_entries.append(item)

    return {
        'catalog_file': str(path),
        'expiry_days': max_days,
        'count': len(out_entries),
        'stale_count': sum(1 for x in out_entries if x['is_stale']),
        'entries': out_entries,
        'production_approved': False,
    }


def upsert_price_catalog_item(
    name: str,
    unit_price_rmb: float,
    *,
    spec: str = '',
    brand: str = '',
    supplier: str = '',
    sku: str = '',
    unit: str = '件',
    quoted_date: str | None = None,
    catalog_file: str | Path | None = None,
) -> dict[str, Any]:
    """新增或更新一条外购件单价记录（按物料名称+规格唯一更新）。"""
    clean_name = str(name or '').strip()
    if not clean_name:
        raise ValueError('外购件名称不能为空')
    price_val = float(unit_price_rmb)
    if price_val < 0:
        raise ValueError('外购件单价不能为负数')

    clean_spec = str(spec or '').strip()
    qdate = str(quoted_date or date.today().strftime('%Y-%m-%d')).strip()
    path, entries = _read_catalog_entries(catalog_file)

    matched_idx: int | None = None
    for idx, row in enumerate(entries):
        if str(row.get('name') or '').strip().casefold() == clean_name.casefold() and str(row.get('spec') or '').strip().casefold() == clean_spec.casefold():
            matched_idx = idx
            break

    entry = {
        'id': entries[matched_idx]['id'] if matched_idx is not None and entries[matched_idx].get('id') else f'prc_{uuid.uuid4().hex[:8]}',
        'name': clean_name,
        'spec': clean_spec,
        'brand': str(brand or (entries[matched_idx].get('brand', '') if matched_idx is not None else '')).strip(),
        'supplier': str(supplier or (entries[matched_idx].get('supplier', '') if matched_idx is not None else '')).strip(),
        'sku': str(sku or (entries[matched_idx].get('sku', '') if matched_idx is not None else '')).strip(),
        'unit': str(unit or '件').strip() or '件',
        'unit_price_rmb': round(price_val, 2),
        'quoted_date': qdate,
    }
    if matched_idx is not None:
        entries.pop(matched_idx)
    entries.insert(0, entry)
    _write_catalog_entries(path, entries)
    return {
        'saved': True,
        'action': 'updated' if matched_idx is not None else 'inserted',
        'catalog_file': str(path),
        'entry': entry,
        'production_approved': False,
    }


def delete_price_catalog_item(entry_id: str, *, catalog_file: str | Path | None = None) -> dict[str, Any]:
    """删除历史价库中的指定记录。"""
    eid = str(entry_id or '').strip()
    if not eid:
        raise ValueError('请提供要删除的 entry_id')
    path, entries = _read_catalog_entries(catalog_file)
    kept = [x for x in entries if str(x.get('id') or '') != eid]
    removed = len(entries) - len(kept)
    if removed > 0:
        _write_catalog_entries(path, kept)
    return {'removed_count': removed, 'entry_id': eid, 'catalog_file': str(path), 'production_approved': False}


def match_purchased_item_price(
    name: str,
    spec: str = '',
    *,
    catalog_file: str | Path | None = None,
    expiry_days: int = 180,
) -> dict[str, Any]:
    """从本厂历史价库中按「名称+规格精确匹配 → 型号/料号匹配 → 关键词包含」智能匹配历史单价。"""
    q_name = str(name or '').strip().casefold()
    q_spec = str(spec or '').strip().casefold()
    q_combo = f'{q_name} {q_spec}'.strip()
    res = list_price_catalog(catalog_file=catalog_file, expiry_days=expiry_days)
    entries = res['entries']

    best_score = 0.0
    best_entry: dict[str, Any] | None = None
    for row in entries:
        en = row['name'].strip().casefold()
        es = row['spec'].strip().casefold()
        ek = row['sku'].strip().casefold()
        score = 0.0
        if en and es and en == q_name and es == q_spec:
            score = 1.0
        elif (en and en == q_name and not es) or (es and es == q_spec) or (ek and ek in q_combo):
            score = 0.90
        elif en and es and en in q_combo and es in q_combo:
            score = 0.85
        elif en and (en == q_name or (len(en) >= 3 and en in q_combo)):
            score = 0.72 + min(0.10, len(en) * 0.005)
        elif es and len(es) >= 3 and es in q_combo:
            score = 0.70 + min(0.10, len(es) * 0.005)

        if score > best_score:
            best_score = score
            best_entry = row

    if best_entry is None:
        return {
            'matched': False,
            'entry': None,
            'unit_price_rmb': None,
            'is_stale': False,
            'age_days': None,
            'match_score': 0.0,
            'production_approved': False,
        }

    return {
        'matched': True,
        'entry': best_entry,
        'unit_price_rmb': best_entry['unit_price_rmb'],
        'is_stale': best_entry['is_stale'],
        'age_days': best_entry['age_days'],
        'match_score': round(best_score, 3),
        'production_approved': False,
    }
