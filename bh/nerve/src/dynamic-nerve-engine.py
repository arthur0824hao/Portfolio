#!/usr/bin/env python3
"""Opt-in prototype for a typed, identity-fenced BH nerve recipe.

This file is deliberately a library-first prototype.  It is not registered in the
BH dispatcher and it does not install a hook, cron entry, service, pane motor, or
database writer.  The only delivery side effect it knows how to perform is an
Agent Thread NOTICE via ``bh thread-notice`` (the retired inbox writer is gone,
mem68374), using the engine receipt id as the Thread request-id.  A caller may therefore use it from a PostToolUse flow
without creating a second transport.

Recipe shape (``bh.dynamic-nerve-recipe/v1``)::

    {
      "schema": "bh.dynamic-nerve-recipe/v1",
      "recipe_id": "fixture.nerve",
      "generation": 4,
      "source": "fixture.sensor",
      "center": {"id": "center-a", "active": false},
      "event": {
        "id": "event-17",
        "kind": "pain",
        "summary": "worker needs attention",
        "payload": {"where": "probe"}
      },
      "dedupe": {"key": "worker-probe-17", "cooldown_seconds": 60},
      "steps": [
        {"type": "summary", "items": ["probe failed", "retryable"], "limit": 3},
        {"type": "callback", "target": "finch", "message_type": "fyi",
         "priority": "normal", "message": "inspect the bounded probe",
         "max_attempts": 2, "retry_after_seconds": 30}
      ]
    }

The engine has three important safety properties:

* ``recipe_id + center_id + source + callback route`` form an identity fence;
  a different identity cannot reuse an existing state file.
* generations are monotonic; a lower-generation recipe is rejected before state
  mutation, and event fingerprints reject same-key/different-payload conflicts.
* an inactive callback has one deterministic receipt id.  A retry may call the
  Thread transport again after its retry window, but the content-addressed Thread
  message id makes the retry ALREADY_PRESENT, so the durable Thread is at-most-once.  An ACK is a typed
  receipt consumed by :meth:`DynamicNerveEngine.acknowledge`; the engine never
  invents a pane or network ACK transport.
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import fcntl
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Protocol, Sequence


RECIPE_SCHEMA = "bh.dynamic-nerve-recipe/v1"
STATE_SCHEMA = "bh.dynamic-nerve-state/v1"
RECEIPT_SCHEMA = "bh.dynamic-nerve-receipt/v1"
ACK_SCHEMA = "bh.dynamic-nerve-ack/v1"
MAX_SUMMARY_ITEMS = 20
MAX_SUMMARY_BYTES = 4096
MAX_STATE_EVENTS = 128
MAX_RECIPE_BYTES = 128 * 1024
SAFE_ID = re.compile(r"^[A-Za-z0-9_.:-]+$")
MESSAGE_TYPES = {"milestone", "blocker", "question", "fyi", "directive-ack"}
PRIORITIES = {"urgent", "normal", "low"}


class RecipeError(ValueError):
    """A recipe is malformed or violates the bounded typed contract."""


class EngineError(RuntimeError):
    """A persisted engine surface is unreadable or internally inconsistent."""


class CallbackTransport(Protocol):
    def deliver(
        self, recipe: "Recipe", receipt_id: str, ack_id: str, body: str
    ) -> "DeliveryResult":
        ...


@dataclass(frozen=True)
class DeliveryResult:
    accepted: bool
    durable: bool
    detail: str
    raw: str = ""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha(value: Any, length: int = 32) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()[:length]


def _now_iso(epoch: float) -> str:
    return dt.datetime.fromtimestamp(epoch, dt.timezone.utc).isoformat().replace("+00:00", "Z")


def _string(value: Any, field: str, *, max_len: int, safe: bool = False) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RecipeError(f"{field} must be a non-empty string")
    if len(value) > max_len:
        raise RecipeError(f"{field} exceeds {max_len} characters")
    if "\x00" in value:
        raise RecipeError(f"{field} contains NUL")
    if safe and not SAFE_ID.fullmatch(value):
        raise RecipeError(f"{field} contains unsupported characters")
    return value


def _integer(value: Any, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise RecipeError(f"{field} must be an integer")
    if value < minimum or value > maximum:
        raise RecipeError(f"{field} must be between {minimum} and {maximum}")
    return value


def _item(value: Any, field: str) -> str | dict[str, str]:
    if isinstance(value, str):
        return _string(value, field, max_len=512)
    if isinstance(value, dict):
        if set(value) - {"label", "value"}:
            raise RecipeError(f"{field} object may only contain label and value")
        label = _string(value.get("label"), f"{field}.label", max_len=160)
        item_value = _string(value.get("value"), f"{field}.value", max_len=320)
        return {"label": label, "value": item_value}
    raise RecipeError(f"{field} must be a string or {{label,value}} object")


@dataclass(frozen=True)
class CallbackSpec:
    target: str
    message_type: str
    priority: str
    message: str
    max_attempts: int
    retry_after_seconds: int

    @classmethod
    def from_step(cls, step: Mapping[str, Any], index: int) -> "CallbackSpec":
        prefix = f"steps[{index}]"
        target = _string(step.get("target"), f"{prefix}.target", max_len=80, safe=True).lower()
        message_type = _string(
            step.get("message_type", "fyi"), f"{prefix}.message_type", max_len=40, safe=True
        )
        if message_type not in MESSAGE_TYPES:
            raise RecipeError(f"{prefix}.message_type must be one of {sorted(MESSAGE_TYPES)}")
        priority = _string(step.get("priority", "normal"), f"{prefix}.priority", max_len=20, safe=True)
        if priority not in PRIORITIES:
            raise RecipeError(f"{prefix}.priority must be one of {sorted(PRIORITIES)}")
        message = _string(step.get("message"), f"{prefix}.message", max_len=2000)
        max_attempts = _integer(step.get("max_attempts", 2), f"{prefix}.max_attempts", minimum=1, maximum=5)
        retry_after = _integer(
            step.get("retry_after_seconds", 60),
            f"{prefix}.retry_after_seconds",
            minimum=1,
            maximum=86_400,
        )
        return cls(target, message_type, priority, message, max_attempts, retry_after)


@dataclass(frozen=True)
class Recipe:
    schema: str
    recipe_id: str
    generation: int
    source: str
    center_id: str
    center_active: bool
    event_id: str
    event_kind: str
    event_summary: str
    event_payload: Any
    dedupe_key: str
    cooldown_seconds: int
    summary_items: tuple[str | dict[str, str], ...]
    summary_limit: int
    callback: CallbackSpec | None

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any]) -> "Recipe":
        if not isinstance(raw, Mapping):
            raise RecipeError("recipe root must be an object")
        if raw.get("schema") != RECIPE_SCHEMA:
            raise RecipeError(f"schema must be {RECIPE_SCHEMA}")
        recipe_id = _string(raw.get("recipe_id"), "recipe_id", max_len=120, safe=True)
        generation = _integer(raw.get("generation"), "generation", minimum=0, maximum=2**63 - 1)
        source = _string(raw.get("source"), "source", max_len=120, safe=True)

        center = raw.get("center")
        if not isinstance(center, Mapping):
            raise RecipeError("center must be an object")
        center_id = _string(center.get("id"), "center.id", max_len=120, safe=True)
        if not isinstance(center.get("active"), bool):
            raise RecipeError("center.active must be a boolean")
        center_active = bool(center["active"])

        event = raw.get("event")
        if not isinstance(event, Mapping):
            raise RecipeError("event must be an object")
        event_id = _string(event.get("id"), "event.id", max_len=160, safe=True)
        event_kind = _string(event.get("kind"), "event.kind", max_len=80, safe=True)
        event_summary = _string(event.get("summary"), "event.summary", max_len=1000)
        event_payload = event.get("payload", {})
        try:
            _canonical(event_payload)
        except (TypeError, ValueError) as exc:
            raise RecipeError(f"event.payload must be JSON-serializable: {exc}") from exc

        dedupe = raw.get("dedupe")
        if not isinstance(dedupe, Mapping):
            raise RecipeError("dedupe must be an object")
        dedupe_key = _string(dedupe.get("key"), "dedupe.key", max_len=200, safe=True)
        cooldown = _integer(
            dedupe.get("cooldown_seconds", 60),
            "dedupe.cooldown_seconds",
            minimum=0,
            maximum=86_400,
        )

        steps = raw.get("steps")
        if not isinstance(steps, list) or not steps:
            raise RecipeError("steps must be a non-empty list")
        summary_items: list[str | dict[str, str]] = []
        summary_limit = 3
        callback: CallbackSpec | None = None
        for index, step in enumerate(steps):
            if not isinstance(step, Mapping):
                raise RecipeError(f"steps[{index}] must be an object")
            step_type = _string(step.get("type"), f"steps[{index}].type", max_len=30, safe=True)
            if step_type == "summary":
                if summary_items:
                    raise RecipeError("recipe may contain only one summary step")
                raw_items = step.get("items", [event_summary])
                if not isinstance(raw_items, list):
                    raise RecipeError(f"steps[{index}].items must be a list")
                if len(raw_items) > 100:
                    raise RecipeError("summary step is limited to 100 source items")
                summary_items = [_item(item, f"steps[{index}].items[{i}]") for i, item in enumerate(raw_items)]
                summary_limit = _integer(
                    step.get("limit", 3),
                    f"steps[{index}].limit",
                    minimum=1,
                    maximum=MAX_SUMMARY_ITEMS,
                )
            elif step_type == "callback":
                if callback is not None:
                    raise RecipeError("recipe may contain only one callback step")
                callback = CallbackSpec.from_step(step, index)
            else:
                raise RecipeError(f"steps[{index}].type unsupported: {step_type}")
        if not summary_items:
            summary_items = [event_summary]

        return cls(
            schema=RECIPE_SCHEMA,
            recipe_id=recipe_id,
            generation=generation,
            source=source,
            center_id=center_id,
            center_active=center_active,
            event_id=event_id,
            event_kind=event_kind,
            event_summary=event_summary,
            event_payload=event_payload,
            dedupe_key=dedupe_key,
            cooldown_seconds=cooldown,
            summary_items=tuple(summary_items),
            summary_limit=summary_limit,
            callback=callback,
        )

    @property
    def identity_fence(self) -> str:
        return _sha(
            {
                "schema": self.schema,
                "recipe_id": self.recipe_id,
                "center_id": self.center_id,
                "source": self.source,
                "callback": (
                    {
                        "target": self.callback.target,
                        "message_type": self.callback.message_type,
                        "priority": self.callback.priority,
                    }
                    if self.callback
                    else None
                ),
            }
        )

    @property
    def event_hash(self) -> str:
        return _sha(
            {
                "event_id": self.event_id,
                "event_kind": self.event_kind,
                "event_summary": self.event_summary,
                "event_payload": self.event_payload,
                "summary_items": self.summary_items,
                "callback_message": self.callback.message if self.callback else None,
            }
        )

    @property
    def receipt_id(self) -> str:
        return f"dne-{self.identity_fence}-{self.generation}-{_sha(self.dedupe_key, 16)}"

    @property
    def ack_id(self) -> str:
        return f"ack-{self.receipt_id}"


class ThreadTransport:
    """Adapter over ``bh thread-notice`` (Agent Thread NOTICE); never a second transport.

    The retired callosum inbox writer is gone (mem68374).  Thread needs a registered Agent
    sender: ``sender`` or ``INBOX_FROM``; without one the callback is BLOCKED, never sent
    under an invented identity.  ``request_id`` is the engine receipt id, so a retry of the
    same callback is ``ALREADY_PRESENT`` (content-addressed message id) - the durable Thread
    stays at-most-once.  ``command`` is injectable for hermetic PATs.
    """

    SUCCESS = ("DELIVERED", "ALREADY_PRESENT")

    def __init__(
        self,
        work_root: Path,
        *,
        sender: str | None = None,
        command: Sequence[str] | None = None,
        timeout_seconds: int = 60,
        environment: Mapping[str, str] | None = None,
    ) -> None:
        self.work_root = Path(work_root).resolve()
        self.sender = sender
        self.command = list(command or ("bh", "thread-notice"))
        self.timeout_seconds = timeout_seconds
        self.environment = dict(environment or {})

    def deliver(self, recipe: Recipe, receipt_id: str, ack_id: str, body: str) -> DeliveryResult:
        env = os.environ.copy()
        env.update(self.environment)
        sender = (self.sender or env.get("INBOX_FROM", "")).strip()
        target = recipe.callback.target if recipe.callback else ""
        if not sender or not target:
            return DeliveryResult(False, False, "BLOCKED: registered Agent sender (INBOX_FROM) and callback target required")
        try:
            with tempfile.TemporaryDirectory(prefix="dynamic-nerve-thread-") as tmp:
                body_file = Path(tmp) / "BODY.zh-TW.md"
                body_file.write_text(body, encoding="utf-8")
                proc = subprocess.run(
                    [*self.command, "--kind", "Agent", "--recipient", target, "--sender", sender,
                     "--request-id", receipt_id, "--topic", "dynamic-nerve",
                     "--notice-kind", "NOTICE", "--body-file", str(body_file)],
                    text=True,
                    capture_output=True,
                    timeout=self.timeout_seconds,
                    env=env,
                    cwd=str(self.work_root),
                    check=False,
                )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return DeliveryResult(False, False, f"thread-notice invocation failed: {type(exc).__name__}: {exc}")
        raw = (proc.stdout or "") + (proc.stderr or "")
        try:
            receipt = json.loads(proc.stdout or "{}")
        except json.JSONDecodeError:
            receipt = {}
        accepted = (proc.returncode == 0 and isinstance(receipt, dict)
                    and receipt.get("state") in self.SUCCESS and receipt.get("recipient") == target)
        durable = accepted and bool(receipt.get("path")) and bool(receipt.get("sha256"))
        detail = (f"thread {receipt.get('state')} readback verified" if durable
                  else f"thread-notice rc={proc.returncode}; delivery/readback not verified")
        return DeliveryResult(accepted and durable, durable, detail, raw[-2000:])


def _atomic_json(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(value, handle, ensure_ascii=False, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass


def _append_jsonl(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(_canonical(value) + "\n")
        handle.flush()
        os.fsync(handle.fileno())


@contextlib.contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)


class DynamicNerveEngine:
    """Evaluate one recipe at a time with durable state and receipt evidence."""

    def __init__(
        self,
        work_root: Path,
        *,
        transport: CallbackTransport | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.work_root = Path(work_root).resolve()
        self.state_dir = self.work_root / ".bh" / "sentinel-state" / "dynamic-nerve"
        self.receipt_path = self.work_root / ".bh" / "sentinel-log" / "dynamic-nerve" / "receipts.jsonl"
        self.lock_dir = self.state_dir / "locks"
        self.transport = transport or ThreadTransport(self.work_root)
        self.clock = clock or time.time

    def _state_path(self, recipe_id: str) -> Path:
        return self.state_dir / f"{recipe_id}.json"

    def _load_state(self, path: Path) -> dict[str, Any] | None:
        if not path.exists():
            return None
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise EngineError(f"state unreadable: {path}: {exc}") from exc
        if not isinstance(value, dict) or value.get("schema") != STATE_SCHEMA:
            raise EngineError(f"state schema invalid: {path}")
        if not isinstance(value.get("identity_fence"), str) or not SAFE_ID.fullmatch(value["identity_fence"]):
            raise EngineError(f"state identity fence invalid: {path}")
        generation = value.get("generation")
        if isinstance(generation, bool) or not isinstance(generation, int) or generation < 0:
            raise EngineError(f"state generation invalid: {path}")
        events = value.get("events")
        if not isinstance(events, dict) or any(not isinstance(key, str) or not isinstance(event, dict) for key, event in events.items()):
            raise EngineError(f"state events invalid: {path}")
        return value

    def _new_state(self, recipe: Recipe, now: float) -> dict[str, Any]:
        return {
            "schema": STATE_SCHEMA,
            "recipe_id": recipe.recipe_id,
            "identity_fence": recipe.identity_fence,
            "center_id": recipe.center_id,
            "source": recipe.source,
            "generation": recipe.generation,
            "status": "active",
            "events": {},
            "created_at": _now_iso(now),
            "updated_at": _now_iso(now),
        }

    def _receipt(self, recipe: Recipe, outcome: str, now: float, **extra: Any) -> dict[str, Any]:
        result: dict[str, Any] = {
            "schema": RECEIPT_SCHEMA,
            "receipt_id": recipe.receipt_id,
            "ack_id": recipe.ack_id,
            "identity_fence": recipe.identity_fence,
            "recipe_id": recipe.recipe_id,
            "generation": recipe.generation,
            "event_id": recipe.event_id,
            "dedupe_key": recipe.dedupe_key,
            "outcome": outcome,
            "ts": _now_iso(now),
        }
        result.update(extra)
        return result

    def _write_decision(self, recipe: Recipe, state: dict[str, Any], event: dict[str, Any], receipt: dict[str, Any]) -> None:
        event["last_outcome"] = receipt["outcome"]
        event["last_action_at"] = float(self.clock())
        event["last_receipt_id"] = recipe.receipt_id
        state["events"][recipe.dedupe_key] = event
        if len(state["events"]) > MAX_STATE_EVENTS:
            ordered = sorted(
                state["events"].items(),
                key=lambda item: float(item[1].get("last_action_at", 0)),
                reverse=True,
            )[:MAX_STATE_EVENTS]
            state["events"] = dict(ordered)
        state["updated_at"] = _now_iso(float(self.clock()))
        _atomic_json(self._state_path(recipe.recipe_id), state)
        _append_jsonl(self.receipt_path, receipt)

    def _bounded_summary(self, recipe: Recipe) -> dict[str, Any]:
        all_items = list(recipe.summary_items)
        selected = all_items[: recipe.summary_limit]
        while selected and len(_canonical(selected).encode("utf-8")) > MAX_SUMMARY_BYTES:
            selected.pop()
        return {
            "items": selected,
            "source_count": len(all_items),
            "emitted_count": len(selected),
            "truncated": len(selected) < len(all_items),
            "max_items": recipe.summary_limit,
        }

    def _callback_body(self, recipe: Recipe, summary: Mapping[str, Any]) -> str:
        callback = recipe.callback
        if callback is None:
            raise EngineError("callback body requested without callback step")
        payload = {
            "schema": "bh.dynamic-nerve-callback/v1",
            "recipe_id": recipe.recipe_id,
            "identity_fence": recipe.identity_fence,
            "generation": recipe.generation,
            "event_id": recipe.event_id,
            "receipt_id": recipe.receipt_id,
            "ack_id": recipe.ack_id,
            "message": callback.message,
            "summary": summary,
        }
        return "[dynamic-nerve callback]\n" + _canonical(payload)

    def _blocked(self, recipe: Recipe, outcome: str, now: float, **extra: Any) -> dict[str, Any]:
        receipt = self._receipt(recipe, outcome, now, **extra)
        _append_jsonl(self.receipt_path, receipt)
        return {"status": outcome, "receipt": receipt}

    def process(self, raw_recipe: Mapping[str, Any] | Recipe, *, deliver: bool = False) -> dict[str, Any]:
        try:
            recipe = raw_recipe if isinstance(raw_recipe, Recipe) else Recipe.from_mapping(raw_recipe)
        except RecipeError as exc:
            return {"status": "rejected", "reason": "malformed_recipe", "error": str(exc)}

        now = float(self.clock())
        state_path = self._state_path(recipe.recipe_id)
        lock_path = self.lock_dir / f"{recipe.identity_fence}.lock"
        with _file_lock(lock_path):
            try:
                state = self._load_state(state_path)
            except EngineError as exc:
                return {"status": "blocked", "reason": "state_unreadable", "error": str(exc)}

            if state is None:
                state = self._new_state(recipe, now)
            else:
                if state.get("identity_fence") != recipe.identity_fence:
                    return self._blocked(
                        recipe,
                        "identity_conflict",
                        now,
                        existing_identity_fence=state.get("identity_fence"),
                    )
                current_generation = state.get("generation")
                if isinstance(current_generation, bool) or not isinstance(current_generation, int):
                    return self._blocked(recipe, "state_generation_invalid", now)
                if state.get("status") == "teardown":
                    return self._blocked(recipe, "teardown", now, teardown_at=state.get("teardown_at"))
                if recipe.generation < current_generation:
                    return self._blocked(
                        recipe,
                        "stale_generation",
                        now,
                        current_generation=current_generation,
                    )
                if recipe.generation > current_generation:
                    state["generation"] = recipe.generation
                    state["events"] = {}
                    state["status"] = "active"

            prior = state.get("events", {}).get(recipe.dedupe_key)
            if prior is not None and prior.get("event_hash") != recipe.event_hash:
                return self._blocked(recipe, "event_conflict", now, existing_event_hash=prior.get("event_hash"))

            summary = self._bounded_summary(recipe)
            if recipe.center_active:
                if prior is not None and now - float(prior.get("last_action_at", 0)) < recipe.cooldown_seconds:
                    receipt = self._receipt(
                        recipe,
                        "cooldown",
                        now,
                        retry_after_seconds=recipe.cooldown_seconds,
                        summary=summary,
                    )
                    _append_jsonl(self.receipt_path, receipt)
                    return {"status": "cooldown", "summary": summary, "receipt": receipt}
                event = {
                    "event_hash": recipe.event_hash,
                    "attempts": int(prior.get("attempts", 0)) if prior else 0,
                    "callback_attempts": int(prior.get("callback_attempts", 0)) if prior else 0,
                    "acknowledged": bool(prior.get("acknowledged", False)) if prior else False,
                    "summary": summary,
                }
                receipt = self._receipt(recipe, "active_summary", now, summary=summary, transport="none")
                self._write_decision(recipe, state, event, receipt)
                return {"status": "active_summary", "summary": summary, "receipt": receipt}

            if recipe.callback is None:
                return self._blocked(recipe, "callback_missing", now)

            if prior is not None and prior.get("acknowledged"):
                receipt = self._receipt(recipe, "acked", now, attempts=prior.get("callback_attempts", 0))
                _append_jsonl(self.receipt_path, receipt)
                return {"status": "acked", "receipt": receipt}

            callback_attempts = int(prior.get("callback_attempts", 0)) if prior else 0
            if prior is not None and callback_attempts >= recipe.callback.max_attempts:
                receipt = self._receipt(
                    recipe,
                    "retry_exhausted",
                    now,
                    attempts=callback_attempts,
                    max_attempts=recipe.callback.max_attempts,
                )
                _append_jsonl(self.receipt_path, receipt)
                return {"status": "retry_exhausted", "receipt": receipt}

            next_retry_at = float(prior.get("next_retry_at", 0)) if prior else 0
            if prior is not None and now < next_retry_at:
                receipt = self._receipt(
                    recipe,
                    "retry_deferred",
                    now,
                    attempts=callback_attempts,
                    next_retry_at=next_retry_at,
                )
                _append_jsonl(self.receipt_path, receipt)
                return {"status": "retry_deferred", "receipt": receipt}

            if not deliver:
                receipt = self._receipt(recipe, "delivery_ready", now, summary=summary, transport="thread-notice")
                _append_jsonl(self.receipt_path, receipt)
                return {"status": "delivery_ready", "summary": summary, "receipt": receipt}

            event = {
                "event_hash": recipe.event_hash,
                "attempts": int(prior.get("attempts", 0)) if prior else 0,
                "callback_attempts": callback_attempts + 1,
                "acknowledged": False,
                "summary": summary,
                "next_retry_at": now + recipe.callback.retry_after_seconds,
                "delivery_status": "sending",
            }
            sending_receipt = self._receipt(
                recipe,
                "delivery_attempt",
                now,
                attempt=callback_attempts + 1,
                transport="thread-notice",
            )
            self._write_decision(recipe, state, event, sending_receipt)

            result = self.transport.deliver(recipe, recipe.receipt_id, recipe.ack_id, self._callback_body(recipe, summary))
            event["delivery_status"] = "delivered" if result.accepted else "failed"
            event["last_delivery_detail"] = result.detail
            event["next_retry_at"] = now + recipe.callback.retry_after_seconds
            outcome = "delivered" if result.accepted else "delivery_failed"
            receipt = self._receipt(
                recipe,
                outcome,
                now,
                attempt=callback_attempts + 1,
                transport="thread-notice",
                durable=result.durable,
                detail=result.detail,
                raw=result.raw,
            )
            self._write_decision(recipe, state, event, receipt)
            return {"status": outcome, "summary": summary, "receipt": receipt, "delivery": result.__dict__}

    def acknowledge(self, raw_ack: Mapping[str, Any]) -> dict[str, Any]:
        try:
            if not isinstance(raw_ack, Mapping) or raw_ack.get("schema") != ACK_SCHEMA:
                raise RecipeError(f"schema must be {ACK_SCHEMA}")
            recipe_id = _string(raw_ack.get("recipe_id"), "ack.recipe_id", max_len=120, safe=True)
            receipt_id = _string(raw_ack.get("receipt_id"), "ack.receipt_id", max_len=180, safe=True)
            identity_fence = _string(raw_ack.get("identity_fence"), "ack.identity_fence", max_len=64, safe=True)
            generation = _integer(raw_ack.get("generation"), "ack.generation", minimum=0, maximum=2**63 - 1)
        except RecipeError as exc:
            return {"status": "rejected", "reason": "malformed_ack", "error": str(exc)}
        path = self._state_path(recipe_id)
        lock_path = self.lock_dir / f"{identity_fence}.lock"
        now = float(self.clock())
        with _file_lock(lock_path):
            try:
                state = self._load_state(path)
            except EngineError as exc:
                return {"status": "blocked", "reason": "state_unreadable", "error": str(exc)}
            if state is None:
                return {"status": "blocked", "reason": "ack_target_missing"}
            if state.get("identity_fence") != identity_fence:
                return {"status": "blocked", "reason": "ack_identity_conflict"}
            if state.get("generation") != generation:
                return {"status": "blocked", "reason": "ack_stale_generation", "current_generation": state.get("generation")}
            if state.get("status") == "teardown":
                return {"status": "blocked", "reason": "ack_after_teardown"}
            matched_key = None
            for key, event in (state.get("events") or {}).items():
                if event.get("last_receipt_id") == receipt_id:
                    matched_key = key
                    break
            if matched_key is None:
                return {"status": "blocked", "reason": "ack_receipt_missing"}
            event = state["events"][matched_key]
            event["acknowledged"] = True
            event["acknowledged_at"] = _now_iso(now)
            state["updated_at"] = _now_iso(now)
            _atomic_json(path, state)
            receipt = {
                "schema": ACK_SCHEMA,
                "receipt_id": receipt_id,
                "identity_fence": identity_fence,
                "recipe_id": recipe_id,
                "generation": generation,
                "outcome": "acked",
                "ts": _now_iso(now),
            }
            _append_jsonl(self.receipt_path, receipt)
            return {"status": "acked", "receipt": receipt}

    def teardown(self, raw_recipe: Mapping[str, Any] | Recipe, *, reason: str = "caller_requested") -> dict[str, Any]:
        try:
            recipe = raw_recipe if isinstance(raw_recipe, Recipe) else Recipe.from_mapping(raw_recipe)
            reason = _string(reason, "teardown.reason", max_len=300)
        except RecipeError as exc:
            return {"status": "rejected", "reason": "malformed_recipe", "error": str(exc)}
        now = float(self.clock())
        lock_path = self.lock_dir / f"{recipe.identity_fence}.lock"
        with _file_lock(lock_path):
            path = self._state_path(recipe.recipe_id)
            try:
                state = self._load_state(path)
            except EngineError as exc:
                return {"status": "blocked", "reason": "state_unreadable", "error": str(exc)}
            if state is None:
                return {"status": "blocked", "reason": "teardown_target_missing"}
            if state.get("identity_fence") != recipe.identity_fence:
                return {"status": "blocked", "reason": "identity_conflict"}
            state["status"] = "teardown"
            state["teardown_at"] = _now_iso(now)
            state["teardown_reason"] = reason
            state["updated_at"] = _now_iso(now)
            _atomic_json(path, state)
            receipt = self._receipt(recipe, "teardown", now, reason=reason)
            _append_jsonl(self.receipt_path, receipt)
            return {"status": "teardown", "receipt": receipt}


def _load_recipe(path: Path) -> Mapping[str, Any]:
    data = path.read_bytes()
    if len(data) > MAX_RECIPE_BYTES:
        raise RecipeError(f"recipe exceeds {MAX_RECIPE_BYTES} bytes")
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RecipeError(f"recipe is not valid JSON: {exc}") from exc
    if not isinstance(value, Mapping):
        raise RecipeError("recipe root must be an object")
    return value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="opt-in dynamic composable nerve prototype")
    parser.add_argument("--recipe", type=Path, required=True)
    parser.add_argument("--work-root", type=Path, default=Path(os.environ.get("WORK_ROOT", Path(__file__).resolve().parents[3])))
    parser.add_argument("--deliver", action="store_true", help="perform the Thread (bh thread-notice) callback")
    parser.add_argument("--ack-file", type=Path, help="consume a typed ACK receipt instead of evaluating the recipe")
    parser.add_argument("--teardown", action="store_true", help="mark this recipe identity as torn down")
    parser.add_argument("--teardown-reason", default="caller_requested")
    args = parser.parse_args(argv)
    engine = DynamicNerveEngine(args.work_root)
    try:
        if args.ack_file:
            result = engine.acknowledge(json.loads(args.ack_file.read_text(encoding="utf-8")))
        else:
            recipe = _load_recipe(args.recipe)
            result = engine.teardown(recipe, reason=args.teardown_reason) if args.teardown else engine.process(recipe, deliver=args.deliver)
    except (OSError, json.JSONDecodeError, RecipeError) as exc:
        result = {"status": "rejected", "reason": "malformed_input", "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    status = result.get("status")
    if status == "rejected":
        return 2
    if status in {"blocked", "delivery_failed"}:
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
