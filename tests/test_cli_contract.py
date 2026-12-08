from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import tomllib
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
FAKE = Path(__file__).resolve().parent / "fake_opencode.py"
SCHEMA = REPO_ROOT / "schemas" / "job-result.schema.json"


def _type_matches(value, expected: str) -> bool:
    if expected == "object":
        return isinstance(value, dict)
    if expected == "array":
        return isinstance(value, list)
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "null":
        return value is None
    raise AssertionError(f"unsupported schema type: {expected}")


def validate(instance, schema: dict, path: str = "$") -> None:
    """Tiny draft-2020-12 validator for the subset used by this repository."""
    if "type" in schema:
        expected = schema["type"]
        options = expected if isinstance(expected, list) else [expected]
        if not any(_type_matches(instance, option) for option in options):
            raise AssertionError(
                f"{path}: expected {expected}, got {type(instance).__name__}"
            )

    if "enum" in schema and instance not in schema["enum"]:
        raise AssertionError(f"{path}: {instance!r} is not in {schema['enum']!r}")

    if isinstance(instance, (int, float)) and not isinstance(instance, bool):
        if "minimum" in schema and instance < schema["minimum"]:
            raise AssertionError(f"{path}: {instance} < minimum {schema['minimum']}")

    if isinstance(instance, str) and "minLength" in schema:
        if len(instance) < schema["minLength"]:
            raise AssertionError(f"{path}: string shorter than minLength")

    if isinstance(instance, dict):
        required = schema.get("required", [])
        for key in required:
            if key not in instance:
                raise AssertionError(f"{path}: missing required {key!r}")
        properties = schema.get("properties", {})
        if schema.get("additionalProperties") is False:
            extra = sorted(set(instance) - set(properties))
            if extra:
                raise AssertionError(f"{path}: unexpected keys {extra!r}")
        for key, value in instance.items():
            if key in properties:
                validate(value, properties[key], f"{path}.{key}")

    if isinstance(instance, list):
        if schema.get("uniqueItems"):
            encoded = [json.dumps(item, sort_keys=True) for item in instance]
            if len(encoded) != len(set(encoded)):
                raise AssertionError(f"{path}: list items are not unique")
        item_schema = schema.get("items")
        if isinstance(item_schema, dict):
            for index, value in enumerate(instance):
                validate(value, item_schema, f"{path}[{index}]")


class CliContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        mode = FAKE.stat().st_mode
        FAKE.chmod(mode | 0o111)

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        self.state = self.root / "state"
        self.counter = self.root / "counter"
        self.env = os.environ.copy()
        src = str(REPO_ROOT / "src")
        existing = self.env.get("PYTHONPATH")
        self.env["PYTHONPATH"] = src + (os.pathsep + existing if existing else "")
        self.env.update(
            {
                "OPENCODE_DELEGATE_BIN": str(FAKE),
                "OPENCODE_DELEGATE_STATE": str(self.state),
                "OPENCODE_DELEGATE_MODEL": "test/model",
                "OPENCODE_DELEGATE_DEPTH": "0",
                "FAKE_OC_MODE": "ok",
                "FAKE_OC_COUNTER": str(self.counter),
            }
        )
        self.schema = json.loads(SCHEMA.read_text(encoding="utf-8"))

    def tearDown(self) -> None:
        self.temp.cleanup()

    def cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-m", "opencode_delegate.cli", *args],
            cwd=self.repo,
            env=self.env,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=60,
        )

    def one_line_json(self, completed: subprocess.CompletedProcess[str]) -> dict:
        self.assertEqual(completed.returncode, 0, completed.stderr)
        lines = completed.stdout.strip().splitlines()
        self.assertEqual(len(lines), 1, completed.stdout)
        return json.loads(lines[0])

    def test_run_status_result_contract(self) -> None:
        run = self.cli("run", "contract task", "--no-auto", "--timeout", "20")
        job = self.one_line_json(run)
        validate(job, self.schema)
        self.assertEqual(job["status"], "ok")
        self.assertEqual(job["exit"], 0)
        self.assertEqual(job["model"], "test/model")

        status = self.one_line_json(self.cli("status", job["job"]))
        validate(status, self.schema)
        self.assertEqual(status["job"], job["job"])

        result = self.one_line_json(self.cli("result", job["job"]))
        self.assertEqual(
            set(result),
            {
                "job",
                "status",
                "truncated",
                "result_path",
                "result_full_path",
                "text",
            },
        )
        self.assertIn("FAKE_OK: contract task", result["text"])

        full = self.cli("result", job["job"], "--full")
        self.assertEqual(full.returncode, 0, full.stderr)
        self.assertIn("FAKE_OK: contract task", full.stdout)

        cancelled = self.one_line_json(self.cli("cancel", job["job"]))
        self.assertEqual(cancelled["status"], "ok")

    def test_ledger_doctor_install_contract(self) -> None:
        run = self.one_line_json(
            self.cli("run", "ledger task", "--no-auto", "--timeout", "20")
        )
        self.assertEqual(run["status"], "ok")

        ledger = self.one_line_json(self.cli("ledger", "--limit", "5"))
        self.assertEqual(
            set(ledger),
            {
                "runs",
                "limit",
                "statuses",
                "attempts",
                "wall_seconds",
                "stream_bytes",
                "artifact_chars",
                "steps",
                "tool_calls",
                "tokens",
                "cost",
                "raw_stream_tokens_estimate",
                "artifact_tokens_estimate",
                "token_reduction_pct",
                "char_reduction_pct",
            },
        )
        self.assertEqual(ledger["runs"], 1)
        self.assertEqual(ledger["statuses"], {"ok": 1})
        self.assertEqual(ledger["tokens"]["input"], 12)

        doctor = self.one_line_json(
            self.cli("doctor", "--model", "test/model", "--driver", "generic")
        )
        self.assertEqual(doctor["status"], "ok")
        self.assertEqual(doctor["model"], "test/model")
        self.assertEqual(doctor["driver"], "generic")
        self.assertIsInstance(doctor["checks"], list)

        target = self.root / "installed-skill"
        install = self.one_line_json(
            self.cli(
                "install",
                "--driver",
                "claude",
                "--dry-run",
                "--target-dir",
                str(target),
            )
        )
        self.assertEqual(install["status"], "ok")
        self.assertTrue(install["dry_run"])
        self.assertFalse(target.exists())
        targets = {item["target"] for item in install["files"]}
        self.assertEqual(install["mode"], "skill")
        self.assertIn(str(target / "SKILL.md"), targets)
        self.assertIn(str(target / "references" / "cli-reference.md"), targets)
        self.assertIn(str(target / "ADAPTER.md"), targets)

    def test_plugin_install_and_packaging_manifests(self) -> None:
        agy_dry = self.one_line_json(
            self.cli("install", "--driver", "antigravity", "--dry-run")
        )
        self.assertTrue(
            agy_dry["target_dir"].endswith("/.gemini/config/skills/opencode-delegate"),
            agy_dry["target_dir"],
        )

        claude_dir = self.root / "claude-plugin"
        claude = self.one_line_json(
            self.cli(
                "install",
                "--driver",
                "claude",
                "--plugin",
                "--target-dir",
                str(claude_dir),
            )
        )
        self.assertEqual(claude["mode"], "plugin")
        self.assertTrue((claude_dir / ".claude-plugin" / "plugin.json").is_file())
        self.assertTrue((claude_dir / "commands" / "run.md").is_file())
        self.assertTrue(
            (claude_dir / "skills" / "opencode-delegate" / "SKILL.md").is_file()
        )
        self.assertTrue(
            (
                claude_dir
                / "skills"
                / "opencode-delegate"
                / "references"
                / "cli-reference.md"
            ).is_file()
        )

        agy_dir = self.root / "agy-plugin"
        agy = self.one_line_json(
            self.cli(
                "install",
                "--driver",
                "antigravity",
                "--plugin",
                "--target-dir",
                str(agy_dir),
            )
        )
        self.assertEqual(agy["mode"], "plugin")
        manifest = json.loads((agy_dir / "plugin.json").read_text(encoding="utf-8"))
        allowed_top = {
            "name",
            "displayName",
            "description",
            "logo",
            "suggestedPrompts",
            "version",
            "author",
            "homepage",
            "repository",
            "disabled",
        }
        self.assertTrue(set(manifest).issubset(allowed_top), set(manifest))
        self.assertEqual(manifest["name"], "opencode-delegate")
        self.assertTrue((agy_dir / "skills" / "opencode-delegate" / "SKILL.md").is_file())

        bad = self.cli("install", "--driver", "codex", "--plugin", "--dry-run")
        self.assertEqual(bad.returncode, 2)
        self.assertEqual(json.loads(bad.stdout.strip())["status"], "error")

        pyproject = tomllib.loads(
            (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8")
        )
        data_files = pyproject["tool"]["setuptools"]["data-files"]
        bundled = [rel for files in data_files.values() for rel in files]
        self.assertIn("skills/opencode-delegate/references/cli-reference.md", bundled)
        self.assertIn(".claude-plugin/plugin.json", bundled)
        self.assertIn("adapters/antigravity/plugin.json", bundled)
        for rel in bundled:
            self.assertTrue((REPO_ROOT / rel).is_file(), f"missing data-file: {rel}")

        marketplace = json.loads(
            (REPO_ROOT / ".claude-plugin" / "marketplace.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(marketplace["plugins"][0]["name"], "opencode-delegate")

    def test_diff_summary_contract(self) -> None:
        subprocess.run(
            ["git", "init", "-q"], cwd=self.repo, env=self.env, check=True
        )
        subprocess.run(
            ["git", "config", "user.name", "Test User"],
            cwd=self.repo,
            env=self.env,
            check=True,
        )
        subprocess.run(
            ["git", "config", "user.email", "test@example.invalid"],
            cwd=self.repo,
            env=self.env,
            check=True,
        )
        target = self.repo / "target.txt"
        target.write_text("old\n", encoding="utf-8")
        subprocess.run(
            ["git", "add", "target.txt"], cwd=self.repo, env=self.env, check=True
        )
        subprocess.run(
            ["git", "commit", "-qm", "initial"],
            cwd=self.repo,
            env=self.env,
            check=True,
        )

        self.env["FAKE_OC_MODE"] = "touch_forbidden"
        self.env["FAKE_OC_TOUCH"] = str(target)
        job = self.one_line_json(
            self.cli(
                "run",
                "touch a tracked file",
                "--allow-paths",
                "target.txt",
                "--no-auto",
                "--timeout",
                "20",
            )
        )
        validate(job, self.schema)
        self.assertEqual(job["status"], "ok")
        self.assertEqual(
            job["diff_summary"],
            {"files_changed": 1, "insertions": 1, "deletions": 1},
        )

    def test_doctor_warns_when_model_not_listed(self) -> None:
        self.env["FAKE_OC_MODE"] = "models_missing"
        doctor = self.one_line_json(
            self.cli(
                "doctor", "--model", "missing/model", "--driver", "generic"
            )
        )
        self.assertEqual(doctor["status"], "ok")
        model_check = next(
            check for check in doctor["checks"] if check["name"] == "model"
        )
        self.assertEqual(model_check["status"], "warn")
        self.assertIn("not listed", model_check["detail"])

    def test_gate_failure_exit_three(self) -> None:
        completed = self.cli(
            "run",
            "gate contract",
            "--gate",
            "false",
            "--no-auto",
            "--timeout",
            "20",
        )
        self.assertEqual(completed.returncode, 3, completed.stderr)
        job = json.loads(completed.stdout.strip())
        validate(job, self.schema)
        self.assertEqual(job["status"], "gate_failed")
        self.assertEqual(job["gate"]["status"], "fail")
        gate_log = Path(job["gate"]["log_path"])
        self.assertTrue(gate_log.is_file())
        self.assertIn("false", gate_log.read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main()
