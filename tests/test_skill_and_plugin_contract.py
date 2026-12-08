"""Contract tests for the agentskills.io skill, plugins, and trigger evals."""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from opencode_delegate.cli import build_parser

REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "skills" / "opencode-delegate"
SKILL = SKILL_DIR / "SKILL.md"
OPENAI = SKILL_DIR / "agents" / "openai.yaml"
AGENT = REPO_ROOT / "agents" / "opencode-worker.md"
EVALS = REPO_ROOT / "evals" / "trigger_evals.json"
README = REPO_ROOT / "README.md"
COMMANDS = REPO_ROOT / "commands"

CORE_COMMANDS = {"run", "status", "result", "cancel", "ledger", "doctor", "install"}
LINK_RE = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)(?:\s+[^)]*)?\)")
FENCE_RE = re.compile(r"```[^\n]*\n(.*?)```", re.DOTALL)
CLI_RE = re.compile(r"\b(?:opencode-delegate|oc-exec)\s+([a-z][a-z0-9-]*)")
FLAG_RE = re.compile(r"--[a-z][a-z0-9-]*")
INLINE_RE = re.compile(r"`([^`\n]+)`")


def _strip_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def _frontmatter(text: str) -> dict[str, object]:
    assert text.startswith("---\n"), "frontmatter must start on line 1"
    end = text.find("\n---\n", 4)
    assert end != -1, "frontmatter must be closed"
    data: dict[str, object] = {}
    current: str | None = None
    for raw in text[4:end].splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t":
            key, _, value = raw.strip().partition(":")
            assert current is not None, f"nested key without parent: {raw!r}"
            assert isinstance(data[current], dict)
            data[current][key.strip()] = _strip_quotes(value)  # type: ignore[index]
            continue
        key, _, value = raw.partition(":")
        key = key.strip()
        if value.strip():
            data[key] = _strip_quotes(value)
            current = None
        else:
            data[key] = {}
            current = key
    return data


def _simple_yaml(text: str) -> dict[str, object]:
    """Parse the small two-level YAML surface used by openai.yaml."""
    data: dict[str, object] = {}
    current: str | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        if raw[0] in " \t":
            key, _, value = raw.strip().partition(":")
            assert current is not None, f"nested key without parent: {raw!r}"
            assert isinstance(data[current], dict)
            scalar = _strip_quotes(value)
            data[current][key.strip()] = (  # type: ignore[index]
                False if scalar == "false" else True if scalar == "true" else scalar
            )
            continue
        key, _, value = raw.partition(":")
        key = key.strip()
        if value.strip():
            data[key] = _strip_quotes(value)
            current = None
        else:
            data[key] = {}
            current = key
    return data


def _estimate_tokens(text: str) -> int:
    return math.ceil(len(text.encode("utf-8")) / 4)


def _markdown_links(path: Path) -> list[str]:
    text = path.read_text(encoding="utf-8")
    links = []
    for target in LINK_RE.findall(text):
        if target.startswith(("http://", "https://", "mailto:", "#")):
            continue
        links.append(target)
    return links


def _flags(line: str) -> set[str]:
    """Flags outside quoted task text (a task may legitimately contain --foo)."""
    return set(FLAG_RE.findall(re.sub(r'"[^"]*"', "", line)))


def _documented_cli() -> tuple[set[str], set[str]]:
    sources = [README, SKILL, SKILL_DIR / "references" / "cli-reference.md"]
    sources += sorted(COMMANDS.glob("*.md"))
    sources += sorted((REPO_ROOT / "adapters").glob("*/README.md"))
    sources += [SKILL_DIR / "references" / "drivers.md"]

    commands: set[str] = set()
    flags: set[str] = set()
    for path in sources:
        text = path.read_text(encoding="utf-8")
        blocks = FENCE_RE.findall(text)
        for block in blocks:
            found = CLI_RE.findall(block)
            if not found:
                continue
            commands.update(found)
            for line in block.splitlines():
                flags.update(_flags(line))
        for span in INLINE_RE.findall(text):
            found = CLI_RE.findall(span)
            if found:
                commands.update(found)
                flags.update(_flags(span))
            elif span.startswith("-") and " " not in span:
                flags.update(_flags(span))
    return commands, flags


def _parser_surface() -> tuple[set[str], set[str]]:
    parser = build_parser()
    commands: set[str] = set()
    flags: set[str] = set()

    def walk(current: argparse.ArgumentParser) -> None:
        for action in current._actions:
            flags.update(action.option_strings)
            if isinstance(action, argparse._SubParsersAction):
                for name, child in action.choices.items():
                    commands.add(name)
                    walk(child)

    walk(parser)
    return commands, flags


