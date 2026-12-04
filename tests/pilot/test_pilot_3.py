import json
import subprocess
from codex_local_harness import claude_runtime as cr
from tests.pilot._helpers import git_repo, spec


def test_read_only_role_writing_an_ignored_file_is_rejected(tmp_path):
    repo = git_repo(tmp_path)
    g = ["git", "-C", str(repo), "-c", "user.email=t@example.invalid", "-c", "user.name=t"]
    (repo / ".gitignore").write_text("cache/\n")
    subprocess.run(g + ["add", ".gitignore"], check=True)
    subprocess.run(g + ["commit", "-q", "-m", "ignore"], check=True)

    def runner(argv, **kwargs):
        (repo / "cache").mkdir(exist_ok=True)
        (repo / "cache" / "out.txt").write_text("written by a read-only role")
        return subprocess.CompletedProcess(
            argv, 0, stdout=json.dumps({"is_error": False, "result": "ok"}), stderr="")

    result = cr.run_role(spec("reviewer", may_write=False), repo, "review", tmp_path / "run",
                         runner=runner)
    assert result.status == "read-only-role-changed-checkout"
    assert result.exit_code == cr.EXIT_CONTRACT
