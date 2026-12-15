"""Regression tests for the sprint-close launcher targets.

Covers the contract that matters for AGENTS.md Rule 12: the close command can
start the next conversation in either agent CLI, and the OpenCode targets pin the
omni/529-auto model instead of inheriting whatever the config defaults to.
"""

from __future__ import annotations

import os
import subprocess
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "tools" / "sprint" / "close.sh"
SPRINT = "20"


def run_close(
    *args: str,
    model: str | None = None,
    stdin: int | None = None,
) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k != "SPRINT_OPENCODE_MODEL"}
    if model is not None:
        env["SPRINT_OPENCODE_MODEL"] = model
    return subprocess.run(
        ["bash", str(SCRIPT), "--sprint", SPRINT, *args],
        cwd=REPO,
        capture_output=True,
        text=True,
        env=env,
        stdin=stdin,
        timeout=120,
    )


class CloseLauncherTest(unittest.TestCase):
    def test_default_prints_prompt_and_no_launch(self) -> None:
        result = run_close()
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Bootstrap prompt for the next conversation:", result.stdout)
        self.assertIn("Sprint 20 handoff OK", result.stdout)
        self.assertIn("Start it with:", result.stdout)
        self.assertNotIn("Launch target:", result.stdout)

    def test_bare_launch_resolves_a_target(self) -> None:
        result = run_close("--launch", "--print-command")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Launch target:", result.stdout)

    def test_agy_target(self) -> None:
        result = run_close("--launch", "agy", "--print-command")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Launch target: agy", result.stdout)
        self.assertIn("agy -i ", result.stdout)

    def test_opencode_target_pins_529_auto(self) -> None:
        result = run_close("--launch", "opencode", "--print-command")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("opencode mini --model omni/auto --prompt", result.stdout)
        self.assertIn("529-auto", result.stdout)

    def test_model_override_reaches_the_command(self) -> None:
        result = run_close("--launch", "opencode", "--print-command", model="omni/coding")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--model omni/coding", result.stdout)

    def test_opencode_run_target(self) -> None:
        result = run_close("--launch", "opencode-run", "--print-command")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("opencode run --model omni/auto --title", result.stdout)
        self.assertIn("kickoff", result.stdout)

    def test_opencode_tui_target_does_not_claim_a_model(self) -> None:
        result = run_close("--launch", "opencode-tui", "--print-command")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("opencode --prompt", result.stdout)
        self.assertIn("from your config", result.stdout)

    def test_unknown_target_is_rejected(self) -> None:
        result = run_close("--launch", "nope")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unknown --launch target", result.stderr)

    def test_interactive_target_refuses_a_pipe(self) -> None:
        result = run_close("--launch", "opencode", stdin=subprocess.DEVNULL)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("stdin is not a TTY", result.stderr)
        self.assertIn("opencode-run", result.stderr)

    def test_print_command_never_executes(self) -> None:
        result = run_close("--launch", "opencode", "--print-command", stdin=subprocess.DEVNULL)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Command:", result.stdout)

    def test_help_lists_every_target(self) -> None:
        result = subprocess.run(
            ["bash", str(SCRIPT), "--help"],
            cwd=REPO,
            capture_output=True,
            text=True,
            timeout=60,
        )
        self.assertEqual(result.returncode, 0)
        for target in ("agy", "opencode", "opencode-tui", "opencode-run"):
            self.assertIn(target, result.stdout)


if __name__ == "__main__":
    unittest.main()