class SkillAndPluginContractTest(unittest.TestCase):
    def test_skill_frontmatter_follows_agentskills_spec(self) -> None:
        text = SKILL.read_text(encoding="utf-8")
        meta = _frontmatter(text)

        self.assertEqual(meta["name"], SKILL.parent.name)
        description = meta["description"]
        self.assertIsInstance(description, str)
        self.assertTrue(description.strip())
        self.assertLessEqual(len(description), 1024)
        self.assertEqual(meta["license"], "MIT")

        compatibility = meta["compatibility"]
        self.assertIsInstance(compatibility, str)
        self.assertLessEqual(len(compatibility), 500)
        self.assertNotIn("[", compatibility)

        self.assertEqual(meta["disable-model-invocation"], "true")
        self.assertIsInstance(meta["metadata"], dict)
        self.assertEqual(meta["metadata"]["opencode/autoinvoke"], "false")  # type: ignore[index]

        lines = len(text.splitlines())
        tokens = _estimate_tokens(text)
        self.assertLessEqual(lines, 70, f"SKILL.md has {lines} lines")
        self.assertLessEqual(tokens, 650, f"SKILL.md is ~{tokens} tokens")

    def test_openai_manifest_disables_implicit_invocation(self) -> None:
        data = _simple_yaml(OPENAI.read_text(encoding="utf-8"))
        interface = data["interface"]
        self.assertIsInstance(interface, dict)
        self.assertTrue(interface["display_name"])  # type: ignore[index]
        self.assertTrue(interface["short_description"])  # type: ignore[index]
        policy = data["policy"]
        self.assertIsInstance(policy, dict)
        self.assertIs(policy["allow_implicit_invocation"], False)  # type: ignore[index]

    def test_relative_markdown_links_exist(self) -> None:
        for path in (SKILL, README):
            for target in _markdown_links(path):
                relative = target.split("#", 1)[0].rstrip("/")
                self.assertTrue(
                    (path.parent / relative).exists(),
                    f"{path.relative_to(REPO_ROOT)}: broken link {target}",
                )

    def test_commands_exist_and_are_tracked_by_gitignore(self) -> None:
        for name in ("run", "status", "result", "cancel", "doctor"):
            path = COMMANDS / f"{name}.md"
            self.assertTrue(path.is_file(), f"missing command: {path}")
            rel = path.relative_to(REPO_ROOT).as_posix()
            ignored = subprocess.run(
                ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", rel],
                check=False,
            )
            self.assertEqual(ignored.returncode, 1, f"{rel} is gitignored")

        gitignore = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("/result.md", gitignore.splitlines())
        self.assertIn("/result.full.md", gitignore.splitlines())

    def test_documented_cli_surface_exists(self) -> None:
        documented_commands, documented_flags = _documented_cli()
        parser_commands, parser_flags = _parser_surface()

        self.assertTrue(CORE_COMMANDS.issubset(documented_commands))
        self.assertEqual(
            sorted(documented_commands - parser_commands),
            [],
            "documented subcommands missing from build_parser()",
        )
        self.assertEqual(
            sorted(documented_flags - parser_flags),
            [],
            "documented flags missing from build_parser()",
        )

    def test_agent_definition_is_concise(self) -> None:
        text = AGENT.read_text(encoding="utf-8")
        self.assertLessEqual(len(text.splitlines()), 30)
        meta = _frontmatter(text)
        self.assertEqual(meta["name"], "opencode-worker")
        self.assertTrue(meta["description"])

    def test_trigger_evals_cover_positive_and_negative_cases(self) -> None:
        data = json.loads(EVALS.read_text(encoding="utf-8"))
        cases = data["cases"]
        self.assertGreaterEqual(len(cases), 8)
        ids = [case["id"] for case in cases]
        self.assertEqual(len(ids), len(set(ids)))

        positives = [c for c in cases if c["kind"] == "positive"]
        negatives = [c for c in cases if c["kind"] == "negative"]
        self.assertTrue(positives)
        self.assertTrue(negatives)
        self.assertTrue(all(c["should_trigger"] is True for c in positives))
        self.assertTrue(all(c["should_trigger"] is False for c in negatives))
        for case in cases:
            self.assertIsInstance(case["should_trigger"], bool)
            self.assertTrue(case["input"].strip())
            self.assertTrue(case["reason"].strip())


if __name__ == "__main__":
    unittest.main()
