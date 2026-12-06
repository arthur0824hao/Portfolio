from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


SKILL_ROOT = Path(__file__).resolve().parents[1]
CLI = SKILL_ROOT / "bin" / "bh-cns"
CRON_REGISTRY_TEMPLATE = SKILL_ROOT / "registry" / "cron" / "registry.yaml"


def run_cli(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
        env=env,
    )


class BhCnsCronRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        root = Path(self.tmpdir.name)
        self.skill_root = root / "skill-system-bh-cns"
        (self.skill_root / "registry" / "cron").mkdir(parents=True)
        (self.skill_root / "registry" / "behavior").mkdir(parents=True)
        (self.skill_root / "registry" / "antigen").mkdir(parents=True)
        (self.skill_root / "registry" / "cron" / "registry.yaml").write_text(
            CRON_REGISTRY_TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
        )
        self.work_root = root / "Work"
        (self.work_root / ".bh" / "scripts").mkdir(parents=True)
        (self.work_root / ".bh" / "scripts" / "finch-autopilot.sh").write_text(
            "#!/usr/bin/env bash\n", encoding="utf-8"
        )
        (self.work_root / ".bh" / "scripts" / "inbox-write.sh").write_text(
            "#!/usr/bin/env bash\n", encoding="utf-8"
        )
        self.home_root = root / "home"
        (self.home_root / ".claude").mkdir(parents=True)
        (self.home_root / ".codex").mkdir(parents=True)
        (self.home_root / ".claude" / "settings.json").write_text(
            json.dumps(
                {
                    "hooks": {
                        "SessionStart": [
                            {
                                "command": str(
                                    self.work_root / ".bh" / "scripts" / "finch-autopilot.sh"
                                )
                            }
                        ]
                    }
                }
            ),
            encoding="utf-8",
        )
        (self.home_root / ".codex" / "hooks.json").write_text(
            json.dumps(
                {
                    "hooks": [
                        {
                            "event": "PostToolUse",
                            "command": str(
                                self.work_root / ".bh" / "scripts" / "inbox-write.sh"
                            ),
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        self.crontab_capture = root / "crontab.txt"
        self.crontab_capture.write_text(
            "*/5 * * * * <WORK_ROOT>/.bh/scripts/finch-autopilot.sh\n"
            "0 * * * * <WORK_ROOT>/.bh/scripts/inbox-write.sh\n",
            encoding="utf-8",
        )
        self.env = os.environ.copy()
        self.env.update(
            {
                "BH_CNS_SKILL_ROOT": str(self.skill_root),
                "BH_CNS_WORK_ROOT": str(self.work_root),
                "BH_CNS_HOME": str(self.home_root),
                "BH_CNS_CRONTAB_CAPTURE": str(self.crontab_capture),
            }
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_cron_list_json_returns_required_fields_and_shadow_inventory(self) -> None:
        proc = run_cli("cron", "list", "--json", env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["action"], "list")
        self.assertGreaterEqual(len(payload["entries"]), 4)
        for entry in payload["entries"]:
            for key in (
                "owner",
                "effect_surface",
                "cadence",
                "ttl",
                "bypass_policy",
                "last_fire",
            ):
                self.assertIn(key, entry)
        discovered_path = self.skill_root / "registry" / "cron" / "discovered.yaml"
        self.assertTrue(discovered_path.exists())
        discovered = discovered_path.read_text(encoding="utf-8")
        self.assertIn("finch-autopilot.sh", discovered)
        self.assertIn("settings.json", discovered)

    def test_cron_register_persists_manual_entry_and_verify_passes(self) -> None:
        register = run_cli(
            "cron",
            "register",
            "--owner",
            "finch",
            "--effect-surface",
            "pane",
            "--cadence",
            "*/10 * * * *",
            "--ttl",
            "persistent",
            "--bypass-policy",
            "incident-required",
            "--last-fire",
            "unknown",
            "--name",
            "autopilot-shadow",
            "--source-path",
            "<WORK_ROOT>/.bh/scripts/finch-autopilot.sh",
            "--json",
            env=self.env,
        )
        self.assertEqual(register.returncode, 0, register.stderr)
        payload = json.loads(register.stdout)
        self.assertEqual(payload["action"], "register")
        verify = run_cli("cron", "verify", "--json", env=self.env)
        self.assertEqual(verify.returncode, 0, verify.stderr)
        verify_payload = json.loads(verify.stdout)
        self.assertEqual(verify_payload["missing_required_fields"], 0)
        state_text = (self.skill_root / "registry" / "cron" / "state.yaml").read_text(
            encoding="utf-8"
        )
        self.assertIn("autopilot-shadow", state_text)

    def test_cron_register_sets_status_active_so_dispatcher_does_not_silent_drop(self) -> None:
        # Regression (Finch 2026-06-06, memory:24147): make_entry omitted `status`, but the dispatcher
        # (bh-cns-cron-dispatcher.load_registry) loads ONLY entries with status=="active" — so a manual
        # register landed in the dispatcher's drop set (registered but never fires) until hand-backfilled.
        register = run_cli(
            "cron", "register",
            "--owner", "finch",
            "--effect-surface", "sentinel-log",
            "--cadence", "41 * * * *",
            "--ttl", "persistent",
            "--bypass-policy", "log-only",
            "--last-fire", "unknown",
            "--name", "BH.cron.status-default-probe",
            "--source-path", "<WORK_ROOT>/.bh/scripts/probe.sh",
            "--json",
            env=self.env,
        )
        self.assertEqual(register.returncode, 0, register.stderr)
        payload = json.loads(register.stdout)
        # the freshly-built entry carries status:active straight out of register (no manual backfill)
        self.assertEqual(payload["entry"].get("status"), "active", payload)

        # and it survives the dispatcher's exact load filter — i.e. it would actually fire
        import yaml  # available in the bh-cns runtime
        state = yaml.safe_load(
            (self.skill_root / "registry" / "cron" / "state.yaml").read_text(encoding="utf-8")
        )
        entries = state.get("entries") or []
        active = [e for e in entries if e.get("status") == "active"]  # dispatcher's load_registry filter
        names_active = {e.get("name") for e in active}
        self.assertIn("BH.cron.status-default-probe", names_active)
        # no entry is missing status (the silent-drop shape)
        self.assertEqual([e.get("name") for e in entries if not e.get("status")], [])

    def test_crontab_capture_file_remains_unchanged(self) -> None:
        before = self.crontab_capture.read_text(encoding="utf-8")
        run_cli("cron", "list", "--json", env=self.env)
        run_cli(
            "cron",
            "register",
            "--owner",
            "unknown",
            "--effect-surface",
            "file",
            "--cadence",
            "event-hook",
            "--ttl",
            "persistent",
            "--bypass-policy",
            "incident-required",
            "--last-fire",
            "unknown",
            "--name",
            "shadow-entry",
            "--source-path",
            "<WORK_ROOT>/.bh/scripts/inbox-write.sh",
            "--json",
            env=self.env,
        )
        after = self.crontab_capture.read_text(encoding="utf-8")
        self.assertEqual(before, after)


if __name__ == "__main__":
    unittest.main()
