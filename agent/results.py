"""Reads result files written by other automation tools.

JUnit XML covers pytest, Selenium with TestNG/JUnit, Cypress, Robot Framework and most CI tools.
Playwright's own JSON report is also supported, because it records retries.
"""
import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel

STATUSES = ("passed", "failed", "error", "skipped")


class ExternalTest(BaseModel):
    id: str
    name: str
    status: Literal["passed", "failed", "error", "skipped"]
    duration: Optional[float] = None
    message: str = ""
    details: str = ""
    output: str = ""
    assertions: Optional[int] = None  # as counted by the tool itself
    attempts: Optional[int] = None    # None when the file doesn't say


class ExternalRun(BaseModel):
    tests: list[ExternalTest]
    problems: list[str] = []  # signs that the file itself is incomplete or edited


def load_results(path):
    text = Path(path).read_text(encoding="utf-8-sig")
    try:
        run = _playwright_json(json.loads(text)) if text.lstrip().startswith("{") else _junit(text)
    except (ET.ParseError, json.JSONDecodeError) as e:
        raise ValueError(f"{path} is not valid JUnit XML or Playwright JSON: {e}") from e
    if not run.tests:
        raise ValueError(f"{path} contains no test results")
    ids = [t.id for t in run.tests]
    for dupe in sorted({i for i in ids if ids.count(i) > 1}):
        run.problems.append(f"{dupe} is listed {ids.count(dupe)} times")
    return run


def _number(text, kind=float):
    try:
        return kind(str(text).replace(",", ""))
    except ValueError:
        return None


def _junit(text):
    root = ET.fromstring(text)
    if root.tag not in ("testsuites", "testsuite"):
        raise ValueError(f"unexpected root element <{root.tag}>; expected JUnit XML")
    tests = []
    for case in root.iter("testcase"):
        found = {tag: case.find(tag) for tag in ("failure", "error", "skipped")}
        status = {"failure": "failed"}.get(
            hit := next((t for t, e in found.items() if e is not None), "passed"), hit)
        problem = found.get(hit)
        reruns = [e for e in case if e.tag in ("flakyFailure", "flakyError", "rerunFailure", "rerunError")]
        name, group = case.get("name", "unnamed"), case.get("classname", "")
        tests.append(ExternalTest(
            id=f"{group}::{name}" if group else name, name=name, status=status,
            duration=_number(case.get("time")),
            message=problem.get("message", "") if problem is not None else "",
            details=(problem.text or "").strip() if problem is not None else "",
            output="\n".join((case.findtext(t) or "").strip() for t in ("system-out", "system-err")).strip(),
            assertions=_number(case.get("assertions"), int),
            attempts=1 + len(reruns) if reruns else None))
    return ExternalRun(tests=tests, problems=_check_totals(root))


def _check_totals(root):
    """The header counts must match the listed tests. If not, the file was cut short or edited."""
    problems = []
    for suite in root.iter("testsuite"):
        if suite.find("testsuite") is not None:
            continue  # tools disagree on whether parents count nested suites
        cases = suite.findall("testcase")
        for attribute, actual in (("tests", len(cases)),
                                  ("failures", sum(c.find("failure") is not None for c in cases)),
                                  ("errors", sum(c.find("error") is not None for c in cases))):
            declared = _number(suite.get(attribute), int)
            if declared is not None and declared != actual:
                problems.append(f"suite '{suite.get('name', '?')}' declares {attribute}={declared} "
                                f"but lists {actual}")
    return problems


def _playwright_json(data):
    if "suites" not in data:
        raise ValueError("unexpected JSON; expected a Playwright JSON report")
    tests = []

    def walk(suite, path):
        for spec in suite.get("specs", []):
            for test in spec.get("tests", []):
                attempts = test.get("results", [])
                last = attempts[-1] if attempts else {}
                status = {"passed": "passed", "failed": "failed", "timedOut": "failed",
                          "interrupted": "error"}.get(last.get("status"), "skipped")
                error = last.get("error") or {}
                message = re.sub(r"\x1b\[[0-9;]*m", "", error.get("message", ""))
                project = test.get("projectName")
                name = " > ".join([*path, spec["title"]])
                tests.append(ExternalTest(
                    id=f"{spec.get('file', '')}::{name}" + (f" [{project}]" if project else ""),
                    name=spec["title"], status=status, duration=last.get("duration", 0) / 1000,
                    message=message.split("\n")[0], details=error.get("stack", "") or message,
                    attempts=len(attempts) or None))
        for child in suite.get("suites", []):
            walk(child, [*path, child["title"]])

    for top in data["suites"]:
        walk(top, [])
    problems = [f"the run reported an error: {e.get('message', '?')}" for e in data.get("errors", [])]
    return ExternalRun(tests=tests, problems=problems)


# -- test source code ------------------------------------------------------------

SOURCE_SUFFIXES = {".py", ".js", ".ts", ".jsx", ".tsx", ".java", ".cs", ".rb"}
SKIP_DIRS = {"node_modules", ".venv", "venv", ".git", "dist", "build"}
ASSERTION = re.compile(r"\bassert\w*\b|\bexpect\s*\(|\bshould\b|\bverify\w*\s*\(|pytest\.raises", re.I)


def find_source(name, root):
    """Return the code of the test called name, or None if it isn't found exactly once."""
    bare = re.escape(re.sub(r"\[.*\]$", "", name))  # drop pytest parameters
    start = re.compile(rf"""(?:\bdef\s+{bare}\s*\(|\b(?:it|test)(?:\.\w+)?\s*\(\s*(['"`]){bare}\1"""
                       rf"""|\b(?:void|Task|Promise<void>)\s+{bare}\s*\()""")
    hits = []
    for path in Path(root).rglob("*"):
        if path.suffix in SOURCE_SUFFIXES and not SKIP_DIRS & set(path.parts):
            text = path.read_text(encoding="utf-8", errors="replace")
            hits += [_block(text, m.start(), path.suffix in (".py", ".rb")) for m in start.finditer(text)]
    return hits[0] if len(hits) == 1 else None


def _block(text, start, by_indent):
    if by_indent:
        begin = text.rfind("\n", 0, start) + 1
        lines = text[begin:].splitlines()
        indent = len(lines[0]) - len(lines[0].lstrip())
        body = [lines[0]]
        for line in lines[1:]:
            if line.strip() and len(line) - len(line.lstrip()) <= indent and not line.lstrip().startswith(")"):
                break
            body.append(line)
        return "\n".join(body).rstrip()
    depth = 0
    for i in range(text.find("{", start), len(text)):
        depth += {"{": 1, "}": -1}.get(text[i], 0)
        if depth == 0:
            return text[start:i + 1]
    return text[start:]


def count_assertions(source):
    code = re.sub(r"#.*|//.*", "", source)
    # The name in the first line may itself contain "verify" or "should".
    return len(ASSERTION.findall(code.partition("\n")[2] or code.partition("{")[2]))
