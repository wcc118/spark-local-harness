from codex_local_harness import claude_runtime as cr
from tests.pilot._helpers import spec


def test_non_git_checkout_is_a_contract_refusal(tmp_path):
    plain = tmp_path / "plain"
    plain.mkdir()

    def runner(argv, **kwargs):
        raise AssertionError("model must not be called")

    result = cr.run_role(spec(), plain, "task", tmp_path / "run", runner=runner)
    assert result.exit_code == cr.EXIT_CONTRACT
    assert result.status == "not-a-git-checkout"
