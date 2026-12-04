import time
from codex_local_harness import claude_runtime as cr


def test_brace_heavy_output_is_scanned_in_linear_time_and_never_raises():
    text = '{"a":[' * 6000 + '{"verdict": "APPROVE", "findings": []}'
    started = time.monotonic()
    parsed = cr.extract_verdict(text)  # must return a result, not raise RecursionError
    assert time.monotonic() - started < 2.0
    assert parsed.status != "ok"
