"""Tests of the agent itself. No Claude account needed: a stand-in answers the API calls."""
import json

import anthropic
import httpx2
import pytest

from agent import llm
from agent.browser import BrowserSession
from agent.demo import demo_server
from agent.models import Step, Suite, Target, TestCase
from agent.planner import AIPlanner, plan_goal
from agent.results import ExternalTest, count_assertions, find_source, load_results
from agent.runner import run_case
from agent.scoring import score_run, score_test


def step(action, value=None, by=None, target=None, name=None):
    return Step(action=action, value=value, target=Target(by=by, value=target, name=name) if by else None)


def case(*steps, **extra):
    return TestCase(id="c", title="c", type="functional", steps=list(steps), **extra)


def login(password):
    return plan_goal(f"log in with username 'tomsmith' and password '{password}', "
                     "verify 'You logged into a secure area!' is shown")


# -- planner ---------------------------------------------------------------------

def test_goal_keeps_order_and_quotes():
    goal = plan_goal("""Type "it's" into the 'Name' field, then click 'Save' and verify 'Saved' is shown.""")
    assert [s.action for s in goal.steps] == ["fill", "click", "expect_text"]
    assert goal.steps[0].value == "it's"


@pytest.mark.parametrize("goal, message", [
    ("click 'Save', wait a while, verify 'Saved' is shown", "wait a while"),
    ("click 'Save'", "at least one check"),
    ("verify 'Error' is not shown", "at least one check"),
])
def test_goals_that_would_prove_too_little_are_refused(goal, message):
    with pytest.raises(ValueError, match=message):
        plan_goal(goal)


@pytest.mark.parametrize("word", ["verify", "check", "Confirm that", "assert"])
def test_words_for_verify(word):
    assert plan_goal(f"{word} 'Saved' is shown").steps[0].action == "expect_text"


# -- runner ----------------------------------------------------------------------

def test_planted_login_bug_is_caught(browser):
    wrong = plan_goal("log in with username 'tomsmith' and password 'wrong', "
                      "verify 'Your password is invalid!' is shown")
    with demo_server(bug="") as url:
        assert run_case(browser, wrong, url).status == "passed"
    with demo_server(bug="login") as url:
        assert run_case(browser, wrong, url).status == "failed"


@pytest.mark.parametrize("user, button", [("Email", "Sign in"), ("E-mail address", "Log in"), ("User", "Submit")])
def test_login_forms_with_other_labels(browser, demo_url, user, button):
    with BrowserSession(browser, demo_url) as session:
        # The newsletter field and the Google button must not be mistaken for the login form.
        session.page.set_content(f"""<button>Sign in with Google</button>
            <label>{user}<input id=u></label><label>Password<input id=p type=password></label>
            <button onclick="o.textContent = 'Hi ' + u.value + p.value">{button}</button><p id=o></p>""")
        for s in plan_goal("log in with username 'al' and password 'x', verify 'Hi alx' is shown").steps:
            session.do(s)


def test_username_is_preferred_over_another_email_field(browser, demo_url):
    with BrowserSession(browser, demo_url) as session:
        session.page.set_content("<label>Newsletter email<input></label><label>Username<input id=u></label>")
        session.do(plan_goal("log in with username 'al' and password 'x', verify 'y' is shown").steps[0])
        assert session.page.locator("#u").input_value() == "al"


def test_failures_keep_page_contents_and_trace(browser, demo_url, tmp_path):
    failed = run_case(browser, login("wrong"), demo_url, tmp_path, timeout=.5, tracing="retain-on-failure")
    assert "Your password is invalid!" in "\n".join(failed.full_log)
    assert (tmp_path / failed.trace).stat().st_size > 0
    passed = run_case(browser, login("SuperSecretPassword!"), demo_url, tmp_path, tracing="retain-on-failure")
    assert passed.status == "passed" and not passed.trace and not passed.page


def test_secrets_stay_out_of_failure_details(browser, demo_url, tmp_path, monkeypatch):
    monkeypatch.setenv("SHOP_USER", "hush-hush")
    result = run_case(browser, plan_goal("type '{{env:SHOP_USER}}' into the 'Username' field, verify 'x' is shown"),
                      demo_url, tmp_path, timeout=.5, tracing="on")
    assert result.status == "failed" and "{{env:SHOP_USER}}" in result.page
    assert "hush-hush" not in result.model_dump_json()
    assert not result.trace and not list(tmp_path.glob("*.zip"))


