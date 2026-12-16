"""Writes reports/latest/report.html and results.json."""
import json
from html import escape
from pathlib import Path

STYLE = """
body{font:15px/1.5 system-ui,sans-serif;max-width:1000px;margin:2rem auto;padding:0 1rem;color:#1c2430;background:#fff}
h1{font-size:1.5rem}h2{font-size:1.15rem;margin-top:2.2rem}table{border-collapse:collapse;width:100%}
th,td{text-align:left;vertical-align:top;padding:.5rem .7rem;border-bottom:1px solid #d8dee6}
pre{white-space:pre-wrap;overflow-wrap:anywhere;margin:.4rem 0;font-size:.85rem}
img{max-width:100%;border:1px solid #d8dee6}.good{color:#137a3e}.bad{color:#b3261e}.warn{color:#8a5a00}
.tag{font-weight:600;white-space:nowrap}summary{cursor:pointer}td:first-child{overflow-wrap:anywhere}
"""
GOOD = {"passed", "CONFIRMED", "TRUSTED"}
BAD = {"failed", "FALSE PASS", "FALSE FAIL", "NOT TRUSTED"}


def _tag(text):
    tone = "good" if text in GOOD else "bad" if text in BAD else "warn"
    return f'<span class="tag {tone}">{escape(str(text))}</span>'


def write_report(folder, cases, scores=(), run_score=None):
    """cases: list of (CaseResult, note)."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "results.json").write_text(json.dumps({
        "cases": [{**c.model_dump(), "note": note} for c, note in cases],
        "audit": [s.model_dump() for s in scores],
        "audit_run": run_score.model_dump() if run_score else None,
    }, indent=2, ensure_ascii=False), encoding="utf-8")

    html = ["<!doctype html><html lang=en><meta charset=utf-8><title>Test agent report</title>",
            f"<style>{STYLE}</style><h1>Test agent report</h1>"]
    if run_score:
        html.append(f"<h2>Audit of external results: {_tag(run_score.verdict)}"
                    f" {'' if run_score.score is None else f'{run_score.score}/100'}</h2>")
        if run_score.reasons:
            html.append("<ul>" + "".join(f"<li>{escape(r)}</li>" for r in run_score.reasons) + "</ul>")
        html.append("<table><tr><th>Test<th>Tool said<th>Agent found<th>Score<th>Verdict</tr>")
        for s in scores:
            html.append(f"<tr><td><details><summary>{escape(s.id)}</summary><pre>{escape(s.why)}</pre></details>"
                        f"<td>{escape(s.claimed)}<td>{escape(s.agent or '-')}"
                        f"<td>{'-' if s.score is None else s.score}<td>{_tag(s.verdict)}</tr>")
        html.append("</table>")
    if cases:
        passed = sum(c.status == "passed" for c, _ in cases)
        html.append(f"<h2>Agent runs: {passed} of {len(cases)} passed</h2>"
                    "<table><tr><th>Case<th>Type<th>Result<th>Time</tr>")
        for c, note in cases:
            picture = f'<img src="{escape(c.screenshot)}" alt="Final page" loading="lazy">' if c.screenshot else ""
            page = f"<details><summary>Page contents</summary><pre>{escape(c.page)}</pre></details>" if c.page else ""
            trace = f'<p>Trace: <a href="{escape(c.trace)}">{escape(c.trace)}</a></p>' if c.trace else ""
            html.append(f"<tr><td><details{'' if c.status == 'passed' else ' open'}><summary>{escape(c.title)}"
                        f"</summary><pre>{escape(chr(10).join(c.log))}</pre>{page}{trace}{picture}</details>"
                        f"<td>{escape(c.type)}<td>{_tag(c.status)}<br>{escape(note)}<td>{c.duration:g} s</tr>")
        html.append("</table>")
    path = folder / "report.html"
    path.write_text("\n".join(html), encoding="utf-8")
    return path
