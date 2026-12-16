"""Ask Claude to explore a site and write a test suite that pytest can run.

  python main.py "Test login, including bad passwords" --url demo --name login
  python main.py "Reproduce these tests" --url https://staging.example.com --name recheck --from-results junit.xml
  python main.py --serve-demo
"""
import argparse
import re
import sys
from contextlib import nullcontext
from pathlib import Path

from playwright.sync_api import sync_playwright

from agent import llm
from agent.demo import demo_server
from agent.planner import AIPlanner, PlanningError
from agent.results import load_results

SUITES = Path(__file__).parent / "suites"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("instruction", nargs="?", help="what to test, in your own words")
    parser.add_argument("--url", default="demo", help="site under test (default: the bundled demo app)")
    parser.add_argument("--name", help="suite name: lower-case letters, digits and _")
    parser.add_argument("--max-cases", type=int, default=12)
    parser.add_argument("--from-results", help="reproduce the tests in this JUnit XML or Playwright JSON file")
    parser.add_argument("--allow-host", action="append", default=[], help="another host the agent may visit")
    parser.add_argument("--headed", action="store_true", help="show the browser")
    parser.add_argument("--force", action="store_true", help="replace an existing suite")
    parser.add_argument("--serve-demo", action="store_true", help="only serve the demo app")
    args = parser.parse_args()

    if args.serve_demo:
        with demo_server(port=8000) as url:
            input(f"Demo app: {url}\nPress Enter to stop.\n")
        return
    if not args.instruction or not args.name:
        parser.error("an instruction and --name are required")
    if not re.fullmatch(r"[a-z0-9_]+", args.name):
        parser.error("--name may only use lower-case letters, digits and _")
    if args.url != "demo" and not re.match(r"https?://", args.url):
        parser.error("--url must start with http:// or https://")
    path = SUITES / f"{args.name}.suite.json"
    if path.exists() and not args.force:
        parser.error(f"{path.name} already exists; use --force to replace it")

    references = None
    if args.from_results:
        try:
            # The reported outcome is left out on purpose, so it can't influence the agent.
            references = [{"id": t.id, "name": t.name} for t in load_results(args.from_results).tests]
        except (OSError, ValueError) as e:
            parser.error(str(e))
        args.max_cases = max(args.max_cases, len(references))

    with demo_server() if args.url == "demo" else nullcontext(args.url) as url, sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        try:
            planner = AIPlanner(llm.client(), browser, url, args.allow_host, say=lambda t: print("  " + t))
            suite = planner.plan(args.instruction, args.name, args.url, args.max_cases, references)
        except (llm.LLMError, PlanningError) as e:
            sys.exit(f"Planning failed: {e}")
        finally:
            browser.close()
    suite.save(path)
    print(f"\nSaved {len(suite.cases)} cases to suites/{path.name}. Review them, then run:\n"
          f"  pytest tests/test_suites.py -k {args.name}")


if __name__ == "__main__":
    main()
