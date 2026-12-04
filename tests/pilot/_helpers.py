import subprocess
from pathlib import Path


def git_repo(tmp_path: Path, name: str = "repo") -> Path:
    repo = tmp_path / name
    repo.mkdir()
    g = ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    (repo / "a.txt").write_text("x\n")
    subprocess.run(g + ["add", "a.txt"], check=True)
    subprocess.run(g + ["commit", "-q", "-m", "init"], check=True)
    return repo


def spec(name="coder", may_write=True, timeout=5):
    from codex_local_harness import claude_runtime as cr
    return cr.RoleSpec(name=name, model="m", authority="t", allowed_tools=("Read",),
                       disallowed_tools=(), max_budget_usd=1.0, timeout_seconds=timeout,
                       may_write_checkout=may_write)


def ok_runner(stdout_text="ok"):
    import json
    def runner(argv, **kwargs):
        return subprocess.CompletedProcess(
            argv, 0, stdout=json.dumps({"is_error": False, "result": stdout_text}), stderr="")
    return runner
