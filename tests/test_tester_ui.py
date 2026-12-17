"""The tester's page, driven through a real browser, and the rules of its backend."""
import json
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import expect

from agent import service as service_module
from agent.demo import demo_server
from agent.planner import plan_goal
from agent.service import FormError, Service, clean_url, describe, read_lines
from agent.suites import load_baseline
from test_agent_internals import FakeClaude, dumped
from tester_ui import Server

GOOD = ("log in with username 'tomsmith' and password 'SuperSecretPassword!', "
        "verify 'You logged into a secure area!' is shown")
WRONG = "log in with username 'tomsmith' and password 'wrong', verify 'Your password is invalid!' is shown"


LOGIN = ("Test login, including a wrong password. The username is tomsmith and the password is SuperSecretPassword!")
SECRET = "SuperSecretPassword!"


@pytest.fixture(autouse=True)
def clean_password(monkeypatch):
    monkeypatch.setenv("TESTER_PASSWORD", "x")  # so that it is removed again afterwards
    monkeypatch.delenv("TESTER_PASSWORD")


@pytest.fixture
def ui(tmp_path):
    (tmp_path / "suites").mkdir()
    server = Server(0, Service(tmp_path / "runs", tmp_path / "suites", tmp_path / "created"))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def no_claude(monkeypatch):
    monkeypatch.setattr(service_module, "has_claude", lambda: False)
    monkeypatch.setattr("tester_ui.has_claude", lambda: False)


def post(ui, path, data, **headers):
    request = urllib.request.Request(ui.url + path, json.dumps(data).encode(),
                                     {"Content-Type": "application/json", **headers})
    try:
        with urllib.request.urlopen(request) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def wait_for(ui, run_id):
    deadline = time.time() + 60
    while ui.service.view(run_id)["status"] == "running":
        assert time.time() < deadline, "the run never finished"
        time.sleep(.1)
    return ui.service.view(run_id)


def finish(page, text):
    expect(page.get_by_role("status")).to_have_text(text, timeout=60_000)


def fill(page, url, instruction, exact=True):
    if exact:
        page.get_by_label("Exact steps").check()
    page.get_by_label("Website address").fill(url)
    page.get_by_label("Instruction", exact=True).fill(instruction)


def run(page):
    page.get_by_role("button", name="Run tests").click()


# -- the page ----------------------------------------------------------------------

def test_tester_runs_saves_and_replays(ui, page, no_claude):
    page.goto(ui.url)
    page.get_by_label("Exact steps").check()
    page.get_by_role("button", name="Fill in an example").click()
    run(page)
    finish(page, "All 3 tests passed")

    page.get_by_label("Name", exact=True).fill("shop")
    page.get_by_role("button", name="Save tests").click()
    expect(page.get_by_text("Saved as tests/created/test_shop.py.")).to_be_visible()
    assert list(load_baseline(ui.service.suites)["results"].values()) == ["passed"] * 3

    page.get_by_label("Run existing tests").check()
    expect(page.get_by_label("Website address")).to_be_hidden()
    expect(page.get_by_label("shop")).to_be_checked()  # the only one there is
    run(page)
    expect(page.get_by_text("Regression, ")).to_have_count(3, timeout=60_000)
    finish(page, "All 3 tests passed")

    file = ui.service.created / "test_shop.py"  # change a test, as in PyCharm
    file.write_text(file.read_text(encoding="utf-8").replace("Total: $20", "Total: $99"), encoding="utf-8")
    run(page)
    finish(page, "2 of 3 passed")
    expect(page.get_by_text("Check that 'Total: $99' is shown: text is not shown")).to_be_visible()
    expect(page.get_by_text("REGRESSION: passed in the baseline")).to_be_visible()


def test_tester_sees_a_bug(ui, page, no_claude, monkeypatch):
    monkeypatch.setenv("DEMO_BUG", "login")
    page.goto(ui.url)
    fill(page, "demo", f"{GOOD}\nNegative: {WRONG}")
    run(page)
    finish(page, "1 of 2 passed")
    expect(page.get_by_text("Check that 'Your password is invalid!' is shown: text is not shown")).to_be_visible()
    with page.expect_popup() as popup:
        page.get_by_role("link", name="Open the full report").click()
    expect(popup.value.get_by_text("1 of 2 passed")).to_be_visible()


