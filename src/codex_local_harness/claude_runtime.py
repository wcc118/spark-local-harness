"""Claude Code headless runtime for bounded harness roles (claude-only profile).

Each role runs as one `claude -p` process in a clean checkout, with a per-role
tool allowlist, a dollar budget and a wall-clock timeout. The packet is sent on
stdin. The process exits after one result, so the harness can acknowledge it
like any other worker run. Enforcement is at tool level and checkout level; it
is not a sandbox.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Sequence

EXIT_OK = 0
EXIT_FAILED = 1
EXIT_TIMEOUT = 124
EXIT_CONTRACT = 65  # matches the local worker's precondition/contract exit

WRITE_TOOLS = frozenset({"Edit", "Write", "MultiEdit", "NotebookEdit"})
REQUIRED_ROLES = ("coder", "reviewer", "investigator", "test_designer")
VERDICT_ROLE = "reviewer"
VALID_VERDICTS = ("APPROVE", "REQUEST_CHANGES")

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True)
class RoleSpec:
    name: str
    model: str
    authority: str
    allowed_tools: tuple[str, ...]
    disallowed_tools: tuple[str, ...]
    max_budget_usd: float
    timeout_seconds: int
    may_write_checkout: bool


@dataclass(frozen=True)
class RunResult:
    exit_code: int
    status: str
    role: str
    model: str
    session_id: str | None
    num_turns: int | None
    cost_usd: float | None
    result_text: str
    run_dir: Path
    verdict: str | None = None
    findings: list | None = None


@dataclass(frozen=True)
class VerdictExtraction:
    """Outcome of parsing a reviewer's final JSON verdict object."""

    status: str  # "ok", "malformed-verdict" or "ambiguous-verdict"
    verdict: str | None
    findings: list | None
    candidates: list[dict] = field(default_factory=list)
    reason: str = ""


# Only whitespace or a closing code fence may follow the final verdict object.
_TRAILER = re.compile(r"\s*(```\s*)?\Z")


DUPLICATE_VERDICT_KEY = "__duplicate_verdict_key__"


def _object_with_duplicate_marker(pairs: list[tuple[str, object]]) -> dict:
    """Build an object, flagging a repeated "verdict" key instead of silently keeping the last."""
    obj = dict(pairs)
    if sum(1 for key, _ in pairs if key == "verdict") > 1:
        obj[DUPLICATE_VERDICT_KEY] = True
    return obj


def _verdict_candidates(text: str) -> tuple[list[dict], int, bool]:
    """Return top-level verdict objects, where the last one ends, and whether any '{' failed to decode.

    A '{' that does not decode may hide a nested verdict-shaped object, so the caller must
    treat any such failure as malformed rather than resuming inside it.
    """
    decoder = json.JSONDecoder(object_pairs_hook=_object_with_duplicate_marker)
    candidates: list[dict] = []
    last_end = -1
    broken = False
    pos = text.find("{")
    while pos != -1:
        try:
            obj, end = decoder.raw_decode(text, pos)
        except json.JSONDecodeError:
            broken = True
            pos = text.find("{", pos + 1)
            continue
        if isinstance(obj, dict) and "verdict" in obj:
            candidates.append(obj)
            last_end = end
        # Skip past the whole object so nested objects are not counted separately.
        pos = text.find("{", end)
    return candidates, last_end, broken


def extract_verdict(text: str) -> VerdictExtraction:
    """Parse the reviewer verdict; anything but a final, known verdict fails closed."""
    candidates, last_end, broken = _verdict_candidates(text)

    def malformed(reason: str) -> VerdictExtraction:
        return VerdictExtraction("malformed-verdict", None, None, candidates, reason)

    if broken:
        return malformed("undecodable JSON fragment; a nested verdict cannot be ruled out")
    if not candidates:
        return malformed("no verdict object found")
    if not _TRAILER.match(text, last_end):
        return malformed("text does not end with the verdict object")
    last = candidates[-1]
    if any(c.get(DUPLICATE_VERDICT_KEY) for c in candidates):
        return malformed("verdict object repeats the verdict key")
    if len(candidates) > 1:
        # Not approvable: the last object is recorded for audit but not exposed.
        return VerdictExtraction("ambiguous-verdict", None, None, candidates,
                                 "more than one verdict object; last one recorded but not exposed")
    verdict = last.get("verdict")
    if verdict not in VALID_VERDICTS:
        return malformed("unknown verdict value")
    findings = last.get("findings", [])
    if not isinstance(findings, list):
        return malformed("findings is not a list")
    return VerdictExtraction("ok", verdict, findings, candidates)


