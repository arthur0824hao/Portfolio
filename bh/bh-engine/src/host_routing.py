"""Fixed-fleet SSH routing. Transport failures remain failures; requests never retry.

The private SSH helper accepts only exec/file operations. It conveys the original
policy/effect envelope, never a claimed MCP subject or provider credential.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import functools
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import shlex
import socket
import subprocess
import uuid
from typing import Any, Callable

HOSTS = frozenset({'node-a', 'node-c', 'node-b', 'node-x', 'node-x'})
HEADS = {'node-x': 'node-c', 'node-x': 'node-b'}
CONFIG = Path('~/.config/bh/host-routing') / (socket.gethostname().split('.')[0].lower() + '.json')
MAX_REQUEST = 2 * 1024 * 1024
# Exact shell stream devices are not user data paths; no other outside-HOME path is exempt.
_STANDARD_DEVICE_PATHS = frozenset(
    {'/dev/null', '/dev/stdin', '/dev/stdout', '/dev/stderr'}
)
REMOTE_COMMAND = 'exec "$HOME/.local/share/bh-engine-host-routing/rpc"'
FILE_METHODS = {
    'file_read': 'engine', 'file_hash': 'engine',
    'file_write_text': 'engine', 'file_transfer': 'engine',
    'file_list': 'completion', 'file_search': 'completion',
    'file_stat': 'completion', 'file_upload': 'completion',
    'file_validate_zip': 'completion', 'file_atomic_move': 'completion',
    'file_read_many': 'digest', 'file_edit_text': 'digest',
}


def _json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()


def _digest(value: Any) -> str:
    return hashlib.sha256(_json(value)).hexdigest()


def configuration() -> dict[str, Any]:
    path = CONFIG.expanduser()
    stat = path.stat()
    if stat.st_uid != os.getuid() or stat.st_mode & 0o022:
        raise PermissionError('HOST_ROUTING_CONFIG_NOT_PRIVATE')
    config = json.loads(path.read_text())
    if config.get('host') not in HOSTS or set(config['nodes']) != HOSTS:
        raise ValueError('HOST_ROUTING_FIXED_FLEET_REQUIRED')
    if socket.gethostname().split('.')[0].lower() not in config['hostnames']:
        raise RuntimeError('HOST_ROUTING_NATIVE_HOST_BINDING_CHANGED')
    home = Path.home().resolve()
    if home != Path(config['home']).resolve():
        raise RuntimeError('HOST_ROUTING_NATIVE_HOME_BINDING_CHANGED')
    source = Path(config['nodes_source'])
    if hashlib.sha256(source.read_bytes()).hexdigest() != config['nodes_sha256']:
        raise RuntimeError('HOST_ROUTING_NODE_MAP_CHANGED')
    for host, node in config['nodes'].items():
        if not str(node['work_root']).startswith('/'):
            raise ValueError('HOST_ROUTING_ABSOLUTE_ROOT_REQUIRED')
        alias = config['ssh'][host]
        if not alias or alias.startswith('-') or any(c not in 'abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_.-' for c in alias):
            raise ValueError('HOST_ROUTING_SSH_ALIAS_INVALID')
    return config


def _under(path: str, root: str) -> bool:
    try:
        PurePosixPath(path).relative_to(PurePosixPath(root))
        return True
    except ValueError:
        return False


def _absolute(path: str, root: str) -> str:
    # Resolve dot segments lexically: foreign paths must never resolve locally.
    if not path.startswith('/'):
        path = root + '/' + path
    return os.path.normpath(path)


def select_host(config: dict[str, Any], paths: list[str], target_host: str | None = None) -> str:
    if target_host is not None and target_host not in HOSTS:
        raise ValueError('HOST_ROUTING_UNKNOWN_TARGET')
    local = config['host']
    selected: set[str] = set()
    for path in paths:
        absolute = _absolute(path, config['nodes'][local]['work_root'])
        matches: list[tuple[int, str]] = []
        for host, node in config['nodes'].items():
            if host in HEADS:
                continue
            for root in [node['work_root'], *node.get('path_aliases', [])]:
                if _under(absolute, root):
                    matches.append((len(root), host))
        if matches:
            selected.add(max(matches)[1])
        elif not path.startswith('/'):
            selected.add(target_host or local)
    if len(selected) > 1:
        raise ValueError('HOST_ROUTING_CROSS_HOST_PAYLOAD')
    inferred = next(iter(selected), local)
    if target_host:
        if selected and inferred not in {target_host, HEADS.get(target_host, target_host)}:
            raise ValueError('HOST_ROUTING_TARGET_PATH_CONFLICT')
        return target_host
    return inferred


def command_paths(command: str) -> list[str]:
    # Nested shell evaluation stays on the original conservative classifier.
    if any(marker in command for marker in ('$(', '`', '<(', '>(')):
        lexer = shlex.shlex(command, posix=True, punctuation_chars=True)
        lexer.whitespace_split = True
        return [token for token in lexer if token.startswith('/')]
    lexer = shlex.shlex(command, posix=True, punctuation_chars='();<>|&\n')
    lexer.whitespace = ' \t\r'
    lexer.whitespace_split = True
    lexer.commenters = ''
    paths = []
    program = None
    redirect = False
    literal = False
    sed_script_seen = False
    sed_file = False
    sed_expression = False
    readonly_address = re.compile(r'/(?:\\.|[^/\\])*/(?:,\+?[0-9]+)?[pPdDqQnNgGhHx=]?')
    for token in lexer:
        if token and all(char in ';&|()\n' for char in token):
            program = None
            redirect = literal = sed_script_seen = sed_file = sed_expression = False
            continue
        if token and any(char in '<>' for char in token) and all(char in ';&|()<>\n' for char in token):
            redirect = True
            continue
        if redirect:
            redirect = False
        elif program is None:
            program = PurePosixPath(token).name
        elif program in {'printf', 'echo'}:
            continue
        elif program == 'curl':
            if literal:
                literal = False
                continue
            if token in {'--request-target', '-X', '--request'}:
                literal = True
                continue
        elif program == 'sed':
            if sed_file:
                sed_file = False
            elif token in {'-f', '--file'}:
                sed_file = sed_script_seen = True
                continue
            elif token in {'-e', '--expression'}:
                sed_expression = sed_script_seen = True
                continue
            elif token.startswith('-'):
                if token not in {'-n', '--quiet', '--silent', '-E', '--regexp-extended', '-r', '-u', '-z', '-s', '--sandbox', '--debug', '-i', '--in-place'}:
                    sed_script_seen = True
                continue
            elif sed_expression or not sed_script_seen:
                sed_expression = False
                sed_script_seen = True
                if readonly_address.fullmatch(token):
                    continue
        if token.startswith('/'):
            paths.append(token)
    return paths



def _failure(reason: str, target: str, *, possible_started: bool, detail: str = '') -> dict[str, Any]:
    return {'ok': False, 'state': 'UNKNOWN' if possible_started else 'UNAVAILABLE',
            'reason': reason, 'target_host': target, 'actual_host': None,
            'effect_started': None if possible_started else False, 'no_replay': True,
            'detail': detail,
            'remedy': ('Reconcile the original route_id/effect_id on the exact target before any new attempt.'
                       if possible_started else
                       'Restore the registered host SSH route and native helper binding; submit a new authorized attempt only after reachability is established.')}


def _state(config: dict[str, Any]) -> Path:
    root = Path(config['state_root']).expanduser().resolve()
    if not _under(str(root), str(Path.home().resolve())):
        raise PermissionError('HOST_ROUTING_STATE_OUTSIDE_HOME')
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    return root


@contextmanager
def _locked_record(config: dict[str, Any], route_id: str):
    root = _state(config)
    key = hashlib.sha256(route_id.encode()).hexdigest()
    with (root / (key + '.lock')).open('a') as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield root / (key + '.json')


def _save(path: Path, record: dict[str, Any]) -> None:
    temp = path.with_suffix('.new')
    fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'wb') as out:
        out.write(_json(record))
        out.flush()
        os.fsync(out.fileno())
    os.replace(temp, path)
    directory = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)


def _once(config: dict[str, Any], request: dict[str, Any], action: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    with _locked_record(config, request['route_id']) as path:
        identity = _digest({key: value for key, value in request.items() if key != 'visited'})
        if path.exists():
            previous = json.loads(path.read_text())
            if previous['identity_sha256'] != identity:
                raise RuntimeError('HOST_ROUTING_EFFECT_COLLISION')
            return previous.get('result') or dict(_failure('ROUTED_EFFECT_RECONCILE_REQUIRED', request['target_host'], possible_started=True), route_id=request['route_id'])
        _save(path, {'identity_sha256': identity, 'request': request, 'state': 'INTENT'})
        # An exception, kill or broken SSH after INTENT leaves a durable hold.
        result = action()
        result = dict(result, route_id=request['route_id'])
        _save(path, {'identity_sha256': identity, 'request': request, 'state': 'RESULT', 'result': result})
        return result


def _ssh(config: dict[str, Any], hop: str, request: dict[str, Any]) -> dict[str, Any]:
    argv = ['/usr/bin/ssh', '-T', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
            '-o', 'ForwardAgent=no', '-o', 'ConnectionAttempts=1', '-o', 'ConnectTimeout=10',
            config['ssh'][hop], REMOTE_COMMAND]
    raw = _json(request)
    if len(raw) > MAX_REQUEST:
        raise ValueError('HOST_ROUTING_REQUEST_TOO_LARGE')
    try:
        proc = subprocess.run(argv, input=raw, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=int(request['arguments'].get('timeout_seconds', 120)) + 45,
                              check=False)
    except subprocess.TimeoutExpired:
        return _failure('HOST_UNREACHABLE', request['target_host'], possible_started=True, detail='SSH response deadline; original target execution remains UNKNOWN')
    except OSError as exc:
        return _failure('HOST_UNREACHABLE', request['target_host'], possible_started=False, detail=type(exc).__name__)
    if proc.returncode:
        # rc255 also occurs after a remote effect: retain ambiguity, never resend.
        return _failure('HOST_UNREACHABLE' if proc.returncode == 255 else 'HOST_ROUTING_NATIVE_ERROR', request['target_host'], possible_started=True, detail='ssh_returncode=' + str(proc.returncode))
    try:
        result = json.loads(proc.stdout)
    except (UnicodeError, ValueError):
        return _failure('HOST_ROUTING_INVALID_RESPONSE', request['target_host'], possible_started=True)
    if not isinstance(result, dict):
        return _failure('HOST_ROUTING_INVALID_RESPONSE', request['target_host'], possible_started=True)
    if result.get('ok') is not False and result.get('actual_host') != request['target_host']:
        return _failure('HOST_ROUTING_TARGET_WITNESS_MISMATCH', request['target_host'], possible_started=True)
    return result


def _forward(config: dict[str, Any], request: dict[str, Any]) -> dict[str, Any]:
    target = request['target_host']
    visited = request['visited']
    if config['host'] in visited or len(visited) > 2:
        raise RuntimeError('HOST_ROUTING_CYCLE')
    forwarded = dict(request, visited=[*visited, config['host']])
    head = HEADS.get(target)
    hop = head if head and config['host'] != head else target
    return _once(config, request, lambda: _ssh(config, hop, forwarded))


def _witness(result: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    # Existing success/failure states are preserved. actual_host is observed here.
    result = dict(result, actual_host=config['host'])
    result.setdefault('ok', result.get('state') in {'PASS', 'PASS_REUSED'})
    return result


def route_exec(command: str, *, cwd: str | None = None, timeout_seconds: int = 120,
               target_host: str | None = None, effect_id: str | None = None) -> dict[str, Any]:
    from .execution_surface import _require_enabled, _normalize_timeout, run_local_command
    _require_enabled()
    _normalize_timeout(timeout_seconds)
    config = configuration()
    arguments = {'command': command, 'cwd': cwd, 'timeout_seconds': timeout_seconds}
    target = select_host(config, ([cwd] if cwd else []) + command_paths(command), target_host)
    request = {'operation': 'exec', 'arguments': arguments, 'target_host': target,
               'route_id': effect_id or uuid.uuid4().hex, 'visited': []}
    if target == config['host']:
        _native_paths(config, request)
        return _once(config, request, lambda: _witness(run_local_command(**arguments), config))
    return _forward(config, request)


def install_file_routing(engine: Any, completion: Any, digest: Any = None) -> None:
    for method, owner in FILE_METHODS.items():
        if (owner == 'digest') != (digest is not None):
            continue
        instance = {'engine': engine, 'completion': completion, 'digest': digest}[owner]
        original = getattr(instance, method)
        @functools.wraps(original)
        def routed(effect, payload, harness_policy, authority_policy, _method=method, _original=original):
            config = configuration()
            from .remote_contract import assert_secret_free
            assert_secret_free([effect, payload, harness_policy, authority_policy])
            paths = [str(payload[key]) for key in ('path', 'source', 'destination') if key in payload]
            paths.extend(str(path) for path in payload.get('paths', []))
            target = select_host(config, paths, payload.get('target_host'))
            arguments = {'effect': effect, 'payload': payload, 'harness_policy': harness_policy, 'authority_policy': authority_policy}
            request = {'operation': _method, 'arguments': arguments, 'target_host': target,
                       'route_id': str(effect['effect_id']), 'visited': []}
            if target == config['host']:
                _native_paths(config, request)
                return _once(config, request, lambda: _witness(_original(effect, payload, harness_policy, authority_policy), config))
            return _forward(config, request)
        setattr(instance, method, routed)
    if digest is not None:
        return
    original_reconcile = engine.reconcile
    def reconcile(effect_id):
        config = configuration()
        with _locked_record(config, effect_id) as path:
            if not path.exists():
                return original_reconcile(effect_id)
            record = json.loads(path.read_text())
        request = record['request']
        if request['target_host'] == config['host']:
            return record.get('result') or _failure('ROUTED_EFFECT_RECONCILE_REQUIRED', config['host'], possible_started=True)
        query = dict(request, operation='reconcile', arguments={}, visited=[config['host']])
        head = HEADS.get(query['target_host'])
        hop = head if head and head != config['host'] else query['target_host']
        return _ssh(config, hop, query)
    engine.reconcile = reconcile


def _native_paths(config: dict[str, Any], request: dict[str, Any]) -> None:
    arguments = request['arguments']
    payload = arguments if request['operation'] == 'exec' else arguments['payload']
    # Remote shell effects assert actual host and HOME before any user command.
    # Existing file policies continue to enforce narrower allowed path roots.
    paths = [str(payload[key]) for key in ('path', 'source', 'destination', 'cwd') if payload.get(key)]
    paths.extend(str(path) for path in payload.get('paths', []))
    if request['operation'] == 'exec':
        paths.extend(command_paths(payload['command']))
    for path in paths:
        if path in _STANDARD_DEVICE_PATHS:
            continue
        resolved = Path(path).expanduser().resolve()
        if config['host'] != 'node-a' and not _under(str(resolved), str(Path.home().resolve())):
            raise PermissionError('HOST_ROUTING_SHARED_HOST_HOME_ONLY')


def receive(request: dict[str, Any]) -> dict[str, Any]:
    config = configuration()
    if set(request) != {'operation', 'arguments', 'target_host', 'route_id', 'visited'}:
        raise ValueError('HOST_ROUTING_ENVELOPE_INVALID')
    if request['target_host'] not in HOSTS or request['operation'] not in {*FILE_METHODS, 'exec', 'reconcile'}:
        raise ValueError('HOST_ROUTING_OPERATION_NOT_ALLOWED')
    if request['target_host'] != config['host']:
        # The only allowed intermediary is the selected leaf's own fleet head.
        if HEADS.get(request['target_host']) != config['host']:
            raise ValueError('HOST_ROUTING_UNEXPECTED_INTERMEDIARY')
        if request['operation'] == 'reconcile':
            return _ssh(config, request['target_host'], dict(request, visited=[*request['visited'], config['host']]))
        return _forward(config, request)
    if request['operation'] == 'reconcile':
        with _locked_record(config, request['route_id']) as path:
            if not path.exists():
                return _failure('ROUTED_EFFECT_NOT_FOUND', config['host'], possible_started=True)
            record = json.loads(path.read_text())
            return record.get('result') or _failure('ROUTED_EFFECT_RECONCILE_REQUIRED', config['host'], possible_started=True)
    _native_paths(config, request)
    def execute():
        operation = request['operation']
        if operation == 'exec':
            from .execution_surface import run_local_command
            result = run_local_command(**request['arguments'])
        else:
            from .remote_engine import RemoteEngine
            from .remote_completion import RemoteCompletion
            engine = RemoteEngine()
            completion = RemoteCompletion(engine)
            if FILE_METHODS[operation] == 'digest':
                from .remote_rdc_digest import RDCDigest
                owner = RDCDigest(engine, completion)
            else:
                owner = engine if FILE_METHODS[operation] == 'engine' else completion
            result = getattr(owner, operation)(**request['arguments'])
        return _witness(result, config)
    return _once(config, request, execute)


def install_native_file_tools(server: Any) -> None:
    """Add only the missing file/exec family to the legacy Minun endpoint."""
    from mcp.types import ToolAnnotations
    from .remote_engine import RemoteEngine
    from .remote_completion import RemoteCompletion
    from .remote_rdc_digest import RDCDigest
    engine = RemoteEngine()
    completion = RemoteCompletion(engine)
    install_file_routing(engine, completion)
    digest = RDCDigest(engine, completion)
    install_file_routing(engine, completion, digest)
    handlers = {}
    for method, owner in FILE_METHODS.items():
        instance = {'engine': engine, 'completion': completion, 'digest': digest}[owner]
        handler = getattr(instance, method)
        handlers['remote.' + method.replace('file_', 'file.', 1).replace('_', '-')] = handler
        def make_tool(bound):
            def file_tool(effect: dict[str, Any], payload: dict[str, Any],
                          harness_policy: dict[str, Any], authority_policy: dict[str, Any]) -> dict[str, Any]:
                return bound(effect, payload, harness_policy, authority_policy)
            return file_tool
        server.tool(name='bh.remote.' + method.replace('file_', 'file.', 1),
                    structured_output=True,
                    annotations=ToolAnnotations(read_only_hint=method not in {'file_write_text', 'file_transfer', 'file_upload', 'file_atomic_move', 'file_edit_text'}),
                    description='One original file envelope routed to its registered WORK_ROOT host.')(make_tool(handler))
    @server.tool(name='bh.remote.effect.reconcile', structured_output=True,
                 annotations=ToolAnnotations(read_only_hint=True))
    def reconcile(effect_id: str) -> dict[str, Any]:
        return engine.reconcile(effect_id)
    @server.tool(name='bh.remote.invoke', structured_output=True,
                 description='Invoke exactly one registered file nerve; original effect and policies remain unchanged.')
    def invoke(effect: dict[str, Any], payload: dict[str, Any],
               harness_policy: dict[str, Any], authority_policy: dict[str, Any]) -> dict[str, Any]:
        nerve = str(effect.get('nerve_id', ''))
        if nerve not in handlers:
            raise KeyError('BH_REMOTE_NERVE_UNAVAILABLE')
        return handlers[nerve](effect, payload, harness_policy, authority_policy)


def main() -> int:
    import sys
    raw = sys.stdin.buffer.read(MAX_REQUEST + 1)
    if len(raw) > MAX_REQUEST:
        raise ValueError('HOST_ROUTING_REQUEST_TOO_LARGE')
    try:
        result = receive(json.loads(raw))
    except Exception as exc:
        from .execution_surface import redact_output
        result = {'ok': False, 'state': 'UNKNOWN', 'reason': redact_output(str(exc)),
                  'error_type': type(exc).__name__, 'actual_host': None,
                  'effect_started': None, 'no_replay': True,
                  'remedy': 'Read the original target route ledger before any new effect attempt.'}
    sys.stdout.buffer.write(_json(result) + b'\n')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
