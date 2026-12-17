# AI Testing Agent

Give it an instruction in plain English. Claude explores your site in a real browser and writes
functional, end-to-end and negative tests. pytest then runs them, as often as you like, without
any AI involved. It can also check results reported by **other** automation tools, by re-running
the same scenarios itself and scoring how far each result can be trusted.

Built with Python, pytest and Playwright. Made to be used from PyCharm.

## Set up
In PyCharm, open the project, create a virtual environment for it, then in the Terminal tab:

```
pip install -r requirements.txt
playwright install chromium
```

Only these need a Claude account: `main.py`, `--ai-review` and `--heal`. Sign in with
`ant auth login` ([Anthropic's CLI](https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart)),
or set `ANTHROPIC_API_KEY` as an environment variable. API use is billed to that account.

## Use it from a web page
For testers who don't want to touch code. In PyCharm, run **Tester UI** (or `python tester_ui.py`) and
leave it running. A page opens at http://127.0.0.1:8765/.

The first step is a choice:

- **Run existing tests** lists the tests saved from this page. Pick a set to run it again. A test that passed
  when it was saved and fails now is marked as a regression.
  It also lists suites made with `main.py`.
- **Create new tests** asks for the three things below.

1. **Website address**, or `demo` for the practice shop.
2. **Instruction**, in their own words or as exact steps.
   - *In my own words*: the agent looks at the site and creates the tests. If Claude is set up it does
     this. Otherwise a built-in test creator (`agent/drafter.py`) covers opening the page, its links, a
     search and logging in, and says which parts of the instruction it made no test for. It tries
     things out on the site first, so expected texts are what the site shows now: read them.
   - *Exact steps*: one test per line in the phrases listed under "Write tests by hand". Start a line
     with `Negative:` or `E2E:` to set its type.
3. **What to test**: functional, negative, end to end. Tick Regression to save the tests that pass, to run again later.

Results appear as each test finishes, with steps, screenshots and a link to the full report. **Save
tests** writes them to `tests/created/test_<name>.py`, an ordinary pytest file, and remembers the current
results as the baseline. Open the file in PyCharm to change it: each line is one step, in the phrases
under "Write tests by hand". The page reads the same file, so an edit counts in both places. A test you
turn into other Python code still runs in PyCharm, and the page says that it left it out.

If a saved test needs a password, set `TESTER_PASSWORD` in PyCharm's run configuration. The page asks
for it instead.

Runs are kept in `reports/ui/`, including the instruction as
typed, so put passwords under **Login details** instead. That password is kept in memory only, for one
run, and tests refer to it as `{{env:TESTER_PASSWORD}}`. For other secrets write `{{env:NAME}}` and set
them in the run configuration, and keep that configuration out of Git.

The page only works on the computer running it, has no login, and does one run at a time.

## Run from PyCharm
Pick one from the run configuration list at the top right:

| Configuration | What it does |
|---|---|
| Tester UI | opens the web page above and keeps it running |
| All tests | everything, including the agent's own tests |
| Functional / Negative / E2E (visible browser) | one type of test |
| Regression | replays saved suites and compares them with the baseline |
| Update baseline | replays saved suites and remembers the results |
| Audit example results | checks `examples/external_results.xml`; two results fail on purpose |

Afterwards, open `reports/latest/report.html` for steps, screenshots and scores.

## 1. Create tests from an instruction
```
python main.py "Test login and the cart, including bad input" --url demo --name shop
python main.py "Test the search" --url https://staging.example.com --name search
```
This saves `suites/<name>.suite.json`. **Review it**: the expected results are Claude's reading of
your instruction. Use a test environment, because the agent clicks and submits for real. It is kept
to the site you name; `--allow-host` adds others.

Write passwords as `{{env:SHOP_PASSWORD}}` in the instruction. The value is read from that
environment variable when a test runs, and isn't written to the suite or report. A page that
displays the value would still show it in a screenshot or snapshot.

## 2. Run them
```
pytest -m negative                        # or functional, e2e
pytest -m regression                      # all saved suites
pytest -m regression --update-baseline    # accept the current results
pytest -m regression -k search --base-url https://other-environment.example.com
pytest -m regression --heal               # let Claude find elements that have moved
```
- **failed**: a check did not hold, so it is probably a bug.
- **error**: a step couldn't be carried out, so the test proves nothing.

For each failure, the log and report include the page contents. The report also links a Playwright
trace, a step-by-step replay you can open with:

```
playwright show-trace reports/latest/<name>-trace.zip
```
A trace records everything typed, so tests that use `{{env:...}}` are never traced. Before sharing
any other trace, remember that passwords written directly in a test are in it.

`--heal` can only change how an action finds its element, never what a test checks.

## 3. Check another tool's results
```
pytest tests/test_audit.py --audit-file results.xml
```
Reads JUnit XML (Selenium, Cypress, pytest, TestNG, Robot Framework...) and Playwright JSON.
To have the agent repeat those tests itself, first create matching cases:

```
python main.py "Reproduce these tests" --url https://staging.example.com --name recheck --from-results results.xml
```
Claude isn't told what the other tool reported. Cases are matched by `source_ref`, which holds the
other test's id; you can also set it by hand.

### The score
It rates the **reported result**, not the product. A real failure with good evidence scores high.

| Points | For |
|---|---|
| 50 | the agent's own run gives the same result |
| 20 | evidence: assertion count, output, failure trace |
| 10 | it really executed (a pass in 0 s did not) |
| 10 | no retries |
| 10 | the test code has assertions (`--audit-source <folder>`; add `--ai-review` for Claude's opinion) |

Unknown items earn half, except the agent's own run, which earns nothing until it is done. An
unconfirmed result therefore can't exceed 50.

| Verdict | Meaning |
|---|---|
| CONFIRMED | the agent got the same result, with a score of at least 70 |
| UNVERIFIED | plausible, but nothing independent confirms it (shown as skipped) |
| SUSPECT | weak evidence, or a pass that checks nothing |
| FALSE PASS / FALSE FAIL | the agent got the opposite result |

One false pass, or totals in the file that don't add up, makes the whole run NOT TRUSTED whatever
the average. `--min-score 70` also fails anything below that score. The weights are a starting
point and live in `agent/scoring.py`.

## Write tests by hand
```python
def test_search(ai_agent):
    passed, log = ai_agent("Type 'Alan Turing' into the 'Search' field, then click 'Search', "
                           "then verify 'Bletchley Park' is shown", "https://en.wikipedia.org/")
    assert passed, "\n".join(log)
```
These goals use no AI, only the phrases below. Anything else is refused rather than skipped.

- `log in with username 'u' and password 'p'` (also finds forms labelled Email, Sign in and so on)
- `type 'value' into the 'Field' field`, `select 'option' from the 'Field' list`
- `click 'Name'`, `press 'Enter'`, `open '/path'`
- `verify 'text' is shown`, `verify 'text' is not shown`, `verify the url contains 'text'`, `verify the page has content`.
  `check`, `confirm` and `assert` work in place of `verify`.
- To name one exact element: `the username field`, `the password field`, `the login button`,
  `the button named 'Save'` (or `link`, `checkbox` and other roles), `the field labelled 'Name'`,
  `the field with placeholder 'Name'`, `the text 'Hi'`, `the element with test id 'x'`,
  `the element matching 'css'`. Use these in `click ...`, `tick ...`, `type 'x' into ...`,
  `select 'x' from ...`, `press 'Enter' in ...`, `verify ... is there`, `is gone` or `contains 'x'`.

Files in `tests/created` use `run_steps` instead, with one phrase per line:
```python
URL = "https://staging.example.com"

@pytest.mark.negative
def test_empty_search(run_steps):
    "An empty search is refused"
    run_steps(
        "click 'Search'",
        "verify 'Type something first' is shown",
        start="/search",
    )
```

## Try it on a broken app
Set the environment variable `DEMO_BUG=login` (any password works) or `DEMO_BUG=total` (wrong
total), run Regression, and see it caught.

## Limits
- Web pages in Chromium only: no API, mobile, visual or performance testing yet.
- The agent can be wrong too. Read the log before acting on FALSE PASS or FALSE FAIL.
- `tests/test_wikipedia.py` needs internet access and can break when Wikipedia changes.

## Layout
```
tester_ui.py         serves the tester's page     web/              the page itself
agent/service.py     runs tests for the page      agent/suites.py   saved suites, baseline
agent/drafter.py     creates tests without AI    agent/created.py  writes and reads tests/created
main.py              creates suites from an instruction
conftest.py          connects the agent to pytest
agent/planner.py     fixed-phrase planner and AI planner
agent/browser.py     carries out single steps    agent/runner.py   runs a case
agent/results.py     reads other tools' files    agent/scoring.py  scores them
agent/llm.py         all calls to Claude         agent/report.py   HTML and JSON report
tests/created/       tests saved from the page
suites/              saved suites and baseline   demo_app/         app to practise on
```