def test_mistakes_are_explained_next_to_the_field(ui, page, no_claude):
    page.goto(ui.url)
    run(page)
    expect(page.locator("#url-error")).to_contain_text("Enter a web address")
    fill(page, "demo", "make sure it works\nclick 'Login'")
    run(page)
    expect(page.locator("#instruction-error")).to_contain_text("Line 1: I don't understand")
    expect(page.locator("#instruction-error")).to_contain_text("Line 2: end with a check")
    expect(page.locator("#result")).to_be_hidden()


def test_steps_can_be_added_with_buttons(ui, page, no_claude):
    page.goto(ui.url)
    page.get_by_label("Exact steps").check()
    box = page.get_by_label("Instruction", exact=True)
    page.get_by_role("button", name="Click", exact=True).click()
    page.keyboard.type("Save")
    box.press("End")
    page.get_by_role("button", name="Check text is shown").click()
    page.keyboard.type("Saved")
    assert box.input_value() == "click 'Save', verify 'Saved' is shown"


def test_claude_plans_from_free_text(ui, page, monkeypatch):
    claude = FakeClaude(("open_page", {"path": ""}), ("submit_suite", {"cases": [
        dumped(plan_goal(GOOD), id="login"), dumped(plan_goal(WRONG), id="wrong", type="negative")]}))
    monkeypatch.setattr(service_module.llm, "client", lambda: claude.client)
    page.goto(ui.url)
    page.get_by_label("In my own words").check()
    fill(page, "demo", "Try the login", exact=False)
    page.get_by_label("End to end").uncheck()
    run(page)
    finish(page, "All 2 tests passed")
    asked = json.dumps(claude.requests[0]["messages"][0])
    assert "Try the login" in asked and "functional, negative." in asked


def test_regression_saves_new_tests_for_later(ui, page, no_claude):
    page.goto(ui.url)
    fill(page, "demo", LOGIN, exact=False)
    page.get_by_label("Regression").check()
    run(page)
    finish(page, "All 4 tests passed")
    expect(page.get_by_text("Saved as tests/created/test_demo.py.")).to_be_visible()

    page.get_by_label("Run existing tests").check()
    run(page)
    expect(page.get_by_text("Regression, ")).to_have_count(4, timeout=60_000)
    finish(page, "All 4 tests passed")


def test_existing_tests_can_be_chosen(ui, page, no_claude):
    for name, lines in (("cart", GOOD), ("logins", f"{GOOD}\n{WRONG}")):
        _, started = post(ui, "api/runs", {"url": "demo", "instruction": lines, "scope": ["functional"]})
        wait_for(ui, started["id"])
        ui.service.save(started["id"], name)
    (ui.service.created / "test_broken.py").write_text("def (")  # must not take the page down

    page.goto(ui.url)
    expect(page.get_by_label("Run existing tests")).to_be_checked()
    expect(page.get_by_text("Practice shop, 2 tests")).to_be_visible()
    run(page)
    expect(page.locator("#suite-error")).to_have_text("Choose which tests to run.")
    page.get_by_label("broken").check()
    run(page)
    expect(page.locator("#suite-error")).to_contain_text("test_broken.py has a mistake in line 1")
    page.get_by_label("cart").check()
    run(page)
    finish(page, "The test passed")
    expect(page.locator("#meta")).to_contain_text("cart, Practice shop")

    page.get_by_label("Create new tests").check()
    page.get_by_role("button", name="Use these settings again").click()
    expect(page.get_by_label("cart")).to_be_checked()


def test_without_saved_tests_the_page_offers_to_create_some(ui, page, no_claude):
    page.goto(ui.url)
    expect(page.get_by_label("Create new tests")).to_be_checked()
    page.get_by_label("Run existing tests").check()
    expect(page.get_by_text("You have no saved tests yet")).to_be_visible()
    page.get_by_role("button", name="Create new tests").click()
    expect(page.get_by_label("Website address")).to_be_focused()


