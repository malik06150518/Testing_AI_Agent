"""What the tester's page can do: check the form, run the tests in the background, save them."""
import json
import os
import re
import threading
import time
from contextlib import nullcontext
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import sync_playwright
from pydantic import ValidationError

from agent import llm
from agent.demo import demo_server
from agent.drafter import MADE_UP_PASSWORD, Drafter, DraftError
from agent.models import ENV, Suite, TestCase
from agent.planner import AIPlanner, PlanningError, plan_goal
from agent.report import write_report
from agent.runner import run_case
from agent.suites import SUITES, compare, load_baseline, load_suites, update_baseline

RUNS = Path(__file__).resolve().parent.parent / "reports" / "ui"
TYPES = ("functional", "negative", "e2e")
# The password typed on the page lives only here, in memory. Tests refer to it by name.
PASSWORD = "TESTER_PASSWORD"
LABEL = re.compile(r"(?:[-*]\s+|\d+[.)]\s+)?(?:(functional|negative|e2e|end[- ]to[- ]end)\s*:\s*)?", re.I)


class FormError(Exception):
    """Something the tester can correct. field: url, instruction, scope or name."""

    def __init__(self, field, message):
        super().__init__(message)
        self.field = field


class Busy(Exception):
    pass


class _Stopped(Exception):
    pass


def has_claude():
    """Whether credentials are set up. They are not tried out, so they may still be refused."""
    api = llm.client()
    return bool(api.api_key or api.auth_token or api.credentials)


def clean_url(text):
    text = (text or "").strip()
    if text.lower() == "demo":
        return "demo"
    if text and not re.match(r"[a-z][a-z0-9+.-]*://", text, re.I):
        text = ("http://" if re.match(r"(localhost|127\.0\.0\.1)\b", text, re.I) else "https://") + text
    try:
        parsed = urlparse(text)
        valid = parsed.scheme in ("http", "https") and parsed.hostname and not re.search(r"\s", text)
        parsed.port  # raises ValueError if it isn't a number
    except ValueError:
        valid = False
    if not valid:
        raise FormError("url", "Enter a web address such as https://staging.example.com, or demo.")
    if parsed.username or parsed.password:
        raise FormError("url", "Leave the username and password out of the address.")
    return text


