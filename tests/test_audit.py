"""Checks results from another tool: pytest tests/test_audit.py --audit-file results.xml

A test here passes when the reported RESULT can be trusted, so a genuine failure, confirmed by
the agent, passes the audit.
"""
import pytest


def test_result(external_test, audit, request):
    score, agent_run = audit(external_test)
    if score.verdict == "NOT RUN":
        pytest.skip("the other tool skipped this test")
    text = f"{score.verdict}, {score.score}/100\n{score.why}"
    if agent_run:
        text += "\n\nagent's own run:\n" + "\n".join(agent_run.full_log)
    assert score.verdict not in ("FALSE PASS", "FALSE FAIL", "SUSPECT"), text
    assert score.score >= request.config.getoption("min_score"), text
    if score.verdict == "UNVERIFIED":
        pytest.skip(text.splitlines()[0] + ": no independent run confirmed it")


def test_file_is_consistent(external_run):
    if external_run is None:
        pytest.skip("no --audit-file given")
    assert not external_run.problems, "\n".join(external_run.problems)
