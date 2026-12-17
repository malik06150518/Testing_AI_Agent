"""Creates tests from an instruction without AI.

It looks for topics it knows in the instruction (opening the page, links, search, login), tries
them out on the site, and writes tests from what it sees. Whatever it can't turn into a test is
reported, never silently skipped. With Claude set up, AIPlanner is used instead.
"""
import re
from urllib.parse import urljoin, urlparse

from playwright.sync_api import Error as PlaywrightError

from agent.browser import BrowserSession, StepError
from agent.models import ENV, Step, Target, TestCase, resolve_env
from agent.planner import plan_goal

MAX_LINKS = 5
TOPICS = {
    "login": r"\b(log(ging)?[- ]?(in|out|on|off)|sign(ing)?[- ]?(in|out)|password|credentials?|authenticat\w+)\b",
    "links": r"\b(links?|menus?|navigat\w+|navbar)\b",
    "search": r"\bsearch\w*\b",
    "page": r"\b(pages?|home ?page|site|website|loads?|loading|opens?|title|heading)\b",
}
# Words that don't ask for anything by themselves. Others are reported as not covered.
PLAIN = set("""a an the this that these those it its is are be been being was were will would should shall can could may must
do does did done of on in into at to from for with without by as and or but not no nor if when then than so also both
each every all any some my our your their his her i we you they user users name username email address valid invalid
wrong right correct incorrect good bad empty blank missing input inputs data value values test tests testing tested
check checks verify verifies ensure make sure confirm see whether validate validation including include includes
functional functionality negative e2e end regression case cases scenario scenarios feature features works work working
properly correctly successful successfully success fail fails failed error errors message messages shown show shows
displayed display displays appear appears get gets give given use uses using try want need please write create run
able allowed rejected rejects reject refused accepted main new existing existing's go goes back other different click
clicking button buttons field fields form enter entering type typing account website's web application app result
results term word find finding returns return expected expect correct's access accessible quickly still""".split())
BAD_OUTCOME = r"\b(reject\w*|refus\w*|denied|not (be )?(able|allowed)|should(n't| not)|should fail|fails?\b)"
RISKY = r"log ?out|sign ?out|log ?off|delete|remove|cancel|unsubscribe|buy|pay|checkout|order|download|print"
MESSAGE = r"invalid|incorrect|wrong|error|required|fail|not match|try again|denied|unknown|not found|enter|must|empty"
LOGOUT = r"^(log|sign) ?(out|off)"

Q = r"""(?:'([^']*)'|"([^"]*)")"""  # quoted text in an instruction
MADE_UP_PASSWORD = "wrong-password-1"  # used to check that a wrong password is refused


class DraftError(Exception):
    pass


def _login(part):
    return Target(by="login", value=part)


PASSWORD_THERE = Step(action="expect_visible", target=_login("password"))
PASSWORD_GONE = Step(action="expect_gone", target=_login("password"))
HAS_CONTENT = Step(action="expect_visible", target=Target(by="css", value="body"))


def sentences(instruction):
    """Split into sentences, leaving quoted values and addresses whole."""
    parts = re.findall(r"""(?:'[^'\n]*'(?!\w)|"[^"\n]*"|[^\n.;]|\.(?=\S))+""", instruction)
    return [p.strip(" \t-*") for p in parts if p.strip(" \t-*")]


def _given(kind, sentence):
    """A value such as: password 'x', password is x, password: x. Returns (value, is it a wrong one)."""
    match = re.search(rf"(\b(?:wrong|invalid|incorrect|bad|unknown)\s+)?\b{kind}\b\s*"
                      rf"(?:(?:is|:|=)\s*(?:{Q}|(\S+))|{Q})", sentence, re.I)
    if not match:
        return None, False
    quoted = [g for g in (match[2], match[3], match[5], match[6]) if g]
    value = quoted[0] if quoted else (match[4] or "").rstrip(".,;")
    if not quoted and value.lower() in PLAIN | {"required"}:
        return None, False
    return value or None, bool(match[1])


def credentials(instruction):
    """(username, password, wrong password) as far as the instruction gives them."""
    user = password = wrong = None
    for sentence in instruction.splitlines():
        for part in sentences(sentence):
            name, bad_name = _given(r"(?:user ?name|user|e-?mail(?: address)?|login)", part)
            secret, bad_secret = _given(r"pass(?:word|code)", part)
            refused = re.search(BAD_OUTCOME, part, re.I)
            if secret and (bad_secret or bad_name or refused):
                wrong = wrong or secret
            else:
                password = password or secret
            if not bad_name:
                user = user or name
    return user, password, wrong