def load_profile(path: Path) -> dict[str, RoleSpec]:
    """Load and validate role specs from a claude-only profile file."""
    data = json.loads(path.read_text(encoding="utf-8"))
    if data.get("runtime") != "claude-code-headless":
        raise ValueError("profile runtime must be claude-code-headless")
    roles = data.get("roles", {})
    missing = [r for r in REQUIRED_ROLES if r not in roles]
    if missing:
        raise ValueError(f"profile missing roles: {', '.join(missing)}")
    specs: dict[str, RoleSpec] = {}
    for name, raw in roles.items():
        allowed = tuple(raw.get("allowed_tools", ()))
        if not allowed:
            raise ValueError(f"role {name} has no allowed tools")
        may_write = bool(raw.get("may_write_checkout", False))
        if not may_write and WRITE_TOOLS.intersection(allowed):
            raise ValueError(f"read-only role {name} lists a write tool")
        specs[name] = RoleSpec(
            name=name,
            model=raw["model"],
            authority=raw["authority"],
            allowed_tools=allowed,
            disallowed_tools=tuple(raw.get("disallowed_tools", ())),
            max_budget_usd=float(raw["max_budget_usd"]),
            timeout_seconds=int(raw["timeout_seconds"]),
            may_write_checkout=may_write,
        )
    return specs


MEMORY_TOOLS = (
    "mcp__memory__search_memory",
    "mcp__memory__get_memory",
    "mcp__memory__record_memory_use",
)
MEMORY_PREAMBLE = (
    "Before starting, search shared memory for lessons relevant to this task "
    "(search_memory, then get_memory for promising hits). Apply a lesson only if its "
    "conditions match this task; record_memory_use only when you actually applied one.\n\n"
)


@dataclass(frozen=True)
class MemorySettings:
    enabled: bool
    mcp_config: Path | None


def load_memory(path: Path) -> MemorySettings:
    data = json.loads(path.read_text(encoding="utf-8")).get("memory", {})
    enabled = bool(data.get("enabled", False))
    config = data.get("mcp_config")
    if enabled and not config:
        raise ValueError("memory enabled but no mcp_config given")
    return MemorySettings(enabled=enabled, mcp_config=Path(config) if config else None)


def build_command(
    spec: RoleSpec,
    claude_bin: str = "claude",
    memory: MemorySettings | None = None,
) -> list[str]:
    allowed = list(spec.allowed_tools)
    use_memory = bool(memory and memory.enabled)
    if use_memory:
        allowed += [t for t in MEMORY_TOOLS if t not in allowed]
    argv = [
        claude_bin,
        "-p",
        "--model", spec.model,
        "--output-format", "json",
        "--permission-mode", "dontAsk",
        "--max-budget-usd", f"{spec.max_budget_usd:.2f}",
        "--no-session-persistence",
        # No user, project or local settings: user CLAUDE.md, hooks, allow rules and the checkout's
        # own .claude/settings*.json cannot widen the role allowlist. Claude Code still runs some
        # read-only commands on its own and managed policy still applies, so this is not a full sandbox.
        "--setting-sources", "",
        "--strict-mcp-config",
        "--allowedTools", *allowed,
    ]
    if spec.disallowed_tools:
        argv += ["--disallowedTools", *spec.disallowed_tools]
    if use_memory:
        argv += ["--mcp-config", str(memory.mcp_config)]
    return argv


def _git_status(checkout: Path) -> str:
    proc = subprocess.run(
        ["git", "-C", str(checkout), "status", "--porcelain=v1"],
        capture_output=True, text=True, check=True,
    )
    return proc.stdout


