"""Carries out single steps in a real browser. No AI in here: checks are decided by Playwright."""
import re
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Error as PlaywrightError
from playwright.sync_api import expect

from agent.models import resolve_env

SNAPSHOT_LIMIT = 30_000

# How login forms name their parts, most specific first.
LOGIN = {
    "username": (r"^user ?name", r"user", r"e-?mail", r"login|account"),
    "password": (r"^password$", r"pass"),
    "submit": (r"^((log|sign) ?in|submit)$", r"(log|sign) ?in|submit"),
}


class StepError(Exception):
    """The step could not be carried out (element missing, navigation blocked...)."""


class CheckFailed(Exception):
    """The step ran, and what it expected was not true."""


class BrowserSession:
    """One isolated browser context, restricted to the site under test."""

    def __init__(self, browser, base_url, allowed_hosts=(), timeout=5.0):
        self.base_url = base_url
        self.timeout = timeout * 1000
        self.hosts = {urlparse(base_url).hostname, *allowed_hosts}
        self.page_errors = []
        self.context = browser.new_context()
        self.context.set_default_timeout(self.timeout)
        self.context.set_default_navigation_timeout(30_000)
        self.context.route("**/*", self._guard)
        self.page = self.context.new_page()
        self.page.on("pageerror", lambda e: self.page_errors.append(str(e)))

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.context.close()

    def allowed(self, url):
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https"):
            return parsed.scheme == "about"
        host = parsed.hostname or ""
        return any(host == h or host.endswith("." + h) for h in self.hosts if h)

    def _guard(self, route):
        request = route.request
        if request.is_navigation_request() and request.frame.parent_frame is None \
                and not self.allowed(request.url):
            route.abort()
        else:
            route.continue_()

    def open(self, path=""):
        url = urljoin(self.base_url, path)
        if not self.allowed(url):
            raise StepError(f"blocked: {url} is outside the site under test")
        try:
            self.page.goto(url, wait_until="domcontentloaded")
        except PlaywrightError as e:
            raise StepError(f"could not open {url}: {_first_line(e)}") from e
        self._check_host()

    def _check_host(self):
        # Server redirects are not seen by the route guard, so look at where we ended up.
        if not self.allowed(self.page.url):
            raise StepError(f"left the site under test: {self.page.url}")

    def snapshot(self, limit=SNAPSHOT_LIMIT):
        text = self.page.locator("body").aria_snapshot()
        if len(text) > limit:
            text = text[:limit] + f"\n[cut: {len(text) - limit} more characters]"
        return f"URL: {self.page.url}\nTITLE: {self.page.title()}\n\n{text}"

    # -- finding elements ---------------------------------------------------

    def _strategies(self, target, action):
        page, v = self.page, target.value
        if target.by == "role":
            name = {"name": target.name} if target.name else {}
            yield page.get_by_role(v, exact=True, **name) if name else page.get_by_role(v)
            if name:
                yield page.get_by_role(v, **name)
        elif target.by == "label":
            yield page.get_by_label(v, exact=True)
            yield page.get_by_label(v)
        elif target.by == "placeholder":
            yield page.get_by_placeholder(v)
        elif target.by == "text":
            yield page.get_by_text(v, exact=True)
            yield page.get_by_text(v)
        elif target.by == "testid":
            yield page.get_by_test_id(v)
        elif target.by == "css":
            yield page.locator(v)
        elif target.by == "login":
            for pattern in LOGIN[v]:
                yield page.get_by_role("button" if v == "submit" else "textbox", name=re.compile(pattern, re.I))
        elif action in ("fill", "select"):
            roles = ("combobox", "listbox") if action == "select" else ("textbox", "searchbox", "combobox", "spinbutton")
            for exact in (True, False):
                for role in roles:
                    yield page.get_by_role(role, name=v, exact=exact)
            yield page.get_by_placeholder(v)
        else:
            for exact in (True, False):
                for role in ("button", "link", "menuitem", "tab", "checkbox", "radio"):
                    yield page.get_by_role(role, name=v, exact=exact)
            yield page.get_by_text(v, exact=True)

    def find(self, target, action):
        """Return exactly one visible element. Guessing between several would make results
        meaningless, so an ambiguous explicit target is an error."""
        deadline = self.timeout
        waited = 0
        while True:
            for locator in self._strategies(target, action):
                visible = locator.filter(visible=True)
                try:
                    count = visible.count()
                except PlaywrightError as e:
                    raise StepError(f"bad target {target}: {_first_line(e)}") from e
                if count == 1 or (count > 1 and target.by in ("auto", "login")):
                    return visible.first
                if count > 1:
                    raise StepError(f"{count} visible elements match {target}; be more specific")
            if waited >= deadline:
                raise StepError(f"no visible element matches {target}")
            self.page.wait_for_timeout(100)
            waited += 100

    def visible(self, target):
        return any(l.filter(visible=True).count() for l in self._strategies(target, "click"))

    # -- steps ---------------------------------------------------------------

    def do(self, step):
        try:
            value = resolve_env(step.value) if step.value is not None else None
        except KeyError as e:
            raise StepError(e.args[0]) from e
        if step.is_check:
            self._check(step, value)
            return
        if step.action == "goto":
            self.open(value)
            return
        try:
            if step.action == "press":
                (self.find(step.target, "click") if step.target else self.page.keyboard).press(value)
            else:
                element = self.find(step.target, step.action)
                if step.action == "click":
                    element.click()
                elif step.action == "fill":
                    element.fill(value)
                elif step.action == "select":
                    element.select_option(label=value)
                elif step.action == "check":
                    element.check()
        except PlaywrightError as e:
            # Playwright's call log can repeat the typed value; keep the first line only.
            message = _first_line(e)
            if value and value != step.value:
                message = message.replace(value, step.value)
            raise StepError(message) from None
        self._check_host()

    def _check(self, step, value):
        page = self.page
        try:
            if step.action == "expect_text":
                expect(page.get_by_text(value).filter(visible=True).first).to_be_visible(timeout=self.timeout)
            elif step.action == "expect_no_text":
                # Give a late message the chance to appear before declaring it absent.
                page.wait_for_load_state("load")
                page.wait_for_timeout(500)
                expect(page.get_by_text(value).filter(visible=True)).to_have_count(0, timeout=1000)
            elif step.action == "expect_url":
                expect(page).to_have_url(re.compile(re.escape(value)), timeout=self.timeout)
            elif step.action == "expect_visible":
                try:
                    self.find(step.target, "click")
                except StepError as e:
                    raise CheckFailed(str(e)) from e
            elif step.action == "expect_gone":
                self._wait_until_gone(step.target)
            elif step.action == "expect_value":
                expect(self.find(step.target, "fill")).to_have_value(value, timeout=self.timeout)
        except AssertionError:
            wanted = {"expect_text": "text is not shown", "expect_no_text": "text is shown but should not be",
                      "expect_url": f"URL is {page.url}", "expect_value": "field has a different value"}
            raise CheckFailed(wanted[step.action]) from None
        except PlaywrightError as e:
            raise StepError(_first_line(e)) from e


    def _wait_until_gone(self, target):
        """Gone twice, half a second apart: while a page reloads, everything is gone for a moment."""
        waited = 0
        while True:
            self.page.wait_for_load_state("load")
            if not self.visible(target):
                self.page.wait_for_timeout(500)
                self.page.wait_for_load_state("load")
                if not self.visible(target):
                    return
            if waited >= self.timeout:
                raise CheckFailed("it is still there")
            self.page.wait_for_timeout(100)
            waited += 100


def _first_line(error):
    return str(error).strip().splitlines()[0]
