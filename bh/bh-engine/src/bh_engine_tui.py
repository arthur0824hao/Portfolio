"""Terminal dashboard for the existing bh-engine sensor and journal."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import curses
import json
import os
import textwrap
import unicodedata
import tempfile
import sys
import time
from pathlib import Path
from datetime import datetime, timezone
from uuid import uuid4


JOURNAL_TAIL_BYTES = 65536
ATTENTION = {"BREAKER", "HELD", "GATED", "FAILED"}
TABS = ("Nodes", "Harness", "Jobs", "Thread", "Loom", "Wake")
BROWSER_MIN_WIDTH = 80


def clean(value) -> str:
    """Keep terminal control characters out of displayed sensor data."""
    return "".join(char if char.isprintable() else " " for char in str(value))


def value_or_dash(value) -> str:
    return "-" if value is None else clean(value)


def job_status(job: dict) -> str:
    if job["status"] != "active" or job.get("killed_by_switch"):
        return "DISABLED"
    if job.get("handover") == "bh-engine-disabled":
        return "WEAVER"
    if job.get("held"):
        return "HELD"
    if job.get("admitted") is False:
        return "GATED"
    if job.get("breaker_open"):
        return "BREAKER"
    if job.get("running_pid"):
        return "RUNNING"
    if job.get("last_rc") not in (0, None):
        return "FAILED"
    return "IDLE"


def jobs_for_display(snapshot: dict, attention_only: bool) -> list[dict]:
    jobs = snapshot.get("jobs", [])
    if attention_only:
        jobs = [job for job in jobs if job_status(job) in ATTENTION]
    return sorted(jobs, key=lambda job: (job_status(job) not in ATTENTION, job["name"]))


def header_lines(snapshot: dict) -> tuple[str, str]:
    engine = snapshot["engine"]
    if not engine["alive"]:
        state = "DOWN"
    elif engine["paused_all"]:
        state = "PAUSED"
    else:
        state = "RUNNING"
    age = engine["heartbeat_age_sec"]
    heartbeat = "-" if age is None else f"{age:.1f}s"
    registry = "OK" if snapshot["registry"]["ok"] else "COMPILE FAILED"
    guardian = value_or_dash(snapshot["guardian"].get("status"))
    summary = f"{state}   heartbeat {heartbeat}   registry {registry}   guardian {guardian}"
    timestamp = f"{clean(snapshot['host'])}   {clean(snapshot['at'])}"
    return timestamp, summary


def recent_events(journal: Path, job: str, limit: int = 6) -> list[str]:
    """Read only the bounded end of the native journal and show allowlisted fields."""
    try:
        with journal.open("rb") as fh:
            size = fh.seek(0, 2)
            offset = max(0, size - JOURNAL_TAIL_BYTES)
            fh.seek(offset)
            if offset:
                fh.readline()
            lines = fh.read(JOURNAL_TAIL_BYTES).splitlines()
    except OSError:
        return []

    result = []
    for raw in reversed(lines):
        try:
            event = json.loads(raw)
        except (ValueError, UnicodeError):
            continue
        if not isinstance(event, dict) or event.get("job") != job:
            continue
        stamp = value_or_dash(event.get("at") or event.get("ts"))
        kind = value_or_dash(event.get("event"))
        rc = event.get("rc")
        result.append(f"{stamp}  {kind}" + (f"  rc={rc}" if type(rc) is int else ""))
        if len(result) == limit:
            break
    return result


def detail_lines(job: dict, journal: Path) -> list[str]:
    return [
        clean(job["name"]),
        f"{job_status(job)}   {value_or_dash(job.get('kind'))}   owner {value_or_dash(job.get('owner'))}",
        f"Schedule: {value_or_dash(job.get('schedule'))}   Next: {value_or_dash(job.get('next_due'))}",
        f"Gate: {value_or_dash(job.get('gate_state'))}   Worker PID: {value_or_dash(job.get('running_pid'))}",
        f"Ownership: {value_or_dash(job.get('handover'))}   Breaker: {bool(job.get('breaker_open'))}",
        f"Last start: {value_or_dash(job.get('last_start'))}   Exit: {value_or_dash(job.get('last_rc'))}",
        f"Last success: {value_or_dash(job.get('last_success'))}",
        f"Runs: {value_or_dash(job.get('runs'))}   Failures: {value_or_dash(job.get('failures'))}"
        f"   Consecutive: {value_or_dash(job.get('consecutive_failures'))}",
        "",
        "Recent events",
        *(recent_events(journal, job["name"]) or ["No recent events for this job."]),
    ]


def job_line(job: dict, name_width: int) -> str:
    name = clean(job["name"])
    if len(name) > name_width:
        name = name[: name_width - 1] + "~"
    state = job_status(job)
    last_exit = job.get("last_rc") if state not in {"WEAVER", "DISABLED"} else None
    return f"{name:<{name_width}}  {state:<9}  {value_or_dash(last_exit):>4}"


def print_snapshot(snapshot: dict) -> None:
    timestamp, summary = header_lines(snapshot)
    print(f"BH ENGINE   {timestamp}\n{summary}")
    if snapshot.get("alarm"):
        print(f"ALARM   {value_or_dash(snapshot['alarm'].get('kind'))}")
    jobs = jobs_for_display(snapshot, False)
    print(f"\n{'Job':<50}  {'State':<9}  {'Exit':>4}")
    for job in jobs:
        print(job_line(job, 50))
    print(f"\n{len(jobs)} jobs")


def cluster_lines(cluster: dict, tab: int) -> list[tuple[str, bool]]:
    if tab == 0:
        rows = [("Host       Reachability   Primary/term      Syncthing   Disk     Boot (UTC)", False)]
        for host, node in cluster.get("nodes", {}).items():
            primary = f"{value_or_dash(node.get('primary'))}/{value_or_dash(node.get('term'))}"
            syncing = {True: "RUNNING", False: "DOWN"}.get(node.get("syncthing"), "-")
            space = node.get("disk_percent")
            disk = "-" if space is None else f"{space:.1f}%"
            rows.append((
                f"{host:<10} {node['state']:<14} {primary:<17} {syncing:<11} {disk:<8} "
                f"{value_or_dash(node.get('booted_at'))}", node["state"] == "UNREACHABLE"))
        return rows

    rows = [("Host       Revision      Mirror   Return structure                Modified (UTC)", False)]
    for host, harness in cluster.get("harness", {}).items():
        mirror = {True: "SYNC", False: "DRIFT"}.get(harness.get("in_sync"), "UNKNOWN")
        revision = (harness.get("revision") or "-")[:12]
        rows.append((
            f"{host:<10} {revision:<13} {mirror:<8} "
            f"{value_or_dash(harness.get('return_structure')):<31} "
            f"{value_or_dash(harness.get('modified_at'))}",
            harness.get("different_from_primary") is True or harness.get("in_sync") is False))
        if harness.get("latest_conflict"):
            rows.append((f"           Latest conflict: {harness['latest_conflict']}", False))
    return rows


def activity_lines(cluster: dict, tab: int) -> list[tuple[str, bool]]:
    rows = []
    if tab == 2:
        rows.append(("Native direct-exec audit, last 60 minutes", False))
        for host, audit in cluster.get("routes", {}).items():
            counts = ", ".join(f"{name}={count}" for name, count in audit.get("by_error", {}).items())
            rows.append((f"{host:<10} {audit.get('state','UNKNOWN'):<8}  "
                         f"Calls {value_or_dash(audit.get('calls')):<5}  Failures {value_or_dash(audit.get('failures'))}  {counts}",
                         bool(audit.get("failures"))))
            for event in audit.get("recent_failures", []):
                rows.append((f"  {value_or_dash(event.get('at'))}  {value_or_dash(event.get('host'))}  "
                             f"{value_or_dash(event.get('code'))}  route {value_or_dash(event.get('id'))}", False))
    elif tab == 3:
        rows.append(("Seat                     Root ZIPs   Oldest (UTC)              State", False))
        for item in cluster.get("thread", {}).get("seats", []):
            state = item["state"]
            rows.append((f"{item['seat']:<25}{value_or_dash(item.get('root_zip_count')):<12}"
                         f"{value_or_dash(item.get('oldest_at')):<26}{state}", state in {"OVERDUE", "WATCHLIST"}))
    elif tab == 4:
        for host, node in cluster.get("loom", {}).items():
            blocked = node.get("blocked")
            label = "UNKNOWN" if blocked is None else str(len(blocked))
            rows.append((f"{host}   Blocked packages: {label}", bool(blocked)))
            rows.extend(("  " + name, True) for name in blocked or [])
            if node.get("recent_runs") is None:
                rows.append(("  Weaver run state unavailable", False))
            for run in node.get("recent_runs") or []:
                rows.append((f"  {value_or_dash(run.get('state')):<14} {value_or_dash(run.get('at'))}   {run['id']}", False))
    elif tab == 5:
        rows.append(("Seat              Interval   Scheduled                  Actual                     Delay", False))
        for seat, item in cluster.get("wake", {}).get("seats", {}).items():
            delay = item.get("delay_min")
            rows.append((f"{seat:<18}{value_or_dash(item.get('every_min')):<11}"
                         f"{value_or_dash(item.get('scheduled_at')):<27}{value_or_dash(item.get('actual_at')):<27}"
                         f"{'UNKNOWN' if delay is None else str(delay) + 'm'}", item["state"] == "LATE"))
    return rows or [("No current observations from the selected source.", False)]


def cluster_items(cluster: dict, tab: int) -> list[tuple[str, bool, list[str]]]:
    """Map each selectable row to its native sensor details."""
    results = []
    if tab == 0:
        for host, item in cluster.get("nodes", {}).items():
            state = item["state"]
            sync = {True: "RUNNING", False: "DOWN"}.get(item.get("syncthing"), "-")
            disk = item.get("disk_percent")
            results.append((f"{host}  {state}", state == "UNREACHABLE", [
                host, f"Reachability: {state}", f"Primary: {value_or_dash(item.get('primary'))}",
                f"Term: {value_or_dash(item.get('term'))}", f"Syncthing: {sync}",
                f"Disk: {disk:.1f}%" if disk is not None else "Disk: -",
                f"Boot (UTC): {value_or_dash(item.get('booted_at'))}",
            ]))
    elif tab == 1:
        for host, item in cluster.get("harness", {}).items():
            mirror = {True: "SYNC", False: "DRIFT"}.get(item.get("in_sync"), "UNKNOWN")
            revision = value_or_dash(item.get("revision"))
            detail = [host, f"Revision: {revision}", f"Mirror: {mirror}",
                      f"Return structure: {value_or_dash(item.get('return_structure'))}",
                      f"Modified (UTC): {value_or_dash(item.get('modified_at'))}"]
            if item.get("latest_conflict"):
                detail.append(f"Latest conflict: {item['latest_conflict']}")
            results.append((f"{host}  {revision[:12]}  {mirror}",
                            item.get("different_from_primary") is True or mirror == "DRIFT", detail))
    elif tab == 2:
        for host, item in cluster.get("routes", {}).items():
            state = item.get("state", "UNKNOWN")
            detail = [host, f"Route audit: {state}", f"Calls: {value_or_dash(item.get('calls'))}",
                      f"Failures: {value_or_dash(item.get('failures'))}"]
            detail.extend(f"{code}: {count}" for code, count in item.get("by_error", {}).items())
            detail.extend(f"{value_or_dash(e.get('at'))}  {value_or_dash(e.get('code'))}  {value_or_dash(e.get('id'))}"
                          for e in item.get("recent_failures", []))
            results.append((f"{host}  {state}", bool(item.get("failures")), detail))
    elif tab == 3:
        for item in cluster.get("thread", {}).get("seats", []):
            seat, state = item["seat"], item["state"]
            results.append((f"{seat}  {state}", state in {"OVERDUE", "WATCHLIST"}, [
                seat, f"State: {state}", f"Root ZIPs: {value_or_dash(item.get('root_zip_count'))}",
                f"Oldest (UTC): {value_or_dash(item.get('oldest_at'))}",
            ]))
    elif tab == 4:
        for host, item in cluster.get("loom", {}).items():
            blocked = item.get("blocked")
            count = "UNKNOWN" if blocked is None else str(len(blocked))
            detail = [host, f"Blocked packages: {count}", *(blocked or [])]
            recent = item.get("recent_runs")
            if recent is None:
                detail.append("Weaver run state unavailable")
            else:
                detail.append("Recent runs")
                detail.extend(f"{value_or_dash(run.get('state'))}  {run['id']}" for run in recent)
            results.append((f"{host}  Blocked {count}", bool(blocked), detail))
    else:
        for seat, item in cluster.get("wake", {}).get("seats", {}).items():
            delay = item.get("delay_min")
            state = item["state"]
            results.append((f"{seat}  {state}", state == "LATE", [
                seat, f"State: {state}", f"Interval: {value_or_dash(item.get('every_min'))}",
                f"Scheduled: {value_or_dash(item.get('scheduled_at'))}",
                f"Actual: {value_or_dash(item.get('actual_at'))}",
                f"Delay: {'UNKNOWN' if delay is None else str(delay) + 'm'}",
            ]))
    return results


def pane_text(screen, row: int, col: int, width: int, text: str, attr: int = 0) -> None:
    """Clip one pane by display width so CJK text stays inside its column."""
    cells = 0
    characters = []
    for char in clean(text):
        char_width = (0 if unicodedata.combining(char)
                      else 2 if unicodedata.east_asian_width(char) in "WF" else 1)
        if cells + char_width > width:
            break
        characters.append(char)
        cells += char_width
    screen_put(screen, row, col, "".join(characters) + " " * (width - cells), attr)


def screen_put(screen, row: int, col: int, text: str, attr: int = 0) -> None:
    height, width = screen.getmaxyx()
    if 0 <= row < height and 0 <= col < width - 1:
        try:
            screen.addnstr(row, col, clean(text), width - col - 1, attr)
        except curses.error:
            # The terminal can resize between measuring and drawing.
            pass


def snapshot_folder(journal: Path) -> Path:
    # Terminal-only button. A manual session has no seat, so put its local
    # snapshot with the registered primary PO, never in an unowned TEMP root.
    search = str(Path(__file__).resolve().parents[1] / "lib")
    sys.path.insert(0, search)
    try:
        from canonical_identity import registry_snapshot, resolve_registry_id
        with registry_snapshot(observer_only=True) as (_, registry, source):
            seat = os.environ.get("BH_SEAT", "").strip() or registry["primary_po"]["seat"]
            owner = resolve_registry_id(seat, registry, source)["id"]
    except (ImportError, KeyError, TypeError, RuntimeError) as error:
        raise ValueError("SNAPSHOT_OWNER_UNAVAILABLE") from error
    finally:
        sys.path.remove(search)
    if owner in ("", ".", "..") or Path(owner).name != owner:
        raise ValueError("BAD_SNAPSHOT_OWNER")
    folder = journal.parent.parent / "TEMP" / owner / "bh-engine-tui"
    if not folder.is_absolute() or folder.resolve() != folder:
        raise ValueError("UNSAFE_SNAPSHOT_PATH")
    return folder


def save_snapshot(journal: Path, runtime: dict, cluster: dict) -> Path:
    folder = snapshot_folder(journal)
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.resolve() != folder:
        raise ValueError("UNSAFE_SNAPSHOT_PATH")
    now = datetime.now(timezone.utc)
    target = folder / f"MANUAL_SNAPSHOT-{now.strftime('%Y%m%dT%H%M%SZ')}-{uuid4().hex[:8]}.json"
    engine = {name: runtime["engine"].get(name) for name in ("alive", "heartbeat_age_sec", "paused_all")}
    payload = {"schema": "bh/engine-dashboard-snapshot/v1", "at": now.isoformat(),
               "host": runtime["host"], "engine": engine, "cluster": cluster, "jobs": runtime["jobs"]}
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=folder, delete=False) as temporary:
        path = Path(temporary.name)
        try:
            json.dump(payload, temporary, ensure_ascii=False, indent=2)
            temporary.write("\n")
            temporary.flush()
            os.fsync(temporary.fileno())
            path.replace(target)
        finally:
            path.unlink(missing_ok=True)
    return target


class Dashboard:
    def __init__(self, snapshot, journal: Path, interval: float, cluster):
        self.snapshot = snapshot
        self.journal = journal
        self.interval = interval
        self.data = None
        self.error = None
        self.attention_only = False
        self.detail = False
        self.selected_name = None
        self.position = 0
        self.offset = 0
        self.tab = 0
        self.show_routes = False
        self.view_offset = 0
        self.view_position = 0
        self.notice = None
        self.cluster = cluster
        self.cluster_data = {}
        self.cluster_refresh = None
        self.cluster_refresh_at = 0.0

    def refresh_cluster(self, pool) -> None:
        if self.cluster_refresh is not None and self.cluster_refresh.done():
            try:
                self.cluster_data = self.cluster_refresh.result()
            except (OSError, ValueError):
                self.cluster_data = {}
            self.cluster_refresh = None
        if self.cluster_refresh is None and time.monotonic() >= self.cluster_refresh_at:
            self.cluster_refresh = pool.submit(self.cluster)
            self.cluster_refresh_at = time.monotonic() + max(self.interval, 15.0)

    def refresh(self) -> None:
        try:
            self.data = self.snapshot()
            self.error = None
        except (OSError, ValueError) as error:
            self.error = type(error).__name__

    def selection(self, jobs: list[dict]) -> int:
        for index, job in enumerate(jobs):
            if job["name"] == self.selected_name:
                return index
        return min(self.position, max(0, len(jobs) - 1))

    def cluster_rows(self) -> list[tuple[str, bool]]:
        if not self.cluster_data:
            return [("Reading cluster status...", False)]
        if self.tab < 2:
            return cluster_lines(self.cluster_data, self.tab)
        return activity_lines(self.cluster_data, self.tab)

    def draw_browser(self, screen, jobs, height, width) -> int:
        page = height - 6
        left = min(19, width // 5)
        middle = (width - left - 6) * 45 // 100
        columns = ((1, left - 2), (left + 1, middle - 2),
                   (left + middle + 1, width - left - middle - 3))
        job_view = self.tab == 2 and not self.show_routes
        title = "Route audit" if self.show_routes and self.tab == 2 else TABS[self.tab]
        for (col, size), label in zip(columns, ("Sections", title, "Preview")):
            pane_text(screen, 4, col, size, label, curses.A_BOLD)
        for row in range(4, height - 1):
            screen_put(screen, row, left, "|", curses.A_DIM)
            screen_put(screen, row, left + middle, "|", curses.A_DIM)
        for index, label in enumerate(TABS[:page]):
            marker = ">" if index == self.tab else " "
            attr = curses.A_REVERSE if index == self.tab else 0
            pane_text(screen, index + 5, *columns[0], f"{marker} {index + 1} {label}", attr)

        if job_view:
            preview = detail_lines(jobs[self.position], self.journal) if jobs else []
            rows = [(f"{job['name']}  {job_status(job)}", job_status(job) in ATTENTION)
                    for job in jobs]
            selected = self.position
            offset = self.offset
        else:
            entries = cluster_items(self.cluster_data, self.tab)
            self.view_position = min(self.view_position, max(0, len(entries) - 1))
            selected = self.view_position
            offset = self.view_offset
            rows = [(line, warning) for line, warning, _ in entries]
            preview = entries[selected][2] if entries else []
            if not entries:
                message = "Reading cluster status..." if not self.cluster_data else "No current observations."
                rows = [(message, False)]
        offset = max(0, min(offset, selected))
        if selected >= offset + page:
            offset = selected - page + 1
        if job_view:
            self.offset = offset
        else:
            self.view_offset = offset
        for index, (line, warning) in enumerate(rows[offset:offset + page], offset):
            attr = curses.A_REVERSE if index == selected else curses.A_BOLD if warning else 0
            pane_text(screen, 5 + index - offset, *columns[1], line, attr)
        if not rows:
            pane_text(screen, 5, *columns[1], "No jobs match this view.")
        preview_rows = [wrapped for line in preview
                        for wrapped in textwrap.wrap(line, columns[2][1], expand_tabs=False) or [""]]
        for index, line in enumerate(preview_rows[:page]):
            pane_text(screen, index + 5, *columns[2], line, curses.A_BOLD if index == 0 else 0)
        keys = "1-6 / Tab Sections   j/k Select   → / Enter Open   ← Back   r Refresh   d Snapshot   q Quit"
        if job_view:
            keys = "f Filter   v Audit   " + keys
        elif self.tab == 2:
            keys = "v Jobs   " + keys
        screen_put(screen, height - 1, 1, keys, curses.A_REVERSE)
        screen.refresh()
        return page

    def draw(self, screen, jobs: list[dict]) -> int:
        height, width = screen.getmaxyx()
        screen.erase()
        screen_put(screen, 0, 1, "BH ENGINE", curses.A_BOLD)
        if height < 9 or width < 37:
            screen_put(screen, 2, 1, "Enlarge terminal  |  q Quit")
            screen.refresh()
            return 1

        if self.data is not None:
            timestamp, summary = header_lines(self.data)
            screen_put(screen, 0, 12, timestamp)
            screen_put(screen, 1, 1, summary, curses.A_BOLD)
            if self.data.get("alarm"):
                screen_put(screen, 2, 1, f"ALARM   {value_or_dash(self.data['alarm'].get('kind'))}", curses.A_BOLD)
        if self.error:
            text = f"Refresh failed ({self.error})"
            if self.data is not None:
                text += "   displaying last snapshot"
            screen_put(screen, 3, 1, text, curses.A_BOLD)

        if self.notice:
            screen_put(screen, 2, 1, self.notice, curses.A_BOLD)
        tabs = "   ".join(f"{index + 1} {title}" for index, title in enumerate(TABS))
        screen_put(screen, 3, 1, tabs, curses.A_DIM)
        if height >= 12 and width >= BROWSER_MIN_WIDTH and not self.detail:
            return self.draw_browser(screen, jobs, height, width)
        if self.tab != 2 or self.show_routes:
            primary = value_or_dash(self.cluster_data.get("primary"))
            term = value_or_dash(self.cluster_data.get("term"))
            screen_put(screen, 4, 1, f"{TABS[self.tab]}   Primary {primary}   Term {term}", curses.A_BOLD)
            rows = self.cluster_rows()
            page = max(1, height - 7)
            self.view_offset = min(self.view_offset, max(0, len(rows) - page))
            for row, (line, warning) in enumerate(rows[self.view_offset:self.view_offset + page], 5):
                attr = (curses.A_BOLD | curses.color_pair(1)) if warning else 0
                screen_put(screen, row, 1, line, attr)
            keys = "Tab / 1-6 View   Up/Down Scroll   ← / Esc Back   r Refresh   d Snapshot   q Quit"
            if self.tab == 2:
                keys = "v Jobs   " + keys
            screen_put(screen, height - 1, 1, keys, curses.A_REVERSE)
            screen.refresh()
            return page

        page = max(1, height - 8)
        if self.detail and jobs:
            for row, line in enumerate(detail_lines(jobs[self.position], self.journal), start=4):
                if row >= height - 1:
                    break
                screen_put(screen, row, 1, line, curses.A_BOLD if row == 4 else 0)
            screen_put(screen, height - 1, 1, "Tab View   Esc Back   Up/Down Job   r Refresh   q Quit", curses.A_REVERSE)
        else:
            name_width = min(68, width - 19)
            label = "Needs attention" if self.attention_only else "All jobs"
            flagged = sum(job_status(job) in ATTENTION for job in (self.data or {}).get("jobs", []))
            screen_put(screen, 4, 1, f"{label} ({len(jobs)})   Attention {flagged}   v Route audit", curses.A_BOLD)
            screen_put(screen, 5, 1, f"{'Job':<{name_width}}  {'State':<9}  {'Exit':>4}", curses.A_DIM)
            self.offset = min(self.offset, self.position)
            if self.position >= self.offset + page:
                self.offset = self.position - page + 1
            if jobs:
                for index, job in enumerate(jobs[self.offset : self.offset + page], start=self.offset):
                    attr = curses.A_REVERSE if index == self.position else 0
                    screen_put(screen, 6 + index - self.offset, 1, job_line(job, name_width), attr)
            elif self.data is not None and not self.error:
                screen_put(screen, 6, 1, "No jobs match this view.")
            screen_put(screen, height - 1, 1, "Tab View   Up/Down Move   Enter Detail   f Filter   d Snapshot   q Quit", curses.A_REVERSE)
        screen.refresh()
        return page

    def run(self, screen) -> None:
        pool = ThreadPoolExecutor(max_workers=1)
        try:
            self.event_loop(screen, pool)
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def event_loop(self, screen, pool) -> None:
        if curses.has_colors():
            try:
                curses.use_default_colors()
                curses.init_pair(1, curses.COLOR_RED, -1)
            except curses.error:
                pass
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        screen.keypad(True)
        screen.timeout(200)
        refresh_at = 0.0
        while True:
            if time.monotonic() >= refresh_at:
                self.refresh()
                refresh_at = time.monotonic() + self.interval
            self.refresh_cluster(pool)
            jobs = jobs_for_display(self.data or {}, self.attention_only)
            self.position = self.selection(jobs)
            page = self.draw(screen, jobs)
            key = screen.getch()
            if key in (ord("q"), ord("Q")):
                return
            if key in (ord("r"), ord("R")):
                refresh_at = 0.0
                self.cluster_refresh_at = 0.0
            elif key == ord("d"):
                try:
                    if self.data is None:
                        raise ValueError("Waiting for first refresh")
                    saved = save_snapshot(self.journal, self.data, self.cluster_data)
                    self.notice = f"Snapshot saved: {saved.relative_to(self.journal.parent.parent.parent)}"
                except (OSError, ValueError) as error:
                    self.notice = f"Snapshot unavailable: {type(error).__name__}"
            elif key == 9 or ord("1") <= key <= ord("6"):
                self.tab = (self.tab + 1) % len(TABS) if key == 9 else key - ord("1")
                self.view_offset = self.view_position = 0
                self.detail = False
            elif key == ord("v") and self.tab == 2:
                self.show_routes = not self.show_routes
                self.view_offset = self.view_position = 0
                self.detail = False
            elif key in (27, curses.KEY_LEFT, ord("h")):
                self.detail = False
            elif key in (10, 13, curses.KEY_ENTER, curses.KEY_RIGHT, ord("l")):
                self.detail = self.tab != 2 or self.show_routes or bool(jobs)
                if self.detail and (self.tab != 2 or self.show_routes):
                    self.view_offset = 0
            elif self.tab != 2 or self.show_routes:
                delta = {curses.KEY_UP: -1, curses.KEY_DOWN: 1, curses.KEY_PPAGE: -page,
                         curses.KEY_NPAGE: page, ord("k"): -1, ord("j"): 1}.get(key, 0)
                height, width = screen.getmaxyx()
                if height >= 12 and width >= BROWSER_MIN_WIDTH and not self.detail:
                    self.view_position = max(0, self.view_position + delta)
                else:
                    self.view_offset = max(0, self.view_offset + delta)
            elif key in (ord("f"), ord("F")):
                self.attention_only = not self.attention_only
                self.detail = False
            elif key in (curses.KEY_UP, curses.KEY_DOWN, curses.KEY_PPAGE, curses.KEY_NPAGE, ord("j"), ord("k")) and jobs:
                delta = {
                    curses.KEY_UP: -1, curses.KEY_DOWN: 1,
                    curses.KEY_PPAGE: -page, curses.KEY_NPAGE: page,
                    ord("k"): -1, ord("j"): 1,
                }[key]
                self.position = max(0, min(len(jobs) - 1, self.position + delta))
                self.selected_name = jobs[self.position]["name"]
            if self.selected_name is None and jobs:
                self.selected_name = jobs[self.position]["name"]


def run_tui(snapshot, journal: Path, interval: float, once: bool, cluster) -> int:
    if once:
        print_snapshot(snapshot())
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        print("bh engine tui requires a terminal. Use --once for a snapshot.", file=sys.stderr)
        return 2
    try:
        curses.wrapper(Dashboard(snapshot, journal, interval, cluster).run)
    except KeyboardInterrupt:
        return 0
    except curses.error as error:
        print(f"bh engine tui could not initialize this terminal: {error}", file=sys.stderr)
        return 2
    return 0