def run_role(
    spec: RoleSpec,
    checkout: Path,
    packet_text: str,
    run_dir: Path,
    *,
    claude_bin: str = "claude",
    memory: MemorySettings | None = None,
    runner: Runner = subprocess.run,
) -> RunResult:
    run_dir.mkdir(parents=True, exist_ok=True)
    # The child runs inside the checkout, so every path it receives must be absolute.
    checkout = Path(checkout).resolve()
    if memory and memory.enabled:
        packet_text = MEMORY_PREAMBLE + packet_text
    (run_dir / "packet.md").write_text(packet_text, encoding="utf-8")

    def finish(code: int, status: str, **extra) -> RunResult:
        base = dict(
            session_id=None, num_turns=None, cost_usd=None, result_text="",
        )
        base.update(extra)
        result = RunResult(
            exit_code=code, status=status, role=spec.name, model=spec.model,
            run_dir=run_dir, **base,
        )
        summary = {
            "role": result.role,
            "model": result.model,
            "exit_code": result.exit_code,
            "status": result.status,
            "session_id": result.session_id,
            "num_turns": result.num_turns,
            "cost_usd": result.cost_usd,
        }
        if spec.name == VERDICT_ROLE:
            summary["verdict"] = result.verdict
            summary["findings"] = result.findings
        (run_dir / "summary.json").write_text(
            json.dumps(summary, indent=2) + "\n", encoding="utf-8"
        )
        return result

    if _git_status(checkout).strip():
        return finish(EXIT_CONTRACT, "dirty-checkout")

    argv = build_command(spec, claude_bin, memory)
    # Keep the checkout clean: test runs must not leave bytecode or pytest cache behind.
    # Make `python3 -m pytest` work without an env prefix: the allowlist matches the bare command.
    src_dir = checkout / "src"
    inherited = os.environ.get("PYTHONPATH", "")
    pythonpath = str(src_dir) + (os.pathsep + inherited if inherited else "") if src_dir.is_dir() else inherited
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1", PYTEST_ADDOPTS="-p no:cacheprovider")
    if pythonpath:
        env["PYTHONPATH"] = pythonpath
    try:
        proc = runner(
            argv, input=packet_text, cwd=str(checkout), env=env,
            capture_output=True, text=True, timeout=spec.timeout_seconds,
        )
    except subprocess.TimeoutExpired:
        return finish(EXIT_TIMEOUT, "timeout")

    (run_dir / "result.json").write_text(proc.stdout or "", encoding="utf-8")
    (run_dir / "stderr.log").write_text(proc.stderr or "", encoding="utf-8")

    if not spec.may_write_checkout and _git_status(checkout).strip():
        return finish(EXIT_CONTRACT, "read-only-role-changed-checkout")

    try:
        payload = json.loads(proc.stdout)
    except (json.JSONDecodeError, TypeError):
        return finish(EXIT_CONTRACT, "malformed-output")
    if not isinstance(payload, dict):
        return finish(EXIT_CONTRACT, "malformed-output")

    extra = dict(
        session_id=payload.get("session_id"),
        num_turns=payload.get("num_turns"),
        cost_usd=payload.get("total_cost_usd"),
        result_text=str(payload.get("result") or ""),
    )
    if proc.returncode != 0 or payload.get("is_error"):
        return finish(EXIT_FAILED, str(payload.get("subtype") or "error"), **extra)
    if spec.name == VERDICT_ROLE:
        return _finish_verdict(extract_verdict(extra["result_text"]), run_dir, finish, extra)
    return finish(EXIT_OK, "success", **extra)


def _finish_verdict(
    parsed: VerdictExtraction,
    run_dir: Path,
    finish: Callable[..., RunResult],
    extra: dict,
) -> RunResult:
    """Record every candidate, then map the parse outcome to an exit code."""
    (run_dir / "verdict.json").write_text(
        json.dumps({
            "status": parsed.status,
            "reason": parsed.reason,
            # Only an ok outcome exposes a verdict; candidates are kept for audit either way.
            "verdict": parsed.verdict if parsed.status == "ok" else None,
            "findings": parsed.findings if parsed.status == "ok" else None,
            "candidates": parsed.candidates,
        }, indent=2) + "\n",
        encoding="utf-8",
    )
    if parsed.status == "ok":
        extra = dict(extra, verdict=parsed.verdict, findings=parsed.findings)
        return finish(EXIT_OK, "success", **extra)
    # Malformed and ambiguous verdicts are never treated as approval and expose no verdict.
    extra = dict(extra, verdict=None, findings=None)
    return finish(EXIT_CONTRACT, parsed.status, **extra)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="codex-local-claude-worker")
    parser.add_argument("role", choices=REQUIRED_ROLES)
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--packet", type=Path, required=True)
    parser.add_argument("--profile", type=Path, required=True)
    parser.add_argument("--run-dir", type=Path, required=True)
    parser.add_argument("--claude-bin", default="claude")
    args = parser.parse_args(argv)

    specs = load_profile(args.profile)
    result = run_role(
        specs[args.role],
        args.checkout,
        args.packet.read_text(encoding="utf-8"),
        args.run_dir,
        claude_bin=args.claude_bin,
        memory=load_memory(args.profile),
    )
    print(json.dumps({
        "exit_code": result.exit_code,
        "status": result.status,
        "role": result.role,
        "model": result.model,
        "run_dir": str(result.run_dir),
        "result_text": result.result_text,
        "verdict": result.verdict,
        "findings": result.findings,
    }, indent=2))
    return result.exit_code


if __name__ == "__main__":
    raise SystemExit(main())