def test_missing_element_is_an_error_not_a_failure(browser, demo_url):
    result = run_case(browser, case(step("click", by="auto", target="Nope"), step("expect_text", "x")),
                      demo_url, timeout=.5)
    assert result.status == "error"


def test_ambiguous_target_is_refused(browser, demo_url):
    result = run_case(browser, case(step("fill", "x", by="css", target="input"), step("expect_text", "x")),
                      demo_url, timeout=.5)
    assert result.status == "error" and "2 visible elements" in result.steps[-1].detail


def test_agent_stays_on_the_site_under_test(browser, demo_url):
    result = run_case(browser, case(step("goto", "https://example.com/"), step("expect_text", "Example")), demo_url)
    assert result.status == "error" and "outside the site" in result.steps[-1].detail


def test_secrets_stay_out_of_results(browser, demo_url, monkeypatch):
    monkeypatch.setenv("SHOP_PASSWORD", "SuperSecretPassword!")
    result = run_case(browser, login("{{env:SHOP_PASSWORD}}"), demo_url)
    assert result.status == "passed"
    assert "SuperSecretPassword!" not in result.model_dump_json()


def test_healing_fixes_actions_but_never_checks(browser, demo_url):
    button = Target(by="role", value="button", name="Login")
    asked = []

    def healer(failed_step, snapshot, error):
        asked.append(failed_step.action)
        return button

    moved = login("SuperSecretPassword!")
    moved.steps[2] = step("click", by="role", target="button", name="Sign on")
    result = run_case(browser, moved, demo_url, timeout=.5, healer=healer)
    assert result.status == "passed" and result.steps[2].healed

    missing = case(step("expect_visible", by="role", target="button", name="Sign on"))
    assert run_case(browser, missing, demo_url, timeout=.5, healer=healer).status == "failed"
    assert asked == ["click"]


# -- AI planner and judge, with the real SDK and canned answers --------------------

