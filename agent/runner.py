"""Runs a test case step by step and records the evidence."""
import time
from pathlib import Path

from playwright.sync_api import Error as PlaywrightError

from agent.browser import BrowserSession, CheckFailed, StepError
from agent.models import ENV, CaseResult, StepResult, hide_env

PAGE_LIMIT = 5_000


def run_case(browser, case, base_url, report_dir=None, allowed_hosts=(), timeout=5.0, healer=None,
             tracing="off"):
    """Run one case in a fresh browser context.

    healer(step, snapshot, error) may suggest a new target when an ACTION can't find its
    element. Checks are never healed: changing a check would hide the bug it just found.

    tracing: "on", "off" or "retain-on-failure". A trace records everything typed, so cases
    that use {{env:NAME}} secrets are never traced.
    """
    started = time.perf_counter()
    results, status, screenshot, page, trace = [], "passed", None, "", None
    traced = report_dir and tracing != "off" and not any(ENV.search(s.value or "") for s in case.steps)
    with BrowserSession(browser, base_url, allowed_hosts, timeout) as session:
        if traced:
            session.context.tracing.start(screenshots=True, snapshots=True)
        try:
            session.open(case.start)
            for step in case.steps:
                try:
                    healed = _do(session, step, healer)
                    results.append(StepResult(step=str(step), ok=True, healed=bool(healed),
                                              detail=f"now using {healed}" if healed else ""))
                except (CheckFailed, StepError) as e:
                    results.append(StepResult(step=str(step), ok=False, detail=str(e)))
                    status = "failed" if isinstance(e, CheckFailed) else "error"
                    break
        except StepError as e:
            results.append(StepResult(step=f"open {case.start or base_url}", ok=False, detail=str(e)))
            status = "error"
        if status != "passed":
            try:
                page = hide_env(session.snapshot(PAGE_LIMIT), case.steps)
            except PlaywrightError:
                pass
        if report_dir:
            path = Path(report_dir) / f"{case.id}.png"
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                session.page.screenshot(path=path)
                screenshot = path.name
            except PlaywrightError:
                pass  # a missing picture must not change the verdict
        if traced:
            if tracing == "on" or status != "passed":
                trace = f"{case.id}-trace.zip"
                session.context.tracing.stop(path=Path(report_dir) / trace)
            else:
                session.context.tracing.stop()
        return CaseResult(id=case.id, title=case.title, type=case.type, status=status, steps=results,
                          duration=round(time.perf_counter() - started, 2), url=session.page.url,
                          screenshot=screenshot, page_errors=session.page_errors, page=page, trace=trace)


def _do(session, step, healer):
    try:
        session.do(step)
    except StepError as e:
        if not healer or step.is_check or step.target is None:
            raise
        target = healer(step, session.snapshot(), str(e))
        if target is None:
            raise
        session.do(step.model_copy(update={"target": target}))
        return target
