from codex_local_harness import claude_runtime as cr


def test_multiple_verdicts_with_trailing_text_are_ambiguous_not_malformed():
    text = ('{"verdict": "APPROVE", "findings": []}\n'
            '{"verdict": "REQUEST_CHANGES", "findings": []}\n'
            'Final notes follow.')
    parsed = cr.extract_verdict(text)
    assert parsed.status == "ambiguous-verdict"
    assert parsed.verdict is None
