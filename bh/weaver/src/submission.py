from __future__ import annotations

import os
import re
import threading
from typing import Any

from .core import *

SCHEMA = 'bh/weaver-submission/v1'
LEDGER_SCHEMA = 'bh/weaver-submission-ledger/v1'
PENDING_SCHEMA = 'bh/weaver-pending/v1'
ALLOWED_ENTRIES = {'cli', 'windows-cli', 'tui', 'actor', 'rerun', 'resident-api', 'auto'}
_CALLER = re.compile(r'(?:Arthur|UNDECLARED|[A-Za-z][A-Za-z0-9-]{0,70})\Z')
_SHA256 = re.compile(r'[a-f0-9]{64}\Z')


def _caller(value: Any) -> str:
    value = str(value or '').strip()
    if not _CALLER.fullmatch(value):
        raise Boundary('SUBMISSION_CALLER_IDENTITY')
    return value


def _entry(value: Any) -> str:
    value = str(value or '').strip().lower()
    if value not in ALLOWED_ENTRIES:
        raise Boundary('SUBMISSION_ENTRY_IDENTITY')
    return value


def request(*, entry: str | None = None, caller: str | None = None,
            tty: bool | None = None, caller_source: str | None = None,
            environ: dict[str, str] | None = None) -> dict[str, Any]:
    """Build attribution input. This does not grant launch authority.

    Caller follows the accepted PO report contract: explicit --caller, then
    BH_CALLER, then Arthur for an interactive terminal, otherwise UNDECLARED.
    The resident assigns submitted_at, seq, origin, and rerun_of.
    """
    env = os.environ if environ is None else environ
    interactive = bool(tty)
    if caller is not None:
        resolved = _caller(caller)
        source = caller_source or 'CLI_FLAG'
    elif env.get('BH_CALLER'):
        resolved = _caller(env['BH_CALLER'])
        source = 'ENV_BH_CALLER'
    elif interactive:
        resolved = 'Arthur'
        source = 'TTY_DEFAULT'
    else:
        resolved = 'UNDECLARED'
        source = 'NONINTERACTIVE_DEFAULT'
    resolved_entry = _entry(entry or env.get('BH_WEAVER_SUBMISSION_ENTRY') or 'cli')
    return {
        'caller': resolved,
        'caller_source': source,
        'entry': resolved_entry,
        'tty': interactive,
        'attribution_only': True,
    }


def _root(state: Any, origin_sha256: str) -> P:
    if not _SHA256.fullmatch(str(origin_sha256 or '')):
        raise Boundary('SUBMISSION_ORIGIN_IDENTITY')
    return P(state) / 'submissions' / origin_sha256


def read_ledger(state: Any, origin_sha256: str) -> dict[str, Any]:
    root = _root(state, origin_sha256)
    value = obj(root / 'ledger.json', {}) or {}
    items = value.get('items') if isinstance(value, dict) else None
    return {
        'schema': LEDGER_SCHEMA,
        'origin_sha256': origin_sha256,
        'items': [x for x in (items or []) if isinstance(x, dict)],
    }


def record(state: Any, origin_sha256: str, run_id: str,
           supplied: dict[str, Any] | None = None) -> dict[str, Any]:
    """Append one durable, serialized submission receipt for this origin."""
    identifier(run_id)
    supplied = supplied if isinstance(supplied, dict) else {}
    normalized = request(
        entry=supplied.get('entry') or 'resident-api',
        caller=supplied.get('caller'),
        tty=bool(supplied.get('tty')),
        caller_source=supplied.get('caller_source') or 'SERVER_NORMALIZED',
        environ={},
    )
    root = _root(state, origin_sha256)
    root.mkdir(parents=True, exist_ok=True)
    lock_path = root.parent / (origin_sha256 + '.lock')
    with lease(lock_path):
        ledger = read_ledger(state, origin_sha256)
        prior = ledger['items'][-1] if ledger['items'] else None
        seq = int(prior.get('seq', 0)) + 1 if prior else 1
        receipt = {
            'schema': SCHEMA,
            'id': f'submission-{origin_sha256[:16]}-{seq:06d}',
            'caller': normalized['caller'],
            'caller_source': normalized['caller_source'],
            'entry': normalized['entry'],
            'submitted_at': now(),
            'origin_sha256': origin_sha256,
            'run_id': run_id,
            'seq': seq,
            # A resend of the same origin is a dedupe onto the existing run; only an explicit
            # rerun transaction is a rerun (it replaces the attempt of that run id).
            'deduped_to': prior.get('run_id') if prior and prior.get('run_id') == run_id and normalized['entry'] != 'rerun' else None,
            'rerun_of': (prior.get('run_id') if prior else run_id) if normalized['entry'] == 'rerun' else None,
            'tty': normalized['tty'],
            'attribution_only': True,
            'authority_effect': 'NONE',
        }
        if supplied.get('operation') == 'go':
            receipt['operation'] = 'go'
        ledger['items'].append(receipt)
        ledger['latest'] = receipt
        ledger['count'] = len(ledger['items'])
        ledger['updated_at'] = receipt['submitted_at']
        save(root / f'{seq:06d}.json', receipt)
        save(root / 'ledger.json', ledger)
        return receipt


def latest(state: Any, origin_sha256: str | None) -> dict[str, Any] | None:
    if not origin_sha256 or not _SHA256.fullmatch(str(origin_sha256)):
        return None
    ledger = read_ledger(state, origin_sha256)
    return ledger['items'][-1] if ledger['items'] else None


