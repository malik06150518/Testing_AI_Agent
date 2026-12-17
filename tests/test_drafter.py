"""Creating tests from an instruction without AI."""
import pytest

from agent.browser import BrowserSession, CheckFailed
from agent.demo import demo_server
from agent.drafter import Drafter, DraftError, credentials, not_covered
from agent.models import Step, Target
from agent.runner import run_case

ALL = ("functional", "negative", "e2e")
LOGIN = "Test login, including a wrong password. The username is tomsmith and the password is SuperSecretPassword!"


@pytest.mark.parametrize("text, found", [
    (LOGIN, ("tomsmith", "SuperSecretPassword!", None)),
    ("username 'a b' and password 'c.d'", ("a b", "c.d", None)),
    ("email: a@b.co, password: x1", ("a@b.co", "x1", None)),
    ("Username is al. Password is {{env:PW}}.", ("al", "{{env:PW}}", None)),
    ("The username is al and the password is 'good'. A wrong password 'zzz' is rejected", ("al", "good", "zzz")),
    ("Log in with username 'al' and password 'zzz' should be rejected", ("al", None, "zzz")),
    ("Check the username and password fields", (None, None, None)),
    ("The password is required", (None, None, None)),
])
def test_credentials_are_found(text, found):
    assert credentials(text) == found


def test_unknown_words_are_reported():
    assert not_covered("Test the login and the cart with username 'shopper'", ["login"]) == ["cart"]


def test_login_tests_catch_a_bug(browser):
    with demo_server(bug="") as url:
        cases, _ = Drafter(browser, url).draft(LOGIN, ALL)
        assert [c.type for c in cases] == ["functional", "e2e", "negative", "negative"]
        assert all(run_case(browser, c, url).status == "passed" for c in cases)
    with demo_server(bug="login") as url:
        # Both the tests made before the bug and those made with it already there must fail.
        for made in (cases, Drafter(browser, url).draft(LOGIN, ALL)[0]):
            assert [c.title for c in made if run_case(browser, c, url).status == "failed"] == ["A wrong password is rejected"]


def test_login_that_should_work_and_does_not_is_a_failure(browser, demo_url):
    cases, _ = Drafter(browser, demo_url).draft("Login works. Username is tomsmith, password is oops", ("functional",))
    assert [run_case(browser, c, demo_url).status for c in cases] == ["failed"]


def test_only_wanted_types_and_gaps_are_reported(browser, demo_url):
    cases, notes = Drafter(browser, demo_url).draft("Test the login and the cart", ("functional", "negative"))
    assert {c.type for c in cases} == {"negative"}
    assert "cart" in notes[0] and any("successful login" in n for n in notes)


def test_exact_steps_can_be_mixed_in(browser, demo_url):
    cases, _ = Drafter(browser, demo_url).draft("verify 'Login page' is shown\nThe page opens", ("functional",))
    assert len(cases) == 2


def test_vague_instructions_are_refused(browser, demo_url):
    with pytest.raises(DraftError, match="Exact steps"):
        Drafter(browser, demo_url).draft("do the thing", ALL)


def test_gone_means_gone(browser, demo_url):
    with BrowserSession(browser, demo_url, timeout=.5) as session:
        session.open()
        session.do(Step(action="expect_gone", target=Target(by="text", value="Nope")))
        with pytest.raises(CheckFailed):
            session.do(Step(action="expect_gone", target=Target(by="login", value="password")))
