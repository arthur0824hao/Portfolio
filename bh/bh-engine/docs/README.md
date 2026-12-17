# bh.engine — sole husk install, hot-plug components

Husks install **only** this engine. Hook components come from the exact,
parent-tracked default declared in `.bh/engine/registry-source.json`:

- `plugins/bh-cns/skills/skill-system-bh-cns/registry/hooks/registry.yaml`
- `.bh/engine/components.overlay.yaml`

They are read **on every event**. Enable/disable/add a hook in YAML; the next
event picks it up. Optional `Project/skills` hydration is never an implicit
registry source; tests and operators may replace the default registry and its
overlay only with the explicit `--registry` argument. Relative override paths
resolve from `WORK_ROOT`. Invalid default sources emit a typed diagnostic and
preserve the husk entrypoint's fail-open behavior without falling back to
another path. Invalid explicit overrides fail closed with exit code 2 and also
never fall back. Per-component `fail_mode` remains authoritative after a
registry loads.

Prompt/persona composition is not yet an engine registry component; it remains
owned by the existing injection wire and persona injector. Do not re-bake
`~/.claude/settings.json`.

The Pi husk resolves its bundled `jiti` loader relative to the real Pi
entrypoint, including a symlinked `pi` executable. `BH_PI_ENTRYPOINT` is an
explicit fallback for embedded/test hosts whose process entrypoint is not Pi.
No host-specific package-manager path belongs in the husk or its PATs.

```bash
bh engine-husk-install --husk cc
bh engine-husk-install --husk codex
bh engine-husk-install --husk pi
bh engine-husk-install --husk opencode
bh engine-dispatch --husk opencode --event SessionStart --list-components
```

The OpenCode husk is a single user-plugin symlink. It translates native
`session`, `chat.message`, `tool.execute`, permission, and compaction hooks into
the shared `SessionStart`, `UserPromptSubmit`, `PreToolUse`, `PostToolUse`,
`PermissionRequest`, `PreCompact`, and `Stop` vocabulary. It contains no
component policy: registry changes are visible on the next event.

OpenCode project plugins under `.opencode/plugins/` are auto-discovered runtime
surfaces; installing the user husk does not own, remove, or silently consolidate
them. `engine-husk-install --husk opencode --dry-run` emits a read-only JSON
plan with the exact current project-plugin-set digest. A real install fails
closed until that digest is supplied with `--ack-project-plugin-set`, then
writes a mode-0600 transaction receipt under the user's state root and verifies
the exact symlink. `--rollback RECEIPT` restores the prior file/symlink/absence
only when the destination still matches the receipt-installed symlink. Planning
and source acceptance do not imply live activation, plugin semantic parity, or
statusline ownership; live install/reload remains a separate operator effect.

Do not treat Swift panes as an experimental trial surface.

## Git-object plane (`.bh/engine/requests/`, `bh-engine-git-ingress.py`)

Separate from the husk registry above: `.bh/engine/requests/` and `.bh/engine/schema/` are the
**git-object plane** for reaching any bh.machine through bh-engine with zero calls to GitHub's REST/API
surface (Arthur's rule; authority = local git objects, never a queried control plane). A JSON file
committed to `.bh/engine/requests/*.json` on `main` is read straight out of git objects by
`bh-engine-git-ingress.py` (`.bh/scripts/bh-engine/bh-engine-git-ingress.py`, run as a systemd --user
service on the cluster prime, node-c, per
`.bh/scripts/bh-engine/bh-engine-git-ingress.service`) and — once validated — enqueued into the same
`bh_engine.actions` bus the Workbench router's `POST /api/bh-engine/actions` writes to, for that
machine's own `bh-engine-sentinel.py` to claim and execute. Results and a live sensor snapshot
(`sensor/latest.json`) are published to a separate, history-free `bh-engine/results` branch (one amended
commit, force-pushed every ~30s tick), readable over a plain raw-file fetch.

See `.bh/engine/requests/README.md` for the ChatGPT-facing submission protocol, and
`.bh/engine/schema/bh-engine-request.v1.json` for the request schema. This plane has no execution surface
of its own — it only ever talks to git objects (fetch/show, SSH transport) and to the `bh_engine` schema
in the `Work-memory` database; every actual effect still runs inside the closed verb set
`bh-engine-sentinel.py` already enforces.

**Reading results**: this repo is PRIVATE, so a plain `raw.githubusercontent.com` fetch against
`bh-engine/results` 404s for ChatGPT (it cannot authenticate to GitHub). Read the same
results/sensor data instead through the public Workbench's token-authenticated
`/api/v2/engine/*` surface (`.bh/Workbench/website/backend/v2/engine_read.py`):
`https://<PRIVATE_HOST>/api/v2/engine/sensor?token=<READ_TOKEN>` and
`.../api/v2/engine/results/<request_id>?token=<READ_TOKEN>` — see
`.bh/engine/requests/README.md`'s "How to read results" for the full endpoint list and the auth
contract (a shared token Arthur hands to ChatGPT out-of-band, never committed). The
`bh-engine/results` branch itself remains the durable, authoritative copy of this data (Arthur's
zero-GitHub-API rule for the ingress/egress path is unaffected — the read surface above talks to
the local results worktree on disk, never to GitHub, and needs no GitHub credentials of its own).

### Operator install (node-c only — not run automatically by this repo)

```bash
mkdir -p ~/.config/systemd/user
cp .bh/scripts/bh-engine/bh-engine-git-ingress.service ~/.config/systemd/user/
# Optional: PG overrides only if the default `host=<IP> dbname=Work-memory` connection needs them.
#   printf 'WORKBENCH_DB_USER=...\nWORKBENCH_DB_PASSWORD=...\n' > ~/.config/bh-engine/git-ingress.env
systemctl --user daemon-reload
systemctl --user enable --now bh-engine-git-ingress.service
systemctl --user status bh-engine-git-ingress.service
journalctl --user -u bh-engine-git-ingress.service -f   # or: tail -f ~/.local/state/bh/bh-engine/git-ingress/service.log
```

One-shot dry run before enabling the resident (safe: `--once` ticks exactly once and exits):

```bash
python3 .bh/scripts/bh-engine/bh-engine-git-ingress.py --once
```
