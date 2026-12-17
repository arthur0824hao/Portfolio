"""Read-only inventory. Dispatch, artifact verification and adoption keep separate receipts."""
import hashlib
import json
import re
import stat
import time
import zipfile
import zlib

import worktime

LABELS = {'letter': 'Thread', 'returns': 'Weaver 根目錄回件', 'notice': '根目錄機器通知', 'stored': 'machine/ 留存', 'action': '需處理的機器回件與警告', 'doctor': '待 Doctor 接管', 'review': '待核對'}


def inbox_metadata(letters, errors):
    """Summarize the current letter set. File modification times can precede local sync."""
    from datetime import datetime, timedelta, timezone
    meta = dict(scope='local-root-letters', state='UNKNOWN', count=None, latest_file_at=None)
    if errors:
        return meta
    meta['count'] = len(letters)
    if not letters:
        return dict(meta, state='EMPTY')
    try:
        seconds = [(row['mtime_ns'] // 1_000_000_000 if 'mtime_ns' in row
                    else int(row['mtime'])) for row in letters]
        newest = max(seconds)
        stamp = datetime.fromtimestamp(newest, timezone(timedelta(hours=8)))
    except (TypeError, ValueError, KeyError, OverflowError, OSError):
        return meta
    return dict(meta, state='READY', latest_file_at=stamp.isoformat(timespec='seconds'),
                latest_count=seconds.count(newest))


def inbox_line(meta):
    if meta.get('state') == 'EMPTY':
        return '本機根目錄目前沒有已辨識的原信。'
    if meta.get('state') != 'READY':
        return '本機原信的最新檔案時間待核。'
    count = meta['latest_count']
    tie = f'，同秒 {count} 封' if count > 1 else ''
    if meta.get('latest_observed_since'):
        return (f"現存原信中，最近一批自 {meta['latest_observed_since']} 起在各輪本機快照可見"
                f"（{meta['observed_count']} 封，首次取樣含存量）。實際到達時間未核。")
    return f"本機原信最新修改於 {meta['latest_file_at']}{tie}。送達時間另查回條。"


def _legacy_doctor(path, kind, seat):
    required = {'THREAD.json', 'THREAD.md', 'DOCTOR-POINTER.json', 'DOCTOR.zip', 'MANIFEST.json'}
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        if len(names) != len(required) or set(names) != required:
            return False
        if any(archive.getinfo(n).file_size > 128 * 1024 for n in ('THREAD.json', 'MANIFEST.json', 'DOCTOR-POINTER.json')):
            return False
        meta = json.loads(archive.read('THREAD.json'))
        if (meta.get('schema'), meta.get('emitter'), meta.get('shortpurpose'), meta.get('target')) != (
                'bh/thread/v1', 'Weaver', 'doctor', {'category': kind, 'id': seat}):
            return False
        manifest = json.loads(archive.read('MANIFEST.json'))
        hashes = manifest.get('files', {})
        if manifest.get('schema') != 'bh/thread-content/v1' or set(hashes) != required - {'MANIFEST.json'}:
            raise ValueError('DOCTOR_MANIFEST')
        pointer = json.loads(archive.read('DOCTOR-POINTER.json'))
        event = f"{pointer['window_id']}:{pointer['revision']}"
        if (not pointer['window_id'] or meta.get('event_id') != event or meta.get('revision') != pointer['revision']
                or pointer.get('sha256') != hashes.get('DOCTOR.zip')):
            raise ValueError('DOCTOR_EVENT_OR_POINTER')
        for name, expected in hashes.items():
            actual = hashlib.sha256()
            with archive.open(name) as stream:
                for block in iter(lambda: stream.read(65536), b''):
                    actual.update(block)
            if actual.hexdigest() != expected:
                raise ValueError('DOCTOR_MEMBER_DIGEST')
        return True


MACHINE = frozenset({'returns', 'notice'})
INPUT_ERRORS = (OSError, ValueError, RuntimeError, KeyError, IndexError, TypeError, AttributeError,
                EOFError, zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, NotImplementedError)


