# Hooks Structure Book

module: hooks
type: structure-book
schema_version: 1
owner: finch
last_audited: 2026-07-30
tier: 1
parent_manifest: `.bh/modules/MANIFEST.yaml`

## Purpose

Claude Code hook scripts that fire at lifecycle events. Each hook is a small bash/python program registered in `~/.claude/settings.json`. This module is **Tier-1** because hooks are the system entry points — they shape what agents see, what gets logged, and what gets escalated.

## Module layout

```
.bh/hooks/
├── aster-status-hook.sh         # Aster pane status injection at SessionStart
├── dispatch-format-lint.sh      # PreTool: block invalid dispatch format
├── persona-inject.sh            # SessionStart: inject per-cortex persona
├── pretool-memory-first.sh      # PreTool: ★OBSERVE only（★★【不】enforce —— 它從來沒擋過；★真 gate 已落地 `bh memory-first-topic-gate`，見下表）
├── posttool-ep-monitor-event.py # PostTool: active-agent EP event injection + next-tool ACK
├── touch-ledger.sh              # PostTool entry shim: streams raw event JSON to touch-ledger.py
├── touch-ledger.py              # PostTool streaming core: attribution ledger + session trust receipt
├── husk-stop-hook-codex.sh      # Codex Stop: inbox/checkup plus Aster-only global action close gate
├── save-session-id.sh           # SessionStart: log session id for tracing
├── wren-self-check-reminder.sh  # Lifecycle: periodic Wren self-check
├── wren_discord_pull.py         # DEPRECATED 2026-05-31: discord 永久停用 (dead no-op, severed from wiring)
├── hooks.operator-book.yaml     # this module's operator-book
├── hooks.structure-book.md      # this file
├── ../.opencode/plugins/bh-nerve-gate.js # repo-local OpenCode tool gate
└── hooks.wire-book.yaml         # wire registry
```

## Hook trigger map

```mermaid
graph LR
    SessionStart[SessionStart event]
    UserPromptSubmit[UserPromptSubmit event]
    PreToolUse[PreToolUse event]
    PostToolUse[PostToolUse event]
    Stop[Stop event]

    SessionStart --> PersonaInject[persona-inject.sh]
    SessionStart --> AsterStatus[aster-status-hook.sh]
    SessionStart --> SaveSession[save-session-id.sh]

    UserPromptSubmit -.->|DEPRECATED 2026-05-31 discord 停用| WrenDiscord[wren_discord_pull.py]
    UserPromptSubmit --> WrenSelfCheck[wren-self-check-reminder.sh]

    PreToolUse --> ICDLint[icd-format-lint.sh]
    PreToolUse --> DispatchLint[dispatch-format-lint.sh]
    PreToolUse --> MemoryFirst[pretool-memory-first.sh]
    PostToolUse --> EPMonitor[posttool-ep-monitor-event.py]
    Stop --> CodexHuskStop[husk-stop-hook-codex.sh]

    OpenCodeBefore[OpenCode tool.execute.before]
    OpenCodeBefore --> OpenCodeNerveGate[.opencode/plugins/bh-nerve-gate.js]
    OpenCodeNerveGate --> BhAdmission[bh opencode-bh-nerve-gate]
```

For Aster on Codex, `husk-stop-hook-codex.sh` consumes `.bh/scripts/aster-heartbeat-action-surface.py` and `proactive-next aster --peek`. It blocks only Aster close when substantive global work remains; heartbeat receipt rows and external recheck carriers are excluded from that decision.

## Hook execution model

```mermaid
graph TD
    Event[Claude Code lifecycle event fires]
    Settings[~/.claude/settings.json]
    Lookup[Lookup hooks registered for this event]
    Run[Run hook script]
    StdinEnv[Hook reads stdin + env vars from CC]
    Stdout[Hook writes stdout]
    ExitCode[Hook exits with code]
    Block{exit code != 0<br/>AND mode=block?}
    Continue[Continue event flow]
    Stop_event[Block event<br/>e.g. block prompt submission]

    Event --> Settings
    Settings --> Lookup
    Lookup --> Run
    Run --> StdinEnv
    StdinEnv --> Stdout
    Stdout --> ExitCode
    ExitCode --> Block
    Block -->|yes| Stop_event
    Block -->|no| Continue
```

