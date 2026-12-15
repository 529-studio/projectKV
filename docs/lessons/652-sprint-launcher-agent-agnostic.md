# Lesson 652: A Sanctioned Workflow That Hardcodes One Client

## Navigation Aid & Quick Reference
- **Domain**: Sprint boundaries, agent tooling, handoff automation.
- **Relevant Issues**: Issue #652, AGENTS.md #12, Rule 5.
- **Key Files**:
  - `tools/sprint/close.sh` (handoff validation + next-conversation launcher)
  - `.agents/skills/sprint-close/SKILL.md` (the procedure that calls it)
  - `tools/sprint/test_close.py` (launcher target contract)
- **Core Invariant**: A rule that applies to every agent CLI must be implemented by a launcher that can start every agent CLI. If the only path is hardcoded to one binary, the rule is enforced for that binary and silently skipped for the rest.

---

## 1. Symptom

`tools/sprint/close.sh --launch` ended with:

```sh
command -v agy >/dev/null 2>&1 || exit 1
exec agy -i "$PROMPT"
```

AGENTS.md #12 says a sprint boundary is crossed by starting a new conversation seeded from the handoff, and names this script as the only sanctioned way to do it. An OpenCode session could validate a handoff and read the prompt, then had nothing to run. The gateway out of the rule existed only because the launcher was written against one CLI.

Two smaller defects came from the same shortcut:

- `--help` was `sed -n '2,11p'`, a fixed slice of the header, so a new target would have been invisible in help.
- The prompt was assembled only for the `agy` argv, so any second target needed its own duplicated prompt string.

## 2. What Was Actually Wrong

Validation and launching were one function. Validation (`--sprint`, `--init`, size ceiling, numbered sections, next-sprint section, tracked, committed) is agent-agnostic and was worth keeping. Launching is per-client and is the only part that should know a binary exists. Bundling them meant "add a client" looked like "edit the validator".

## 3. The Fix

- `resolve_target` returns one of `agy`, `opencode`, `opencode-tui`, `opencode-run`, or fails on an unknown name. `auto` prefers `agy` for backward compatibility, then OpenCode.
- One `ARGV` array per target; the prompt is built once and reused.
- `opencode mini --model omni/auto --prompt "$PROMPT"` pins the model, because `omni/auto` is the alias the omni provider maps to gateway id `529-auto`. `SPRINT_OPENCODE_MODEL` overrides it.
- The full TUI has no `--model` flag, so `opencode-tui` inherits the config model and says so rather than implying a pin it cannot make.
- `--print-command` prints the argv with `%q` and exits before any `exec`, so the command is inspectable in CI.
- A non-TTY stdin is refused for interactive targets with a pointer to `opencode-run`, instead of `exec`ing a TUI into a pipe and hanging.
- `--help` now prints the whole contiguous header comment via `awk`, so a new target cannot be missing from help.

## 4. Rules Extracted

1. **A workflow tool may depend on one client only if the workflow does.** When a rule is written for "the agent", the launcher needs a target parameter before the second client exists, not after.
2. **Keep the validator client-agnostic.** Anything that checks a document must not import knowledge of a binary; the launch step is the only place a CLI name belongs.
3. **Print the argv you are about to `exec`.** `%q`-quoted, before execution. It is the cheapest way for a reviewer to see that the model pin and the prompt are real.
4. **Interactive targets must refuse a pipe.** A TUI exec'd with no TTY hangs the caller instead of failing.
5. **Help text must be derived, not sliced.** A hardcoded line range is a second, silently stale copy of the header.

## 5. Verification

- `tools/sprint/close.sh --sprint 20` prints `Sprint 20 handoff OK (9776 B, 7 sections, tracked, committed)` and the unchanged bootstrap prompt.
- `make test-tools` runs `tools/sprint/test_close.py`: 9 tests over default, `agy`, `opencode`, `opencode-tui`, `opencode-run`, model override, unknown target, `--print-command`, and help completeness.
- `opencode run --model omni/auto "Reply with exactly: LAUNCHER_OK"` returned the sentinel, so the pinned model id resolves against the gateway.
