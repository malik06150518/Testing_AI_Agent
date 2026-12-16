"""Scores how far a result reported by another tool can be trusted.

The score is about the RESULT, not the product: a well-proven failure scores high.
Points add up to 100. What the file doesn't tell us earns half points, except the independent
re-run, which earns nothing until it has been done. So an unconfirmed result can't exceed 50.
"""
from typing import Literal, Optional

from pydantic import BaseModel

from agent.results import count_assertions

WEIGHTS = {"re-run": 50, "evidence": 20, "execution": 10, "stability": 10, "assertions": 10}
CONFIRMED_AT = 70


class Criterion(BaseModel):
    name: str
    points: float
    out_of: int
    reason: str


class Score(BaseModel):
    id: str
    claimed: str
    agent: Optional[str] = None
    score: Optional[int] = None  # None for skipped tests
    verdict: Literal["CONFIRMED", "UNVERIFIED", "SUSPECT", "FALSE PASS", "FALSE FAIL", "NOT RUN"]
    criteria: list[Criterion] = []

    @property
    def why(self):
        return "\n".join(f"{c.points:>4g}/{c.out_of:<3} {c.name}: {c.reason}" for c in self.criteria)


def score_test(test, agent_status=None, source=None, judgement=None):
    """agent_status: what our own run of the same scenario gave (passed/failed/error/None)."""
    if test.status == "skipped":
        return Score(id=test.id, claimed=test.status, verdict="NOT RUN")
    claims_pass = test.status == "passed"
    parts = {}

    if agent_status in (None, "error"):
        agrees = None
        parts["re-run"] = (0, "no matching agent case" if agent_status is None
                           else "the agent could not complete its own run, so nothing was confirmed")
    else:
        agrees = claims_pass == (agent_status == "passed")
        parts["re-run"] = (int(agrees), f"the agent's own run {agent_status}")

    if claims_pass:
        if test.assertions == 0:
            parts["evidence"] = (0, "the tool itself counted 0 assertions")
        elif test.assertions:
            parts["evidence"] = (1, f"the tool counted {test.assertions} assertions")
        elif test.output:
            parts["evidence"] = (.75, "output was captured")
        else:
            parts["evidence"] = (.5, "the file has no evidence for the pass")
    elif test.details:
        parts["evidence"] = (1, "failure message and trace are present")
    else:
        parts["evidence"] = (.5, "only a message, no trace") if test.message \
            else (0, "a failure with no explanation")

    if test.duration is None:
        parts["execution"] = (.5, "no duration recorded")
    elif claims_pass and test.duration <= 0:
        parts["execution"] = (0, "took 0 s, so it may not have run")
    else:
        parts["execution"] = (1, f"ran for {test.duration:g} s")

    if test.attempts is None:
        parts["stability"] = (.5, "retries not recorded")
    elif test.attempts > 1:
        parts["stability"] = (0, f"flaky: needed {test.attempts} attempts")
    else:
        parts["stability"] = (1, "no retries")

    no_checks = False
    if judgement:
        parts["assertions"] = (judgement.strength / 10, f"AI review: {judgement.reason}")
        no_checks = judgement.strength == 0
    elif source is None:
        parts["assertions"] = (.5, "test code not available")
    else:
        found = count_assertions(source)
        no_checks = found == 0
        parts["assertions"] = (1, f"{found} found in the test code") if found \
            else (0, "the test code checks nothing")

    criteria = [Criterion(name=n, points=round(parts[n][0] * w, 1), out_of=w, reason=parts[n][1])
                for n, w in WEIGHTS.items()]
    total = round(sum(c.points for c in criteria))

    if agrees is False:
        verdict, total = ("FALSE PASS" if claims_pass else "FALSE FAIL"), min(total, 25)
    elif claims_pass and (no_checks or test.assertions == 0):
        # Passing without checking anything proves nothing, even if the feature happens to work.
        verdict, total = "SUSPECT", min(total, 40)
    elif agrees and total >= CONFIRMED_AT:
        verdict = "CONFIRMED"
    elif agrees is None and total >= 30:
        verdict = "UNVERIFIED"
    else:
        verdict = "SUSPECT"
    return Score(id=test.id, claimed=test.status, agent=agent_status, score=total,
                 verdict=verdict, criteria=criteria)


class RunScore(BaseModel):
    score: Optional[int]
    verdict: Literal["TRUSTED", "REVIEW", "NOT TRUSTED"]
    reasons: list[str]


def score_run(scores, problems=()):
    scored = [s.score for s in scores if s.score is not None]
    count = {v: sum(s.verdict == v for s in scores) for v in
             ("FALSE PASS", "FALSE FAIL", "SUSPECT", "UNVERIFIED", "NOT RUN")}
    reasons = list(problems) + [f"{n} {v.lower()}" for v, n in count.items() if n]
    if problems or count["FALSE PASS"] or not scored:
        verdict = "NOT TRUSTED"  # one hidden bug outweighs any average
    elif reasons:
        verdict = "REVIEW"
    else:
        verdict = "TRUSTED"
    return RunScore(score=round(sum(scored) / len(scored)) if scored else None,
                    verdict=verdict, reasons=reasons)
