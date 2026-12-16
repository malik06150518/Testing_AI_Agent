"""Runs every case in suites/*.suite.json. Select with -m negative, -m e2e, -k <suite name>..."""


def test_suite(suite_case, run_suite_case):
    result, note = run_suite_case(*suite_case)
    assert result.status == "passed", "\n".join(filter(None, [f"{result.status}: {note}", *result.full_log]))
