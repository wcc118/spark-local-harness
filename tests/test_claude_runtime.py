from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from codex_local_harness import claude_runtime as cr

PROFILE = Path(__file__).resolve().parents[1] / "profiles" / "claude-only-v1.json"

STUB = """#!{python}
import json, os, pathlib, sys, time
pathlib.Path(os.environ["STUB_LOG"]).write_text(
    json.dumps({{"argv": sys.argv[1:], "stdin": sys.stdin.read()}})
)
mode = os.environ.get("STUB_MODE", "ok")
ok = {{"type": "result", "subtype": "success", "is_error": False,
      "result": os.environ.get("STUB_RESULT", "done"),
      "session_id": "sess-1", "num_turns": 2, "total_cost_usd": 0.01}}
if mode == "ok":
    print(json.dumps(ok))
elif mode == "write":
    pathlib.Path("changed.txt").write_text("x")
    print(json.dumps(ok))
elif mode == "error":
    print(json.dumps({{"subtype": "error_max_budget_usd", "is_error": True, "result": "",
                      "session_id": "sess-2", "num_turns": 1, "total_cost_usd": 3.0}}))
    sys.exit(1)
elif mode == "malformed":
    print("not json")
elif mode == "sleep":
    time.sleep(30)
"""


def _spec(name: str = "coder", **overrides) -> cr.RoleSpec:
    base = dict(
        name=name,
        model="claude-sonnet-5-5",
        authority="test",
        allowed_tools=("Read", "Edit", "Bash(git status:*)"),
        disallowed_tools=("Bash(gh:*)",),
        max_budget_usd=1.0,
        timeout_seconds=20,
        may_write_checkout=True,
    )
    base.update(overrides)
    return cr.RoleSpec(**base)


@pytest.fixture()
def checkout(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    git = ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.txt").write_text("hello\n")
    subprocess.run(git + ["add", "a.txt"], check=True)
    subprocess.run(git + ["commit", "-q", "-m", "init"], check=True)
    return repo


@pytest.fixture()
def stub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "fake-claude"
    path.write_text(STUB.format(python=sys.executable))
    path.chmod(0o755)
    monkeypatch.setenv("STUB_LOG", str(tmp_path / "stub-log.json"))
    return path


def _stub_log(tmp_path: Path) -> dict:
    return json.loads((tmp_path / "stub-log.json").read_text())


# --- profile and command construction -------------------------------------

def test_real_profile_loads_all_roles_with_expected_models():
    specs = cr.load_profile(PROFILE)
    assert set(specs) == set(cr.REQUIRED_ROLES)
    assert specs["coder"].model == "claude-sonnet-5-5"
    assert specs["reviewer"].model == "claude-opus-5-5"
    assert specs["investigator"].model == "claude-haiku-5-5"


def test_read_only_roles_have_no_write_tools_in_real_profile():
    specs = cr.load_profile(PROFILE)
    for name in ("reviewer", "investigator"):
        assert not specs[name].may_write_checkout
        assert not cr.WRITE_TOOLS.intersection(specs[name].allowed_tools)


def test_profile_rejects_write_tool_on_read_only_role(tmp_path: Path):
    data = json.loads(PROFILE.read_text())
    data["roles"]["reviewer"]["allowed_tools"].append("Edit")
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="read-only role reviewer"):
        cr.load_profile(bad)


def test_profile_rejects_missing_role(tmp_path: Path):
    data = json.loads(PROFILE.read_text())
    del data["roles"]["investigator"]
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="missing roles: investigator"):
        cr.load_profile(bad)


def test_build_command_is_headless_bounded_and_tool_scoped():
    argv = cr.build_command(_spec(), claude_bin="/bin/claude")
    assert argv[0] == "/bin/claude"
    assert argv[1] == "-p"
    assert argv[argv.index("--model") + 1] == "claude-sonnet-5-5"
    assert argv[argv.index("--output-format") + 1] == "json"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--max-budget-usd") + 1] == "1.00"
    assert "--no-session-persistence" in argv
    assert argv[argv.index("--setting-sources") + 1] == ""
    assert "--strict-mcp-config" in argv
    allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
    assert allowed == ["Read", "Edit", "Bash(git status:*)"]
    assert argv[argv.index("--disallowedTools") + 1] == "Bash(gh:*)"


# --- run behaviour ---------------------------------------------------------

def test_dirty_checkout_is_refused_before_any_model_call(checkout, stub, tmp_path):
    (checkout / "untracked.txt").write_text("x")
    result = cr.run_role(_spec(), checkout, "task", tmp_path / "run",
                         claude_bin=str(stub))
    assert result.exit_code == cr.EXIT_CONTRACT
    assert result.status == "dirty-checkout"
    assert not (tmp_path / "stub-log.json").exists()