def read_lines(instruction, types):
    """One test per line -> (cases of the wanted types, number of lines left out)."""
    cases, problems, left_out = [], [], 0
    for number, line in enumerate(instruction.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        label = LABEL.match(line)
        kind = (label.group(1) or "functional").lower()
        kind = kind if kind in TYPES else "e2e"
        goal = line[label.end():]
        try:
            case = plan_goal(goal)
        except ValidationError:
            problems.append(f"Line {number}: end with a check, such as: verify 'Welcome' is shown")
            continue
        except ValueError as e:
            problems.append(f"Line {number}: {e}".replace("of the goal", "of the line"))
            continue
        if kind in types:
            cases.append(case.model_copy(update={"id": f"{kind}_{number}", "type": kind}))
        else:
            left_out += 1
    if problems:
        raise FormError("instruction", "\n".join(problems))
    return cases, left_out


TARGETS = {"username": "the username field", "password": "the password field", "submit": "the login button"}


def describe(step):
    """A step in words a tester would use."""
    t, v = step.target, step.value
    if v == f"{{{{env:{PASSWORD}}}}}" and step.action == "fill":
        return "Type your password into the password field"
    if v == "" and step.action == "fill" and t and t.by == "login":
        return f"Leave {TARGETS[t.value]} empty"
    where = "" if not t else TARGETS[t.value] if t.by == "login" else f"'{t.name or t.value}'"
    if t and not t.name and (t.value == "searchbox" or t.by == "css" and re.search("search|name=q", t.value)):
        where = "the search box"
    return {"goto": f"Open {v}", "click": f"Click {where}", "fill": f"Type '{v}' into {where}",
            "select": f"Choose '{v}' from {where}", "check": f"Tick {where}",
            "press": f"Press {v}" + (f" in {where}" if t else ""),
            "expect_text": f"Check that '{v}' is shown", "expect_no_text": f"Check that '{v}' is not shown",
            "expect_url": f"Check that the address contains '{v}'",
            "expect_visible": "Check that the page has content" if t and t.value == "body" else f"Check that {where} is there",
            "expect_gone": f"Check that {where} is gone",
            "expect_value": f"Check that {where} contains '{v}'"}[step.action]


def with_login(instruction, username, password):
    """Add the details from the login fields, with the password as a placeholder."""
    parts = []
    if username:
        quote = '"' if "'" in username else "'"
        parts.append(f"The username is {quote}{username}{quote}")
    if password:
        parts.append(f"The password is '{{{{env:{PASSWORD}}}}}'")
    return "\n".join([instruction, ". ".join(parts)]) if instruction and parts else instruction


def _same_site(a, b):
    return a.rstrip("/").lower() == b.rstrip("/").lower()


def _has_plain_password(case):
    return any(s.action == "fill" and s.value not in ("", None, MADE_UP_PASSWORD) and not ENV.search(s.value)
               and re.search("pass", f"{s.target.value} {s.target.name}", re.I) for s in case.steps)


def save_tests(folder, run, cases, name, only_passed=False):
    """Write a run's new tests to a suite, with their results as the baseline. Returns how many."""
    wanted = ("passed",) if only_passed else ("passed", "failed", "error")
    status = {c["id"]: c["status"] for c in run["cases"] if not c["suite"] and c["status"] in wanted}
    ran = [c for c in cases if c.id in status]
    if ran:
        Suite(name=name, instruction=run["instruction"], base_url=run["url"], cases=ran).save(folder / f"{name}.suite.json")
        update_baseline({f"{name}-{c.id}": status[c.id] for c in ran}, folder)
    return len(ran)


def suggest_name(folder, url):
    base = re.sub(r"[^a-z0-9]+", "_", url.lower().split("://")[-1]).strip("_")[:36].strip("_") or "site"
    name, number = base, 2
    while (folder / f"{name}.suite.json").exists():
        name, number = f"{base}_{number}", number + 1
    return name


class Run:
    """One press of "Run tests". `state` is what the page shows."""

    def __init__(self, run_id, folder, suites, url, instruction, scope, types, mode, cases, show_browser, notes,
                 keep, asked, username):
        self.folder, self.suites, self.cases, self.show_browser = folder, suites, cases, show_browser
        self.types, self.keep = types, keep  # keep: save the tests for regression afterwards
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.state = {"id": run_id, "started": datetime.now().isoformat(timespec="seconds"), "url": url,
                      "instruction": instruction, "asked": asked, "username": username,
                      "scope": scope, "mode": mode, "status": "running",
                      "phase": "Opening the browser", "message": "", "notes": notes, "activity": [],
                      "cases": [], "report": False, "can_save": False, "plain_password": False, "saved_as": None}

    def view(self):
        with self.lock:
            return json.loads(json.dumps(self.state))

    def set(self, **changes):
        with self.lock:
            self.state.update(changes)

    def _say(self, text):
        if self.stop.is_set():
            raise _Stopped
        with self.lock:
            self.state["activity"] = [*self.state["activity"], text][-200:]

    def execute(self):
        status, message = "done", ""
        try:
            url = self.state["url"]
            with demo_server() if url == "demo" else nullcontext(url) as address, sync_playwright() as p:
                browser = p.chromium.launch(headless=not self.show_browser,
                                            slow_mo=500 if self.show_browser else 0)
                try:
                    self._work(browser, address)
                finally:
                    browser.close()
            if self.keep:
                self._keep()
        except _Stopped:
            status, message = "stopped", "You stopped this run. Tests that hadn't started were not run."
        except (llm.LLMError, PlanningError) as e:
            status, message = "error", f"Claude couldn't plan the tests: {e}"
        except DraftError as e:
            status, message = "error", f"No tests were created. {e}"
        except PlaywrightError as e:
            status, message = "error", f"The browser stopped working: {str(e).strip().splitlines()[0]}"
        except Exception as e:  # whatever happens, the page must not wait for ever
            status, message = "error", f"Something went wrong in the agent: {type(e).__name__}: {e}"
        with self.lock:
            for case in self.state["cases"]:
                if case["status"] in ("waiting", "running"):
                    case["status"] = "not run"
            self.state.update(status=status, message=message, phase="")
            self.folder.mkdir(parents=True, exist_ok=True)
            (self.folder / "run.json").write_text(json.dumps(
                {**self.state, "new_cases": [c.model_dump(exclude_none=True) for c in self.cases]},
                indent=2, ensure_ascii=False), encoding="utf-8")

    def _keep(self):
        note = "These tests can be saved for regression below."
        if self.state["plain_password"]:
            note = "The tests were not saved for regression, because they contain a password as plain text. " + note
        else:
            name = suggest_name(self.suites, self.state["url"])
            count = save_tests(self.suites, self.state, self.cases, name, only_passed=True)
            if count:
                self.set(saved_as=name)
                left = len(self.cases) - count
                note = f"{left} that didn't pass {'was' if left == 1 else 'were'} not saved." if left else ""
            else:
                note = "Nothing was saved for regression, because no test passed."
        if note:
            self.set(notes=[*self.state["notes"], note])

    def _work(self, browser, address):
        state, types = self.state, self.types
        if state["mode"] == "ai" and types and not has_claude():
            self.set(phase="Creating tests from your instruction")
            self.cases, notes = Drafter(browser, address, say=self._say).draft(state["instruction"], types)
            self.set(notes=[*state["notes"], *notes])
        elif state["mode"] == "ai" and types:
            self.set(phase="Claude is exploring the site and creating tests")
            suite = AIPlanner(llm.client(), browser, address, say=self._say).plan(
                f"{state['instruction']}\n\nOnly write cases of these types: {', '.join(types)}.", "ui", state["url"])
            self.cases = [c for c in suite.cases if c.type in types]
            if not self.cases:
                raise PlanningError("none of the tests it wrote were of the types you ticked")
        work = [(c, c.id, None) for c in self.cases]
        if "regression" in state["scope"]:
            work += [(case.model_copy(update={"id": f"{name}-{case.id}"}), f"{name}-{case.id}", name)
                     for name, suite in load_suites(self.suites) if _same_site(suite.base_url, state["url"])
                     for case in suite.cases]
        self.set(cases=[{"id": key, "title": c.title, "type": "regression" if suite else c.type,
                         "suite": suite, "status": "waiting", "note": "", "duration": None,
                         "steps": [{"text": describe(s), "status": "waiting", "detail": ""} for s in c.steps],
                         "page": "", "page_errors": [], "screenshot": None, "trace": None} for c, key, suite in work])
        baseline, results = load_baseline(self.suites), []
        for index, (case, key, suite) in enumerate(work):
            if self.stop.is_set():
                raise _Stopped
            shown = self.state["cases"][index]
            with self.lock:
                shown["status"] = "running"
                self.state["phase"] = f"Running test {index + 1} of {len(work)}"
            result = run_case(browser, case, address, self.folder, tracing="retain-on-failure")
            note = compare(baseline, key, result.status) if suite else ""
            results.append((result, note))
            write_report(self.folder, results)
            with self.lock:
                shown.update(status=result.status, note=note, duration=result.duration, page=result.page,
                             page_errors=result.page_errors, screenshot=result.screenshot, trace=result.trace)
                if result.steps and result.steps[0].step.startswith("open "):  # the start page didn't load
                    shown["steps"].insert(0, {"text": "Open the site", "status": "", "detail": ""})
                for step, outcome in zip(shown["steps"], result.steps):
                    missing = f"{PASSWORD} is not set" in outcome.detail
                    detail = "enter the password under Login details and run again" if missing else outcome.detail
                    step.update(status="ok" if outcome.ok else result.status, detail=detail)
                for step in shown["steps"][len(result.steps):]:
                    step["status"] = "not run"
                self.state["report"] = True
                self.state["can_save"] = bool(self.cases)
                self.state["plain_password"] = state["url"] != "demo" and any(map(_has_plain_password, self.cases))


class Service:
    def __init__(self, runs=RUNS, suites=SUITES):
        self.folder, self.suites = Path(runs), Path(suites)
        self.lock = threading.Lock()
        self.current = None

    def start(self, form):
        """Check the form and start a run. Returns its id."""
        url = clean_url(form.get("url"))
        asked = (form.get("instruction") or "").strip()
        username, password = form.get("username") or "", form.get("password") or ""
        mode = "ai" if form.get("mode") == "ai" else "steps"
        instruction = with_login(asked, username, password) if mode == "ai" else asked
        scope = [s for s in (*TYPES, "regression") if s in (form.get("scope") or [])]
        if not scope:
            raise FormError("scope", "Tick at least one kind of test.")
        types, cases, notes = [s for s in scope if s in TYPES], [], []
        saved = any(_same_site(s.base_url, url) for _, s in load_suites(self.suites))
        keep = "regression" in scope and not saved
        if keep:
            types = types or list(TYPES)
            notes.append("No tests were saved for this address yet, so new ones were created from your instruction.")
        elif not types and instruction:
            notes.append("This ran the tests saved for this address. To create new ones from your instruction, "
                         "tick Functional, Negative or End to end.")
        if types:
            if not instruction:
                raise FormError("instruction", "Say what to test. No tests are saved for this address yet." if keep
                                else "Say what to test, or tick only Regression to rerun saved tests.")
            if mode == "steps":
                cases, left_out = read_lines(instruction, types)
                if left_out:
                    notes.append(f"{left_out} {'test was' if left_out == 1 else 'tests were'} left out because "
                                 f"{'its type is' if left_out == 1 else 'their types are'} not ticked.")
                if not cases and (keep or "regression" not in scope):
                    raise FormError("scope", "None of your tests are of the types you ticked.")
        with self.lock:
            if self.current and self.current.state["status"] == "running":
                raise Busy("Another run is still going. Wait for it to finish, or stop it.")
            run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            while (self.folder / run_id).exists() or (self.current and self.current.state["id"] == run_id):
                time.sleep(.2)
                run_id = datetime.now().strftime("%Y%m%d-%H%M%S")
            # Replaced for every run, so one site never gets the password of another.
            os.environ.pop(PASSWORD, None)
            if password:
                os.environ[PASSWORD] = password
            self.current = Run(run_id, self.folder / run_id, self.suites, url, instruction, scope, types, mode,
                               cases, bool(form.get("show_browser")), notes, keep, asked, username)
            threading.Thread(target=self.current.execute, daemon=True).start()
            return run_id

    def view(self, run_id):
        if self.current and self.current.state["id"] == run_id:
            return self.current.view()
        saved = self._saved(run_id)
        return saved and {k: v for k, v in saved.items() if k != "new_cases"}

    def _saved(self, run_id):
        try:
            return json.loads((self.folder / run_id / "run.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def recent(self, count=8):
        found = []
        for path in sorted(self.folder.glob("*/run.json"), reverse=True)[:count]:
            run = self._saved(path.parent.name)
            if run:
                found.append({"id": run["id"], "started": run["started"], "url": run["url"], "status": run["status"],
                              "passed": sum(c["status"] == "passed" for c in run["cases"]), "total": len(run["cases"])})
        return found

    def running(self):
        return self.current.state["id"] if self.current and self.current.state["status"] == "running" else None

    def stop(self, run_id):
        if self.running() == run_id:
            self.current.stop.set()

    def save(self, run_id, name):
        """Keep a run's new tests as a suite, with today's results as their baseline."""
        run = self._saved(run_id)
        if not run or not run["new_cases"] or not run["can_save"]:
            raise FormError("name", "This run has no new tests to save.")
        if not re.fullmatch(r"[a-z0-9_]{1,40}", name or ""):
            raise FormError("name", "Use only lower-case letters, digits and _ (40 at most).")
        path = self.suites / f"{name}.suite.json"
        if path.exists():
            raise FormError("name", f"There is already a suite called {name}. Choose another name.")
        save_tests(self.suites, run, [TestCase.model_validate(c) for c in run["new_cases"]], name)
        run["saved_as"] = name
        (self.folder / run_id / "run.json").write_text(json.dumps(run, indent=2, ensure_ascii=False), encoding="utf-8")
        if self.current and self.current.state["id"] == run_id:
            self.current.set(saved_as=name)
        return path.name