_LARK_LEGACY = {
    "ret-Lark-Blender-v034r-Repair-r119.zip": ("bd5ca4df176eb8ef145b32b4713fb837225b4877dd34ca1da4723b970f8b4a47", "b63ae983514f07dc9058b28cb082c9e1c43da250742a7d22652d8cba1613b3dd"),
    "ret-Lark-Blender-v034r-Continuation-r120.zip": ("b2f343fe7e61f183997f5a41005581f5d12173c6866b8e73af3a52fb5723572c", "a06b401b889ff9aa58f896b41080030febf4826221666c2ed732adb5a436c9a0"),
    "ret-Lark-Blender-v034r-Continuation-r121.zip": ("3ab5dd941d25c4c0764dcd900203cd445e594cb79f714d8c55bf93727e1f7bfa", "ec2d517d2d93d525f728a20ebd479b1321e8fdd6a7215fd09299859a76a4618a"),
    "ret-Lark-Blender-v034r-Continuation-r122.zip": ("93c11f83b807253bfc85d59bfa96554368e0f90073d21ab0bb44a2e39c18e173", "c950aef043bd3d51a79b09111d473ad44c0a8483b2d84b45783aa2579cb6dcca"),
}


def _lark_return(path):
    seal, origin = _LARK_LEGACY[path.name]
    if path.stat().st_size > 150000 or hashlib.sha256(path.read_bytes()).hexdigest() != seal:
        raise ValueError('LARK_RETURN_DIGEST')
    prefix = path.name[4:-4] + '/'
    with zipfile.ZipFile(path) as archive:
        manifest = json.loads(archive.read(prefix + 'RETURN-MANIFEST.json'))
        context = json.loads(archive.read(prefix + 'RETURN-CONTEXT.json'))
        weave = json.loads(archive.read(prefix + 'WEAVE.json'))
        expected = manifest['files']
        if (manifest.get('schema') != 'bh/weave-return/v4' or manifest.get('producer') != 'Weaver'
                or manifest.get('return') != path.name or manifest.get('origin') != path.name[4:]
                or manifest.get('origin_sha256') != origin or context.get('origin_sha256') != origin
                or context.get('schema') != 'bh/return-context/v1' or context.get('run_id') != 'run-' + origin
                or context.get('owner_goose') != 'Lark' or context.get('ownership_return_to') != 'Lark'
                or weave.get('schema') != 'bh/weave/v5' or weave.get('origin_package') != path.name[4:]
                or weave.get('return_package') != path.name or weave.get('owner_goose') != 'Lark'
                or weave.get('target_goose') != 'Lark'
                or set(archive.namelist()) != {prefix + n for n in (*expected, 'RETURN-MANIFEST.json')}):
            raise ValueError('LARK_RETURN_BINDINGS')
        for member, sha in expected.items():
            if hashlib.sha256(archive.read(prefix + member)).hexdigest() != sha:
                raise ValueError('LARK_RETURN_MEMBER_DIGEST')


from thread_classify import is_machine_notice, is_pass_return