## IR-no-syslog enforcement

```mermaid
graph LR
    Hook[Hook script]
    Decide{Logging needed?}
    OK[.bh/sentinel-log/<name>.log]
    BLOCK[/var/log/ OR logger]
    Antigen[bh-immune.sh nerve no-syslog<br/>FAIL + antigen]

    Hook --> Decide
    Decide -->|yes, BH-internal| OK
    Decide -->|NEVER| BLOCK
    BLOCK -.->|detected| Antigen
```

## Source of truth

| component | path | purpose |
|---|---|---|
| Settings registration | `~/.claude/settings.json` `hooks` key | maps event → script |
| Hook scripts | `.bh/hooks/*.sh` + `*.py` | executable surfaces; active/dead truth comes from registry + rendered live config, not directory count |
| Canonical registry | `Project/BH-skills/skills/system/skill-system-bh-cns/registry/hooks/registry.yaml` | platform/event/matcher source rendered by hook-adapter |
| Touch-ledger delivery chain | registry `touch-ledger` → `.bh/hooks/touch-ledger.sh` → `implementation_core: .bh/hooks/touch-ledger.py` | the shim is the platform-wired event target; the separately registered core consumes stdin without argv-size loss |
| CC hook latency policy | registry `timeout_cc*` / `hot_path_cc*` fields | the only source for direct bounded UserPromptSubmit/Stop observers; do not patch live config by hand |
| Canonical snapshots | `Project/BH-skills/skills/system/skill-system-bh-cns/registry/canonical-settings/` | generated platform templates |
| Log path | `.bh/sentinel-log/<hook>.log` (per hook) | IR-no-syslog compliant |
| Runtime parity audit | `bh hook-config-consistency-lint --json` + `bh cc-hook-runtime-parity-audit --json` | registry/template/live parity; prose drift still needs explicit audit |
| OpenCode project plugin | `.opencode/plugins/bh-nerve-gate.js` | auto-loaded project-local; no global config mutation |
| OpenCode gate policy | `.bh/config/opencode-bh-nerve-gate.json` | fail-closed schema + registry paths |
| OpenCode admission nerve | `.bh/scripts/nerve/opencode-bh-nerve-gate.py` | strict JSON decision; never executes candidate command |

## Test / CI

Codex file edits have two observable shapes: a first-class `apply_patch` event, or
code-mode's outer `exec` event whose JavaScript invokes `tools.apply_patch(...)`. The
touch-ledger matcher therefore covers `Bash|apply_patch|exec`. Bash retains
shell/generator parity; direct `apply_patch` supplies exact patch provenance; and the
`exec` path accepts only a statically recoverable literal patch. A detected dynamic or
unparseable nested patch marks the session provenance untrusted instead of guessing.

- `bash .bh/scripts/bh-immune.sh nerve no-syslog` — grep `.bh/hooks/` for syslog violations
- `bash .bh/scripts/bh-immune.sh nerve critical-scripts` — verify hook files exist
- Per-hook manual test: bash -x to trace execution with fake stdin
- `bh .bh/scripts/tests/cc-hook-latency-ledger-truth-ncs.py` — large Write payload, explicit ledger-untrusted receipt, bounded CC hot-path declarations

## Latency and provenance truth boundary

UserPromptSubmit must not wait on a general `bh` router cold/NFS tail. The registry therefore renders
only selected non-blocking observers as `BH_ROUTED=1 /usr/bin/timeout --foreground <seconds> …`, paired
with Claude Code's `timeout` field. `timeout` is an observable bounded failure, not permission to silently
drop a gate that is meant to block.

