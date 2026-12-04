from codex_local_harness import claude_runtime as cr
from tests.pilot._helpers import git_repo, spec, ok_runner


def test_summary_records_the_run_id(tmp_path):
    repo = git_repo(tmp_path)
    run = tmp_path / "run-20260101T000000Z-1"
    cr.run_role(spec(), repo, "task", run, runner=ok_runner("done"))
    import json
    summary = json.loads((run / "summary.json").read_text())
    assert summary["run_id"] == "run-20260101T000000Z-1"