def _check_sender(meta, path, target, root, hashes, roster_cache):
    """Verify consistency of envelope, roster and body. Not a digital signature."""
    actor = meta.get('sender')
    if (not isinstance(actor, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', actor)
            or meta.get('writer') != actor or meta.get('filename') != path.name
            or path.name != f"{target}-{actor}-{meta.get('reason')}-{meta['message_id'][:12]}.zip"):
        raise ValueError('THREAD_SENDER_MISMATCH')
    legacy_receipt = (meta.get('producer') is None and meta.get('transport') == 'ARTHUR_HUMAN_BUS'
                      and meta.get('reply_route') is None and meta.get('reply_target') is None
                      and meta.get('effect_id') and meta.get('origin') == meta.get('origin_sha256')
                      and re.fullmatch('[a-f0-9]{64}', str(meta.get('origin'))))
    if not legacy_receipt and meta.get('reply_target') != actor:
        raise ValueError('THREAD_REPLY_TARGET_MISMATCH')
    if 'registry' not in roster_cache:
        roster_cache['registry'] = json.loads((worktime.WORK / 'Obsidian/BH/Harness/current/REGISTRY/CURRENT-SEATS.json').read_text(encoding='utf-8'))
    registry = roster_cache['registry']
    kinds = []
    for kind in ('Goose','Heron','Agent','Finch','Wren'):
        if not legacy_receipt and meta.get('reply_route') != f'Thread/{kind}/{actor}/':
            continue
        mailbox = root / kind / actor
        alias = (registry.get('aliases') or {}).get(f'{actor}-{kind}')
        # Historical aliases are evidence of a prior writer, never authority to activate it.
        roster = registry.get(kind) or []
        if (actor in roster or (alias and alias in roster) or actor in (registry.get('retired_seats') or {})):
            if mailbox.resolve() == mailbox and mailbox.is_dir():
                kinds.append(kind)
    if len(kinds) != 1:
        raise ValueError('THREAD_SENDER_OR_REPLY_ROUTE_MISMATCH')
    source = meta.get('origin')
    if meta.get('producer') == 'bh-thread-notice':
        source = meta.get('origin_sha256')
        contents = dict(schema='bh/thread-notice-origin/v1', request_id=meta.get('request_id'),
                        notice_kind=meta.get('type'), files={k:v for k,v in hashes.items() if k!='THREAD.json'})
        if meta.get('original_recipient') is not None:
            contents['original_recipient'] = meta['original_recipient']
        if (source != _identity_hash(contents) or not meta.get('request_id') or not meta.get('type')
                or meta.get('sender_provenance') != f'CLI_ASSERTED_{kinds[0].upper()}_SEAT'
                or meta.get('intent') != meta.get('reason')):
            raise ValueError('THREAD_ORIGIN_OR_SENDER_MISMATCH')
    elif meta.get('producer') is not None or meta.get('sender_provenance') is not None:
        raise ValueError('THREAD_PRODUCER_MISMATCH')
    basis = dict(origin=source, intent=meta.get('intent'), target=target,
                 target_kind=meta['target_kind'], sender=actor)
    if not isinstance(source,str) or not source or not meta.get('intent') or meta['message_id'] != _identity_hash(basis):
        raise ValueError('THREAD_IDENTITY_MISMATCH')


def _identity_hash(value):
    return hashlib.sha256((json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)+'\n').encode()).hexdigest()


def classify(path, kind, seat, *, selection=None, roster_cache=None):
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError('INBOX_NONREGULAR')
    if path.suffix != '.zip':
        raise ValueError('OTHER_READER')
    if kind == 'Agent' and seat == 'Lark' and path.name in _LARK_LEGACY:
        _lark_return(path)
        return 'returns' if is_pass_return(path) else 'action'
    if path.name.startswith('ret-'):
        carrier, _, _, _ = worktime._return_motor().classify_zip(path, seat)
        if carrier != 'weaver-return':
            raise ValueError('EXPECTED_WEAVER_RETURN')
        return 'returns' if is_pass_return(path) else 'action'
    if not path.name.startswith(seat + '-'):
        # PO-Heron r1692（Portal-Heron 24bd253e191c 回報）：停用席的信改投接手席（GLOBAL R131L197，thread-stall.json disable 的 successor／delegate），
        # 檔名與 target 仍是原收件席；照原收件席驗 carrier，驗過就算本席的信，不再 THREAD_TARGET_NAME。
        _orig = _handover_origin(path.name, seat, worktime.WORK if selection is not None else None)
        if not _orig:
            raise ValueError('THREAD_TARGET_NAME')
        seat, kind = _orig
        if selection is not None:
            selection['transferred_from'] = seat
    if '-doctor-' in path.name and _legacy_doctor(path, kind, seat):
        return 'doctor'
    checked_hashes = {} if selection is not None else None
    motor = worktime._thread_motor()
    if selection is not None:
        meta, checksum, _ = motor.validate_zip(path, kind, seat, member_hashes=checked_hashes)
    else:
        meta, checksum, _ = motor.validate_zip(path, kind, seat)
    if (meta.get('schema') != 'bh/thread-llm/v2' or meta.get('target_kind') != kind
            or not re.fullmatch('[a-fA-F0-9]{64}', meta['message_id'])):
        raise ValueError('LEGACY_OR_INVALID_THREAD')
    if selection is not None:
        _check_sender(meta, path, seat, worktime.WORK / '.bh/Thread', checked_hashes, {} if roster_cache is None else roster_cache)
        selection.update(message_id=meta['message_id'], sha256=checksum, sender=meta['sender'])
    if is_machine_notice(path, meta):
        return 'notice'
    reason = str(meta.get('reason') or '')
    if reason in {'package-result', 'bh-engine-notice', 'wag-root-overdue', 'wag-read-overdue', 'node-x-ep-worker-down'} or reason.startswith(('return-failed-', 'return-partial-')):
        return 'action'
    return 'letter'


