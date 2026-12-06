from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml


SKILL_ROOT = Path(__file__).resolve().parents[1]
CLI = SKILL_ROOT / "bin" / "bh-cns"
BEHAVIOR_REGISTRY_TEMPLATE = SKILL_ROOT / "registry" / "behavior" / "registry.yaml"


def run_cli(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
        env=env,
    )


class BhCnsBehaviorRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        root = Path(self.tmpdir.name)
        self.skill_root = root / "skill-system-bh-cns"
        (self.skill_root / "registry" / "behavior").mkdir(parents=True)
        (self.skill_root / "registry" / "cron").mkdir(parents=True)
        (self.skill_root / "registry" / "antigen").mkdir(parents=True)
        (self.skill_root / "registry" / "behavior" / "registry.yaml").write_text(
            BEHAVIOR_REGISTRY_TEMPLATE.read_text(encoding="utf-8"), encoding="utf-8"
        )
        self.fixture_root = root / "fixture-project"
        self.fixture_root.mkdir()
        self.target = self.fixture_root / "worker.py"
        self.target.write_text("print('clean')\n", encoding="utf-8")
        self.incident_root = self.fixture_root / ".bh" / "incidents"
        self.env = os.environ.copy()
        self.env.update({"BH_CNS_SKILL_ROOT": str(self.skill_root)})

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_register_list_verify_and_diff_cycle(self) -> None:
        register = run_cli(
            "behavior",
            "register",
            "--file",
            str(self.target),
            "--behavior-spec",
            "tests/worker.behavior.yaml",
            "--registered-by",
            "daedalus",
            "--json",
            env=self.env,
        )
        self.assertEqual(register.returncode, 0, register.stderr)
        listed = run_cli("behavior", "list", "--json", env=self.env)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        list_payload = json.loads(listed.stdout)
        self.assertEqual(len(list_payload["entries"]), 1)
        verify_clean = run_cli("behavior", "verify", "--file", str(self.target), "--json", env=self.env)
        self.assertEqual(verify_clean.returncode, 0, verify_clean.stderr)
        self.assertEqual(json.loads(verify_clean.stdout)["findings"], [])
        self.target.write_text("print('infected')\n", encoding="utf-8")
        diffed = run_cli("behavior", "diff", "--file", str(self.target), "--json", env=self.env)
        self.assertEqual(diffed.returncode, 0, diffed.stderr)
        diff_payload = json.loads(diffed.stdout)
        self.assertTrue(diff_payload["changed"])
        verify_dirty = run_cli("behavior", "verify", "--file", str(self.target), "--json", env=self.env)
        self.assertEqual(verify_dirty.returncode, 0, verify_dirty.stderr)
        finding = json.loads(verify_dirty.stdout)["findings"][0]
        self.assertEqual(finding["classification"], "infection")

    def test_bypass_with_incident_writes_fixture_artifact(self) -> None:
        run_cli(
            "behavior",
            "register",
            "--file",
            str(self.target),
            "--behavior-spec",
            "tests/worker.behavior.yaml",
            "--registered-by",
            "daedalus",
            "--json",
            env=self.env,
        )
        self.target.write_text("print('drifted')\n", encoding="utf-8")
        proc = run_cli(
            "behavior",
            "verify",
            "--file",
            str(self.target),
            "--bypass-with-incident",
            "--incident-root",
            str(self.incident_root),
            "--json",
            env=self.env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(len(payload["incident_artifacts"]), 1)
        incident_path = Path(payload["incident_artifacts"][0])
        self.assertTrue(incident_path.exists())
        incident_text = incident_path.read_text(encoding="utf-8")
        self.assertIn("ttl_days: 7", incident_text)

    def test_behavior_read_gate_missing_recent_evidence_emits_antigen(self) -> None:
        run_cli(
            "behavior",
            "register",
            "--file",
            str(self.target),
            "--behavior-spec",
            "tests/worker.behavior.yaml",
            "--registered-by",
            "daedalus",
            "--json",
            env=self.env,
        )
        gate_path = self.skill_root / "registry" / "behavior" / "read-gate.yaml"
        gate = yaml.safe_load(gate_path.read_text(encoding="utf-8"))
        old = (datetime.now(UTC) - timedelta(hours=72)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
        for entry in gate["entries"]:
            entry["recorded_at"] = old
        gate_path.write_text(yaml.safe_dump(gate, sort_keys=False), encoding="utf-8")

        proc = run_cli(
            "behavior",
            "verify",
            "--operation-target",
            str(self.target),
            "--behavior-read-age-hours",
            "1",
            "--json",
            env=self.env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertGreaterEqual(payload["antigen_warning_count"], 1)
        antigen_ids = {item.get("antigen_id") for item in payload["findings"] if isinstance(item, dict)}
        self.assertIn("bh-problem://behavior/missing-read-gate", antigen_ids)
        antigen_state = yaml.safe_load((self.skill_root / "registry" / "antigen" / "state.yaml").read_text(encoding="utf-8"))
        self.assertTrue(any(row.get("antigen_id") == "bh-problem://behavior/missing-read-gate" for row in antigen_state["entries"]))

    def test_direct_inbox_patch_probe_emits_antigen(self) -> None:
        proc = run_cli(
            "behavior",
            "verify",
            "--probe-inbox-file",
            "/tmp/project/.bh/inbox/lark/inbox.md",
            "--writer",
            "vim",
            "--json",
            env=self.env,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        antigen_ids = {item.get("antigen_id") for item in payload["findings"] if isinstance(item, dict)}
        self.assertIn("bh-problem://inbox/direct-patch", antigen_ids)
        antigen_state = yaml.safe_load((self.skill_root / "registry" / "antigen" / "state.yaml").read_text(encoding="utf-8"))
        self.assertTrue(any(row.get("antigen_id") == "bh-problem://inbox/direct-patch" for row in antigen_state["entries"]))


if __name__ == "__main__":
    unittest.main()