def test_typed_password_is_used_but_never_stored(ui, page, no_claude):
    with demo_server(bug="") as site:
        page.goto(ui.url)
        page.get_by_label("Website address").fill(site)
        page.get_by_role("button", name="Login", exact=True).click()
        page.keyboard.type("tomsmith")
        page.get_by_label("Password", exact=True).fill(SECRET)
        page.get_by_label("Regression").check()
        run(page)
        finish(page, "All 4 tests passed")
        expect(page.get_by_text("Saved as ")).to_be_visible()
        assert SECRET not in page.evaluate("JSON.stringify(localStorage)")
        for folder in (ui.service.folder, ui.service.suites, ui.service.created):
            for file in filter(lambda f: f.is_file(), folder.rglob("*")):
                assert SECRET.encode() not in file.read_bytes(), file

        page.get_by_label("Run existing tests").check()  # the same site, so it needn't be typed again
        expect(page.get_by_label("Password for these tests")).to_have_value(SECRET)
        page.reload()  # the form comes back, without the password
        expect(page.get_by_label("Username")).to_have_value("tomsmith")
        page.get_by_label("Run existing tests").check()
        run(page)
        expect(page.get_by_text("Enter the password they need.")).to_be_visible()
        page.get_by_label("Password for these tests").fill(SECRET)
        run(page)
        expect(page.get_by_text("Regression, ")).to_have_count(4, timeout=60_000)
        finish(page, "All 4 tests passed")


def test_page_keeps_up_when_a_test_stops_halfway(ui, page, no_claude, monkeypatch):
    monkeypatch.setenv("DEMO_BUG", "login")
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    page.goto(ui.url)
    page.get_by_role("button", name="Try it on the practice shop").click()
    finish(page, "4 of 5 passed")
    expect(page.get_by_text("(not run)").first).to_be_visible()
    assert not errors


def test_page_opened_as_a_file_says_where_to_go(page):
    page.goto((Path(__file__).parent.parent / "web" / "index.html").as_uri())
    expect(page.get_by_role("heading", name="This is only the page's file")).to_be_visible()
    expect(page.get_by_role("link", name="http://127.0.0.1:8765/")).to_be_visible()
    expect(page.get_by_role("button", name="Run tests")).to_be_disabled()
    expect(page.get_by_text("Can't reach the agent")).to_be_hidden()


def test_settings_of_a_run_can_be_used_again(ui, page, no_claude):
    page.goto(ui.url)
    page.get_by_role("button", name="Try it on the practice shop").click()
    finish(page, "All 5 tests passed")
    page.get_by_label("Instruction", exact=True).fill("something else")
    page.get_by_role("button", name="Use these settings again").click()
    expect(page.get_by_label("Instruction", exact=True)).to_have_value(
        "Check that the page opens. Test login, including a wrong password.")


def test_instruction_without_a_known_topic_is_explained(ui, page, no_claude):
    page.goto(ui.url)
    fill(page, "demo", "Do the thing", exact=False)
    run(page)
    finish(page, "The run couldn't finish")
    expect(page.get_by_text("No tests were created. I couldn't find anything")).to_be_visible()


def test_page_fits_a_phone(ui, page, no_claude):
    page.set_viewport_size({"width": 360, "height": 740})
    page.goto(ui.url)
    page.get_by_label("Exact steps").check()
    page.get_by_role("button", name="Fill in an example").click()
    run(page)
    finish(page, "All 3 tests passed")
    assert page.evaluate("document.documentElement.scrollWidth") <= 360


# -- the backend -------------------------------------------------------------------

def test_lines_become_typed_tests():
    cases, left_out = read_lines(f"1. {GOOD}\n\nNegative: {WRONG}\nEnd-to-end: {GOOD}", ("functional", "e2e"))
    assert [c.type for c in cases] == ["functional", "e2e"] and left_out == 1


