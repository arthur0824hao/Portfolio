#!/usr/bin/env python3
"""One bh.cron connector probe; no resident loop, credential provisioning or cutover.

A private configuration supplies an existing dedicated OAuth client and refresh
credential. Failures retain safe evidence and exactly-once notification intents.
A recovered incident becomes a persistent positive-flow regression input.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import socket
import stat
import subprocess
import urllib.error
import urllib.parse
import urllib.request

MAX_RESPONSE = 256 * 1024
SAFE_AUDIT = {'schema', 'at', 'node', 'branch', 'status', 'route', 'client_hash', 'resource_hash'}
NODE = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}\Z')

class ProbeFailure(Exception):
    def __init__(self, branch, status=None):
        super().__init__(branch)
        self.branch, self.status = branch, status

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ProbeFailure('redirect_refused', code)

def utc():
    return datetime.now(timezone.utc).isoformat()

def encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()

def private_json(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ProbeFailure('private_config_permissions')
        raw = stream.read(MAX_RESPONSE + 1)
        if len(raw) > MAX_RESPONSE:
            raise ProbeFailure('private_config_size')
        return json.loads(raw)

def save(path, value, exclusive=False):
    flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | (os.O_EXCL if exclusive else os.O_TRUNC)
    fd = os.open(path, flags, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        stream.write(encode(value)); stream.flush(); os.fsync(stream.fileno())

def allowed_url(url, allow_loopback):
    p = urllib.parse.urlsplit(url)
    if p.username or p.password or p.fragment or not p.hostname:
        raise ProbeFailure('url_binding')
    if p.scheme != 'https':
        try:
            local = ipaddress.ip_address(p.hostname).is_loopback
        except ValueError:
            local = False
        if not (allow_loopback and p.scheme == 'http' and local):
            raise ProbeFailure('https_required')
    return url

def request(url, payload, *, token=None, session=None, form=False, notification=False):
    headers = {'Accept': 'application/json, text/event-stream',
               'User-Agent': 'bh-connector-canary/1',
               'Content-Type': 'application/x-www-form-urlencoded' if form else 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if session:
        headers['Mcp-Session-Id'] = session
        headers['MCP-Protocol-Version'] = '2025-03-26'
    body = urllib.parse.urlencode(payload).encode() if form else json.dumps(payload).encode()
    req = urllib.request.Request(url, body, headers, method='POST')
    try:
        with urllib.request.build_opener(NoRedirect()).open(req, timeout=15) as response:
            if response.headers.get_content_type() == 'text/event-stream':
                size, data, obj = 0, [], None
                while True:
                    line = response.readline(MAX_RESPONSE + 1)
                    size += len(line)
                    if size > MAX_RESPONSE:
                        raise ProbeFailure('response_size')
                    if line.startswith(b'data:'):
                        data.append(line[5:].strip())
                    if not line or line in (b'\n', b'\r\n'):
                        if data:
                            event = json.loads(b'\n'.join(data))
                            data = []
                            if isinstance(event, dict) and event.get('id') == payload.get('id'):
                                obj = event
                                break
                        if not line:
                            raise ProbeFailure('mcp_event_identity')
            else:
                raw = response.read(MAX_RESPONSE + 1)
                if len(raw) > MAX_RESPONSE:
                    raise ProbeFailure('response_size')
                if notification and response.status in (200, 202, 204) and not raw:
                    return {}, response.headers.get('Mcp-Session-Id')
                obj = json.loads(raw)
            if not isinstance(obj, dict):
                raise ProbeFailure('response_shape')
            return obj, response.headers.get('Mcp-Session-Id')
    except urllib.error.HTTPError as error:
        # Never retain response bodies, request headers or arbitrary server messages.
        raise ProbeFailure('http_failure', error.code) from None
    except (urllib.error.URLError, TimeoutError, OSError):
        raise ProbeFailure('transport_failure') from None
    except (UnicodeError, ValueError, TypeError):
        raise ProbeFailure('response_shape') from None

def probe(node, client, allow_loopback=False):
    issuer = allowed_url(node['issuer'], allow_loopback).rstrip('/')
    resource = allowed_url(node['resource'], allow_loopback)
    auth, _ = request(issuer + '/oauth/token', {'grant_type': 'refresh_token',
                      'refresh_token': client['refresh_token'], 'client_id': client['client_id'],
                      'resource': resource}, form=True)
    access = auth.get('access_token')
    if not isinstance(access, str) or not access or not isinstance(auth.get('token_type'), str) or auth['token_type'].lower() != 'bearer':
        raise ProbeFailure('refresh_response')
    # Rotating refresh is intentionally not persisted. Signed-mode overlap is the
    # requirement; this client must not silently become another token-sync writer.
    initialized, session = request(resource, {'jsonrpc': '2.0', 'id': 1, 'method': 'initialize',
        'params': {'protocolVersion': '2025-03-26', 'capabilities': {},
                   'clientInfo': {'name': 'bh-connector-canary', 'version': '1'}}}, token=access)
    if initialized.get('id') != 1 or 'error' in initialized or not isinstance(initialized.get('result'), dict):
        raise ProbeFailure('mcp_initialize')
    request(resource, {'jsonrpc': '2.0', 'method': 'notifications/initialized'}, token=access,
            session=session, notification=True)
    reply, _ = request(resource, {'jsonrpc': '2.0', 'id': 2, 'method': 'tools/call',
                                 'params': {'name': 'bh.engine_info', 'arguments': {}}},
                       token=access, session=session)
    result = reply.get('result', {})
    if reply.get('id') != 2 or 'error' in reply or not isinstance(result, dict) or result.get('isError'):
        raise ProbeFailure('mcp_tool_failure')
    info = result.get('structuredContent')
    if info is None:
        try:
            info = json.loads(next(p['text'] for p in result['content']
                                   if isinstance(p, dict) and p.get('type') == 'text'))
        except (StopIteration, KeyError, TypeError, ValueError):
            raise ProbeFailure('engine_info_shape') from None
    if not isinstance(info, dict) or info.get('schema') != 'bh-engine-info/v2' or info.get('plugin') != 'bh-engine':
        raise ProbeFailure('engine_identity')
    return {'node': node['node'], 'state': 'PASS', 'branch': 'authenticated_engine_info',
            'package_version': info.get('package_version'), 'at': utc()}

def audit_window(path, since):
    if path is None or not path.is_file():
        return []
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, 'rb') as stream:
        st = os.fstat(stream.fileno())
        if not stat.S_ISREG(st.st_mode) or st.st_uid != os.getuid() or st.st_mode & 0o077:
            raise ProbeFailure('audit_permissions')
        start = max(0, st.st_size - MAX_RESPONSE)
        stream.seek(start)
        if start:
            stream.readline()
        lines = stream.read(MAX_RESPONSE).decode('utf-8', errors='replace').splitlines()
    # Router timestamps have whole-second precision; include the entire start second.
    since_at = datetime.fromisoformat(since).replace(microsecond=0)
    rows = []
    for line in lines:
        try:
            row = json.loads(line)
            if (row.get('schema') == 'bh/oauth-audit/v1' and isinstance(row.get('at'), str)
                    and datetime.fromisoformat(row['at']) >= since_at
                    and set(row) <= SAFE_AUDIT
                    and all(row.get(key) is None or isinstance(row[key], str) and re.fullmatch(r'[0-9a-f]{64}', row[key])
                            for key in ('client_hash', 'resource_hash'))
                    and isinstance(row.get('node'), str) and NODE.fullmatch(row['node'])
                    and isinstance(row.get('branch'), str) and re.fullmatch(r'[A-Za-z][A-Za-z0-9_]{0,95}', row['branch'])
                    and row.get('route', 'other') in {'token', 'authorize', 'register', 'claude', 'chatgpt', 'other'}
                    and (row.get('status') is None or type(row['status']) is int and 400 <= row['status'] <= 599)):
                rows.append(row)
        except (ValueError, TypeError, AttributeError):
            continue
    return rows[-100:]

def report(incident, directory, work, runner=subprocess.run):
    body = directory / 'BODY.zh-TW.md'
    if not body.exists():
        text = ('# BH connector canary failure\n\nNode: ' + incident['node'] + '\nBranch: ' +
                incident['branch'] + '\nEvidence: Work@' + socket.gethostname().split('.')[0] + ':' +
                str((directory / 'RESULT.json').relative_to(work)) + '\n\n' +
                'No token, key, helper value or server response is attached. Repair the original connector; '
                'do not replay an UNKNOWN submission.\n')
        fd = os.open(body, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as stream:
            stream.write(text); stream.flush(); os.fsync(stream.fileno())
    leaf = 'Raven.ConnectorCanary.' + incident['incident_id']
    commands = {
        'raven': ['bh', 'thread-notice', '--kind', 'Agent', '--recipient', 'Raven'],
        'po-heron': ['bh', 'thread-notice', '--kind', 'Heron', '--recipient', 'PO-Heron'],
        'wpt-card': ['bh', 'wpt-module-adapter', 'upsert-leaf', '--id', leaf,
                     '--parent', 'Raven.R131L39.ConnectorStatelessSelfEvo.20261111',
                     '--label', 'Connector canary: ' + incident['node'] + '/' + incident['branch'],
                     '--stage', 'Failure evidence retained; investigate original connector', '--status', 'ready',
                     '--owner', 'raven', '--writer', 'raven', '--agent', 'Raven',
                     '--work-kind', 'effect', '--evidence-path', str(directory / 'RESULT.json')],
    }
    receipts = {}
    for name, command in commands.items():
        intent = directory / (name + '.INTENT.json')
        receipt = directory / (name + '.RECEIPT.json')
        if receipt.exists():
            receipts[name] = private_json(receipt)
            continue
        if intent.exists():
            receipts[name] = {'state': 'UNKNOWN_NEEDS_RECONCILIATION'}
            continue
        if name != 'wpt-card':
            command += ['--sender', 'Raven', '--request-id', 'Raven.Canary.' + incident['incident_id'] + '.' + name,
                        '--topic', 'connector-canary-failure', '--notice-kind', 'NOTICE', '--body-file', str(body),
                        '--attachment', str(directory / 'RESULT.json')]
        save(intent, {'schema': 'bh/canary-notify-intent/v1', 'state': 'NEEDS_RECONCILE',
                      'incident_id': incident['incident_id'], 'target': name}, exclusive=True)
        try:
            result = runner(command, cwd=work, capture_output=True, text=True, timeout=40, check=False)
            # Motor output may include private error paths; retain only typed state
            # and deterministic receipt identity, never arbitrary stdout/stderr.
            try:
                value = json.loads(result.stdout)
            except (ValueError, TypeError):
                value = {}
            observation = {'returncode': result.returncode,
                           **{k: value[k] for k in ('state', 'message_id', 'zip_sha256', 'ok', 'reason_code') if k in value}}
        except (OSError, subprocess.TimeoutExpired):
            observation = {'state': 'UNKNOWN_NEEDS_RECONCILIATION'}
        save(receipt, observation, exclusive=True)
        receipts[name] = observation
    return receipts

def run(config, state, work, audit=None, allow_loopback=False, reporter=report):
    if not state.is_absolute() or not state.is_relative_to(work / '.bh'):
        raise ProbeFailure('state_scope')
    if state.is_symlink() or any(p.is_symlink() for p in state.parents if p != work.parent):
        raise ProbeFailure('state_symlink')
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    lock_fd = os.open(state / '.lock', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        fcntl.flock(lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        cfg = private_json(config)
        nodes, client = cfg['nodes'], cfg['client']
        if audit is None and cfg.get('audit') is not None:
            if not isinstance(cfg['audit'], str):
                raise ProbeFailure('audit_path_binding')
            audit = Path(cfg['audit']).expanduser()
            if not audit.is_absolute():
                raise ProbeFailure('audit_path_binding')
        if not nodes or len(nodes) > 16 or len({n['node'] for n in nodes}) != len(nodes):
            raise ProbeFailure('node_set')
        for node in nodes:
            if not NODE.fullmatch(node['node']):
                raise ProbeFailure('node_identity')
        if not all(isinstance(client.get(k), str) and client[k] for k in ('client_id', 'refresh_token')):
            raise ProbeFailure('client_binding')
        results = []
        for node in nodes:
            started = utc()
            active = state / (node['node'] + '.active.json')
            try:
                observed = probe(node, client, allow_loopback)
                if active.exists():
                    incident = private_json(active)
                    regression = {'schema': 'bh/connector-regression/v1', 'incident_id': incident['incident_id'],
                                  'node': node['node'], 'former_branch': incident['branch'],
                                  'probe': 'refresh_initialize_engine_info', 'expected': 'PASS', 'recovered_at': utc()}
                    path = state / ('regression-' + incident['incident_id'] + '.json')
                    if not path.exists():
                        save(path, regression, exclusive=True)
                    active.unlink()
                # Every subsequent tick exercises the exact same authenticated
                # positive flow for every recovered case on its original node.
                observed['regression_cases'] = sorted(p.stem for p in state.glob('regression-*.json')
                    if private_json(p)['node'] == node['node'])
            except ProbeFailure as error:
                observed = {'node': node['node'], 'state': 'FAIL', 'branch': error.branch,
                            'status': error.status, 'at': utc()}
                if active.exists():
                    incident = private_json(active)
                else:
                    ident = hashlib.sha256(encode(observed)).hexdigest()[:24]
                    incident = dict(observed, incident_id=ident)
                    save(active, incident, exclusive=True)
                directory = state / incident['incident_id']
                directory.mkdir(mode=0o700, exist_ok=True)
                if not (directory / 'RESULT.json').exists():
                    try:
                        audit_rows = audit_window(audit, started)
                        audit_state = 'COLLECTED' if audit is not None and audit.is_file() else 'NOT_AVAILABLE'
                    except (ProbeFailure, OSError, ValueError):
                        audit_rows, audit_state = [], 'READ_FAILED'
                    save(directory / 'RESULT.json', dict(incident, audit=audit_rows, audit_state=audit_state), exclusive=True)
                observed['incident_id'] = incident['incident_id']
                observed['notifications'] = reporter(incident, directory, work)
            results.append(observed)
        output = {'schema': 'bh/connector-canary/v1', 'at': utc(), 'results': results,
                  'state': 'PASS' if all(r['state'] == 'PASS' for r in results) else 'FAIL',
                  'credential_provisioned': False, 'cutover': False}
        save(state / 'latest.json', output)
        return output
    finally:
        os.close(lock_fd)

def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work-root', type=Path, default=Path(os.environ.get('WORK_ROOT', Path.home() / 'Work')))
    p.add_argument('--config', type=Path, required=True)
    p.add_argument('--state', type=Path)
    p.add_argument('--audit', type=Path)
    p.add_argument('--allow-loopback-test', action='store_true')
    a = p.parse_args()
    try:
        result = run(a.config, a.state or a.work_root / '.bh/sentinel-state/connector-canary',
                     a.work_root, a.audit, a.allow_loopback_test)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0 if result['state'] == 'PASS' else 1
    except (ProbeFailure, OSError, ValueError, KeyError, TypeError) as error:
        branch = error.branch if isinstance(error, ProbeFailure) else type(error).__name__
        print(json.dumps({'state': 'BLOCKED', 'branch': branch, 'credential_provisioned': False}))
        return 2

if __name__ == '__main__':
    raise SystemExit(main())
