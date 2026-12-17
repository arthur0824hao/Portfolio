#!/usr/bin/env python3
"""Librarian v1 requests: reversible, intent-first MOVE; never permanent DELETE.

Imports the existing B020 filesystem motor. Control-v2 is deliberately separate
from legacy done/results/METABOLISM: old moves never acquire invented history.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import os
from pathlib import Path
import socket
import stat
import sys
import time
from datetime import datetime, timezone

SCRIPTS = Path(__file__).resolve().parent
if not (SCRIPTS / 'core/metab.py').is_file():
    SCRIPTS = Path.home() / 'Work/.bh/scripts'
sys.path.insert(0, str(SCRIPTS))
from core import metab as motor
from core.metab_queue import queue_root
sys.path.insert(0, str(SCRIPTS / 'lib'))
import todelete_root as todelete  # R131L194：_to_delete 只在 Work/ 下

BH = Path(os.path.realpath(Path.home() / 'Work/Obsidian/BH'))
HISTORY_PARTS = {'History', 'read', 'Plan'}
ACTIVE_FLAGS = ('active', 'pending', 'unsubmitted', 'arthur_original', 'credential', 'referenced')


def now():
    return datetime.now(timezone.utc).isoformat()


def exists(path):
    return os.path.lexists(path)


def intersects(a, b):
    return a.is_relative_to(b) or b.is_relative_to(a)


def generation(path):
    s = motor.safe(path)
    return {k: getattr(s, 'st_' + k) for k in ('dev', 'ino', 'mode', 'size', 'mtime_ns', 'ctime_ns')}


def content_hash(snapshot):
    rows = snapshot['entries']
    if len(rows) == 1 and 'sha256' in rows[0]:
        return rows[0]['sha256']
    return motor.sha(motor.encode([{'path': r['path'], 'sha256': r.get('sha256'),
                                  'directory': stat.S_ISDIR(r['mode'])} for r in rows]))


def atomic_checkpoint(path, value):
    """Replace our checkpoint only after census has reconciled interrupted bytes."""
    temporary = path.with_name(path.name + '.next')
    if exists(temporary):
        raise ValueError('CENSUS_CHECKPOINT_PENDING_RECOVERY')
    motor.publish(temporary, value)
    with motor.directory_fd(path.parent) as fd:
        os.replace(temporary.name, path.name, src_dir_fd=fd, dst_dir_fd=fd)
        os.fsync(fd)


def result_identity(out):
    return motor.sha(motor.encode({key: value for key, value in out.items() if key != "at"}))


def publish_move_summary(run, out, scheduled):
    first = run / "result.json"
    if not exists(first):
        motor.publish(first, out)
        return
    if scheduled and out["state"] == "PARTIAL" and not out["moved"]:
        latest = max(run.glob("reconciled-*.json"), default=first)
        try:
            if result_identity(motor.load(latest)) == result_identity(out):
                return
        except (OSError, ValueError, TypeError):
            pass  # a missing or unreadable prior receipt cannot suppress this one
    motor.publish(run / f"reconciled-{time.time_ns()}.json", out)


class ScheduledPreview:
    """Full receipt once per observed result; reuse only claim-blocked previews."""

    def __init__(self, state, executor):
        self.state = Path(state)
        self.executor = executor
        self.selector = Path.home() / "Work/Obsidian/BH/Harness/current.json"

    def identity(self, binding, name):
        # Existing claim publications are immutable. An added, removed or
        # replaced claim directory entry invalidates a previously held preview.
        paths = (self.executor.control / "claims",
                 self.executor.control / motor.sha(name.encode()))
        checks = []
        for path in paths:
            if path.is_symlink():
                raise ValueError("UNSAFE_PREVIEW_DEPENDENCY")
            if not exists(path):
                checks.append(None)
                continue
            info = path.lstat()
            checks.append([info.st_dev, info.st_ino, info.st_mtime_ns, info.st_ctime_ns])
        if self.selector.is_symlink():
            raise ValueError("UNSAFE_PREVIEW_DEPENDENCY")
        # The elected locator may be re-copied with identical bytes; that
        # metadata activity does not change the verified selection's identity.
        selector = motor.sha(self.selector.read_bytes())
        return motor.sha(motor.encode({"manifest": binding, "basis": checks, "selector": selector}))

    def path(self, identity):
        return self.state / (identity + ".json")

    def read(self, identity):
        head = self.path(identity)
        if not exists(head):
            return None
        view = motor.load(head)
        if view.get("basis") != identity or not view.get("reuse_claim_blocked"):
            return None
        checksum = view["result_sha256"]
        if not isinstance(checksum, str) or len(checksum) != 64 or any(
            value not in "0123456789abcdef" for value in checksum
        ):
            raise ValueError("INVALID_PREVIEW_READBACK_HASH")
        full = self.state / (checksum + ".result.json")
        readback = motor.load(full)
        if result_identity(readback) != view["result_sha256"]:
            raise ValueError("PREVIEW_READBACK_HASH_CHANGED")
        return {**view, "state": "DRY_RUN_PREVIOUSLY_REPORTED", "full_readback": str(full)}

    def report(self, identity, out):
        if (out.get("schema") != "bh/metab-apply-result/v1" or out.get("state") != "DRY_RUN"
                or not out.get("dry_run") or out["moved"] or out["permanent_delete"]):
            return out
        if self.state.resolve() != self.state:
            raise ValueError("UNSAFE_PREVIEW_STATE")
        motor.mkdir(self.state.parent)
        motor.mkdir(self.state)
        checksum = result_identity(out)
        full = self.state / (checksum + ".result.json")
        if not exists(full):
            motor.publish(full, out)
        blocked = identity is not None and bool(out["skipped"]) and not out["planned"] and all(
            row["reason"].startswith("UNKNOWN_PREVIOUS_SOURCE_CLAIM_BINDING:")
            for row in out["skipped"]
        )
        view = {"schema": "bh/metab-scheduled-preview/v1", "manifest": out["manifest"],
                "manifest_binding": out["manifest_binding"], "state": "DRY_RUN_RECORDED",
                "result_sha256": checksum, "basis": identity, "reuse_claim_blocked": blocked,
                "totals": out["totals"], "dry_run": True, "moved": [], "permanent_delete": False,
                "full_readback": str(full)}
        # Only fully claim-blocked previews can bypass re-evaluation. Cases
        # with missing data still run; equal output already has a full receipt.
        if blocked:
            head = self.path(identity)
            if not exists(head):
                motor.publish(head, view)
        return view


class Executor:
    def __init__(self, root=BH, rename_backend='exclusive-rename', *, queue=None):
        # A custom root is an import-only filesystem-consumer seam, not a CLI
        # authority override. Production main always uses canonical BH.
        self.root = Path(root)
        motor.safe(self.root, True)
        self.q = Path(queue) if queue is not None else queue_root(self.root)
        self.control = self.q / 'control-v2'
        if rename_backend not in {'noreplace', 'exclusive-rename'}:
            raise ValueError('UNKNOWN_RENAME_BACKEND')
        self.rename_backend = rename_backend

    def resolve(self, value):
        p = Path(value)
        if '..' in p.parts:
            raise ValueError('OUTSIDE_BH_OR_DOTDOT')
        alias = Path('~/Work/Obsidian/BH')
        if self.root == BH and p.is_absolute() and p.is_relative_to(alias):
            p = self.root / p.relative_to(alias)
        elif not p.is_absolute():
            p = self.root / p
        if not p.is_relative_to(self.root) and not p.is_relative_to(self.q) and not self.work_stage(p):
            raise ValueError('OUTSIDE_BH_AND_EXECUTOR_QUEUE')
        # No realpath of caller input: it would erase evidence of a symlink.
        for node in reversed((p, *p.parents)):
            if exists(node) and stat.S_ISLNK(node.lstat().st_mode):
                raise ValueError('KEEP_SYMLINK')
        return p

    @staticmethod
    def work_stage(p):
        """R131L194：Work/_to_delete 底下某個部位的 stage 或其中的件（不含 Work 根的 _to_delete 本身）。"""
        return todelete.in_stage(p)

    def retired_copy(self, path):
        """R013 + PO-Heron r1023 authorize this exact historical closure copy.

        This is an explicit original-request scope, not an authorization inferred
        from a filename containing 'retired' or from a caller metadata flag.
        Its embedded harness-merge/selected data is not canonical live Harness.
        """
        parts = todelete.legacy_spelling(path).relative_to(self.root).parts
        name = 'BH-GOOSE-UNIFIED-HARNESS-P0-VNEXT-CLOSURE-20260923-V1'
        if parts[:3] == ('TEMP', 'BH-Goose', name):
            return parts[3:]
        if (len(parts) >= 6 and parts[:3] == ('TEMP', 'BH-Goose', '_to_delete')
                and parts[3].startswith('R1014-') and parts[4:6] == ('_to_delete', name)):
            return parts[6:]
        return None

    def protected(self, p):
        # 新位置的 stage 換回舊拼法 <部位>/_to_delete/...，保護規則照舊套在部位路徑上。
        p = todelete.legacy_spelling(p)
        relative = p.relative_to(self.root)
        parts = relative.parts
        if not parts:
            return True
        retired = self.retired_copy(p)
        # Reserved *structural* names inside this exact embedded retired
        # Harness are data. Secret/key/env names remain forbidden before reads.
        if retired is not None and retired[:2] == ('harness-merge', 'selected'):
            structural = {'harness', 'arthur', 'contracts', 'policy', 'registry',
                          'current.json', 'selected.json'}
            parts = tuple(s for s in parts if s.casefold() not in structural)
        if any(s.casefold() in {'harness', 'main', '.obsidian', '.aws', '.azure', '.config-private'} for s in parts):
            return True
        if motor.protected(Path(*parts)):
            return True
        return any(s.casefold().startswith('r011') or s.casefold() == 'r695-c28-return' for s in parts)

    def guard(self, source, semantic, manifest):
        if intersects(source, self.q) or intersects(semantic, self.q):
            raise ValueError('KEEP_STAGE_OR_EXECUTOR_CONTROL')
        parts = source.relative_to(self.root).parts
        if self.protected(source):
            raise ValueError('KEEP_PROTECTED_PATH_OR_BH_ROOT')
        # Structural ancestors are protected even if an inbox happens to be empty.
        if parts[0] == 'Thread':
            if len(parts) <= 3:
                raise ValueError('KEEP_THREAD_CATEGORY_SEAT_ANCESTOR')
            if parts[3] not in HISTORY_PARTS:
                raise ValueError('KEEP_UNPROCESSED_THREAD_ROOT')
        elif parts[0] == 'TEMP':
            if len(parts) <= 2:
                raise ValueError('KEEP_TEMP_SEAT_ANCESTOR')
        elif len(parts) <= 1:
            raise ValueError('KEEP_BH_TOP_LEVEL_ANCESTOR')
        if '_to_delete' in parts or intersects(source, self.q):
            raise ValueError('KEEP_STAGE_OR_EXECUTOR_CONTROL')
        if intersects(source, semantic):
            raise ValueError('KEEP_SEMANTIC_DESTINATION_OR_ANCESTOR')
        for value in manifest.get('keep_paths', []):
            if intersects(source, self.resolve(value)):
                raise ValueError('KEEP_ACTIVE_WORK_BOUNDARY')

    def snapshot(self, source):
        if self.retired_copy(source) is None:
            result = motor.inventory(source)
            for entry in result['entries']:
                p = source / entry['path'] if entry['path'] else source
                if self.protected(p) or '_to_delete' in Path(entry['path']).parts:
                    raise ValueError('KEEP_PROTECTED_OR_STAGED_DESCENDANT')
            return result
        # The core inventory reserves live governance names. Traverse only
        # this explicitly retired copy, retaining its file reader and exact
        # inventory schema, ownership/no-follow/device/entry/byte bounds.
        device = motor.safe(source).st_dev
        entries, files, total = [], [], 0

        def visit(path, relative):
            nonlocal total
            if len(entries) >= motor.MAX_ENTRIES or self.protected(path) or '_to_delete' in Path(relative).parts:
                raise ValueError('KEEP_PROTECTED_OR_ENUMERATION_BOUND:' + relative)
            info = motor.safe(path)
            if info.st_dev != device:
                raise ValueError('mount boundary')
            row = {'path': relative, 'dev': info.st_dev, 'ino': info.st_ino,
                   'mode': info.st_mode, 'size': info.st_size, 'mtime_ns': info.st_mtime_ns}
            entries.append(row)
            if stat.S_ISDIR(info.st_mode):
                with os.scandir(path) as stream:
                    names = []
                    for child in stream:
                        names.append(child.name)
                        if len(names) > motor.MAX_ENTRIES:
                            raise ValueError('bounded enumeration exceeded')
                for name in sorted(names):
                    visit(path / name, relative + '/' + name if relative else name)
            elif stat.S_ISREG(info.st_mode) and info.st_nlink == 1:
                total += info.st_size
                if total > motor.MAX_BYTES:
                    raise ValueError('bounded bytes exceeded; HOLD, not eligible')
                files.append((path, row))
            else:
                raise ValueError('special/link/hardlink entry')

        visit(source, '')
        # Classify all names before opening any retired-copy payload.
        for path, row in files:
            actual = motor.inventory(path)['entries'][0]
            if {k: v for k, v in actual.items() if k not in {'path', 'sha256'}} != {k: v for k, v in row.items() if k != 'path'}:
                raise ValueError('CHANGED_DURING_RETIRED_INVENTORY')
            row['sha256'] = actual['sha256']
        return {'sha256': motor.sha(motor.encode(entries)), 'bytes': total, 'entries': entries}

    def binding(self, path):
        data = motor.read_bytes(path)
        return {'path': str(path), 'sha256': motor.sha(data), 'generation': generation(path)}

    def directory_binding(self, path):
        info = motor.safe(self.resolve(str(path)), True)
        return {'path': str(path), 'identity': [info.st_dev, info.st_ino, info.st_mode, info.st_uid]}

    def fresh_directory(self, path):
        path = self.resolve(str(path))
        motor.safe(path.parent, True)
        with motor.directory_fd(path.parent) as parent:
            # Unlike mkdir(exist_ok), an existing namespace is never adopted.
            os.mkdir(path.name, 0o700, dir_fd=parent)
            os.fsync(parent)
        return self.directory_binding(path)

    def move_once(self, source, destination, backend, namespace=None, transaction=None, validate=None, expected=None):
        source, destination = self.resolve(str(source)), self.resolve(str(destination))
        if backend == 'noreplace':
            motor.rename_noreplace(source, destination)
            return
        if backend != 'exclusive-rename' or not namespace:
            raise ValueError('UNKNOWN_EXCLUSIVE_NAMESPACE_REQUIRED')
        scope = self.resolve(namespace['path'])
        if not destination.parent.is_relative_to(scope):
            # Rollback returns to the original parent; its SOURCE must still be
            # inside the exact fresh stage namespace that this transaction owns.
            if not source.parent.is_relative_to(scope):
                raise ValueError('UNKNOWN_RENAME_OUTSIDE_OWN_NAMESPACE')
        if self.directory_binding(scope) != namespace:
            raise ValueError('UNKNOWN_FRESH_NAMESPACE_CHANGED')
        with motor.directory_fd(source.parent) as a, motor.directory_fd(destination.parent) as b:
            before = self.directory_binding(scope)
            for path, fd in ((source.parent, a), (destination.parent, b)):
                opened = os.fstat(fd)
                named = motor.safe(path, True)
                if (opened.st_dev, opened.st_ino) != (named.st_dev, named.st_ino):
                    raise ValueError('UNKNOWN_PARENT_NAMESPACE_CHANGED')
            if before != namespace:
                raise ValueError('UNKNOWN_FRESH_NAMESPACE_CHANGED')
            try:
                os.stat(destination.name, dir_fd=b, follow_symlinks=False)
            except FileNotFoundError:
                pass
            else:
                raise ValueError('UNKNOWN_DESTINATION_COLLISION_NO_RENAME')
            # This selected backend retains its documented advisory no-clobber
            # boundary; never overwrite a named destination, including a link.
            try:
                os.rename(source.name, destination.name, src_dir_fd=a, dst_dir_fd=b)
            except OSError as exc:
                # DrvFS can refuse directory rename while permitting leaf MOVE.
                # Only a verified no-effect refusal may switch to child MOVE.
                if (transaction is None and source.parent.is_relative_to(scope)
                        and not destination.parent.is_relative_to(scope)
                        and exists(source) and stat.S_ISDIR(motor.safe(source).st_mode)):
                    # Existing rollback already fsyncs its own intent. Keep
                    # reverse child accounting in that exact stage's History.
                    transaction = scope / 'History' / ('rollback-tree-' + motor.sha(
                        motor.encode([str(source), str(destination)]))[:48] + '.json')
                if (exc.errno not in {1, 13, 16, 22, 95} or transaction is None
                        or not exists(source) or exists(destination)
                        or not stat.S_ISDIR(motor.safe(source).st_mode)):
                    raise
                self.move_tree(source, destination, namespace, transaction, validate, expected)
            os.fsync(a)
            os.fsync(b)

    @staticmethod
    def image_matches(actual, expected, tree=False):
        if not tree:
            return actual == expected
        # Child MOVE preserves each file inode/SHA/mtime. Only scaffold
        # directories acquire new identity, size and mtime; never relax files.
        def rows(image):
            return [{k: v for k, v in entry.items()
                     if not (stat.S_ISDIR(entry['mode']) and k in {'ino', 'size', 'mtime_ns'})}
                    for entry in image['entries']]
        return actual['bytes'] == expected['bytes'] and rows(actual) == rows(expected)

    def tree_partition(self, source, destination, expected):
        """Account for every original file and every directory scaffold."""
        wanted = {entry['path']: entry for entry in expected['entries']}
        present = {}
        for label, path in (('source', source), ('destination', destination)):
            image = self.snapshot(path) if exists(path) else {'entries': [], 'bytes': 0}
            present[label] = {entry['path']: entry for entry in image['entries']}
            for relative, entry in present[label].items():
                old = wanted.get(relative)
                if old is None:
                    raise ValueError('UNKNOWN_TREE_EXTRA:' + label + ':' + relative)
                if stat.S_ISDIR(old['mode']):
                    if not stat.S_ISDIR(entry['mode']) or entry['mode'] != old['mode']:
                        raise ValueError('UNKNOWN_TREE_DIRECTORY_CHANGED:' + label + ':' + relative)
                elif entry != old:
                    raise ValueError('UNKNOWN_TREE_FILE_CHANGED:' + label + ':' + relative)
        for relative, old in wanted.items():
            count = sum(relative in entries for entries in present.values())
            if count == 0:
                raise ValueError('UNKNOWN_TREE_ENTRY_BOTH_ABSENT:' + relative)
            if not stat.S_ISDIR(old['mode']) and count != 1:
                raise ValueError('UNKNOWN_TREE_FILE_BOTH_PRESENT:' + relative)
        return present

    def repair_child_results(self, transaction, plan, partition):
        """Reconcile durable child INTENTs; never rename a staged child again."""
        journal = transaction.with_suffix('.jsonl')
        records = [json.loads(line) for line in motor.read_bytes(journal).splitlines()
                   if line.strip()] if exists(journal) else []
        if len(records) > motor.MAX_ENTRIES * 8:
            raise ValueError('UNKNOWN_CHILD_JOURNAL_BOUND')
        source, destination = Path(plan['source']), Path(plan['destination'])
        intents = [record for record in records if record.get('event') == 'INTENT']
        for relative, entry in partition['destination'].items():
            if stat.S_ISDIR(entry['mode']):
                continue
            if not any(record.get('action') == 'MOVE_CHILD' and record.get('source') == str(source / relative)
                       and record.get('destination') == str(destination / relative)
                       and record.get('preimage') == entry for record in intents):
                raise ValueError('UNKNOWN_STAGED_CHILD_WITHOUT_ORIGINAL_INTENT:' + relative)
        for record in intents:
            action = record.get('action')
            if action == 'MOVE_CHILD':
                a, b = self.resolve(record['source']), self.resolve(record['destination'])
                if not a.is_relative_to(source) or not b.is_relative_to(destination) or a.relative_to(source) != b.relative_to(destination):
                    raise ValueError('UNKNOWN_CHILD_INTENT_SCOPE_CHANGED')
                relative = str(b.relative_to(destination))
                effect = relative not in partition['source'] and partition['destination'].get(relative) == record.get('preimage')
            elif action == 'MKDIR_CHILD':
                path = self.resolve(record['destination'])
                if not path.is_relative_to(destination):
                    raise ValueError('UNKNOWN_CHILD_DIRECTORY_SCOPE_CHANGED')
                relative = '' if path == destination else str(path.relative_to(destination))
                entry = partition['destination'].get(relative)
                effect = entry is not None and stat.S_ISDIR(entry['mode'])
            elif action == 'REMOVE_EMPTY_SOURCE_DIR':
                path = self.resolve(record['source'])
                if not path.is_relative_to(source):
                    raise ValueError('UNKNOWN_CHILD_DIRECTORY_SCOPE_CHANGED')
                relative = '' if path == source else str(path.relative_to(source))
                effect = relative not in partition['source'] and relative in partition['destination']
            else:
                raise ValueError('UNKNOWN_CHILD_INTENT_ACTION')
            key = {k: v for k, v in record.items() if k not in {'event', 'at', 'reconciled_at'}}
            complete = any(old.get('event') == 'RESULT' and
                           {k: v for k, v in old.items() if k not in {'event', 'at', 'reconciled_at'}} == key
                           for old in records)
            if effect and not complete:
                observed_at = now()
                motor.append(journal, {**record, 'event': 'RESULT', 'at': observed_at,
                                       'reconciled_at': observed_at})

    def move_tree(self, source, destination, namespace, transaction, validate=None, expected=None):
        """Resume an intent-backed partition, moving only source-owned leaves."""
        transaction = self.resolve(str(transaction))
        if exists(transaction):
            plan = motor.load(transaction)
            if (plan['source'] != str(source) or plan['destination'] != str(destination)
                    or plan['namespace'] != namespace):
                raise ValueError('UNKNOWN_TREE_PLAN_BINDING_CHANGED')
        else:
            if exists(destination):
                raise ValueError('UNKNOWN_TREE_DESTINATION_COLLISION')
            preimage = self.snapshot(source)
            if expected is not None and preimage != expected:
                raise ValueError('UNKNOWN_TREE_SOURCE_CHANGED_BEFORE_INTENT')
            plan = {'source': str(source), 'destination': str(destination), 'namespace': namespace,
                    'preimage': preimage, 'event': 'CHILD_MOVE_INTENT', 'at': now()}
            motor.publish(transaction, plan)
        if expected is not None and plan['preimage'] != expected:
            raise ValueError('UNKNOWN_TREE_ORIGINAL_PREIMAGE_CHANGED')
        expected = plan['preimage']
        partition = self.tree_partition(source, destination, expected)
        if validate:
            validate()
        self.repair_child_results(transaction, plan, partition)
        directories = [entry for entry in expected['entries'] if stat.S_ISDIR(entry['mode'])]
        for entry in directories:
            target = destination / entry['path'] if entry['path'] else destination
            if not exists(target):
                if validate:
                    validate()
                operation = {'event': 'INTENT', 'action': 'MKDIR_CHILD', 'destination': str(target), 'at': now()}
                motor.append(transaction.with_suffix('.jsonl'), operation)
                with motor.directory_fd(target.parent) as parent:
                    os.mkdir(target.name, stat.S_IMODE(entry['mode']), dir_fd=parent)
                    with motor.directory_fd(target) as child:
                        os.fchmod(child, stat.S_IMODE(entry['mode']))
                        os.fsync(child)
                    os.fsync(parent)
                motor.append(transaction.with_suffix('.jsonl'), {**operation, 'event': 'RESULT', 'at': now()})
        for entry in expected['entries']:
            if stat.S_ISDIR(entry['mode']):
                continue
            relative = entry['path']
            if relative not in partition['source']:
                continue
            if validate:
                validate()
            if self.directory_binding(Path(namespace['path'])) != namespace:
                raise ValueError('UNKNOWN_FRESH_NAMESPACE_CHANGED')
            a, b = source / relative, destination / relative
            child = {'event': 'INTENT', 'action': 'MOVE_CHILD', 'source': str(a),
                     'destination': str(b), 'preimage': entry, 'at': now()}
            motor.append(transaction.with_suffix('.jsonl'), child)
            if self.snapshot(a)['entries'][0] != {**entry, 'path': ''}:
                raise ValueError('UNKNOWN_TREE_CHILD_CHANGED:' + relative)
            self.move_once(a, b, 'exclusive-rename', namespace)
            if self.snapshot(b)['entries'][0] != {**entry, 'path': ''}:
                raise ValueError('UNKNOWN_TREE_CHILD_POSTIMAGE_CHANGED:' + relative)
            motor.append(transaction.with_suffix('.jsonl'), {**child, 'event': 'RESULT', 'at': now()})
        self.tree_partition(source, destination, expected)
        for entry in reversed(directories):
            old = source / entry['path'] if entry['path'] else source
            if exists(old):
                if validate:
                    validate()
                operation = {'event': 'INTENT', 'action': 'REMOVE_EMPTY_SOURCE_DIR', 'source': str(old), 'at': now()}
                motor.append(transaction.with_suffix('.jsonl'), operation)
                with motor.directory_fd(old.parent) as parent:
                    os.rmdir(old.name, dir_fd=parent)
                    os.fsync(parent)
                motor.append(transaction.with_suffix('.jsonl'), {**operation, 'event': 'RESULT', 'at': now()})
        if exists(source) or not self.image_matches(self.snapshot(destination), expected, tree=True):
            raise ValueError('UNKNOWN_TREE_POSTIMAGE')

    def journals(self, row, value):
        # Fresh wrappers give R1018 a normal part/{History,_to_delete} pair.
        # For direct staging, a source named History must not become its own
        # journal container: retain the canonical sibling sidecar only.
        for location in row['journals']:
            motor.append(self.resolve(location), value)


    def prepare(self, item, manifest, binding):
        item = {'path': item} if isinstance(item, str) else item
        source = self.resolve(item['path'])
        semantic = self.resolve(manifest['content_destination'])
        self.guard(source, semantic, manifest)
        if self.protected(semantic) or '_to_delete' in semantic.parts:
            raise ValueError('KEEP_PROTECTED_SEMANTIC_DESTINATION')
        if any(item.get(k) for k in ACTIVE_FLAGS) or item.get('current_references'):
            raise ValueError('KEEP_ACTIVE_WORK_BOUNDARY')
        preimage = self.snapshot(source)
        raw_sha = content_hash(preimage)
        if item.get('sha256') and item['sha256'] not in {raw_sha, preimage['sha256']}:
            raise ValueError('CHANGED_SOURCE_SHA')
        semantic_binding = self.binding(semantic)
        if semantic_binding['generation']['size'] == 0:
            raise ValueError('CONTENT_DESTINATION_MISSING')
        source_generation = generation(source)
        stage_base = self.resolve(str(todelete.stage_of(source.parent)))  # R131L194
        direct = stage_base / source.name
        if exists(direct):
            raise ValueError('UNKNOWN_DESTINATION_COLLISION_NO_RENAME')
        scope = None
        if self.rename_backend == 'exclusive-rename':
            stage_id = motor.sha(motor.encode({'manifest': binding, 'source': str(source),
                                               'generation': source_generation}))[:48]
            scope = self.resolve(str(stage_base / ('R1014-' + stage_id)))
            if exists(scope):
                raise ValueError('UNKNOWN_FRESH_STAGE_ALREADY_EXISTS_NO_REPLAY')
            destination = todelete.stage_of(scope) / source.name
            journals = [scope / 'History/METABOLISM.jsonl', destination.parent / 'METABOLISM.jsonl']  # scope 本身在 Work/_to_delete 內（R131L194）
        else:
            destination = direct
            history = source.parent if source.parent.name == 'History' else source.parent / 'History'
            journals = [stage_base / 'METABOLISM.jsonl']
            if not intersects(history, source):
                journals.insert(0, history / 'METABOLISM.jsonl')
        destination = self.resolve(str(destination))
        if self.protected(destination) or intersects(destination, semantic):
            raise ValueError('KEEP_PROTECTED_DESTINATION')
        return {'path': str(source), 'source': str(source), 'original': str(source),
                'destination': str(destination), 'kind': 'file' if stat.S_ISREG(source.lstat().st_mode) else 'dir',
                'preimage': preimage, 'source_generation': source_generation,
                'source_sha256': preimage['sha256'], 'content_sha256': raw_sha,
                'content_destination': str(semantic), 'content_destination_binding': semantic_binding,
                'content_destination_sha256': semantic_binding['sha256'],
                'manifest_binding': binding, 'declared_seat': manifest.get('seat'),
                'rename_backend': self.rename_backend, 'atomic_no_clobber': self.rename_backend == 'noreplace',
                'same_uid_namespace_exclusion': False, 'stage_scope': str(scope) if scope else None,
                'journals': [str(p) for p in journals], 'permanent_delete': False}

    def observe(self, row):
        observations = {}
        for key in ('source', 'destination'):
            try:
                p = self.resolve(row[key])
                if not exists(p):
                    observations[key] = {'state': 'ABSENT'}
                else:
                    observations[key] = {'state': 'PRESENT', 'snapshot': self.snapshot(p),
                                         'generation': generation(p)}
            except (OSError, ValueError, KeyError) as exc:
                observations[key] = {'state': 'UNKNOWN', 'reason': str(exc)}
        return observations

    def reconcile(self, run):
        result = {'state': 'UNKNOWN', 'replayed': False, 'read_only': True, 'items': []}
        try:
            with os.scandir(run) as scan:
                names = []
                for entry in scan:
                    names.append(entry.name)
                    if len(names) > motor.MAX_ENTRIES:
                        raise ValueError('CONTROL_BOUND')
            for name in sorted(names):
                if name.startswith('intent-') and name.endswith('.json'):
                    intent = motor.load(run / name)
                    index = intent['intent_id']
                    observed = self.observe(intent)
                    row = {'intent': intent, 'observed': observed, 'replayed': False,
                           **self.move_state(intent, observed, run / f'tree-{index}.json')}
                    receipt = run / f'result-{index}.json'
                    if exists(receipt):
                        row['recorded_result'] = motor.load(receipt)
                    result['items'].append(row)
        except (OSError, ValueError, KeyError) as exc:
            result['reason'] = 'UNKNOWN_CONTROL_PARTIAL:' + str(exc)
        return result

    def move_state(self, row, observed, tree_path):
        source, destination = observed['source'], observed['destination']
        a, b = source['state'], destination['state']
        tree = exists(tree_path)
        if tree:
            try:
                plan = motor.load(tree_path)
                if (plan['source'] != row['source'] or plan['destination'] != row['destination']
                        or plan['preimage'] != row['preimage']):
                    raise ValueError('UNKNOWN_TREE_PLAN_BINDING_CHANGED')
            except (OSError, ValueError, KeyError) as exc:
                return {'state': 'UNKNOWN', 'reason': str(exc)}
        if a == 'UNKNOWN' or b == 'UNKNOWN':
            return {'state': 'UNKNOWN', 'reason': 'UNKNOWN_PATH_OBSERVATION'}
        if a == 'ABSENT' and b == 'ABSENT':
            return {'state': 'UNKNOWN', 'reason': 'UNKNOWN_SOURCE_AND_DESTINATION_ABSENT'}
        if a == 'ABSENT' and b == 'PRESENT':
            if self.image_matches(destination['snapshot'], row['preimage'], tree):
                return {'state': 'STAGED', 'reason': 'DESTINATION_ONLY_VERIFIED_SHA_ITEMS'}
            return {'state': 'UNKNOWN', 'reason': 'UNKNOWN_DESTINATION_POSTIMAGE_CHANGED'}
        if tree:
            try:
                partition = self.tree_partition(Path(row['source']), Path(row['destination']), row['preimage'])
                return {'state': 'PARTIAL_MOVE', 'reason': 'VERIFIED_CHILD_PARTITION',
                        'remaining_files': [p for p, entry in partition['source'].items()
                                            if not stat.S_ISDIR(entry['mode'])],
                        'staged_files': [p for p, entry in partition['destination'].items()
                                        if not stat.S_ISDIR(entry['mode'])]}
            except (OSError, ValueError, KeyError) as exc:
                return {'state': 'UNKNOWN', 'reason': str(exc)}
        if b == 'PRESENT':
            return {'state': 'UNKNOWN', 'reason': 'UNKNOWN_SOURCE_AND_DESTINATION_BOTH_PRESENT'}
        if (source['snapshot'] != row['preimage']
                or source['generation'] != row['source_generation']):
            return {'state': 'UNKNOWN', 'reason': 'UNKNOWN_SOURCE_GENERATION_OR_SHA_CHANGED'}
        return {'state': 'NOT_STARTED', 'reason': 'SOURCE_ONLY_VERIFIED_NO_EFFECT'}

    def make_control(self):
        for directory in (self.control, self.control / 'claims'):
            motor.mkdir(directory)

    def planned(self, item, manifest, binding, run, index):
        """Find the original source claim before trying to open a moved source."""
        item = {'path': item} if isinstance(item, str) else item
        source = self.resolve(item['path'])
        self.guard(source, self.resolve(manifest['content_destination']), manifest)
        if any(item.get(k) for k in ACTIVE_FLAGS) or item.get('current_references'):
            raise ValueError('KEEP_ACTIVE_WORK_BOUNDARY')
        intent_path = run / f'intent-{index}.json'
        claim_path = self.control / 'claims' / (motor.sha(str(source).encode()) + '.json')
        claim = motor.load(claim_path) if exists(claim_path) else None
        if claim and (claim['source'] != str(source) or claim['manifest'] != binding
                      or claim['run'] != str(run)):
            prior = self.resolve(claim['run'])
            if not prior.is_relative_to(self.control):
                raise ValueError('UNKNOWN_SOURCE_CLAIM_OUTSIDE_CONTROL')
            # A conflicting binding is a refusal, not a recovery request.
            # Expanding the original run for every preview item repeats every
            # payload observation quadratically and duplicates all its evidence.
            evidence = {'state': 'UNKNOWN', 'replayed': False, 'read_only': True,
                        'claim': claim, 'run': str(prior)}
            raise ValueError('UNKNOWN_PREVIOUS_SOURCE_CLAIM_BINDING:' + json.dumps(evidence, sort_keys=True))
        if exists(intent_path):
            row = motor.load(intent_path)
            if (row['source'] != str(source) or row['manifest_binding'] != binding
                    or row['intent_id'] != str(index)):
                raise ValueError('UNKNOWN_ORIGINAL_INTENT_BINDING_CHANGED')
            if claim and claim['source_generation'] != row['source_generation']:
                raise ValueError('UNKNOWN_SOURCE_CLAIM_GENERATION_CHANGED')
            return row
        row = self.prepare(item, manifest, binding)
        if claim and row['source_generation'] != claim['source_generation']:
            raise ValueError('UNKNOWN_SOURCE_CLAIM_GENERATION_CHANGED')
        return row

    def validate_move(self, row, manifest, source_manifest, binding):
        self.guard(Path(row['source']), Path(row['content_destination']), manifest)
        self.resolve(row['destination'])
        if (self.binding(Path(row['content_destination'])) != row['content_destination_binding']
                or self.binding(source_manifest) != binding):
            raise ValueError('UNKNOWN_ORIGINAL_BINDING_CHANGED')

    def complete_move(self, row, run, index, after, recovered):
        receipt = run / f'result-{index}.json'
        tree = run / f'tree-{index}.json'
        if exists(tree):
            plan = motor.load(tree)
            partition = self.tree_partition(Path(row['source']), Path(row['destination']), row['preimage'])
            self.repair_child_results(tree, plan, partition)
        # This immutable completion anchor is written before its append-only
        # projections. A crash repairs missing projections using the same at,
        # never a historical mtime or an invented old completion time.
        if exists(receipt):
            event = motor.load(receipt)
            if (event['source'] != row['source'] or event['destination'] != row['destination']
                    or event['postimage'] != after or event.get('status') != 'EXECUTED'
                    or event.get('manifest_binding') != row['manifest_binding']
                    or event.get('preimage') != row['preimage'] or not event.get('at')):
                raise ValueError('UNKNOWN_COMPLETION_RECEIPT_CHANGED')
        else:
            candidates = []
            for path in [*(self.resolve(p) for p in row['journals']), run / 'events.jsonl']:
                if not exists(path):
                    continue
                for line in motor.read_bytes(path).splitlines():
                    if not line.strip():
                        continue
                    old = json.loads(line)
                    if (old.get('event') == 'STAGED' and old.get('status') == 'EXECUTED'
                            and old.get('source') == row['source'] and old.get('destination') == row['destination']):
                        if (old.get('postimage') != after or old.get('manifest_binding') != row['manifest_binding']
                                or old.get('preimage') != row['preimage'] or not old.get('at')):
                            raise ValueError('UNKNOWN_HISTORICAL_COMPLETION_CHANGED')
                        if old not in candidates:
                            candidates.append(old)
            if len(candidates) > 1:
                raise ValueError('UNKNOWN_CONFLICTING_HISTORICAL_COMPLETIONS')
            if candidates:
                event = candidates[0]
            else:
                event = {**row, 'event': 'STAGED', 'mark': 'MOVE', 'status': 'EXECUTED',
                         'at': now(), 'postimage': after, 'to': row['destination'],
                         'sha256': row['content_sha256'] if row['kind'] == 'file' else None,
                         'source_sha256': row['source_sha256'] if row['kind'] == 'file' else None,
                         'inventory_sha256': after['sha256'], 'items': len(after['entries']), 'bytes': after['bytes'],
                         'lifecycle': {'ledger': str(run / 'events.jsonl'),
                                       'state': str(run / 'manifest.json'), 'lock': str(self.control / '.writer.lock')}}
                event['staged_at'] = event['at']
                if recovered:
                    event['reconciled_at'] = event['at']
            motor.publish(receipt, event)
        projections = [(self.resolve(p), event) for p in row['journals']]
        projections += [(self.resolve(p), {**event, 'event': 'RESULT'}) for p in row['journals']]
        projections.append((run / 'events.jsonl', event))
        for path, record in projections:
            records = [json.loads(line) for line in motor.read_bytes(path).splitlines() if line.strip()] if exists(path) else []
            if not any({k: v for k, v in old.items() if k != 'at'} ==
                       {k: v for k, v in record.items() if k != 'at'} for old in records):
                motor.append(path, record)
        return event

    def apply(self, manifest, name, dry=False, manifest_path=None, *, scheduled=False):
        source_manifest = self.resolve(str(manifest_path or self.q / 'inbox' / name))
        binding = self.binding(source_manifest)
        if json.loads(motor.read_bytes(source_manifest)) != manifest:
            raise ValueError('MANIFEST_PARSED_BYTES_MISMATCH')
        run = self.control / motor.sha(name.encode())
        if not exists(run) and (exists(self.q / 'done' / name)
                               or exists(self.q / 'done' / (Path(name).stem + '.result.json'))):
            return {'state': 'UNKNOWN', 'reason': 'LEGACY_DONE_EXISTS_NO_REPLAY', 'replayed': False, 'read_only': True}
        res = {'schema': 'bh/metab-apply-result/v1', 'manifest': name, 'manifest_binding': binding,
               'at': now(), 'dry_run': dry, 'moved': [], 'skipped': [], 'planned': [],
               'reconciled': [], 'permanent_delete': False}
        items = manifest.get('items')
        if not isinstance(items, list) or len(items) > motor.MAX_ENTRIES:
            raise ValueError('ITEM_LIST_REQUIRED_OR_BOUND')

        def execute():
            if exists(run):
                if motor.load(run / 'manifest.json') != binding:
                    raise ValueError('UNKNOWN_RUN_MANIFEST_BINDING_CHANGED')
            elif not dry:
                motor.mkdir(run)
                motor.publish(run / 'manifest.json', binding)
            for index, item in enumerate(items):
                row = None
                try:
                    row = self.planned(item, manifest, binding, run, index)
                    intent_path = run / f'intent-{index}.json'
                    claim_path = self.control / 'claims' / (motor.sha(row['source'].encode()) + '.json')
                    tree_path = run / f'tree-{index}.json'
                    if exists(run / f'rollback-intent-{index}.json'):
                        raise ValueError('UNKNOWN_ORIGINAL_ROLLBACK_STARTED')
                    if not dry:
                        if not exists(claim_path):
                            motor.publish(claim_path, {'manifest': binding, 'source': row['source'],
                                                       'source_generation': row['source_generation'], 'run': str(run)})
                        if not exists(intent_path):
                            row = {**row, 'event': 'INTENT', 'intent_at': now(), 'intent_id': str(index),
                                   'action': 'MOVE', 'status': 'PENDING'}
                            motor.publish(intent_path, row)
                    observed = self.observe(row)
                    state = self.move_state(row, observed, tree_path)
                    res['reconciled'].append({'path': row['source'], **state})
                    if state['state'] == 'UNKNOWN':
                        raise ValueError(state['reason'])
                    if exists(run / f'result-{index}.json') and state['state'] != 'STAGED':
                        raise ValueError('UNKNOWN_COMPLETED_MOVE_NOT_AT_DESTINATION')
                    self.validate_move(row, manifest, source_manifest, binding)
                    if dry:
                        res['planned'].append({**row, 'observed': observed, **state})
                        continue
                    namespace_path = run / f'namespace-{index}.json'
                    namespace = None
                    if exists(namespace_path):
                        namespace = motor.load(namespace_path)['stage_namespace']
                        if namespace and self.directory_binding(Path(namespace['path'])) != namespace:
                            raise ValueError('UNKNOWN_FRESH_NAMESPACE_CHANGED')
                    else:
                        stage = Path(row['stage_scope']).parent if row['stage_scope'] else Path(row['destination']).parent
                        if todelete.under_base(stage):
                            todelete.ensure(stage)
                        motor.mkdir(stage)
                        if row['stage_scope']:
                            scope = Path(row['stage_scope'])
                            namespace = self.directory_binding(scope) if exists(scope) else self.fresh_directory(scope)
                        motor.publish(namespace_path, {'stage_namespace': namespace})
                    row = {**row, 'stage_namespace': namespace}
                    if row['stage_scope']:
                        motor.mkdir(Path(row['destination']).parent)
                        motor.mkdir(Path(row['stage_scope']) / 'History')
                    else:
                        for journal in row['journals']:
                            motor.mkdir(Path(journal).parent)
                    if state['state'] != 'STAGED':
                        journal_intent = {**row, 'event': 'INTENT'}
                        journal_intent.pop('status', None)
                        self.journals(row, journal_intent)
                        self.validate_move(row, manifest, source_manifest, binding)
                        fresh = self.move_state(row, self.observe(row), tree_path)
                        if fresh['state'] != state['state']:
                            raise ValueError('UNKNOWN_PREMOVE_STATE_CHANGED')
                        validate = lambda: self.validate_move(row, manifest, source_manifest, binding)
                        if state['state'] == 'PARTIAL_MOVE':
                            self.move_tree(Path(row['source']), Path(row['destination']), namespace, tree_path, validate, row['preimage'])
                        else:
                            self.move_once(Path(row['source']), Path(row['destination']), row['rename_backend'],
                                           namespace, tree_path, validate, row['preimage'])
                    after = self.snapshot(Path(row['destination']))
                    if exists(Path(row['source'])) or not self.image_matches(after, row['preimage'], exists(tree_path)):
                        raise ValueError('UNKNOWN_POSTIMAGE_CHANGED')
                    self.validate_move(row, manifest, source_manifest, binding)
                    res['moved'].append(self.complete_move(row, run, index, after, state['state'] == 'STAGED'))
                except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                    reason = str(exc)
                    state = 'KEEP' if reason.startswith('KEEP') else 'HOLD' if reason.startswith('HOLD') else 'UNKNOWN'
                    observed = self.observe(row) if row else None
                    detail = self.move_state(row, observed, run / f'tree-{index}.json') if row else None
                    res['skipped'].append({'path': item, 'state': state, 'reason': reason,
                                           'observed': observed, 'reconciliation': detail})
            res['totals'] = {'moved': len(res['moved']), 'items': sum(x['items'] for x in res['moved']),
                             'bytes': sum(x['bytes'] for x in res['moved']), 'skipped': len(res['skipped'])}
            res['state'] = 'DRY_RUN' if dry else 'PARTIAL' if res['skipped'] else 'COMPLETE'
            if not dry:
                publish_move_summary(run, res, scheduled)
                if res['state'] == 'COMPLETE':
                    terminal = run / 'terminal-result.json'
                    if exists(terminal):
                        saved = motor.load(terminal)
                        if any(saved.get(key) != res.get(key) for key in
                               ('state', 'manifest', 'manifest_binding', 'totals', 'moved', 'skipped')):
                            raise ValueError('UNKNOWN_TERMINAL_RESULT_CHANGED')
                    else:
                        motor.publish(terminal, res)
            return res

        if dry:
            return execute()
        self.make_control()
        lock = self.control / '.writer.lock'
        with motor.directory_fd(lock.parent) as parent:
            fd = os.open(lock.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            motor.safe(lock, False)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return execute()
        finally:
            os.close(fd)

    def rollback(self, intent_path, dry=False):
        intent_path = self.resolve(str(intent_path))
        if not intent_path.is_relative_to(self.control):
            raise ValueError('ROLLBACK_INTENT_OUTSIDE_CONTROL')
        row = motor.load(intent_path)
        receipt = intent_path.with_name(intent_path.name.replace('intent-', 'result-', 1))
        if not exists(receipt):
            return {'state': 'UNKNOWN', 'reason': 'NO_CONFIRMED_STAGE_NO_AUTOMATIC_COMPENSATION', 'replayed': False}
        staged = motor.load(receipt)
        source, destination = self.resolve(row['source']), self.resolve(row['destination'])
        self.guard(source, Path(row['content_destination']), {})
        if exists(source) or self.snapshot(destination) != staged['postimage']:
            return {'state': 'UNKNOWN', 'reason': 'ROLLBACK_COLLISION_OR_CHANGED_POSTIMAGE', 'replayed': False}
        rollback_intent = intent_path.with_name(intent_path.name.replace('intent-', 'rollback-intent-', 1))
        if exists(rollback_intent):
            return {'state': 'UNKNOWN', 'observed': self.observe(row), 'replayed': False, 'read_only': True}
        if dry:
            return {'state': 'DRY_RUN', 'action': 'ROLLBACK', 'source': str(destination), 'destination': str(source)}
        # Same writer lock as MOVE: rollback may not race another candidate run.
        lock = self.control / '.writer.lock'
        with motor.directory_fd(lock.parent) as parent:
            fd = os.open(lock.name, os.O_RDWR | os.O_NOFOLLOW, dir_fd=parent)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            if exists(rollback_intent):
                return {'state': 'UNKNOWN', 'replayed': False, 'read_only': True}
            motor.publish(rollback_intent, {**row, 'event': 'ROLLBACK_INTENT', 'intent_at': now()})
            if staged.get('journals'):
                self.journals(staged, {**staged, 'event': 'INTENT', 'action': 'ROLLBACK',
                                       'rollback': True, 'status': 'REVERTED', 'at': now()})
            self.guard(source, Path(row['content_destination']), {})
            if exists(source) or self.snapshot(destination) != staged['postimage']:
                raise ValueError('UNKNOWN_ROLLBACK_CAS_CHANGED')
            self.move_once(destination, source, staged.get('rename_backend', 'noreplace'),
                           staged.get('stage_namespace'))
            tree = intent_path.with_name(intent_path.name.replace('intent-', 'tree-', 1))
            reverse = Path(staged['stage_scope']) / 'History' / ('rollback-tree-' + motor.sha(
                motor.encode([str(destination), str(source)]))[:48] + '.json') if staged.get('stage_scope') else None
            if not self.image_matches(self.snapshot(source), row['preimage'], exists(tree) or (reverse is not None and exists(reverse))):
                raise ValueError('UNKNOWN_ROLLBACK_POSTIMAGE')
            result = {**staged, 'event': 'ROLLBACK', 'source': str(source),
                      'destination': str(destination), 'status': 'REVERTED', 'rollback': True,
                      'at': now(), 'postimage': self.snapshot(source), 'permanent_delete': False}
            if staged.get('journals'):
                self.journals(staged, result)
                self.journals(staged, {**result, 'event': 'RESULT', 'at': now()})
            motor.publish(rollback_intent.with_name(rollback_intent.name.replace('intent-', 'result-', 1)), result)
            return result
        except (OSError, ValueError, AttributeError) as exc:
            return {'state': 'UNKNOWN', 'reason': str(exc), 'replayed': False, 'observed': self.observe(row)}
        finally:
            os.close(fd)

    def census(self, req, name, budget, dry=False):
        if dry:
            return self.census_locked(req, name, budget, True)
        lock = self.q / 'census' / ('.request-' + motor.sha(name.encode()) + '.writer.lock')
        with motor.directory_fd(lock.parent) as parent:
            fd = os.open(lock.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            motor.safe(lock, False)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.census_locked(req, name, budget, False)
        finally:
            os.close(fd)

    def custody_path(self, name):
        return self.q / 'census' / (Path(name).stem + '.custody-intent.json')

    def reconcile_custody(self, name, dry=False):
        if dry:
            return self.custody_locked(name, dry=True)
        lock = self.q / 'census' / ('.request-' + motor.sha(name.encode()) + '.writer.lock')
        with motor.directory_fd(lock.parent) as parent:
            fd = os.open(lock.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            motor.safe(lock, False)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.custody_locked(name)
        finally:
            os.close(fd)

    def finish_request(self, name, out, binding):
        lock = self.q / 'census' / ('.request-' + motor.sha(name.encode()) + '.writer.lock')
        with motor.directory_fd(lock.parent) as parent:
            fd = os.open(lock.name, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600, dir_fd=parent)
        try:
            motor.safe(lock, False)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return self.custody_locked(name, out, binding)
        finally:
            os.close(fd)


    def census_path(self, value):
        """Lexical observation scope; unlike MOVE, metadata may describe a link."""
        path = Path(value)
        alias = Path('~/Work/Obsidian/BH')
        if '..' in path.parts:
            raise ValueError('CENSUS_OUTSIDE_ROOT_OR_DOTDOT')
        if self.root == BH and path.is_absolute() and path.is_relative_to(alias):
            path = self.root / path.relative_to(alias)
        elif not path.is_absolute():
            path = self.root / path
        if not path.is_relative_to(self.root) and self.blocked_loom_identity(path) is None:
            raise ValueError('CENSUS_OUTSIDE_ROOT')
        return path

    def blocked_loom_identity(self, path):
        """Census-only hot allocation; never broadens MOVE or request custody."""
        path = Path(path)
        if path.is_relative_to(self.root):
            return None
        if not hasattr(self, '_census_hot_temp'):
            self._census_hot_temp = queue_root(self.root).parent.parent
            self._census_hot_owners = set()
        if not path.is_relative_to(self._census_hot_temp):
            return None
        parts = path.relative_to(self._census_hot_temp).parts
        if len(parts) < 2 or parts[1] != 'blocked-looms':
            return None
        owner = parts[0]
        if owner not in self._census_hot_owners:
            if motor.canonical_id(owner, self.root / 'Harness') != owner:
                raise ValueError('CENSUS_EXACT_CURRENT_SEAT_REQUIRED')
            self._census_hot_owners.add(owner)
        return {'host': socket.gethostname().split('.')[0].lower(),
                'owner': owner,
                'path': str(self._census_hot_temp / owner / 'blocked-looms')}


    def census_metadata(self, path):
        # directory_fd is no-follow, but deliberately imposes no MOVE-only
        # owner/writable restrictions on metadata observations.
        with motor.directory_fd(path.parent) as parent:
            return os.stat(path.name, dir_fd=parent, follow_symlinks=False)


    def census_evidence(self, progress, data, reason, dry):
        evidence = progress.with_name(progress.name + '.interrupted-' + motor.sha(data) + '.json')
        if not dry:
            if exists(evidence):
                if motor.load(evidence).get('raw_hex') != data.hex():
                    raise ValueError('CENSUS_CHECKPOINT_EVIDENCE_COLLISION')
            else:
                motor.publish(evidence, {'source': str(progress), 'sha256': motor.sha(data),
                                        'raw_hex': data.hex(), 'reason': reason})
        return str(evidence)


    def census_recover_children(self, out, roots, progress, data, dry):
        # Retry observed failures on their affected child, never on an attempt
        # allowance. A still-unreadable entry produces fresh UNKNOWN evidence.
        # New hot blocked-looms observations never retry a refusal. Old Vault
        # checkpoints retain their original recovery behavior and bytes.
        historical = [e for e in out['errors'] if Path(e['path']).is_relative_to(self.root)]
        if out['errors'] and not historical:
            return out
        if not historical and (not data or out.get('recovery')):
            return out
        resets = {}
        for error in historical:
            path = Path(error['path'])
            for part, root in roots.items():
                if path.is_relative_to(root):
                    relative = path.relative_to(root)
                    child = relative.parts[0] if relative.parts else None
                    resets.setdefault(part, set()).add(child)
        record = {'from_checkpoint_sha256': motor.sha(data), 'at': now(),
                  'evidence': self.census_evidence(progress, data, 'METADATA_ONLY_CENSUS_RECOVERY', dry),
                  'previous_errors': historical, 'resets': [], 'previous_children': {}}
        for part, children in resets.items():
            if None in children:
                children = {None}
            record['previous_children'][part] = {}
            for child in sorted(children, key=lambda value: value or ''):
                record['resets'].append({'part': part, 'child': child})
                if child is None:
                    record['previous_children'][part] = out['parts'][part]['children']
                    out['parts'][part]['children'] = {}
                else:
                    previous = out['parts'][part]['children'].pop(child, None)
                    if previous is not None:
                        record['previous_children'][part][child] = previous
                out['frontier'] = [t for t in out['frontier']
                                   if not (t['part'] == part and (child is None or t['child'] == child))]
                if child is not None:
                    # The explicit recovery visit owns this child; any remaining
                    # root enumeration must not enqueue it a second time.
                    for task in out['frontier']:
                        if task['part'] == part and task['child'] is None:
                            if child not in task['seen']:
                                task['seen'].append(child)
                path = roots[part] / child if child is not None else roots[part]
                task = {'op': 'visit' if child is not None else 'scan',
                        'path': str(path), 'part': part, 'child': child}
                if child is None:
                    task['seen'] = []
                out['frontier'].append(task)
        out['errors'] = [e for e in out['errors'] if e not in historical]
        out.setdefault('recovery', []).append(record)
        out.pop('reason', None)
        return out


    def census_checkpoint(self, req, name, path, dry):
        """Validate both durable candidates before selecting a resumable cursor."""
        roots = {}
        values = req.get('census')
        if not isinstance(values, list) or not values or len(values) > motor.MAX_ENTRIES:
            raise ValueError('CENSUS_ROOT_LIST_REQUIRED_OR_BOUND')
        for value in values:
            root = self.census_path(value)
            if not root.is_relative_to(self.root) and str(root) != self.blocked_loom_identity(root)['path']:
                raise ValueError('CENSUS_BLOCKED_LOOMS_ROOT_REQUIRED')
            key = str(root.relative_to(self.root)) if root.is_relative_to(self.root) else str(root)
            if key in roots:
                raise ValueError('CENSUS_DUPLICATE_ROOT')
            roots[key] = root
        binding = motor.sha(motor.encode(req))

        def component(value):
            return isinstance(value, str) and value not in {'', '.', '..'} and Path(value).name == value

        def validate(out):
            if not isinstance(out, dict):
                raise ValueError('CENSUS_CHECKPOINT_OBJECT_REQUIRED')
            if out.get('request_sha256') != binding or out.get('request') != name:
                raise ValueError('CENSUS_REQUEST_CHANGED')
            if out.get('schema') != 'bh/metab-census/v1' or out.get('cursor_version') != 2:
                raise ValueError('CENSUS_CHECKPOINT_SCHEMA')
            if out.get('observation') != 'NONATOMIC_FILESYSTEM_CAPACITY_NOT_SEMANTIC_COVERAGE':
                raise ValueError('CENSUS_CHECKPOINT_OBSERVATION')
            if 'state' in out and out['state'] not in {'PARTIAL', 'COMPLETE', 'UNKNOWN'}:
                raise ValueError('CENSUS_CHECKPOINT_STATE')
            if not isinstance(out.get('parts'), dict) or set(out['parts']) != set(roots):
                raise ValueError('CENSUS_CHECKPOINT_PARTS')
            if not isinstance(out.get('frontier'), list) or not isinstance(out.get('errors'), list):
                raise ValueError('CENSUS_CHECKPOINT_CURSOR')
            for part in out['parts'].values():
                if not isinstance(part, dict) or not isinstance(part.get('children'), dict):
                    raise ValueError('CENSUS_CHECKPOINT_CHILDREN')
                for child, row in part['children'].items():
                    if not component(child) or not isinstance(row, dict):
                        raise ValueError('CENSUS_CHECKPOINT_CHILD')
                    if any(type(row.get(k)) is not int or row[k] < 0 for k in ('items', 'bytes')):
                        raise ValueError('CENSUS_CHECKPOINT_COUNTER')
                    if row.get('state') not in {'PARTIAL', 'COMPLETE', 'UNKNOWN'}:
                        raise ValueError('CENSUS_CHECKPOINT_CHILD_STATE')
            tasks = set()
            for task in out['frontier']:
                if not isinstance(task, dict) or task.get('op') not in {'scan', 'visit'} or task.get('part') not in roots:
                    raise ValueError('CENSUS_CHECKPOINT_TASK')
                current = Path(task.get('path', ''))
                root = roots[task['part']]
                if not current.is_absolute() or '..' in current.parts or not current.is_relative_to(root):
                    raise ValueError('CENSUS_CHECKPOINT_SCOPE')
                relative = current.relative_to(root)
                expected_child = relative.parts[0] if relative.parts else None
                if task.get('child') != expected_child or (expected_child is None and task['op'] != 'scan'):
                    raise ValueError('CENSUS_CHECKPOINT_CHILD_SCOPE')
                identity = (task['op'], str(current), task['part'])
                if identity in tasks:
                    raise ValueError('CENSUS_CHECKPOINT_DUPLICATE_TASK')
                tasks.add(identity)
                if task['op'] == 'scan':
                    seen = task.get('seen')
                    if not isinstance(seen, list) or len(seen) > 100000 or any(not component(v) for v in seen) or len(set(seen)) != len(seen):
                        raise ValueError('CENSUS_CHECKPOINT_SEEN')
                if 'directory_generation' in task:
                    gen = task['directory_generation']
                    if not isinstance(gen, dict) or set(gen) != {'dev', 'ino', 'mode', 'size', 'mtime_ns', 'ctime_ns'} or any(type(v) is not int for v in gen.values()) or not stat.S_ISDIR(gen['mode']):
                        raise ValueError('CENSUS_CHECKPOINT_GENERATION')
            for error in out['errors']:
                if not isinstance(error, dict) or not isinstance(error.get('reason'), str) or not error['reason']:
                    raise ValueError('CENSUS_CHECKPOINT_ERROR')
                current = Path(error.get('path', ''))
                if not current.is_absolute() or '..' in current.parts or not any(current.is_relative_to(r) for r in roots.values()):
                    raise ValueError('CENSUS_CHECKPOINT_ERROR_SCOPE')
            if 'recovery' in out:
                if not isinstance(out['recovery'], list):
                    raise ValueError('CENSUS_CHECKPOINT_RECOVERY')
                for record in out['recovery']:
                    if not isinstance(record, dict) or not isinstance(record.get('previous_errors'), list) or not isinstance(record.get('resets'), list) or not isinstance(record.get('from_checkpoint_sha256'), str):
                        raise ValueError('CENSUS_CHECKPOINT_RECOVERY')
                    for reset in record['resets']:
                        if not isinstance(reset, dict) or reset.get('part') not in roots or (reset.get('child') is not None and not component(reset['child'])):
                            raise ValueError('CENSUS_CHECKPOINT_RECOVERY_SCOPE')
            return out

        candidates, raw, invalid = {}, {}, {}
        temporary = path.with_name(path.name + '.next')
        for candidate in (path, temporary):
            if not exists(candidate):
                continue
            raw[candidate] = motor.read_bytes(candidate)
            try:
                candidates[candidate] = validate(json.loads(raw[candidate]))
            except (ValueError, TypeError, KeyError) as exc:
                if str(exc) == 'CENSUS_REQUEST_CHANGED':
                    raise
                invalid[candidate] = str(exc)
        if raw and not candidates:
            raise ValueError('CENSUS_NO_VALID_CHECKPOINT: ' + json.dumps({str(k): v for k, v in invalid.items()}))
        selected = candidates.get(temporary, candidates.get(path))
        if path in candidates and temporary in candidates:
            previous, following = candidates[path], candidates[temporary]
            if generation(temporary)['mtime_ns'] < generation(path)['mtime_ns']:
                raise ValueError('CENSUS_STALE_PENDING_CHECKPOINT')
            recovery = [r for r in following.get('recovery', [])
                        if r['from_checkpoint_sha256'] == motor.sha(raw[path])]
            reset_children = {(s['part'], s['child']) for r in recovery for s in r['resets']}
            # A pending publish can only advance counts and enumeration cursors.
            for key, part in previous['parts'].items():
                for child, row in part['children'].items():
                    newer = following['parts'][key]['children'].get(child, {})
                    reset = (key, None) in reset_children or (key, child) in reset_children
                    if not reset and any(newer.get(k, -1) < row[k] for k in ('items', 'bytes')):
                        raise ValueError('CENSUS_AMBIGUOUS_CHECKPOINT_REGRESSION')
            following_scans = {(t['part'], t['path']): t for t in following['frontier'] if t['op'] == 'scan'}
            for task in previous['frontier']:
                newer = following_scans.get((task['part'], task['path']))
                reset = (task['part'], None) in reset_children or (task['part'], task['child']) in reset_children
                if not reset and task['op'] == 'scan' and newer and not set(task['seen']).issubset(newer['seen']):
                    raise ValueError('CENSUS_AMBIGUOUS_CHECKPOINT_CURSOR')
            recovered_errors = [e for r in recovery for e in r['previous_errors']]
            if not all(error in following['errors'] or error in recovered_errors for error in previous['errors']):
                raise ValueError('CENSUS_AMBIGUOUS_CHECKPOINT_ERRORS')
        if exists(temporary) and not dry:
            # Preserve the exact original bytes before either promotion or
            # discarding a truncated pending publish in favour of the last page.
            for candidate, data in raw.items():
                evidence = path.with_name(path.name + '.interrupted-' + motor.sha(data) + '.json')
                receipt = {'source': str(candidate), 'sha256': motor.sha(data),
                           'raw_hex': data.hex(), 'reason': invalid.get(candidate, 'VALID_CHECKPOINT')}
                if exists(evidence):
                    if motor.load(evidence).get('raw_hex') != data.hex():
                        raise ValueError('CENSUS_CHECKPOINT_EVIDENCE_COLLISION')
                else:
                    motor.publish(evidence, receipt)
            with motor.directory_fd(path.parent) as parent:
                if temporary in candidates:
                    os.replace(temporary.name, path.name, src_dir_fd=parent, dst_dir_fd=parent)
                else:
                    os.unlink(temporary.name, dir_fd=parent)
                os.fsync(parent)
        if selected is not None:
            selected_data = raw[temporary] if temporary in candidates else raw[path]
            return self.census_recover_children(selected, roots, path, selected_data, dry)
        return {'schema': 'bh/metab-census/v1', 'cursor_version': 2, 'request': name,
                'request_sha256': binding, 'parts': {k: {'children': {}} for k in roots},
                'frontier': [{'op': 'scan', 'path': str(root), 'part': key, 'child': None, 'seen': []}
                             for key, root in roots.items()],
                'errors': [], 'observation': 'NONATOMIC_FILESYSTEM_CAPACITY_NOT_SEMANTIC_COVERAGE'}


    def census_locked(self, req, name, budget, dry=False):
        """Per-entry traversal cursor; deep children yield PARTIAL, never fake COMPLETE.

        Directory enumeration checkpoints seen names. No symlinks are followed.
        Re-read enumeration skips seen entries while checking deadline at every
        entry. Census is a non-atomic observation, not semantic coverage.
        """
        start = time.monotonic()
        progress = self.q / 'census' / (Path(name).stem + '.partial.v2.json')
        out = self.census_checkpoint(req, name, progress, dry)
        touched = 0
        while out['frontier'] and time.monotonic() - start < budget:
            task = out['frontier'][-1]
            try:
                current = self.census_path(task['path'])
                if task['op'] == 'visit':
                    s = self.census_metadata(current)
                    row = out['parts'][task['part']]['children'].setdefault(task['child'], {'items': 0, 'bytes': 0, 'state': 'PARTIAL'})
                    row['items'] += 1
                    if stat.S_ISREG(s.st_mode) or stat.S_ISLNK(s.st_mode):
                        row['bytes'] += s.st_size
                    if not (stat.S_ISREG(s.st_mode) or stat.S_ISDIR(s.st_mode)):
                        row['opaque_items'] = row.get('opaque_items', 0) + 1
                    out['frontier'].pop()
                    if stat.S_ISDIR(s.st_mode):
                        out['frontier'].append({**task, 'op': 'scan', 'seen': []})
                else:
                    # Generation drift is expected for this NONATOMIC capacity
                    # observation. Keep the saved name cursor, never a MOVE CAS.
                    task.pop('directory_generation', None)
                    seen = set(task['seen'])
                    additions = []
                    finished = True
                    with motor.directory_fd(current) as directory, os.scandir(directory) as scan:
                        for entry in scan:
                            if time.monotonic() - start >= budget:
                                finished = False
                                break
                            if entry.name in seen:
                                continue
                            task['seen'].append(entry.name)
                            if len(task['seen']) > 100000:
                                raise ValueError('CENSUS_DIRECTORY_ENUMERATION_BOUND')
                            # Root quarantine measured separately, never excluded
                            # from the honest traversal total.
                            child = task['child'] or entry.name
                            additions.append({'op': 'visit', 'path': str(current / entry.name),
                                              'part': task['part'], 'child': child})
                    if finished:
                        out['frontier'].pop()
                    out['frontier'].extend(reversed(additions))
                touched += 1
            except FileNotFoundError as exc:
                if task['child'] is None:
                    out['errors'].append({'path': task['path'], 'reason': str(exc),
                                          'operation': 'metadata-' + task['op']})
                else:
                    out.setdefault('changes', []).append({'path': task['path'], 'observation': 'VANISHED_DURING_NONATOMIC_CENSUS'})
                out['frontier'].pop()
            except (OSError, ValueError) as exc:
                out['errors'].append({'path': task['path'], 'reason': str(exc),
                                      'operation': 'metadata-' + task['op']})
                out['frontier'].pop()
            # Persist within a deep child, not only after the entire child.
            if not dry and touched % 32 == 0:
                atomic_checkpoint(progress, out)
        out['at'] = now()
        out['state'] = 'PARTIAL' if out['frontier'] else 'UNKNOWN' if out['errors'] else 'COMPLETE'
        if out['errors']:
            out['reason'] = 'CENSUS_INCOMPLETE_OBSERVATION'
        for part_key, part in out['parts'].items():
            active_children = {t['child'] for t in out['frontier'] if t['part'] == part_key}
            part_root = self.census_path(part_key)
            identity = self.blocked_loom_identity(part_root)
            if identity is not None:
                part['identity'] = identity
            error_children = set()
            for error in out['errors']:
                path = Path(error['path'])
                if path.is_relative_to(part_root):
                    relative = path.relative_to(part_root)
                    error_children.add(relative.parts[0] if relative.parts else None)
            for key, child in part['children'].items():
                if identity is not None:
                    child['identity'] = {**identity, 'package': key,
                                         'path': str(part_root / key)}
                unknown = None in error_children or key in error_children
                child['state'] = 'UNKNOWN' if unknown else 'PARTIAL' if key in active_children else 'COMPLETE'
            included = [v for k, v in part['children'].items() if k != '_to_delete']
            part['total_excl_to_delete'] = {'items': sum(v['items'] for v in included), 'bytes': sum(v['bytes'] for v in included)}
            part['to_delete'] = part['children'].get('_to_delete')
            part['top_by_bytes'] = sorted(([k, v['bytes'], v['items']] for k, v in part['children'].items() if k != '_to_delete'), key=lambda v: -v[1])[:25]
        all_children = [child for part in out['parts'].values() for child in part['children'].values()]
        out['coverage'] = {'requested_parts': list(out['parts']),
                           'counted_items_incl_to_delete': sum(c['items'] for c in all_children),
                           'counted_bytes_incl_to_delete': sum(c['bytes'] for c in all_children),
                           'opaque_items': sum(c.get('opaque_items', 0) for c in all_children),
                           'pending_tasks': len(out['frontier']), 'unreadable_entries': len(out['errors']),
                           'vanished_during_observation': len(out.get('changes', [])),
                           'observation': 'NONATOMIC_FILESYSTEM_CAPACITY_NOT_SEMANTIC_COVERAGE'}
        if not dry:
            atomic_checkpoint(progress, out)
        out['dry_run'] = dry
        return out


    def custody_locked(self, name, out=None, binding=None, dry=False):
        """Reconcile the request file, never repeat any request payload effects."""
        source = self.resolve(str(self.q / 'inbox' / name))
        custody = self.custody_path(name)
        indices = [self.q / part / (Path(name).stem + '.result.json') for part in ('census', 'done')]
        existing = [p for p in indices if exists(p)]
        if len(existing) > 1:
            raise ValueError('UNKNOWN_MULTIPLE_REQUEST_INDICES')
        index = motor.load(existing[0]) if existing else None
        if exists(custody):
            intent = motor.load(custody)
        elif index is not None:
            # Preserve the original embedded intent, not a new custody lineage.
            intent = dict(index['request_custody'])
            intent.pop('stage_namespace', None)
        else:
            if out is None or out.get('state') != 'COMPLETE' or out.get('dry_run'):
                raise ValueError('UNKNOWN_REQUEST_NOT_TERMINAL')
            if self.binding(source) != binding:
                raise ValueError('UNKNOWN_REQUEST_CHANGED_AFTER_EXECUTION')
            scope = None
            if self.rename_backend == 'exclusive-rename':
                identifier = motor.sha(motor.encode({'manifest': binding, 'name': name}))[:48]
                scope = self.q / 'done' / ('R1014-' + identifier)
            destination = scope / name if scope else self.q / 'done' / name
            if exists(destination) or (scope and exists(scope)):
                raise ValueError('UNKNOWN_REQUEST_CUSTODY_DESTINATION_EXISTS')
            intent = {'event': 'INTENT', 'at': now(), 'manifest': binding,
                      'source': str(source), 'destination': str(destination),
                      'rename_backend': self.rename_backend, 'stage_scope': str(scope) if scope else None,
                      'atomic_no_clobber': self.rename_backend == 'noreplace',
                      'same_uid_namespace_exclusion': False, 'permanent_delete': False}
        manifest = intent['manifest']
        backend = intent['rename_backend']
        scope = self.resolve(intent['stage_scope']) if intent.get('stage_scope') else None
        destination = self.resolve(intent['destination'])
        expected_scope = self.q / 'done' / ('R1014-' + motor.sha(motor.encode({'manifest': manifest, 'name': name}))[:48])
        if (intent.get('event') != 'INTENT' or intent.get('source') != str(source)
                or manifest.get('path') != str(source) or not isinstance(manifest.get('sha256'), str)
                or len(manifest['sha256']) != 64 or intent.get('permanent_delete') is not False
                or backend not in {'noreplace', 'exclusive-rename'}
                or (backend == 'exclusive-rename' and (scope != expected_scope or destination != scope / name))
                or (backend == 'noreplace' and (scope is not None or destination != self.q / 'done' / name))):
            raise ValueError('UNKNOWN_REQUEST_CUSTODY_BINDING')
        if binding is not None and manifest != binding:
            raise ValueError('UNKNOWN_REQUEST_CHANGED_AFTER_CUSTODY_INTENT')
        if index is not None:
            recorded = index.get('request_custody', {})
            if index.get('state') != 'COMPLETE' or index.get('dry_run') or any(recorded.get(k) != v for k, v in intent.items()):
                raise ValueError('UNKNOWN_REQUEST_INDEX_BINDING')
            out = index
        observed = {}
        for key, path in (('source', source), ('destination', destination)):
            observed[key] = self.binding(path) if exists(path) else None
        if observed['source'] and observed['destination']:
            return {'state': 'UNKNOWN', 'reason': 'REQUEST_CUSTODY_BOTH_PRESENT', 'observed': observed, 'replayed': False}
        if not observed['source'] and not observed['destination']:
            return {'state': 'UNKNOWN', 'reason': 'REQUEST_CUSTODY_BOTH_ABSENT', 'observed': observed, 'replayed': False}
        present = observed['source'] or observed['destination']
        if present['sha256'] != manifest['sha256']:
            return {'state': 'UNKNOWN', 'reason': 'REQUEST_CUSTODY_SHA_CHANGED', 'observed': observed, 'replayed': False}
        if out is None:
            request_path = source if observed['source'] else destination
            req = motor.load(request_path)
            if 'census' in req:
                progress = self.q / 'census' / (Path(name).stem + '.partial.v2.json')
                if not exists(progress) and not exists(progress.with_name(progress.name + '.next')):
                    raise ValueError('UNKNOWN_REQUEST_CENSUS_CHECKPOINT_MISSING')
                out = self.census_checkpoint(req, name, progress, True)
                if out['frontier'] or out['errors']:
                    raise ValueError('UNKNOWN_REQUEST_CENSUS_NOT_COMPLETE')
                out = {**out, 'state': 'COMPLETE', 'dry_run': False}
            else:
                run = self.control / motor.sha(name.encode())
                terminal = run / 'terminal-result.json'
                out = motor.load(terminal if exists(terminal) else run / 'result.json')
                if out.get('state') != 'COMPLETE' or out.get('manifest_binding') != manifest or out.get('manifest') != name or out.get('dry_run'):
                    raise ValueError('UNKNOWN_REQUEST_TERMINAL_INDEX_MISSING')
        result_path = self.q / ('census' if 'parts' in out else 'done') / (Path(name).stem + '.result.json')
        if existing and existing[0] != result_path:
            raise ValueError('UNKNOWN_REQUEST_INDEX_KIND')
        receipt = custody.with_name(Path(name).stem + '.custody-result.json')
        if exists(receipt):
            saved = motor.load(receipt)
            if saved.get('event') != 'RESULT' or any(saved.get(k) != v for k, v in intent.items() if k not in {'event', 'at'}) or saved.get('destination_binding', {}).get('sha256') != manifest['sha256']:
                raise ValueError('UNKNOWN_REQUEST_CUSTODY_RESULT_CHANGED')
        if dry:
            return {**out, 'state': 'DRY_RUN', 'request_custody': intent,
                    'custody_observed': observed, 'read_only': True, 'dry_run': True}
        if not exists(custody):
            motor.publish(custody, intent)
        namespace = None
        if observed['source'] and scope:
            if exists(scope):
                namespace = self.directory_binding(scope)
                recorded_namespace = index.get('request_custody', {}).get('stage_namespace') if index else None
                if recorded_namespace is not None and namespace != recorded_namespace:
                    raise ValueError('UNKNOWN_REQUEST_CUSTODY_NAMESPACE_CHANGED')
                with os.scandir(scope) as entries:
                    if next(entries, None) is not None:
                        raise ValueError('UNKNOWN_REQUEST_CUSTODY_NAMESPACE_NOT_EMPTY')
            else:
                namespace = self.fresh_directory(scope)
        out['request_custody'] = index['request_custody'] if index is not None else {**intent, 'stage_namespace': namespace}
        if not exists(result_path):
            motor.publish(result_path, out)
        if observed['source']:
            if exists(destination) or self.binding(source) != observed['source']:
                raise ValueError('UNKNOWN_REQUEST_CUSTODY_CAS_CHANGED')
            self.move_once(source, destination, backend, namespace)
        if exists(source) or self.binding(destination)['sha256'] != manifest['sha256']:
            raise ValueError('UNKNOWN_REQUEST_CUSTODY_POSTIMAGE')
        if not exists(receipt):
            motor.publish(receipt, {**intent, 'event': 'RESULT', 'at': now(),
                                   'destination_binding': self.binding(destination)})
        return out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--once', action='store_true')
    parser.add_argument('--dry-run', action='store_true')
    parser.add_argument('--census-budget', type=float, default=420)
    parser.add_argument('--request', action='append', help='Exact inbox basename; repeat to process only named requests')
    parser.add_argument('--rollback-intent', type=Path)
    parser.add_argument('--rename-backend', choices=('exclusive-rename', 'noreplace'), default='exclusive-rename')
    args = parser.parse_args()
    executor = Executor(rename_backend=args.rename_backend)
    if args.rollback_intent:
        print(json.dumps(executor.rollback(args.rollback_intent, args.dry_run), ensure_ascii=False))
        return
    inbox = executor.q / 'inbox'
    motor.safe(inbox, True)
    scheduled = os.environ.get("BH_CRON_JOB") == "bh.cron.metab-apply" and not args.request and not args.dry_run
    preview = ScheduledPreview(Path.home() / ".local/state/bh/bh-engine/metab-apply/previews", executor)
    names = []
    if args.request:
        for name in args.request:
            if Path(name).name != name or name in {'.', '..'} or not name.endswith('.json'):
                parser.error('--request requires a single .json basename')
            if name not in names:
                names.append(name)
    else:
        with os.scandir(inbox) as entries:
            for entry in entries:
                if entry.name.endswith('.json'):
                    names.append(entry.name)
                if len(names) > motor.MAX_ENTRIES:
                    raise ValueError('REQUEST_BOUND')
    reqs = []
    for name in sorted(names):
        try:
            indexed = any(exists(executor.q / part / (Path(name).stem + '.result.json')) for part in ('census', 'done'))
            if not exists(inbox / name) and (exists(executor.custody_path(name)) or indexed):
                reqs.append((name, None))
            else:
                reqs.append((name, motor.load(inbox / name)))
        except (OSError, ValueError) as exc:
            print(json.dumps({'manifest': name, 'state': 'UNKNOWN', 'error': str(exc)}))
    reqs.sort(key=lambda pair: pair[1] is not None and 'census' in pair[1])
    for name, req in reqs:
        dry = args.dry_run or bool(req and req.get('dry_run'))
        try:
            path = inbox / name
            indexed = any(exists(executor.q / part / (Path(name).stem + '.result.json')) for part in ('census', 'done'))
            if exists(executor.custody_path(name)) or indexed:
                print(json.dumps(executor.reconcile_custody(name, dry), ensure_ascii=False))
                continue
            manifest_binding = executor.binding(path)
            if json.loads(motor.read_bytes(path)) != req:
                raise ValueError('MANIFEST_PARSED_BYTES_MISMATCH')
            previous_basis = None
            if scheduled and dry and 'census' not in req:
                try:
                    previous_basis = preview.identity(manifest_binding, name)
                    observed = preview.read(previous_basis)
                    if observed is not None:
                        print(json.dumps(observed, ensure_ascii=False), flush=scheduled)
                        continue
                except (OSError, ValueError, KeyError, TypeError):
                    previous_basis = None  # no preview cache can block the original reader
            out = (executor.census(req, name, args.census_budget, dry) if 'census' in req
                   else executor.apply(req, name, dry, path, scheduled=scheduled))
            if scheduled and dry and 'census' not in req:
                stable_basis = None
                try:
                    if previous_basis is not None and preview.identity(manifest_binding, name) == previous_basis:
                        stable_basis = previous_basis
                except (OSError, ValueError, KeyError, TypeError):
                    pass
                try:
                    # A full computed result can always be stored once. Only
                    # an unchanged dependency permits reusing it next cycle.
                    out = preview.report(stable_basis, out)
                except (OSError, ValueError, KeyError, TypeError):
                    pass
            # Only a fresh terminal result can move its unchanged request. PARTIAL,
            # UNKNOWN and all dry runs leave inbox/census/control/results intact.
            if not dry and out.get('state') == 'COMPLETE' and not out.get('read_only'):
                out = executor.finish_request(name, out, manifest_binding)
            print(json.dumps(out, ensure_ascii=False), flush=scheduled)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            print(json.dumps({'manifest': name, 'state': 'UNKNOWN', 'error': str(exc), 'replayed': False}, ensure_ascii=False))


if __name__ == '__main__':
    main()
