"""Tests created on the tester's page, kept as ordinary pytest files.

The file is the only copy: the page reads it back each time, so an edit made in PyCharm counts in both
places. It is read, never imported, so the page can only run tests whose steps are plain strings.
Anything else is reported, and still runs in pytest.
"""
import ast
import json
import re
from pathlib import Path
from typing import NamedTuple

from agent.models import Suite, TestCase
from agent.planner import parse_steps, phrase

CREATED = Path(__file__).resolve().parent.parent / "tests" / "created"
TYPES = ("functional", "negative", "e2e")

HEADER = '''"""Created on the tester page. Change it as you like: edit a step, copy a test, or delete one.

Each line is one step. The README lists the phrases under "Write tests by hand".{password}
"""
import pytest

URL = {url}
pytestmark = pytest.mark.regression
'''
PASSWORD_NOTE = """
To run these from PyCharm or pytest, set the environment variable(s) {names}."""


class Saved(NamedTuple):
    """suite is None when no test could be read; note says what was left out and why."""
    suite: Suite | None
    note: str = ""


def slug(text):
    return re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")


def test_ids(cases):
    """A readable, unique function name for each case, without test_ in front."""
    ids = []
    for case in cases:
        name = slug(case.title)
        # A long title is a line of exact steps, which may contain a password.
        base = name if name and len(case.title) <= 70 and not re.search("password '", case.title) else case.id
        name, number = base, 2
        while name in ids:
            name, number = f"{base}_{number}", number + 1
        ids.append(name)
    return ids


test_ids.__test__ = False  # not a pytest function


def _text(value):
    return json.dumps(value, ensure_ascii=False)


def write_tests(path, url, cases):
    """cases must already have the ids their functions should get."""
    names = sorted({n for c in cases for s in c.steps for n in re.findall(r"\{\{env:(\w+)\}\}", s.value or "")})
    note = PASSWORD_NOTE.format(names=", ".join(names)) if names else ""
    parts = [HEADER.format(url=_text(url), password=note)]
    for case in cases:
        lines = [f"        {_text(phrase(step))},\n" for step in case.steps]
        if case.start:
            lines.append(f"        start={_text(case.start)},\n")
        doc = f"    {_text(case.title)}\n" if slug(case.title).startswith(case.id) else ""  # a name made from the title
        parts.append(f"\n\n@pytest.mark.{case.type}\ndef test_{case.id}(run_steps):\n{doc}    run_steps(\n{''.join(lines)}    )\n")
    path.parent.mkdir(parents=True, exist_ok=True)
    (path.parent / "__init__.py").touch()  # lets a file here share its name with one in tests/
    path.write_text("".join(parts), encoding="utf-8", newline="\n")


def read_tests(path):
    """The tests in a file -> Saved."""
    try:
        tree = ast.parse(Path(path).read_text(encoding="utf-8-sig"))
    except SyntaxError as e:
        return Saved(None, f"{path.name} has a mistake in line {e.lineno}: {e.msg}.")
    except (OSError, ValueError) as e:
        return Saved(None, f"{path.name} can't be read: {e}.")
    url, cases, problems = None, [], []
    for node in tree.body:
        if isinstance(node, ast.Assign) and [getattr(t, "id", "") for t in node.targets] == ["URL"]:
            url = node.value.value if isinstance(node.value, ast.Constant) else None
        name = getattr(node, "name", "")
        if name.startswith(("test", "Test")):
            try:
                cases.append(_case(node))
            except ValueError as e:
                problems.append(f"{name} (line {node.lineno}): {_reason(e)}")
    if not isinstance(url, str) or not url:
        return Saved(None, f'{path.name} needs a line such as URL = "https://example.com".')
    note = f"Left out of {path.name}: " + "; ".join(problems) + "." if problems else ""
    if not cases:
        return Saved(None, note or f"{path.name} has no tests in it.")
    try:
        return Saved(Suite(name=path.stem.removeprefix("test_"), base_url=url, cases=cases), note)
    except ValueError:
        return Saved(None, f"Two tests in {path.name} have the same name.")


def _reason(error):
    text = str(error)
    return "it needs a step that checks something is there" if "at least one check" in text else text


def _case(node):
    own = "it contains Python code, so run it from PyCharm"
    if not isinstance(node, ast.FunctionDef):
        raise ValueError(own)
    body, title = list(node.body), ast.get_docstring(node)
    if title is not None:
        body.pop(0)
    marks = [ast.unparse(d) for d in node.decorator_list]
    kinds = [m.removeprefix("pytest.mark.") for m in marks]
    if any(k not in (*TYPES, "regression") for k in kinds) or len(body) != 1 or not isinstance(body[0], ast.Expr):
        raise ValueError(own)
    call = body[0].value
    if not (isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "run_steps"
            and [a.arg for a in node.args.args] == ["run_steps"]
            and all(isinstance(a, ast.Constant) and isinstance(a.value, str)
                    for a in [*call.args, *(k.value for k in call.keywords)])
            and all(k.arg == "start" for k in call.keywords)):
        raise ValueError(own)
    return make_case(node.name, title, next((k for k in kinds if k in TYPES), "functional"),
                     [a.value for a in call.args], call.keywords[0].value.value if call.keywords else "")


def make_case(function, title, kind, lines, start=""):
    name = slug(function.removeprefix("test")) or "test"
    return TestCase(id=name, title=title or name.replace("_", " ").capitalize(), type=kind, start=start,
                    steps=[step for line in lines for step in parse_steps(line)])