def enrich_run(state: Any, row: dict[str, Any]) -> dict[str, Any]:
    value = dict(row or {})
    origin = value.get('origin_sha256')
    if not origin:
        return value
    ledger = read_ledger(state, origin)
    if ledger['items']:
        value['submission'] = ledger['items'][-1]
        value['submission_history_count'] = len(ledger['items'])
        value['submission_history'] = [x['id'] for x in ledger['items'][-32:]]
    return value


def inject_context(context: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    value = dict(context)
    submission = row.get('submission')
    if isinstance(submission, dict):
        value['submission'] = safe(submission)
        value['submission_history_count'] = int(row.get('submission_history_count') or submission.get('seq') or 1)
    return value


def public_run(row: dict[str, Any]) -> dict[str, Any]:
    """Return a bounded, observation-only run projection for CLI status."""
    artifact = row.get('return_artifact') if isinstance(row.get('return_artifact'), dict) else {}
    progress = row.get('progress') if isinstance(row.get('progress'), dict) else {}
    return {
        'schema': 'bh/weaver-run-status/v1',
        'run_id': row.get('id') or row.get('run_id'),
        'effect_id': row.get('effect_id'),
        'state': row.get('state'),
        'phase': row.get('phase'),
        'gate': row.get('gate'),
        'origin_sha256': row.get('origin_sha256'),
        'submission': row.get('submission'),
        'submission_history_count': row.get('submission_history_count', 0),
        'effect_started': bool(row.get('effect_started') or row.get('started_at')),
        'execution_outcome': row.get('execution_outcome'),
        'liveness': row.get('liveness'),
        'progress': {
            k: progress.get(k) for k in (
                'fraction', 'coverage', 'a_percent', 'accepted_nodes',
                'total_declared_nodes', 'activated_nodes', 'disposed_nodes', 'live'
            ) if k in progress
        },
        'return': {
            k: artifact.get(k) for k in ('state', 'sha256', 'coverage', 'surface') if k in artifact
        },
    }


def _effect_summary(meta: dict[str, Any]) -> dict[str, Any]:
    package_meta = meta.get('package') if isinstance(meta.get('package'), dict) else {}
    loom = meta.get('loom') if isinstance(meta.get('loom'), dict) else {}
    nodes = loom.get('nodes') if isinstance(loom.get('nodes'), list) else []
    return {
        'writer': package_meta.get('writer') or package_meta.get('owner'),
        'effect_id': package_meta.get('effect_id'),
        'declared_nodes': len(nodes),
    }


_LEDGER_LOCK = threading.Lock()
_LEDGER_CACHE: dict[Any, tuple[Any, Any]] = {}


def _ledger_rows(jobs: Any) -> list[dict[str, Any]]:
    """Every run.json, re-parsed only when its stat identity changed.

    Read-only callers only: the rows are shared between calls. Re-parsing all
    ~1000 ledgers made each pending request cost ~0.5s of CPU (2.5.150).
    """
    state = getattr(jobs, 'state', None)
    if state is None:  # a Jobs-like reader without a ledger directory
        return jobs.raw_rows()
    root = state / 'runs'
    with _LEDGER_LOCK:
        fresh = {}
        rows = []
        for path in sorted(root.glob('*/run.json')):
            try:
                st = path.stat()
            except OSError:
                continue
            key = (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
            hit = _LEDGER_CACHE.get(key[0])
            if hit and hit[0] == key:
                value = hit[1]
            else:
                try:
                    value = obj(path)
                except Boundary:
                    value = None
            fresh[key[0]] = (key, value)
            if isinstance(value, dict):
                rows.append(value)
        _LEDGER_CACHE.clear()
        _LEDGER_CACHE.update(fresh)
        return rows


def pending(folder: Any, jobs: Any, limit: int = 128) -> dict[str, Any]:
    """List exact Loom&Weave origins without a started effect.

    Filesystem is authoritative. Existing queued/reserved rows remain visible
    with disposition QUEUED_NOT_STARTED instead of being silently duplicated.
    """
    limit = max(1, min(int(limit), 128))
    runs = {}
    for row in _ledger_rows(jobs):
        origin = row.get('origin_sha256')
        if isinstance(origin, str):
            runs[origin] = row
    items = []
    scanned = 0
    for raw in folder.scan('loom-weave'):
        if raw.get('kind') != 'package' or raw.get('name', '').startswith('ret-'):
            continue
        scanned += 1
        ident = folder.identity(raw['name'], 'loom-weave')
        existing = runs.get(ident['sha256'])
        effect_started = bool(existing and (
            existing.get('effect_started') or existing.get('started_at') or
            existing.get('execution_outcome') or existing.get('return_artifact')
        ))
        if effect_started:
            continue
        summary = {'writer': raw.get('goose_key'), 'effect_id': None, 'declared_nodes': None}
        try:
            meta = package(folder.location(raw['name'], 'loom-weave'))
            summary = _effect_summary(meta)
        except Exception:
            pass
        items.append({
            'name': raw['name'],
            'sha256': ident['sha256'],
            'bytes': ident.get('bytes'),
            'writer': summary.get('writer'),
            'expected_effect': {
                'effect_id': summary.get('effect_id'),
                'declared_nodes': summary.get('declared_nodes'),
            },
            'run_id': existing.get('id') if existing else None,
            'run_state': existing.get('state') if existing else None,
            'disposition': 'QUEUED_NOT_STARTED' if existing else 'NOT_SUBMITTED',
        })
        if len(items) >= limit:
            break
    return {
        'schema': PENDING_SCHEMA,
        'state': 'PASS',
        'source': 'FRESH_FILESYSTEM_SCAN_PLUS_RESIDENT_RUN_ROWS',
        'surface': 'loom-weave',
        'items': items,
        'count': len(items),
        'scanned_packages': scanned,
        'limit': limit,
        'truncated': len(items) >= limit,
        'observed_at': now(),
    }
