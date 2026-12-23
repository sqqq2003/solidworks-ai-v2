# -*- coding: utf-8 -*-
"""通用批量任务持久化断点续跑清单（原子写入 + 内容 SHA256 校验，绝不替代工程放行）。"""

from __future__ import annotations

import copy
from datetime import datetime
import hashlib
import json
import os
from pathlib import Path
import tempfile
from typing import Any, Iterable

CHECKPOINT_FILENAME = 'job_checkpoint.json'
CANCEL_FLAG_FILENAME = '.cancel_requested'


def request_job_cancel(directory: str | Path, *, reason: str = 'operator_requested') -> Path:
    """Write an atomic cooperative cancellation marker file without killing COM/SW processes."""
    root = Path(directory).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    flag_path = root / CANCEL_FLAG_FILENAME
    payload = {
        'schema_version': 1,
        'requested_at': datetime.now().isoformat(timespec='seconds'),
        'reason': str(reason or 'operator_requested'),
    }
    tmp_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode='w',
            encoding='utf-8',
            dir=root,
            prefix='.cancel_',
            suffix='.tmp',
            delete=False,
        ) as stream:
            tmp_path = Path(stream.name)
            json.dump(payload, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(tmp_path, flag_path)
        return flag_path
    finally:
        if tmp_path is not None and tmp_path.exists():
            try:
                tmp_path.unlink()
            except OSError:
                pass


def is_cancel_requested(directory: str | Path | None, *, check_parent: bool = True) -> bool:
    """Return True if cooperative cancellation has been requested for this job or its parent folder."""
    if not directory:
        return False
    try:
        root = Path(directory).expanduser().resolve()
    except OSError:
        return False
    if (root / CANCEL_FLAG_FILENAME).is_file():
        return True
    if check_parent and root.parent != root and (root.parent / CANCEL_FLAG_FILENAME).is_file():
        return True
    return False


def clear_job_cancel(directory: str | Path | None) -> None:
    """Remove stale cooperative cancellation marker if present."""
    if not directory:
        return
    try:
        flag_path = Path(directory).expanduser().resolve() / CANCEL_FLAG_FILENAME
        if flag_path.is_file():
            flag_path.unlink()
    except OSError:
        pass


def _sha256_file(path: Path) -> str:
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def _safe_relpath(base: Path, target: Path) -> str:
    resolved_base = base.resolve()
    resolved_target = target.resolve()
    return resolved_target.relative_to(resolved_base).as_posix()


class JobCheckpoint:
    """Persistent atomic checkpoint for long-running assembly and full-delivery jobs."""

    def __init__(
        self,
        directory: str | Path,
        *,
        kind: str,
        job_fingerprint: str = '',
        items: dict[str, dict[str, Any]] | None = None,
        stages: dict[str, dict[str, Any]] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        self.directory = Path(directory).expanduser().resolve()
        self.kind = str(kind)
        self.job_fingerprint = str(job_fingerprint or '')
        self.items: dict[str, dict[str, Any]] = dict(items or {})
        self.stages: dict[str, dict[str, Any]] = dict(stages or {})
        self.metadata: dict[str, Any] = dict(metadata or {})
        self.production_approved: bool = False

    @property
    def path(self) -> Path:
        return self.directory / CHECKPOINT_FILENAME

    def to_dict(self) -> dict[str, Any]:
        return {
            'schema_version': 1,
            'artifact_type': 'job_checkpoint',
            'kind': self.kind,
            'job_fingerprint': self.job_fingerprint,
            'production_approved': False,
            'updated_at': datetime.now().isoformat(timespec='seconds'),
            'metadata': self.metadata,
            'stages': self.stages,
            'items': self.items,
        }

    def save(self) -> Path:
        self.directory.mkdir(parents=True, exist_ok=True)
        payload = self.to_dict()
        payload['production_approved'] = False
        tmp_path: Path | None = None
        try:
            with tempfile.NamedTemporaryFile(
                mode='w',
                encoding='utf-8',
                dir=self.directory,
                prefix='.job_ckpt_',
                suffix='.tmp',
                delete=False,
            ) as stream:
                tmp_path = Path(stream.name)
                json.dump(payload, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(tmp_path, self.path)
            return self.path
        finally:
            if tmp_path is not None and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @classmethod
    def load(
        cls,
        directory: str | Path,
        *,
        expected_kind: str | None = None,
        expected_fingerprint: str | None = None,
    ) -> 'JobCheckpoint':
        root = Path(directory).expanduser().resolve()
        ckpt_path = root / CHECKPOINT_FILENAME
        if not ckpt_path.is_file():
            raise FileNotFoundError(f'未找到断点续跑文件：{ckpt_path}')
        raw = json.loads(ckpt_path.read_text(encoding='utf-8-sig'))
        if not isinstance(raw, dict) or raw.get('schema_version') != 1:
            raise ValueError(f'断点文件格式不受支持：{ckpt_path}')
        kind = str(raw.get('kind') or '')
        if expected_kind is not None and kind != expected_kind:
            raise ValueError(f'断点任务类型不匹配：期望 {expected_kind}，实际 {kind}')
        fp = str(raw.get('job_fingerprint') or '')
        if expected_fingerprint is not None and fp != expected_fingerprint:
            raise ValueError('断点输入/工艺指纹已变化，拒绝复用旧断点（请全新导出）')
        return cls(
            root,
            kind=kind,
            job_fingerprint=fp,
            items=raw.get('items') if isinstance(raw.get('items'), dict) else {},
            stages=raw.get('stages') if isinstance(raw.get('stages'), dict) else {},
            metadata=raw.get('metadata') if isinstance(raw.get('metadata'), dict) else {},
        )

    def _verify_output_files(self, entries: Any) -> bool:
        if not isinstance(entries, list):
            return False
        for entry in entries:
            if not isinstance(entry, dict):
                return False
            rel = str(entry.get('relpath') or '').strip()
            expected_sha = str(entry.get('sha256') or '').strip()
            if not rel or not expected_sha:
                return False
            candidate = (self.directory / rel).resolve()
            try:
                candidate.relative_to(self.directory)
            except ValueError:
                return False
            if candidate.is_symlink() or not candidate.is_file() or candidate.stat().st_size <= 0:
                return False
            try:
                if _sha256_file(candidate) != expected_sha:
                    return False
            except OSError:
                return False
        return True

    def can_skip_item(self, key: str, *, source_sha256: str = '') -> dict[str, Any] | None:
        item = self.items.get(str(key))
        if not isinstance(item, dict):
            return None
        status = str(item.get('status') or '')
        if status not in {'done', 'skipped'}:
            return None
        if source_sha256 and str(item.get('source_sha256') or '') != str(source_sha256):
            return None
        out_files = item.get('output_files') or []
        if status == 'done' and out_files and not self._verify_output_files(out_files):
            return None
        if status == 'done' and not out_files:
            return None
        payload = item.get('payload')
        return copy.deepcopy(payload) if isinstance(payload, dict) else copy.deepcopy(item)

    def record_item(
        self,
        key: str,
        *,
        status: str,
        source_sha256: str = '',
        output_files: Iterable[str | Path | dict[str, str]] = (),
        payload: dict[str, Any] | None = None,
        error: str = '',
    ) -> dict[str, Any]:
        k = str(key)
        prev = self.items.get(k) if isinstance(self.items.get(k), dict) else {}
        attempts = int(prev.get('attempts') or 0) + 1
        norm_outputs: list[dict[str, str]] = []
        for entry in output_files or ():
            if isinstance(entry, dict):
                rel = str(entry.get('relpath') or '').strip()
                sha = str(entry.get('sha256') or '').strip()
                if rel and sha:
                    norm_outputs.append({'relpath': rel, 'sha256': sha})
            else:
                p = Path(entry)
                if not p.is_absolute():
                    p = (self.directory / p).resolve()
                else:
                    p = p.resolve()
                if p.is_file() and p.stat().st_size > 0:
                    norm_outputs.append({'relpath': _safe_relpath(self.directory, p), 'sha256': _sha256_file(p)})

        record: dict[str, Any] = {
            'status': str(status),
            'source_sha256': str(source_sha256 or ''),
            'attempts': attempts,
            'output_files': norm_outputs,
            'payload': copy.deepcopy(payload) if isinstance(payload, dict) else None,
            'error': str(error or ''),
            'updated_at': datetime.now().isoformat(timespec='seconds'),
        }
        self.items[k] = record
        self.save()
        return record

    def can_skip_stage(self, stage_name: str) -> Path | None:
        st = self.stages.get(str(stage_name))
        if not isinstance(st, dict) or st.get('status') != 'done':
            return None
        rel = str(st.get('manifest_relpath') or '').strip()
        expected_sha = str(st.get('manifest_sha256') or '').strip()
        if not rel or not expected_sha:
            return None
        cand = (self.directory / rel).resolve()
        try:
            cand.relative_to(self.directory)
        except ValueError:
            return None
        if cand.is_symlink() or not cand.is_file() or cand.stat().st_size <= 0:
            return None
        try:
            if _sha256_file(cand) != expected_sha:
                return None
        except OSError:
            return None
        return cand

    def record_stage(
        self,
        stage_name: str,
        *,
        status: str,
        output_manifest: str | Path | None = None,
        detail: str = '',
    ) -> dict[str, Any]:
        rel = ''
        sha = ''
        if output_manifest is not None:
            p = Path(output_manifest)
            p = (self.directory / p).resolve() if not p.is_absolute() else p.resolve()
            if p.is_file() and p.stat().st_size > 0:
                rel = _safe_relpath(self.directory, p)
                sha = _sha256_file(p)
        entry = {
            'status': str(status),
            'detail': str(detail or ''),
            'manifest_relpath': rel,
            'manifest_sha256': sha,
            'updated_at': datetime.now().isoformat(timespec='seconds'),
        }
        self.stages[str(stage_name)] = entry
        self.save()
        return entry

    def failed_keys(self) -> list[str]:
        return [k for k, v in self.items.items() if isinstance(v, dict) and v.get('status') == 'failed']

    def summary(self) -> dict[str, int]:
        counts = {'total': 0, 'done': 0, 'skipped': 0, 'failed': 0, 'pending': 0}
        for v in self.items.values():
            if not isinstance(v, dict):
                continue
            counts['total'] += 1
            st = str(v.get('status') or 'pending')
            if st in counts:
                counts[st] += 1
            else:
                counts['pending'] += 1
        return counts
