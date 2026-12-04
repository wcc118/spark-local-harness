from codex_local_harness import claude_runtime as cr
from tests.pilot._helpers import git_repo, spec, ok_runner


def test_empty_reviewer_result_has_its_own_status(tmp_path):
    repo = git_repo(tmp_path)
    result = cr.run_role(spec("reviewer", may_write=False), repo, "review", tmp_path / "run",
                         runner=ok_runner(""))
    assert result.exit_code == cr.EXIT_CONTRACT
    assert result.status == "empty-result"