def test_successful_run_records_normalized_summary(checkout, stub, tmp_path):
    run_dir = tmp_path / "run"
    result = cr.run_role(_spec(), checkout, "implement X", run_dir,
                         claude_bin=str(stub))
    assert result.exit_code == cr.EXIT_OK
    assert result.status == "success"
    assert result.session_id == "sess-1"
    assert result.num_turns == 2
    assert result.cost_usd == pytest.approx(0.01)
    assert result.result_text == "done"
    summary = json.loads((run_dir / "summary.json").read_text())
    assert summary["exit_code"] == 0
    assert "result_text" not in summary  # no prompt or output content in health records
    log = _stub_log(tmp_path)
    assert log["stdin"] == "implement X"
    assert "--permission-mode" in log["argv"]


def test_model_error_is_reported_as_failure(checkout, stub, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_MODE", "error")
    result = cr.run_role(_spec(), checkout, "task", tmp_path / "run",
                         claude_bin=str(stub))
    assert result.exit_code == cr.EXIT_FAILED
    assert result.status == "error_max_budget_usd"
    assert result.cost_usd == pytest.approx(3.0)


def test_malformed_output_is_a_contract_failure(checkout, stub, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_MODE", "malformed")
    result = cr.run_role(_spec(), checkout, "task", tmp_path / "run",
                         claude_bin=str(stub))
    assert result.exit_code == cr.EXIT_CONTRACT
    assert result.status == "malformed-output"


def test_read_only_role_that_changes_checkout_is_rejected(checkout, stub, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_MODE", "write")
    spec = _spec("reviewer", may_write_checkout=False)
    result = cr.run_role(spec, checkout, "review", tmp_path / "run",
                         claude_bin=str(stub))
    assert result.exit_code == cr.EXIT_CONTRACT
    assert result.status == "read-only-role-changed-checkout"


def test_writing_role_may_change_checkout(checkout, stub, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_MODE", "write")
    result = cr.run_role(_spec("coder"), checkout, "task", tmp_path / "run",
                         claude_bin=str(stub))
    assert result.exit_code == cr.EXIT_OK


def test_timeout_is_reported_as_timeout(checkout, stub, tmp_path, monkeypatch):
    monkeypatch.setenv("STUB_MODE", "sleep")
    result = cr.run_role(_spec(timeout_seconds=1), checkout, "task",
                         tmp_path / "run", claude_bin=str(stub))
    assert result.exit_code == cr.EXIT_TIMEOUT
    assert result.status == "timeout"


def test_cli_main_returns_run_exit_code(checkout, stub, tmp_path, capsys):
    packet = tmp_path / "packet.md"
    packet.write_text("task")
    profile = tmp_path / "profile.json"
    profile.write_text(PROFILE.read_text())
    code = cr.main([
        "investigator", "--checkout", str(checkout), "--packet", str(packet),
        "--profile", str(profile), "--run-dir", str(tmp_path / "run"),
        "--claude-bin", str(stub),
    ])
    assert code == cr.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["role"] == "investigator"
    assert out["model"] == "claude-haiku-5-5"


# --- reviewer verdict extraction ---------------------------------------------

def _review(checkout, stub, tmp_path, monkeypatch, text: str):
    monkeypatch.setenv("STUB_RESULT", text)
    run_dir = tmp_path / "run"
    spec = _spec("reviewer", may_write_checkout=False, allowed_tools=("Read",))
    result = cr.run_role(spec, checkout, "review", run_dir, claude_bin=str(stub))
    summary = json.loads((run_dir / "summary.json").read_text())
    return result, summary, run_dir


@pytest.mark.parametrize("verdict", ["APPROVE", "REQUEST_CHANGES"])
def test_reviewer_final_verdict_is_extracted_into_summary(
    checkout, stub, tmp_path, monkeypatch, verdict
):
    findings = [{"file": "a.txt", "summary": "nit"}]
    text = "Looked at a.txt.\n\n" + json.dumps({"verdict": verdict, "findings": findings})
    result, summary, _ = _review(checkout, stub, tmp_path, monkeypatch, text)
    assert result.exit_code == cr.EXIT_OK
    assert result.status == "success"
    assert result.verdict == verdict
    assert result.findings == findings
    assert summary["verdict"] == verdict
    assert summary["findings"] == findings


def test_reviewer_verdict_inside_trailing_code_fence_is_accepted(
    checkout, stub, tmp_path, monkeypatch
):
    text = 'Review done.\n```json\n{"verdict": "APPROVE", "findings": []}\n```\n'
    result, summary, _ = _review(checkout, stub, tmp_path, monkeypatch, text)
    assert result.exit_code == cr.EXIT_OK
    assert summary["verdict"] == "APPROVE"
    assert summary["findings"] == []


@pytest.mark.parametrize("text", [
    "Looks good to me, APPROVE.",
    '{"verdict": "LGTM", "findings": []}',
    '{"verdict": "approve", "findings": []}',
    '{"verdict": "APPROVE", "findings": "none"}',
    '{"verdict": "APPROVE", "findings": []}\nActually, wait, more text.',
    '{"verdict": "APPROVE", "findings": [',
])
def test_reviewer_without_valid_final_verdict_is_malformed_not_approval(
    checkout, stub, tmp_path, monkeypatch, text
):
    result, summary, run_dir = _review(checkout, stub, tmp_path, monkeypatch, text)
    assert result.exit_code == cr.EXIT_CONTRACT
    assert result.status == "malformed-verdict"
    assert result.verdict is None
    assert summary["status"] == "malformed-verdict"
    assert summary["verdict"] is None
    assert json.loads((run_dir / "verdict.json").read_text())["status"] == "malformed-verdict"


def test_reviewer_with_multiple_verdicts_uses_last_and_is_ambiguous(
    checkout, stub, tmp_path, monkeypatch
):
    first = {"verdict": "APPROVE", "findings": []}
    last = {"verdict": "REQUEST_CHANGES", "findings": [{"summary": "bug"}]}
    text = f"Draft: {json.dumps(first)}\nFinal:\n{json.dumps(last)}"
    result, summary, run_dir = _review(checkout, stub, tmp_path, monkeypatch, text)
    assert result.exit_code == cr.EXIT_CONTRACT
    assert result.status == "ambiguous-verdict"
    # Not approvable: no verdict or findings are exposed; both candidates stay on record.
    assert result.verdict is None
    assert summary["verdict"] is None
    assert summary["findings"] is None
    recorded = json.loads((run_dir / "verdict.json").read_text())
    assert recorded["candidates"] == [first, last]


def test_nested_verdict_key_is_not_counted_as_separate_candidate():
    text = json.dumps({"verdict": "APPROVE", "findings": [{"verdict": "x"}]})
    parsed = cr.extract_verdict(text)
    assert parsed.status == "ok"
    assert len(parsed.candidates) == 1


@pytest.mark.parametrize("role", ["coder", "test_designer", "investigator"])
def test_non_reviewer_roles_ignore_verdict_text(checkout, stub, tmp_path, monkeypatch, role):
    monkeypatch.setenv("STUB_RESULT", "no verdict here")
    run_dir = tmp_path / "run"
    result = cr.run_role(_spec(role), checkout, "task", run_dir, claude_bin=str(stub))
    assert result.exit_code == cr.EXIT_OK
    assert result.status == "success"
    assert result.verdict is None
    summary = json.loads((run_dir / "summary.json").read_text())
    assert "verdict" not in summary and "findings" not in summary
    assert not (run_dir / "verdict.json").exists()


# --- opt-in memory ----------------------------------------------------------

def test_memory_is_off_by_default_in_real_profile():
    settings = cr.load_memory(PROFILE)
    assert settings.enabled is False
    argv = cr.build_command(_spec(), "claude", settings)
    assert "--mcp-config" not in argv
    assert not any(t.startswith("mcp__memory__") for t in argv)


def test_enabled_memory_adds_mcp_config_tools_and_search_preamble(checkout, stub, tmp_path):
    mcp = tmp_path / "mcp.json"
    mcp.write_text("{}")
    settings = cr.MemorySettings(enabled=True, mcp_config=mcp)
    argv = cr.build_command(_spec(), str(stub), settings)
    assert argv[argv.index("--mcp-config") + 1] == str(mcp)
    allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
    assert "mcp__memory__search_memory" in allowed
    result = cr.run_role(_spec(), checkout, "implement X", tmp_path / "run",
                         claude_bin=str(stub), memory=settings)
    assert result.exit_code == cr.EXIT_OK
    assert _stub_log(tmp_path)["stdin"].startswith("Before starting, search shared memory")
    assert _stub_log(tmp_path)["stdin"].endswith("implement X")


def test_memory_enabled_without_config_is_rejected(tmp_path):
    p = tmp_path / "p.json"
    p.write_text(json.dumps({"memory": {"enabled": True, "mcp_config": None}}))
    with pytest.raises(ValueError, match="no mcp_config"):
        cr.load_memory(p)


def test_memory_preamble_tools_are_all_allowed_when_memory_enabled(tmp_path):
    settings = cr.MemorySettings(enabled=True, mcp_config=tmp_path / "mcp.json")
    argv = cr.build_command(_spec(), "claude", settings)
    allowed = argv[argv.index("--allowedTools") + 1:argv.index("--disallowedTools")]
    for tool in ("mcp__memory__search_memory", "mcp__memory__get_memory",
                 "mcp__memory__record_memory_use"):
        assert tool in allowed


def test_ambiguous_verdict_never_exposes_a_verdict_even_when_last_is_approve(tmp_path):
    text = ('{"verdict": "REQUEST_CHANGES", "findings": []}\n'
            '{"verdict": "APPROVE", "findings": []}')
    parsed = cr.extract_verdict(text)
    assert parsed.status == "ambiguous-verdict"
    captured = {}

    def finish(code, status, **extra):
        captured.update(code=code, status=status, **extra)
        return captured

    run_dir = tmp_path / "run"
    run_dir.mkdir()
    cr._finish_verdict(parsed, run_dir, finish, {})
    assert captured["code"] == cr.EXIT_CONTRACT
    assert captured["status"] == "ambiguous-verdict"
    assert captured["verdict"] is None
    assert captured["findings"] is None
    record = json.loads((run_dir / "verdict.json").read_text())
    assert record["verdict"] is None
    assert [c["verdict"] for c in record["candidates"]] == ["REQUEST_CHANGES", "APPROVE"]


def test_truncated_outer_object_cannot_expose_a_nested_approve():
    text = ('{"verdict": "REQUEST_CHANGES", "findings": '
            '[{"verdict": "APPROVE", "findings": []}')
    parsed = cr.extract_verdict(text)
    assert parsed.status == "malformed-verdict"
    assert parsed.verdict is None


def test_stray_brace_in_prose_fails_closed_not_approved():
    text = 'Note: use {x later.\n{"verdict": "APPROVE", "findings": []}'
    assert cr.extract_verdict(text).status == "malformed-verdict"


def test_repeated_verdict_key_in_one_object_is_malformed_not_approve():
    text = '{"verdict": "REQUEST_CHANGES", "verdict": "APPROVE", "findings": []}'
    parsed = cr.extract_verdict(text)
    assert parsed.status == "malformed-verdict"
    assert parsed.verdict is None


def test_mixed_candidates_report_ambiguous_even_when_last_is_invalid():
    text = ('{"verdict": "APPROVE", "findings": []}\n'
            '{"verdict": "MAYBE", "findings": []}')
    parsed = cr.extract_verdict(text)
    assert parsed.status == "ambiguous-verdict"
    assert parsed.verdict is None


def test_child_environment_puts_checkout_src_on_pythonpath(checkout, tmp_path, monkeypatch):
    (checkout / "src").mkdir()
    seen = {}

    def runner(argv, **kwargs):
        seen["env"] = kwargs["env"]
        return subprocess.CompletedProcess(argv, 0, stdout='{"is_error": false, "result": "ok"}', stderr="")

    monkeypatch.setenv("PYTHONPATH", "/opt/extra")
    cr.run_role(_spec(), checkout, "task", tmp_path / "run", claude_bin="claude", runner=runner)
    assert seen["env"]["PYTHONPATH"] == f"{checkout.resolve() / 'src'}{os.pathsep}/opt/extra"
    assert seen["env"]["PYTHONDONTWRITEBYTECODE"] == "1"


def test_child_environment_without_src_leaves_pythonpath_alone(checkout, tmp_path, monkeypatch):
    seen = {}

    def runner(argv, **kwargs):
        seen["env"] = kwargs["env"]
        return subprocess.CompletedProcess(argv, 0, stdout='{"is_error": false, "result": "ok"}', stderr="")

    monkeypatch.delenv("PYTHONPATH", raising=False)
    cr.run_role(_spec(), checkout, "task", tmp_path / "run", claude_bin="claude", runner=runner)
    assert "PYTHONPATH" not in seen["env"] or seen["env"]["PYTHONPATH"] == ""


def test_relative_checkout_gives_absolute_pythonpath(checkout, tmp_path, monkeypatch):
    (checkout / "src").mkdir()
    seen = {}

    def runner(argv, **kwargs):
        seen["env"] = kwargs["env"]
        seen["cwd"] = kwargs["cwd"]
        return subprocess.CompletedProcess(argv, 0, stdout='{"is_error": false, "result": "ok"}', stderr="")

    monkeypatch.chdir(checkout.parent)
    monkeypatch.delenv("PYTHONPATH", raising=False)
    cr.run_role(_spec(), Path(checkout.name), "task", tmp_path / "run",
                claude_bin="claude", runner=runner)
    assert Path(seen["env"]["PYTHONPATH"]).is_absolute()
    assert seen["env"]["PYTHONPATH"] == str(checkout.resolve() / "src")
    assert Path(seen["cwd"]).is_absolute()