PostTool touch-ledger has the opposite contract: it may never fail a tool call, but it must preserve whether
its evidence is trustworthy. The stdin-streaming ledger core writes session-keyed receipts in a small
per-agent file under `.bh/sentinel-state/touch-ledger-health/`; a concurrent/resumed session cannot overwrite
another session's failure. `untrusted` makes sweep-in refuse a commit due to incomplete provenance; it must
say exactly that and never infer `you did not edit` from a failed recorder.

The delivery chain is deliberately declared at three machine-checkable layers: the CNS hook registry records
`implementation_core`, the hook wire-book records `target` plus `core`, and the nerve registry admits both
executables as tier-1. A bare Python core therefore cannot become an invisible active dependency merely because
the shell shim is the runtime hook target. `bh touch-ledger-registry-coverage-pat` verifies this declaration
against the CC and Codex renderers before a repair can claim the hook is wired.

## Object usage versus mutation ownership — R1148

`object-touch` is a separate path-only usage stream, not an authorship ledger.
Registry `object-touch` / `object-touch-cc-failure` deliver native CC/Codex
after-tool events to `.bh/hooks/object-touch.sh` and
`.bh/scripts/lib/object_touch.py`; CC failures use `PostToolUseFailure`.
Codex's native configuration is `hooks.PostToolUse[].hooks[]`, not the legacy
top-level array. Exact hook trust remains required by Codex; a configuration
hash alone does not prove its observer ran.

OMP uses `.bh/husk/omp/bh-object-touch/index.ts` on `tool_result`, with a
future-start sibling extension binding. It never replays a transcript or replaces
tool output. An existing process does not hot-load a newly discovered factory.
The real finite Raven OMP Read is recorded in
`.bh/TEMP/Raven/R1148-Touch-20261115/OMP-NATIVE-READ.json`; this does not attest
to CC/Codex callbacks or the current parent process loading the extension.

The common sink is node-local `.bh/sentinel-log/touch.jsonl`, schema
`bh/object-touch/v1`: UTC timestamp, actor, actual recording node, nerve, operation,
and path/confidence objects. Patch text is header-projected, including native
Codex `tool_input.command`; patch bodies are not shell-tokenized. Raw commands,
tool output, credentials and write bodies never become ledger fields. The
mutation-only `touch-ledger` and sweep-in trust protocol remain unchanged.

R1308 bounds the original reverse-attribution admission before selected Harness I/O.
The shell preserves a supplied `BH_HARNESS_ROOT` while cleaning freeform environment,
uses a group-wide finite timeout rather than foreground-only termination, and keeps
typed resolver UNKNOWN/errors visible. `pane-resolve --role <pane>` directly enters
the canonical host-qualified single-flight helper. A stuck P9 worker retains its
flock until actual kernel exit, so another tool callback cannot start another
blocked reverse read. UNKNOWN is recorded as UNKNOWN, never another seat or idle.
Actual manual path-only Read returned in1.647s with UNKNOWN/TIMEOUT and an UNKNOWN
sink; a natural post-edit hook also recorded UNKNOWN. This does not claim P9 recovery.



## Lineage notes

- 2026-05-25 Finch: initial structure-book (Tier-1 backfill per Finch-80 Q3=A + BH.Module.OnboardingCompleteness Q3)
- Pre-2026-05-12: Wren-CC outage incident traced to unconditional Stop hook firing Discord. Led to IR-wren-cc-self-mod-hook-discipline.
- 2026-05-19: persona-inject reorganized post `.tkt → .bh` migration; canonical-settings updated.
- **2026-05-27** P-Finch-106 v3 + Finch-108 v2 + Finch-113 batch land (Q10 三書 sync):
  - Cross-platform per NEW canon memory_id=20881 (Aster=Codex / Finch+Lark=cc / Wren=oc)
  - cc 5 hooks landed: session-briefing (Q2) + userprompt-idle-delta (Q3 new) + session-recap (Q5) + hook-fail-policy (Q7) + interoception-brief storm (Q8)
  - Q6 rename: wren_discord_pull → bh-discord-pull, wren-self-check-reminder → bh-self-check-reminder (1 週 backward-compat symlinks)
  - Finch-108 v2: BH-CNS hook registry `Project/BH-skills/skills/system/skill-system-bh-cns/registry/hooks/registry.yaml` + `hook-adapter.py` cc/codex/oc render
  - Finch-113 Q4: `pretool-hook-change-lint.sh` ICD pre-approval canon (warn-only 1 週 → blocker)
  - Canon doc: `.bh/docs/hook-event-data-contract.md` cross-platform event×data×platform matrix
  - Codex cutover 2026-06-03; OC TS plugin pending Finch-109 npm publish
