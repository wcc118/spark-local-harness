import subprocess
from codex_local_harness import claude_runtime as cr
from tests.pilot._helpers import git_repo, spec


def test_refused_run_does_not_write_a_packet(tmp_path):
    repo = git_repo(tmp_path)
    (repo / "dirty.txt").write_text("uncommitted")
    run = tmp_path / "run"
    result = cr.run_role(spec(), repo, "secret task text", run, runner=lambda *a, **k: 1 / 0)
    assert result.status == "dirty-checkout"
    assert not (run / "packet.md").exists()
