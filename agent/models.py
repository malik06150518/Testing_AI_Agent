"""Data shapes shared by the planner, the runner and the scorer."""
import json
import os
import re
from pathlib import Path
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, model_validator

ACTIONS_NEEDING_TARGET = {"click", "fill", "select", "check", "expect_visible", "expect_gone", "expect_value"}
ACTIONS_NEEDING_VALUE = {"goto", "fill", "select", "press", "expect_text", "expect_no_text",
                         "expect_url", "expect_value"}


class Target(BaseModel):
    """How to find one element on the page."""
    model_config = ConfigDict(extra="forbid")

    by: Literal["role", "label", "placeholder", "text", "testid", "css", "auto", "login"] = Field(
        description="role is preferred. auto tries sensible strategies in turn. login is reserved "
                    "for fixed-phrase goals.")
    value: str = Field(description="The role name, label text, placeholder, text, test id or CSS selector.")
    name: Optional[str] = Field(None, description="Accessible name. Only used with by=role.")

    def __str__(self):
        return f"{self.by}={self.value}" + (f" '{self.name}'" if self.name else "")


class Step(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: Literal["goto", "click", "fill", "select", "check", "press", "expect_text",
                    "expect_no_text", "expect_url", "expect_visible", "expect_gone", "expect_value"]
    target: Optional[Target] = None
    value: Optional[str] = Field(
        None, description="Text to type, key to press, path to open, or the expected text. "
                          "Write secrets as {{env:NAME}}, never literally.")

    @model_validator(mode="after")
    def _complete(self):
        if self.action in ACTIONS_NEEDING_TARGET and self.target is None:
            raise ValueError(f"{self.action} needs a target")
        if self.action in ACTIONS_NEEDING_VALUE and self.value is None:
            raise ValueError(f"{self.action} needs a value")
        if self.action.startswith("expect_") and self.action != "expect_value" \
                and self.value is not None and not self.value.strip():
            raise ValueError(f"{self.action} needs a non-empty value")
        return self

    @property
    def is_check(self):
        return self.action.startswith("expect_")

    def __str__(self):
        parts = [self.action]
        if self.target:
            parts.append(f"[{self.target}]")
        if self.value is not None:
            parts.append(repr(self.value))
        return " ".join(parts)


class TestCase(BaseModel):
    __test__ = False  # not a pytest class
    model_config = ConfigDict(extra="forbid")

    id: str = Field(pattern=r"^[a-z0-9_]+$", description="Short snake_case id, unique in the suite.")
    title: str
    type: Literal["functional", "e2e", "negative"]
    start: str = Field("", description="Path to open first, relative to the base URL.")
    steps: list[Step]
    source_ref: Optional[str] = Field(
        None, description="Id of the external test this case reproduces, if any.")

    @model_validator(mode="after")
    def _has_real_check(self):
        # "X is absent" is also true on a blank page, so it can't be the only check.
        if not any(s.is_check and s.action not in ("expect_no_text", "expect_gone") for s in self.steps):
            raise ValueError("a case needs at least one check that something IS there "
                             "(expect_no_text and expect_gone also pass on a blank page)")
        return self


class Suite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    instruction: str = ""
    base_url: str = Field(description="Site under test, or 'demo' for the bundled demo app.")
    cases: list[TestCase]

    @model_validator(mode="after")
    def _unique_ids(self):
        ids = [c.id for c in self.cases]
        dupes = {i for i in ids if ids.count(i) > 1}
        if dupes:
            raise ValueError(f"duplicate case ids: {sorted(dupes)}")
        if not ids:
            raise ValueError("a suite needs at least one case")
        return self

    @classmethod
    def load(cls, path):
        return cls.model_validate_json(Path(path).read_text(encoding="utf-8"))

    def save(self, path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = self.model_dump(exclude_none=True)
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        return path


class StepResult(BaseModel):
    step: str
    ok: bool
    detail: str = ""
    healed: bool = False


class CaseResult(BaseModel):
    """passed: every check held. failed: a check did not hold (likely product bug).
    error: a step could not be carried out, so the case proves nothing either way."""
    id: str
    title: str
    type: str
    status: Literal["passed", "failed", "error"]
    steps: list[StepResult]
    duration: float
    url: str = ""
    screenshot: Optional[str] = None
    page_errors: list[str] = []
    page: str = ""  # what the page contained when the case stopped, unless it passed
    trace: Optional[str] = None

    @property
    def log(self):
        lines = [f"{'ok  ' if s.ok else 'FAIL'} {s.step}{'  (healed)' if s.healed else ''}"
                 + (f"\n       {s.detail}" if s.detail else "") for s in self.steps]
        lines += [f"page error: {e}" for e in self.page_errors]
        return lines

    @property
    def full_log(self):
        return self.log + ([f"\nPage contents:\n{self.page}"] if self.page else [])


ENV = re.compile(r"\{\{env:(\w+)\}\}")


def hide_env(text, steps):
    """Put the placeholders back wherever a page repeats a secret that was typed into it."""
    for name in {n for s in steps for n in ENV.findall(s.value or "")}:
        if os.environ.get(name):
            text = text.replace(os.environ[name], f"{{{{env:{name}}}}}")
    return text


def resolve_env(text):
    """Replace {{env:NAME}} at run time, so secrets never land in suites or reports."""
    def lookup(match):
        name = match.group(1)
        if name not in os.environ:
            raise KeyError(f"environment variable {name} is not set")
        return os.environ[name]
    return ENV.sub(lookup, text)