def _machine_names(folder):
    if folder.is_symlink():
        raise ValueError('MACHINE_SYMLINK')
    return sorted(folder.iterdir()) if folder.exists() else []


def scan(root, kind, seat, *, include_machine=True):
    groups = {key: [] for key in LABELS}
    errors = []
    try:
        if root.is_symlink():
            raise ValueError('INBOX_SYMLINK')
        paths = sorted(root.iterdir())
    except (OSError, ValueError) as exc:
        return groups, [str(exc)]
    roster_cache = {}
    scoped = (kind == 'Goose' and seat in ('PO-Goose','Portal-Goose','Study-Goose')
              and root == worktime.WORK / '.bh/Thread/Goose' / seat)
    for path in paths:
        if path.name.startswith('.') or path.name in worktime.KEEP:
            continue
        mtime = None
        reason = ''
        details = {}
        try:
            entry = path.lstat()
            mtime = entry.st_mtime
            if stat.S_ISDIR(entry.st_mode):
                continue
            if scoped:
                before = worktime._file_seal(path)
                group = classify(path, kind, seat, selection=details, roster_cache=roster_cache)
                if worktime._file_seal(path) != before:
                    raise ValueError('INBOX_CHANGED')
                details = {k:v for k,v in details.items() if k in ('transferred_from', 'sha256')}
                details.update(size=before[2], mtime_ns=before[3])
            else:
                group = classify(path, kind, seat)
        except INPUT_ERRORS as exc:
            details = {}
            reason, group = str(exc), 'review'
        groups[group].append({'name': path.name, 'location': 'root', 'mtime': mtime, 'reason': reason, **details})
    if include_machine:
        try:
            for path in _machine_names(root / 'machine'):
                if path.name.startswith('.'):
                    continue
                # This column is physical custody, and includes both sealed returns and notices.
                if path.suffix == '.zip':
                    groups['stored'].append({'name': path.name, 'location': 'machine', 'mtime': None, 'reason': ''})
        except (OSError, ValueError) as exc:
            errors.append('machine/:' + str(exc))
    return groups, errors


def _move_noreplace(path, destination, seal):
    import ctypes
    import errno
    import os

    def finish_link():
        # link(2) updates ctime. Device, inode, size and mtime bind both names to the checked file.
        if worktime._file_seal(path)[:4] != seal[:4] or worktime._file_seal(destination)[:4] != seal[:4]:
            raise FileExistsError(errno.EEXIST, 'Destination or source changed', str(destination))
        path.unlink()

    rename = getattr(ctypes.CDLL(None, use_errno=True), 'renameat2', None)
    if rename is not None:
        if rename(-100, os.fsencode(path), -100, os.fsencode(destination), 1) == 0:
            return
        error = ctypes.get_errno()
        if error == errno.EEXIST:
            finish_link()
            return
        if error not in {errno.EINVAL, errno.ENOSYS, errno.EOPNOTSUPP}:
            raise OSError(error, os.strerror(error), str(path))
    # NFS supports an exclusive hard link even where RENAME_NOREPLACE is unsupported.
    try:
        os.link(path, destination, follow_symlinks=False)
    except FileExistsError:
        pass
    finish_link()


