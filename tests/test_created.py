"""Tests made on the tester's page: written as pytest files, edited by hand, read back."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from agent.created import read_tests, test_ids, write_tests
from agent.models import Step, Target, TestCase
from agent.planner import parse_steps, phrase

ROOT = Path(__file__).parent.parent
SHOWN = Step(action="expect_text", value="Login page")
CASE = TestCase(id="it_opens", title="It opens", type="negative", start="/login.html", steps=[SHOWN])

TARGETS = [Target(by="auto", value="Save"), Target(by="login", value="password"), Target(by="label", value="It's"),
           Target(by="placeholder", value='a "b"'), Target(by="text", value="x is there"), Target(by="testid", value="t"),
           Target(by="css", value="input[name='q']"), Target(by="role", value="button", name="Log \"in\" 'x'"),
           Target(by="role", value="searchbox")]


@pytest.mark.parametrize("target", TARGETS, ids=str)
@pytest.mark.parametrize("action, value", [
    ("click", None), ("fill", "it's"), ("fill", ""), ("select", "a"), ("check", None), ("press", "Enter"),
    ("expect_visible", None), ("expect_gone", None), ("expect_value", "x, then click 'y'")])
def test_every_step_survives_being_written_and_read(action, value, target):
    step = Step(action=action, target=target, value=value)
    assert parse_steps(phrase(step)) == [step]


def run_pytest(path, *args):
    """Run a file that is outside the project with the project's fixtures."""
    return subprocess.run([sys.executable, "-m", "pytest", "-c", str(ROOT / "pytest.ini"), "-p", "conftest", "-q", str(path), *args],
                          cwd=ROOT, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True, encoding="utf-8")


def test_file_runs_in_pytest_and_an_edit_counts(tmp_path):
    path = tmp_path / "test_shop.py"
    write_tests(path, "demo", [CASE])
    saved = read_tests(path)
    assert saved.suite.cases == [CASE] and saved.suite.base_url == "demo" and not saved.note
    assert "1 passed" in run_pytest(path, "-m", "negative and regression").stdout

    path.write_text(path.read_text(encoding="utf-8").replace("Login page", "Something else"), encoding="utf-8")
    assert read_tests(path).suite.cases[0].steps[0].value == "Something else"
    output = run_pytest(path).stdout
    assert "1 failed" in output and "text is not shown" in output


def test_python_the_page_cannot_run_is_reported(tmp_path):
    path = tmp_path / "test_shop.py"
    write_tests(path, "demo", [CASE])
    path.write_text(path.read_text(encoding="utf-8") + '''

@pytest.mark.skip
def test_skipped(run_steps):
    run_steps("verify 'x' is shown")


def test_loop(run_steps):
    for word in ("a", "b"):
        run_steps(f"verify '{word}' is shown")


def test_typo(run_steps):
    run_steps("klick 'Save'", "verify 'x' is shown")


def test_no_check(run_steps):
    run_steps("click 'Save'")
''', encoding="utf-8")
    saved = read_tests(path)
    assert [c.id for c in saved.suite.cases] == ["it_opens"]
    for name in ("test_skipped", "test_loop", "test_typo", "test_no_check"):
        assert name in saved.note
    assert "klick" in saved.note and "PyCharm" in saved.note


@pytest.mark.parametrize("text, problem", [
    ('URL = "demo"\ndef test_x(:\n', "line 2"), ("def test_x(run_steps):\n    pass\n", "URL"), ('URL = "demo"\n', "no tests")])
def test_broken_files_say_what_is_wrong(tmp_path, text, problem):
    path = tmp_path / "test_x.py"
    path.write_text(text, encoding="utf-8")
    saved = read_tests(path)
    assert saved.suite is None and problem in saved.note


def test_function_names_are_unique_and_hide_passwords():
    line = "log in with username 'a' and password 'hunter2', verify 'x' is shown"
    cases = [CASE, CASE, CASE.model_copy(update={"id": "functional_3", "title": line})]
    assert test_ids(cases) == ["it_opens", "it_opens_2", "functional_3"]
