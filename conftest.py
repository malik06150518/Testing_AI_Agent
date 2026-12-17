"""Connects the agent to pytest. pytest-playwright supplies the browser and --headed."""
from pathlib import Path

import pytest

from agent import llm
from agent.created import TYPES, make_case, slug
from agent.demo import demo_server
from agent.planner import plan_goal
from agent.report import write_report
from agent.results import find_source, load_results
from agent.runner import run_case
from agent.scoring import score_run, score_test
from agent.suites import compare, load_baseline, load_suites, update_baseline

ROOT = Path(__file__).parent
REPORT = ROOT / "reports" / "latest"


def pytest_addoption(parser):
    group = parser.getgroup("test agent")
    group.addoption("--audit-file", help="results from another tool to check (JUnit XML or Playwright JSON)")
    group.addoption("--audit-source", help="folder with the other tool's test code")
    group.addoption("--min-score", type=int, default=0, help="audit: fail results scoring below this")
    group.addoption("--ai-review", action="store_true", help="audit: let Claude judge the test code")
    group.addoption("--heal", action="store_true", help="let Claude find elements that have moved")
    group.addoption("--update-baseline", action="store_true", help="remember this run's suite results")


class State:
    def __init__(self):
        self.cases, self.statuses, self.scores, self.external = [], {}, [], None


STATE = pytest.StashKey[State]()


def pytest_configure(config):
    config.stash[STATE] = State()


def _suite_url(config, suite):
    """--base-url points saved suites at another environment."""
    return config.getoption("base_url") or suite.base_url


def pytest_generate_tests(metafunc):
    if "suite_case" in metafunc.fixturenames:
        metafunc.parametrize("suite_case", [
            pytest.param((name, suite, case), id=f"{name}-{case.id}",
                         marks=[getattr(pytest.mark, case.type), pytest.mark.regression])
            for name, suite in load_suites() for case in suite.cases])
    if "external_test" in metafunc.fixturenames:
        path = metafunc.config.getoption("audit_file")
        tests = []
        if path:
            try:
                state = metafunc.config.stash[STATE]
                state.external = load_results(path)
            except (OSError, ValueError) as e:
                raise pytest.UsageError(f"--audit-file: {e}") from e
            tests = state.external.tests
        metafunc.parametrize("external_test", tests, ids=[t.id for t in tests])


@pytest.fixture(scope="session")
def demo_url():
    with demo_server() as url:
        yield url


@pytest.fixture(scope="session")
def run_agent_case(request, browser, demo_url):
    """run(case, url, label) -> CaseResult, recorded in the report. Each case runs once."""
    config, done = request.config, {}
    healer = llm.make_healer(llm.client()) if config.getoption("heal") else None

    def run(case, url, label, note=lambda result: ""):
        if label not in done:
            url = demo_url if url == "demo" else url
            file_safe = case.model_copy(update={"id": "".join(c if c.isalnum() else "_" for c in label)})
            result = run_case(browser, file_safe, url, REPORT, healer=healer,
                              tracing=config.getoption("tracing"))
            config.stash[STATE].cases.append((result, note(result)))
            done[label] = result
        return done[label]
    return run


@pytest.fixture
def ai_agent(run_agent_case, request):
    """ai_agent(goal, url) -> (passed, log). The goal uses the phrases listed in the README."""
    count = iter(range(1, 1000))

    def run(goal, url="demo"):
        result = run_agent_case(plan_goal(goal), url, f"{request.node.name}_{next(count)}")
        return result.status == "passed", [f"{result.status}: {goal}", *result.full_log]
    return run


@pytest.fixture
def run_steps(run_agent_case, baseline, request):
    """run_steps("a step", "another step", start="/path") for the files in tests/created."""
    function, config = request.function, request.config
    kind = next((t for t in TYPES if request.node.get_closest_marker(t)), "functional")
    name = slug(request.node.name.replace("[chromium]", "").removeprefix("test"))
    count = iter(range(1, 1000))

    def run(*steps, start=""):
        __tracebackhide__ = True
        case = make_case(function.__name__, function.__doc__, kind, steps, start)
        number = next(count)
        key = f"{request.path.stem.removeprefix('test_')}-{name}" + (f"_{number}" if number > 1 else "")
        result = run_agent_case(case, config.getoption("base_url") or request.module.URL, key,
                                lambda r: compare(baseline, key, r.status))
        config.stash[STATE].statuses[key] = result.status
        if result.status != "passed":
            note = compare(baseline, key, result.status)
            pytest.fail("\n".join([f"{result.status}: {note}", *result.full_log]))
    return run


@pytest.fixture(scope="session")
def baseline():
    return load_baseline()


@pytest.fixture
def run_suite_case(run_agent_case, baseline, request):
    def run(name, suite, case):
        key = f"{name}-{case.id}"

        def note(result):
            return compare(baseline, key, result.status)

        result = run_agent_case(case, _suite_url(request.config, suite), key, note)
        request.config.stash[STATE].statuses[key] = result.status
        return result, note(result)
    return run


@pytest.fixture
def audit(run_agent_case, request):
    """audit(external_test) -> Score, after re-running the matching suite case if there is one."""
    config = request.config
    source_dir, review = config.getoption("audit_source"), config.getoption("ai_review")

    def run(test):
        result = None
        for name, suite in load_suites():
            for case in suite.cases:
                if case.source_ref == test.id and test.status != "skipped":
                    result = run_agent_case(case, _suite_url(config, suite), f"{name}-{case.id}")
        source = find_source(test.name, source_dir) if source_dir else None
        judgement = llm.judge_test(llm.client(), test.name, source) if review and source else None
        score = score_test(test, result.status if result else None, source, judgement)
        config.stash[STATE].scores.append(score)
        return score, result
    return run


@pytest.fixture(scope="session")
def external_run(request):
    return request.config.stash[STATE].external


def pytest_terminal_summary(terminalreporter, config):
    state = config.stash[STATE]
    write = terminalreporter.write_line
    run_score = score_run(state.scores, state.external.problems) if state.scores else None
    if run_score:
        terminalreporter.section("audit of external results")
        for s in state.scores:
            write(f"{'-' if s.score is None else s.score:>4}  {s.verdict:<11} {s.id}"
                  f"  (tool: {s.claimed}, agent: {s.agent or 'not run'})")
        write(f"{run_score.verdict}, score {run_score.score}/100"
              + (f": {'; '.join(run_score.reasons)}" if run_score.reasons else ""))
    if config.getoption("update_baseline") and state.statuses:
        update_baseline(state.statuses)
        write(f"baseline updated with {len(state.statuses)} results")
    if state.cases or state.scores:
        write(f"agent report: {write_report(REPORT, state.cases, state.scores, run_score)}")