def not_covered(instruction, topics):
    """Words that name something this module has no tests for."""
    text = re.sub(r"https?://\S+", " ", instruction)
    for value in filter(None, credentials(instruction)):
        text = text.replace(value, " ")
    text = re.sub(Q, " ", text)
    for topic in topics:
        text = re.sub(TOPICS[topic], " ", text, flags=re.I)
    words = [w for w in re.findall(r"[^\W\d_][\w'-]+", text) if w.lower() not in PLAIN]
    return list(dict.fromkeys(words))


class Drafter:
    def __init__(self, browser, base_url, allowed_hosts=(), say=lambda text: None):
        self.browser, self.base_url, self.allowed_hosts, self.say = browser, base_url, allowed_hosts, say
        self.cases, self.notes = [], []

    def draft(self, instruction, types):
        """Return (test cases, notes for the tester)."""
        self.types = types
        rest = []
        for sentence in sentences(instruction):
            try:
                case = plan_goal(sentence)  # already an exact test
            except ValueError:
                rest.append(sentence)
            else:
                kind = "functional" if "functional" in types else types[0]
                self._add(kind, sentence, case.steps)
        text = "\n".join(rest)
        topics = [t for t, pattern in TOPICS.items() if re.search(pattern, text, re.I)]
        if "page" in topics and len(topics) > 1 and not re.search(r"\b(loads?|opens?|title|heading|home ?page)\b", text, re.I):
            topics.remove("page")  # "the login page" is about login
            unknown = not_covered(re.sub(TOPICS["page"], " ", text, flags=re.I), topics)
        else:
            unknown = not_covered(text, topics)
        if not topics and not self.cases:
            raise DraftError("I couldn't find anything in the instruction that I can test without Claude. I know how to "
                             "test opening a page, its links, a search and logging in. For anything else, choose Exact steps.")
        for topic in topics:
            getattr(self, "_" + topic)(text)
        if unknown:
            self.notes.insert(0, "No tests were created for: " + ", ".join(unknown[:12]) + ". Without Claude I can only test "
                                 "opening a page, links, search and logging in. Use Exact steps for the rest.")
        if not self.cases:
            raise DraftError(" ".join(self.notes) or "Nothing on this page fits the instruction and the types you ticked.")
        if rest:
            self.notes.append("These tests were created from what the site does now. Read their checks before relying on them.")
        return self.cases, self.notes

    # -- helpers ------------------------------------------------------------

    def _add(self, kind, title, steps, start=""):
        if kind in self.types:
            self.cases.append(TestCase(id=f"{kind}_{len(self.cases) + 1}", title=title, type=kind, start=start, steps=steps))

    def _open(self, start=""):
        session = BrowserSession(self.browser, self.base_url, self.allowed_hosts)
        try:
            session.open(start)
            self._settle(session.page)
        except StepError as e:
            session.__exit__()
            raise DraftError(f"The site could not be opened: {e}") from e
        except BaseException:
            session.__exit__()
            raise
        return session

    @staticmethod
    def _settle(page):
        """Wait for a click to take effect. Busy pages never go quiet, so don't insist."""
        page.wait_for_timeout(300)
        try:
            page.wait_for_load_state("networkidle", timeout=4000)
        except PlaywrightError:
            pass
        page.wait_for_timeout(300)

    @staticmethod
    def _lines(page):
        return [line.strip() for line in page.locator("body").inner_text().splitlines() if line.strip()]

    def _new_text(self, page, before, prefer=None, secrets=()):
        """A line that appeared, that a later run can look for, or None."""
        fresh = [x for x in self._lines(page) if x not in before and 3 < len(x) <= 120
                 and not re.search(r"\d", x) and not any(s in x for s in secrets)]
        if prefer:
            fresh.sort(key=lambda x: not re.search(prefer, x, re.I))
        return next((x for x in fresh if page.get_by_text(x).filter(visible=True).count()
                     and not any(x in old for old in before)), None)

    def _heading(self, page):
        for text in page.locator("h1, h2").filter(visible=True).all_inner_texts():
            text = " ".join(text.split())
            if 2 < len(text) <= 120 and page.get_by_text(text).filter(visible=True).count():
                return text
        return None

    @staticmethod
    def _there(session, part):
        return session.visible(_login(part))

    # -- topics ---------------------------------------------------------------

    def _page(self, text):
        self.say("Looking at the page")
        with self._open() as session:
            heading = self._heading(session.page) or next(
                (x for x in self._lines(session.page) if 3 < len(x) <= 120 and not re.search(r"\d", x)), None)
        if heading:
            self._add("functional", f"The page opens and shows '{heading}'", [Step(action="expect_text", value=heading)])
        else:
            self.notes.append("The page shows no text to check, so there is no test that it opens.")

    def _links(self, text):
        self.say("Looking for links")
        with self._open() as session:
            here, found = session.page.url.split("#")[0], {}
            for link in session.page.get_by_role("link").filter(visible=True).all()[:60]:
                name, href = " ".join(link.inner_text().split()), link.get_attribute("href") or ""
                address = urljoin(here, href).split("#")[0]
                if name and len(name) <= 80 and href and address != here and session.allowed(address) \
                        and link.get_attribute("target") != "_blank" and not re.search(RISKY, name, re.I) \
                        and session.page.get_by_role("link", name=name, exact=True).filter(visible=True).count() == 1:
                    found.setdefault(address, name)
        if len(found) > MAX_LINKS:
            self.notes.append(f"The page has {len(found)} links. Tests were created for the first {MAX_LINKS}.")
        if not found:
            self.notes.append("No links to other pages of this site were found.")
        for name in list(found.values())[:MAX_LINKS]:
            self.say(f"Trying the link '{name}'")
            click = Step(action="click", target=Target(by="role", value="link", name=name))
            with self._open() as session:
                statuses = []
                session.page.on("response", lambda r, s=statuses: s.append(r.status) if r.request.is_navigation_request()
                                and r.frame.parent_frame is None else None)
                before = self._lines(session.page)
                try:
                    session.do(click)
                except StepError as e:
                    self.notes.append(f"The link '{name}' could not be followed: {e}")
                    continue
                self._settle(session.page)
                broken = bool(statuses) and statuses[-1] >= 400
                path = urlparse(session.page.url).path
                heading = self._heading(session.page)
                sign = heading if heading and heading not in before else self._new_text(session.page, before)
                address = session.page.url
            if sign and not broken:
                with self._open(address) as again:  # text that changes by itself makes a bad check
                    if not again.page.get_by_text(sign).filter(visible=True).count():
                        sign = None
            if broken:
                self.notes.append(f"The link '{name}' leads to an error page (HTTP {statuses[-1]}).")
                if sign:
                    self._add("functional", f"The link '{name}' does not lead to an error page",
                              [click, Step(action="expect_no_text", value=sign), HAS_CONTENT])
            elif sign or len(path) > 1:
                checks = [Step(action="expect_url", value=path)] if len(path) > 1 else []
                checks += [Step(action="expect_text", value=sign) if sign else HAS_CONTENT]
                self._add("functional", f"The link '{name}' opens its page", [click, *checks])

    def _search(self, text):
        term = re.search(rf"\bsearch\w*(?:\s+(?:for|with|of|the|term|word))*\s*{Q}", text, re.I)
        term = term and (term[1] or term[2])
        if not term:
            self.notes.append("To test the search, say what to search for, such as: search for 'shoes'.")
            return
        self.say(f"Searching for '{term}'")
        with self._open() as session:
            page = session.page
            fields = [f for f in page.locator("input:not([type=hidden]), textarea").filter(visible=True).all()]
            target = next((t for t in (Target(by="role", value="searchbox"),
                                       *(Target(by="css", value=c) for c in ("input[type=search]", "input[name=q]",
                                         "input[name*=search i]", "input[placeholder*=search i]")))
                           if fields and page_count(session, t) == 1), None)
            if not target:
                self.notes.append("No search box was found on this page.")
                return
            steps = [Step(action="fill", target=target, value=term), Step(action="press", target=target, value="Enter")]
            already = any(term.lower() in x.lower() for x in self._lines(page))
            address = page.url
            for step in steps:
                session.do(step)
            self._settle(page)
            if already:
                path = urlparse(page.url).path
                checks = [Step(action="expect_url", value=path)] if page.url != address and len(path) > 1 else []
            else:  # kept even if nothing was found: a search that finds nothing should be reported
                checks = [Step(action="expect_text", value=term)]
        if checks:
            self._add("functional", f"Searching for '{term}' shows results for it", steps + checks)
        else:
            self.notes.append(f"'{term}' is on the page before searching, so it can't show that the search works.")

    def _login(self, text):
        self.say("Looking for the login form")
        start = ""
        with self._open() as session:
            if not self._there(session, "password"):
                link = session.page.get_by_role("link", name=re.compile(r"^(log|sign) ?in", re.I)).filter(visible=True)
                if link.count():
                    link.first.click()
                    self._settle(session.page)
                if not self._there(session, "password") or not session.allowed(session.page.url):
                    self.notes.append("No login form was found at this address. Enter the address of the login page itself.")
                    return
                start = session.page.url
            if not (self._there(session, "username") and self._there(session, "submit")):
                self.notes.append("The login form has no username field and login button that I recognise. Use Exact steps.")
                return
        user, password, wrong = credentials(text)

        welcome = None
        if user and password:
            welcome = self._valid_login(user, password, start)
        elif {"functional", "e2e"} & set(self.types):
            self.notes.append("To test a successful login, give the username and password in the instruction, or under "
                              "Login details on the page.")
        if "negative" in self.types:
            self._refused("A wrong password is rejected", user or "agent_test_user", wrong or MADE_UP_PASSWORD, start, welcome)
            self._refused("An empty login is rejected", "", "", start, welcome)

    @staticmethod
    def _login_steps(user, password):
        return [Step(action="fill", target=_login("username"), value=user),
                Step(action="fill", target=_login("password"), value=password),
                Step(action="click", target=_login("submit"))]

    def _attempt(self, session, steps):
        """Carry out a login. Returns (was let in, the text that appeared)."""
        before = self._lines(session.page)
        for step in steps:
            session.do(step)
        self._settle(session.page)
        let_in = not self._there(session, "password")
        secrets = [resolve_env(s.value) for s in steps if s.value and ENV.search(s.value)]
        return let_in, self._new_text(session.page, before, None if let_in else MESSAGE, secrets)

    def _valid_login(self, user, password, start):
        self.say("Trying the login you gave")
        steps = self._login_steps(user, password)
        with self._open(start) as session:
            try:
                let_in, seen = self._attempt(session, steps)
            except StepError as e:
                raise DraftError(f"The login could not be tried: {e}") from e
            button = None
            if let_in:
                for role in ("button", "link"):
                    names = [" ".join(x.split()) for x in
                             session.page.get_by_role(role, name=re.compile(LOGOUT, re.I)).filter(visible=True).all_inner_texts()]
                    if names and names[0] and not button:
                        button = Target(by="role", value=role, name=names[0])
        # If the site refused, the check stays: a login that should work and doesn't must fail.
        checks = [PASSWORD_GONE, Step(action="expect_text", value=seen) if let_in and seen else HAS_CONTENT]
        self._add("functional", "A valid user can log in", steps + checks, start)
        if button:
            self._add("e2e", "A user logs in and logs out again",
                      steps + checks + [Step(action="click", target=button), PASSWORD_THERE], start)
        elif "e2e" in self.types:
            self.notes.append("No end to end test was created, because no logout button was found after logging in.")
        return seen if let_in else None

    def _refused(self, title, user, password, start, welcome):
        self.say(title)
        steps = self._login_steps(user, password)
        with self._open(start) as session:
            try:
                let_in, seen = self._attempt(session, steps)
            except StepError as e:
                self.notes.append(f"No test was created for '{title}': {e}")
                return
        if let_in:  # probably a bug: expect what should happen, so that the test fails and reports it
            absent = welcome or seen
            checks = [Step(action="expect_no_text", value=absent)] if absent else []
            self._add("negative", title, steps + checks + [PASSWORD_THERE], start)
        elif seen:
            self._add("negative", title, steps + [Step(action="expect_text", value=seen), PASSWORD_THERE], start)
        elif welcome:
            self._add("negative", title, steps + [Step(action="expect_no_text", value=welcome), PASSWORD_THERE], start)
        else:
            self.notes.append(f"No test was created for '{title}': the site shows no message to check.")


def page_count(session, target):
    return next(iter(session._strategies(target, "fill"))).filter(visible=True).count()