def route_root(root, kind, seat):
    """Move only verified envelopes. Never overwrite a same-name arrival."""
    import os
    from datetime import datetime, timezone
    records = []
    groups, errors = scan(root, kind, seat, include_machine=False)
    if errors:
        raise OSError(str(errors))
    for group in sorted(MACHINE):
        for row in groups[group]:
            path = root / row['name']
            folder = root / 'machine'
            if folder.is_symlink():
                raise ValueError('MACHINE_SYMLINK')
            folder.mkdir(exist_ok=True)
            dest = folder / path.name
            # Check identity on the exact bytes to be moved; simultaneous consumers may win.
            try:
                seal = worktime._file_seal(path)
                scoped = (kind == 'Goose' and seat in ('PO-Goose','Portal-Goose','Study-Goose')
                          and root == worktime.WORK / '.bh/Thread/Goose' / seat)
                check = classify(path, kind, seat, selection={}) if scoped else classify(path, kind, seat)
                if check != group:
                    raise ValueError('ENVELOPE_CHANGED')
                digest = hashlib.sha256()
                with path.open('rb') as stream:
                    for block in iter(lambda: stream.read(1048576), b''):
                        digest.update(block)
                if worktime._file_seal(path) != seal:
                    raise ValueError('ENVELOPE_CHANGED')
                sha = digest.hexdigest()
                if dest.exists() or dest.is_symlink():
                    if dest.is_symlink() or not dest.is_file():
                        raise ValueError('MACHINE_DESTINATION_CONFLICT:' + path.name)
                    with dest.open('rb') as other:
                        target_hash = hashlib.sha256()
                        for chunk in iter(lambda: other.read(1048576), b''):
                            target_hash.update(chunk)
                    if target_hash.hexdigest() != sha:
                        raise ValueError('MACHINE_DESTINATION_CONFLICT:' + path.name)
                    if worktime._file_seal(dest)[:4] != seal[:4]:
                        twin = folder / '.duplicates'
                        if twin.is_symlink():
                            raise ValueError('MACHINE_DUPLICATES_SYMLINK')
                        twin.mkdir(exist_ok=True)
                        # Reuse the same target if a run stopped between link and unlink.
                        identity = repr((seal[:4], sha)).encode()
                        dest = twin / (hashlib.sha256(identity).hexdigest()[:32] + '-' + path.name)
                record = {'at': datetime.now(timezone.utc).isoformat(), 'source': path.name,
                          'destination': dest.relative_to(root).as_posix(), 'sha256': sha, 'group': group}
                log = folder / '.routing.jsonl'
                if log.is_symlink():
                    raise ValueError('MACHINE_LOG_SYMLINK')
                def journal(state):
                    with log.open('a', encoding='utf-8') as ledger:
                        ledger.write(json.dumps(dict(record, state=state), ensure_ascii=False) + '\n')
                        ledger.flush()
                        os.fsync(ledger.fileno())
                journal('INTENT')
                if worktime._file_seal(path) != seal:
                    raise ValueError('ENVELOPE_CHANGED')
                _move_noreplace(path, dest, seal)
                journal('MOVED')
            except FileNotFoundError:
                if dest.is_file() and not dest.is_symlink():
                    continue
                raise
            records.append(record)
    return records


def oldest_hours(rows):
    stamps = [row['mtime'] for row in rows if row['mtime'] is not None]
    return round(max(0, time.time() - min(stamps)) / 3600, 1) if stamps else None


def disabled_seats(work):
    import json
    path = work / '.bh/Thread/Heron/PO-Heron/Plan/thread-stall.json'
    disabled = json.loads(path.read_text(encoding='utf-8'))['disable']
    if not isinstance(disabled, (dict, list)):
        raise ValueError('SEAT_DISABLE_STATE_INVALID')
    return set(disabled)


def _handover_origin(name, seat, selected_work=None):
    import json
    from pathlib import Path
    work = selected_work or Path(__file__).resolve().parents[3]
    try:
        policy = work / '.bh/Thread/Heron/PO-Heron/Plan/thread-stall.json'
        if selected_work is not None and policy.resolve() != policy:
            return None
        data = json.loads(policy.read_text(encoding='utf-8'))
        if selected_work is not None and (data.get('schema') != 'bh/thread-stall/v1' or data.get('seat') != 'PO-Heron'):
            return None
        dis = data.get('disable') or {}
    except Exception:
        return None
    if not isinstance(dis, dict):
        return None
    for old, v in dis.items():
        if not isinstance(old, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]*', old):
            continue
        if isinstance(v, dict) and seat in (v.get('successor'), v.get('delegate')) and name.startswith(old + '-'):
            for k in ('Heron', 'Goose', 'Agent', 'Finch', 'Wren'):
                original = work / '.bh/Thread' / k / old
                if (selected_work is None or original.resolve() == original) and original.is_dir():
                    return old, k
    return None