class FakeClaude:
    def __init__(self, *answers):
        self.answers, self.requests = list(answers), []
        self.client = anthropic.Anthropic(api_key="test", max_retries=0, http_client=anthropic.DefaultHttpxClient(
            transport=httpx2.MockTransport(self._reply)))

    def _reply(self, request):
        self.requests.append(json.loads(request.content))
        answer = self.answers.pop(0)
        tool = isinstance(answer, tuple)
        block = {"type": "tool_use", "id": f"toolu_{len(self.requests)}", "name": answer[0], "input": answer[1]} \
            if tool else {"type": "text", "text": answer}
        return httpx2.Response(200, json={
            "id": "msg_1", "type": "message", "role": "assistant", "model": llm.MODEL, "content": [block],
            "stop_reason": "tool_use" if tool else "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1}})

    def last_result(self, request=-1):
        return self.requests[request]["messages"][-1]["content"][0]


def dumped(test_case, **changes):
    return {**test_case.model_dump(exclude_none=True), **changes}


def test_ai_planner_explores_repairs_and_submits(browser, demo_url):
    good = dumped(login("SuperSecretPassword!"), id="login", source_ref="T::login")
    broken = {**good, "steps": [{"action": "click", "target": {"by": "text", "value": "Nope"}}, *good["steps"]]}
    claude = FakeClaude(("open_page", {"path": ""}), ("do_step", {"action": "fly"}),
                        ("submit_suite", {"cases": [broken]}), ("submit_suite", {"cases": [good]}))
    suite = AIPlanner(claude.client, browser, demo_url).plan(
        "test login", "login", "demo", references=[{"id": "T::login", "name": "login"}])

    assert "Username" in claude.last_result(1)["content"]
    assert claude.last_result(2)["is_error"]
    assert "could not be carried out" in claude.last_result(3)["content"]
    assert suite.base_url == "demo" and suite.cases[0].source_ref == "T::login"


def test_ai_planner_keeps_cases_that_find_bugs(browser):
    wrong = dumped(plan_goal("log in with username 'tomsmith' and password 'wrong', "
                             "verify 'Your password is invalid!' is shown"), id="wrong_password")
    with demo_server(bug="login") as url:
        suite = AIPlanner(FakeClaude(("submit_suite", {"cases": [wrong]})).client, browser, url).plan("x", "x")
    assert suite.cases[0].id == "wrong_password"


def test_judge_answer_is_parsed():
    claude = FakeClaude('{"strength": 2, "reason": "Only checks the title."}')
    assert llm.judge_test(claude.client, "test_x", "def test_x(): ...").strength == 2


# -- reading results ---------------------------------------------------------------

def write(tmp_path, text, name="r.xml"):
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_junit_statuses_and_wrong_totals(tmp_path):
    run = load_results(write(tmp_path, """<testsuite name="s" tests="5" failures="0">
        <testcase classname="A" name="ok" time="1,200.5" assertions="3"/>
        <testcase classname="A" name="bad"><failure message="m">trace</failure></testcase>
        <testcase classname="A" name="crash"><error message="m"/></testcase>
        <testcase classname="A" name="flaky"><flakyFailure message="m"/></testcase></testsuite>"""))
    assert [t.status for t in run.tests] == ["passed", "failed", "error", "passed"]
    assert run.tests[0].duration == 1200.5 and run.tests[3].attempts == 2
    assert len(run.problems) == 2  # tests=5 but 4 listed, failures=0 but 1 listed


def test_playwright_json(tmp_path):
    result = [{"status": "failed", "duration": 10}, {"status": "passed", "duration": 1500}]
    run = load_results(write(tmp_path, json.dumps({"suites": [{"title": "a.spec.ts", "suites": [
        {"title": "login", "specs": [{"title": "works", "file": "a.spec.ts", "tests": [
            {"projectName": "chromium", "results": result}]}]}]}]}), "r.json"))
    test = run.tests[0]
    assert test.id == "a.spec.ts::login > works [chromium]"
    assert (test.status, test.attempts, test.duration) == ("passed", 2, 1.5)


@pytest.mark.parametrize("text", ["<html/>", "not xml", '{"a": 1}', "<testsuite/>"])
def test_unusable_files_are_refused(tmp_path, text):
    with pytest.raises(ValueError):
        load_results(write(tmp_path, text))


def test_finding_assertions_in_source(tmp_path):
    write(tmp_path, "def test_verify_a():\n    x = 1\n    # assert x\n\n\ndef test_b():\n    assert 1\n", "t.py")
    write(tmp_path, "test('adds item', async () => {\n  if (a) { b() }\n  await expect(page).toHaveURL('/')\n})\n", "t.ts")
    assert count_assertions(find_source("test_verify_a", tmp_path)) == 0
    assert count_assertions(find_source("test_b[chromium]", tmp_path)) == 1
    assert count_assertions(find_source("adds item", tmp_path)) == 1
    assert find_source("missing", tmp_path) is None


# -- scoring -----------------------------------------------------------------------

def external(status="passed", **extra):
    return ExternalTest(id="t", name="t", status=status, **{"duration": 1.0, **extra})


@pytest.mark.parametrize("test, agent, source, verdict", [
    (external(), "passed", None, "CONFIRMED"),
    (external("failed", message="m", details="trace"), "failed", None, "CONFIRMED"),
    (external(), "failed", None, "FALSE PASS"),
    (external("failed", message="m"), "passed", None, "FALSE FAIL"),
    (external(), None, None, "UNVERIFIED"),
    (external(), "error", None, "UNVERIFIED"),
    (external(duration=0), None, None, "SUSPECT"),
    (external(), "passed", "def test_t():\n    click()", "SUSPECT"),
    (external("skipped"), None, None, "NOT RUN"),
])
def test_verdicts(test, agent, source, verdict):
    assert score_test(test, agent, source).verdict == verdict


def test_unconfirmed_result_never_scores_above_half():
    best = external(assertions=5, attempts=1)
    assert score_test(best, None, "def test_t():\n    assert 1").score == 50


def test_one_false_pass_sinks_the_run():
    good, false = score_test(external(), "passed"), score_test(external(), "failed")
    assert score_run([good] * 50).verdict == "TRUSTED"
    assert score_run([good] * 50 + [false]).verdict == "NOT TRUSTED"
    assert score_run([good], ["tests=5 but 4 listed"]).verdict == "NOT TRUSTED"


def test_suite_survives_saving(tmp_path):
    suite = Suite(name="s", base_url="demo", cases=[login("x")])
    assert Suite.load(suite.save(tmp_path / "s.suite.json")) == suite