- **2026-08-02** Shrike OOL leaf: OpenCode 1.18.11 project-local `tool.execute.before` gate landed. Exact Stop/terminal parity remains unsupported; unsupported command-shaped tool ids deny explicitly rather than silently bypass. NCS and isolation receipt are tracked under the Shrike OOL evidence path.

## Cross-platform matrix snapshot (post 2026-05-27 batch)

| Hook | Claude Code (cc) | Codex (Aster) | OpenCode (Wren) |
|---|---|---|---|
| persona-inject | ✓ SessionStart+UserPromptSubmit | ✓ same | ⏳ Finch-109 |
| session-briefing | ✓ SessionStart+PreCompact | ⏳ Finch-108 cutover | ⏳ Finch-109 |
| session-recap | ✓ Stop | ⏳ Finch-108 cutover | ⏳ Finch-109 |
| pretool-memory-first | ⚠ PreToolUse — ★**INFORMATIONAL / fail-open**（★★【不是】fail-closed：所有路徑 `exit 0`，它從來沒有擋過任何東西；只觀察 Bash/Read/Grep/Glob，★不含 Write/Edit） | ⛔ **結構上管不到 Codex 席**（Aster/Owl/Raven/Shrike 跑 Codex，這是 Claude 的 tool-layer hook） | ★2026-07-17：真 gate 已落地於神經層——`bh memory-first-topic-gate`（`.bh/scripts/icd/memory-first-topic-gate.py`），wired 進 `bh icd create`/`request-review`（`.bh/scripts/icd.sh`），runtime-agnostic（cc/codex 同路徑）。Arthur P-finch-537 Q1=D, memory:42193。本 hook 保留為 early-warning，非權威來源 |
| pretool-bare-nerve-log | ✓ PreToolUse (fail-closed IR) | ⏳ verify Codex support | ⏳ Finch-109 |
| opencode-bh-nerve-gate | n/a | n/a | ✓ `tool.execute.before` for `bash` (project-local, fail-closed) |
| pretool-hook-change-lint | ✓ PreToolUse (Edit/Write) | ⏳ Finch-108 cutover | ⏳ Finch-109 |
| interoception-brief | ✓ PostToolUse + storm | ⏳ verify Codex support | ⏳ Finch-109 |
| bh-discord-pull | ✗ DEPRECATED 2026-05-31 (discord 永久停用) | ✗ | ✗ |
| bh-self-check-reminder | ✓ UserPromptSubmit | ⏳ Finch-108 cutover | ⏳ Finch-109 |
| userprompt-idle-delta | ✓ UserPromptSubmit | ⏳ Finch-108 cutover | ⏳ Finch-109 |
| aster-status-hook | n/a | ✓ SessionStart+Stop (Aster-only) | n/a |
| save-session-id | ✓ SessionStart | ⏳ Finch-108 cutover | ⏳ Finch-109 |

## Semantic endpoint dependency

Session briefing and interoception do not derive Herdr identity from the kernel hostname. Both
consume the core semantic endpoint adapter. On physical host `node-a`, the displayed/queried session
is `dev_arthur`; an invalid explicit binding yields unknown sensor data without blocking the user
hook event.
