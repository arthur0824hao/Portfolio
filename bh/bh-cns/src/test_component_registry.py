from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml


SKILL_ROOT = Path(__file__).resolve().parents[1]
CLI = SKILL_ROOT / "bin" / "bh-cns"
COMPONENT_REGISTRY_TEMPLATE = SKILL_ROOT / "registry" / "components" / "registry.yaml"


def run_cli(*args: str, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CLI), *args],
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
        env=env,
    )


class BhCnsComponentRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        root = Path(self.tmpdir.name)
        self.skill_root = root / "skill-system-bh-cns"
        (self.skill_root / "registry" / "components").mkdir(parents=True)
        self.work_root = root / "Work"
        (self.work_root / "Project" / "skills" / "skills" / "skill-system-memory" / "scripts").mkdir(parents=True)
        self.mem_py = self.work_root / "Project" / "skills" / "skills" / "skill-system-memory" / "scripts" / "mem.py"
        self.mem_py.write_text("print('DB 連線：OK')\n", encoding="utf-8")
        registry = yaml.safe_load(COMPONENT_REGISTRY_TEMPLATE.read_text(encoding="utf-8"))
        registry["components"] = [
            {
                "id": "skill-system-memory",
                "owner": "daedalus",
                "enabled": True,
                "class": "memory-organ",
                "primary_entrypoint": {"kind": "plugin-cli", "path": "${WORK_ROOT}/Project/skills/skills/skill-system-memory/scripts/mem.py"},
                "surfaces": ["plugin-cli", "postgres", "mcp-optional"],
                "health": {
                    "command": ["python3", "${WORK_ROOT}/Project/skills/skills/skill-system-memory/scripts/mem.py"],
                    "env": {"SKILL_PGDATABASE": "Work-memory"},
                    "success_contains": "DB 連線：OK",
                },
                "context_exports": ["memory_status"],
                "antigens": ["bh-problem://memory/mcp-transport-closed"],
            }
        ]
        (self.skill_root / "registry" / "components" / "registry.yaml").write_text(
            yaml.safe_dump(registry, sort_keys=False, allow_unicode=True), encoding="utf-8"
        )
        self.env = os.environ.copy()
        self.env.update(
            {
                "BH_CNS_SKILL_ROOT": str(self.skill_root),
                "BH_CNS_WORK_ROOT": str(self.work_root),
            }
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_component_list_and_verify_health(self) -> None:
        listed = run_cli("component", "list", "--json", env=self.env)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        list_payload = json.loads(listed.stdout)
        self.assertEqual(list_payload["component_count"], 1)
        self.assertEqual(list_payload["components"][0]["id"], "skill-system-memory")

        verified = run_cli("component", "verify", "--run-health", "--json", env=self.env)
        self.assertEqual(verified.returncode, 0, verified.stderr)
        verify_payload = json.loads(verified.stdout)
        self.assertEqual(verify_payload["state"], "BH_COMPONENT_CLEAR")
        self.assertEqual(verify_payload["finding_count"], 0)
        self.assertEqual(verify_payload["health_results"][0]["state"], "BH_COMPONENT_CLEAR")

    def test_component_verify_reports_missing_entrypoint(self) -> None:
        self.mem_py.unlink()
        proc = run_cli("component", "verify", "--json", env=self.env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        payload = json.loads(proc.stdout)
        self.assertEqual(payload["state"], "BH_COMPONENT_PAIN")
        self.assertGreater(payload["finding_count"], 0)

    def test_component_enable_disable_writes_state_override(self) -> None:
        disabled = run_cli(
            "component",
            "disable",
            "--id",
            "skill-system-memory",
            "--reason",
            "test disable",
            "--json",
            env=self.env,
        )
        self.assertEqual(disabled.returncode, 0, disabled.stderr)
        disabled_payload = json.loads(disabled.stdout)
        self.assertFalse(disabled_payload["enabled"])

        listed = run_cli("component", "list", "--json", env=self.env)
        self.assertEqual(listed.returncode, 0, listed.stderr)
        list_payload = json.loads(listed.stdout)
        self.assertFalse(list_payload["components"][0]["enabled"])
        self.assertEqual(list_payload["components"][0]["enabled_source"], "state-override")

        enabled = run_cli("component", "enable", "--id", "skill-system-memory", "--json", env=self.env)
        self.assertEqual(enabled.returncode, 0, enabled.stderr)
        self.assertTrue(json.loads(enabled.stdout)["enabled"])


if __name__ == "__main__":
    unittest.main()