@pytest.mark.parametrize("text, url", [("Demo", "demo"), ("example.com/a", "https://example.com/a"),
                                       ("localhost:3000", "http://localhost:3000"),
                                       (" http://localhost:3000 ", "http://localhost:3000")])
def test_addresses(text, url):
    assert clean_url(text) == url


@pytest.mark.parametrize("text", ["", "file:///C:/x", "javascript:alert(1)", "https://", "https://a b.com",
                                  "https://u:p@a.com"])
def test_bad_addresses_are_refused(text):
    with pytest.raises(FormError):
        clean_url(text)


def test_steps_are_described_in_plain_words():
    goal = plan_goal("open '/a', type 'x' into the 'F' field, select 'o' from the 'L' list, press 'Enter', click 'B', "
                     "verify 't' is shown, verify 'n' is not shown, verify the url contains 'u'")
    assert [describe(s) for s in goal.steps][1:3] == ["Type 'x' into 'F'", "Choose 'o' from 'L'"]


@pytest.mark.parametrize("form, field", [
    ({"url": "demo", "instruction": "", "scope": ["functional"]}, "instruction"),
    ({"url": "demo", "instruction": GOOD, "scope": []}, "scope"),
    ({"action": "existing"}, "suite"),
    ({"action": "existing", "suite": "../secret"}, "suite")])
def test_incomplete_forms_are_refused(ui, no_claude, form, field):
    status, answer = post(ui, "api/runs", form)
    assert status == 400 and answer["field"] == field and ui.service.current is None


def test_plain_passwords_are_not_saved_without_asking(ui, no_claude):
    with demo_server(bug="") as site:
        _, started = post(ui, "api/runs", {"url": site, "instruction": LOGIN, "scope": ["regression"], "mode": "ai"})
        result = wait_for(ui, started["id"])
    assert result["can_save"] and not result["saved_as"] and not ui.service.created.exists()


def test_only_one_run_at_a_time_and_it_can_be_stopped(ui, no_claude):
    form = {"url": "demo", "instruction": "\n".join([GOOD] * 12), "scope": ["functional"]}
    status, first = post(ui, "api/runs", form)
    assert status == 201 and post(ui, "api/runs", form)[0] == 409
    post(ui, f"api/runs/{first['id']}/stop", {})
    result = wait_for(ui, first["id"])
    assert result["status"] == "stopped" and result["cases"][-1]["status"] == "not run"


def test_unreachable_site_is_an_error_not_a_pass(ui, no_claude):
    _, started = post(ui, "api/runs", {"url": "http://127.0.0.1:9", "instruction": GOOD, "scope": ["functional"]})
    result = wait_for(ui, started["id"])
    assert result["cases"][0]["status"] == "error" and "could not open" in result["cases"][0]["steps"][0]["detail"]


def test_other_websites_cannot_use_the_agent(ui):
    form = {"url": "demo", "instruction": GOOD, "scope": ["functional"]}
    assert post(ui, "api/runs", form, Origin="https://evil.example")[0] == 403
    assert post(ui, "api/runs", form, Host="evil.example")[0] == 403
    assert post(ui, "api/runs", form, **{"Content-Type": "text/plain"})[0] == 400
    assert ui.service.current is None


def test_files_outside_a_run_are_not_served(ui):
    folder = ui.service.folder / "1"
    folder.mkdir(parents=True)
    (folder / "run.json").write_text("{}")
    (ui.service.folder / "secret.html").write_text("x")
    for path in ("runs/1/../secret.html", "runs/1/..%2fsecret.html", "runs/1/run.json"):
        with pytest.raises(urllib.error.HTTPError):
            urllib.request.urlopen(ui.url + path)


def test_saving_never_replaces_a_suite(ui):
    (ui.service.suites / "shop.suite.json").write_text("{}")
    ui.service.created.mkdir()
    (ui.service.created / "test_cart.py").write_text("")
    folder = ui.service.folder / "1"
    folder.mkdir(parents=True)
    (folder / "run.json").write_text(json.dumps({"new_cases": [{}], "can_save": True}))
    for name in ("shop", "cart", "../x", ""):
        with pytest.raises(FormError):
            ui.service.save("1", name)
