import subprocess
from codex_local_harness import claude_runtime as cr
from tests.pilot._helpers import git_repo, spec


def test_timeout_keeps_partial_output(tmp_path):
    repo = git_repo(tmp_path)

    def runner(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, 1, output="partial-out", stderr="partial-err")

    run = tmp_path / "run"
    result = cr.run_role(spec(timeout=1), repo, "task", run, runner=runner)
    assert result.status == "timeout"
    assert (run / "stdout.partial").read_text() == "partial-out"
    assert (run / "stderr.partial").read_text() == "partial-err"
