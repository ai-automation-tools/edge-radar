#!/usr/bin/env python3
"""Fix stage of the weekly betting-logic review: one DRAFT PR per candidate.

`Weekly-Review-Fix` (Mon 01:00) reads the candidates the Sunday review listed
(`betting_audit.py --analyze deep` writes
reports/Maintenance/betting-audit/autofix_candidates_<date>.json). For each, at most
MAX_FIXES, a headless session edits a throwaway git worktree. Everything after
that is deterministic and decides whether a PR exists:

  1. no diff                                      -> no PR ("no change proposed")
  2. a path outside ALLOWED, a delete, a new source file -> rejected
  3. no source change, or no test change          -> rejected
  4. the changed tests PASS on the old source     -> rejected (they don't pin the defect)
  5. fewer tests collected, or the suite fails    -> one retry with the failure, then rejected
  6. otherwise: commit, push `review-fix/<date>-<n>`, open a DRAFT PR into mike_desktop

Never merges, never touches the main checkout, `.env`, `.bat` files, the executor,
the Kalshi client or app/config.py. Containment is drift_autofix's (ER-04), whose
helpers this reuses: the session reads only inside its worktree, and the tests run
with no `.env`, no credentials and DRY_RUN=true. With MAX_FIXES review-fix PRs
already open, the stage skips: a backlog is a signal to review, not to add more.

    python scripts/backtest/review_autofix.py            # newest candidates file
    python scripts/backtest/review_autofix.py --dry-list # show what it would attempt

Exit: 0 when the stage ran (the outcome is in its report), 1 if it crashed.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path

if (_SHARED := str(Path(__file__).resolve().parents[1] / "shared")) not in sys.path:
    sys.path.insert(0, _SHARED)
import paths  # noqa: F401,E402 -- configures sys.path

import drift_autofix as da  # noqa: E402 -- worktree, env, git and pytest helpers
from agent_cli import run_agent  # noqa: E402

ROOT = paths.PROJECT_ROOT
REPORT_DIR = ROOT / "reports" / "Maintenance" / "betting-audit"
BRANCH_PREFIX = "review-fix/"
MAX_FIXES = 3
MAX_AGE = timedelta(days=3)  # a Sunday review, picked up Monday; older is stale
INPUT_DIR = "data/review_input"  # gitignored; what the fix session may read

# What a review fix may touch: pricing/matching code, the drift probe, the audit
# and shadow book, and tests. Not the executor, the Kalshi client or app/config.py
# (they place orders or hold every limit), not .env, not .bat files (job flags).
ALLOWED_PATHS = (
    "scripts/kalshi/edge_detector.py",
    "scripts/kalshi/futures_edge.py",
    "scripts/kalshi/integration_drift.py",
    "scripts/shared/ticker_display.py",
    "scripts/shared/odds_api.py",
    "scripts/shared/market_client.py",
    "scripts/shared/sports_weather.py",
    "scripts/backtest/betting_audit.py",
    "scripts/backtest/shadow_book.py",
)
ALLOWED = re.compile(r"^(" + "|".join(map(re.escape, ALLOWED_PATHS)) + r"|tests/[\w/]+\.py)$")

FIX_PROMPT = """You are fixing ONE finding from Edge-Radar's weekly betting-logic review,
unattended, in a throwaway git worktree (the current directory). Read AGENTS.md first;
its rules bind you.

The finding: {inp}/candidate.json. The review it came from: {inp}/review.md.
You can read only files inside this worktree.
{retry}
Make the SMALLEST change that fixes this one finding, and add a regression test under
tests/ that FAILS on the current code and passes with your fix. That is checked
automatically: your changed tests are run against the old source, and a test that
passes there rejects the whole fix. You may edit only these files, plus tests:
{allowed}
Any other path, a deleted file, a new source file, or a weakened or deleted existing
test also rejects it. Never change an edge floor, stdev, Kelly fraction or other tuned
parameter: those are operator or evidence decisions, not code fixes. Match the
surrounding code style and comment density.

If the finding is wrong, already fixed, or you are not confident, change NOTHING and
say why: no change is a valid outcome and opens no PR. The full test suite runs after
you finish; you do not need to run it. End with a 3-6 line summary of what you changed
and why.
"""


def open_fix_prs() -> list[dict]:
    """Open review-fix PRs as {title, url}; [] if gh is unavailable."""
    out = subprocess.run(
        ["gh", "pr", "list", "--state", "open", "--json", "title,url,headRefName"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    try:
        prs = json.loads(out.stdout or "[]")
    except ValueError:
        return []
    return [p for p in prs if p.get("headRefName", "").startswith(BRANCH_PREFIX)]


def latest_candidates(now: datetime) -> tuple[Path | None, dict]:
    files = sorted(REPORT_DIR.glob("autofix_candidates_*.json"))
    if not files:
        return None, {}
    f = files[-1]
    if now - datetime.fromtimestamp(f.stat().st_mtime) > MAX_AGE:
        return f, {}
    try:
        return f, json.loads(f.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return f, {}


def classify(changes: list[tuple[str, str]]) -> tuple[str | None, list[str], list[str]]:
    """(rejection or None, changed source files, changed test files)."""
    bad = [p for s, p in changes if s == "D" or not ALLOWED.match(p)]
    if bad:
        return f"touched disallowed paths or deleted files: {', '.join(bad)}", [], []
    src = [p for _, p in changes if not p.startswith("tests/")]
    tests = [p for _, p in changes if p.startswith("tests/")]
    if any(s == "??" for s, p in changes if p in src):
        return "added a new source file", src, tests
    if not src:
        return "no source change (tests only)", src, tests
    if not tests:
        return "no regression test added", src, tests
    return None, src, tests


def pins_the_defect(returncode: int) -> bool:
    """pytest on the OLD source: 1 = tests failed, 2 = collection error (e.g. the
    test imports the fix's new name). Both mean the test depends on the fix. 0 is
    a pass and 5 is "no tests collected": neither pins anything."""
    return returncode in (1, 2)


def _pytest(tree: Path, *args: str):
    # Own basetemp under the gitignored data/: a locked %TEMP%\pytest-of-<user> makes
    # pytest exit 1 after every test passed, which would fail a gate for no reason.
    tmp = str(tree / "data" / "pytest_tmp")
    return da._tree_run(tree, "pytest", *args, "-q", "-p", "no:cacheprovider", "--basetemp", tmp)


def _fails_on_old_source(tree: Path, src: list[str], tests: list[str]) -> bool:
    saved = {p: (tree / p).read_bytes() for p in src}
    da._git("checkout", "--", *src, cwd=tree)
    try:
        res = _pytest(tree, *tests)
    finally:
        for p, b in saved.items():
            (tree / p).write_bytes(b)
    return pins_the_defect(res.returncode)


def _verify(tree: Path, baseline_tests: int) -> tuple[str | None, str]:
    """(rejection reason or None, pytest tail)."""
    reason, src, tests = classify(da._changed(tree))
    if reason:
        return reason, ""
    if not _fails_on_old_source(tree, src, tests):
        return "the new test passes on the old code, so it does not pin the defect", ""
    if da._collected(tree) < baseline_tests:
        return "fewer tests collected than before the fix", ""
    res = _pytest(tree, "tests", "-x")
    tail = "\n".join(res.stdout.strip().splitlines()[-25:])
    if res.returncode != 0:
        return "test suite failed", tail
    return None, tail


def _claude_fix(tree: Path, retry: str) -> str:
    prompt = FIX_PROMPT.format(
        inp=INPUT_DIR, retry=retry, allowed="\n".join(f"  {p}" for p in ALLOWED_PATHS)
    )
    try:
        proc = run_agent(
            prompt, cwd=tree, timeout=1500, model="opus", allow_tools=da.FIX_TOOLS, max_turns=60
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as e:
        return f"(fix session did not complete: {type(e).__name__})"
    return (proc.stdout or proc.stderr or "").strip()


def _commit_and_pr(tree: Path, branch: str, finding: str, tail: str) -> str:
    """ER-04: the public PR carries the finding's title, the diff stat, the test tail
    and the diagram check, never the session's own words (those go to the email)."""
    da._git("add", "-A", cwd=tree)
    stat = da._git("diff", "--cached", "--stat", cwd=tree, check=False)
    diagram = da._tree_run(tree, "scripts/diagrams/build_betting_diagram.py", "--check")
    diagram_line = (diagram.stdout.strip().splitlines() or ["(no output)"])[-1]
    msg = (
        f"fix(review): {finding[:60]}\n\n{stat}\n\n"
        "Opened by Weekly-Review-Fix (review_autofix.py). Review before merging.\n\n"
        "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
    )
    for _ in range(2):  # black may reformat on the first attempt; re-stage once
        res = subprocess.run(
            ["git", "commit", "-q", "-F", "-"],
            input=msg,
            cwd=tree,
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode == 0:
            break
        da._git("add", "-A", cwd=tree)
    else:
        raise RuntimeError(f"commit failed (pre-commit): {(res.stdout + res.stderr)[-400:]}")
    da._git("push", "-q", "origin", f"HEAD:refs/heads/{branch}", cwd=tree)
    body = (
        "**Draft opened automatically by `Weekly-Review-Fix`.** Never auto-merged: review the "
        "diff, then merge into `mike_desktop` as usual.\n\n"
        f"## Finding\n\n{finding}\n\nFrom this week's betting-logic review "
        "(`docs/my-documents/repo-reviews/`, local).\n\n"
        f"## Changed\n\n```\n{stat}\n```\n\n"
        "## Verification\n\n"
        "- Paths limited to pricing/matching code, the drift probe, audit, shadow book and "
        "tests (enforced)\n"
        "- The changed tests fail on the old source and pass with the fix (enforced)\n"
        f"- Betting diagram: `{diagram_line}`\n"
        f"- Full suite in the worktree:\n\n```\n{tail[-1200:]}\n```\n\n"
        "The fix session's own summary is in the owner's Review Fix email.\n\n"
        "🤖 Generated with [Claude Code](https://claude.com/claude-code)"
    )
    out = subprocess.run(
        [
            "gh",
            "pr",
            "create",
            "--draft",
            "--base",
            da.BASE_BRANCH,
            "--head",
            branch,
            "--title",
            f"Review fix: {finding[:70]}",
            "--body",
            body,
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=False,
    )
    if out.returncode != 0:
        raise RuntimeError(f"gh pr create: {out.stderr.strip()[-300:]}")
    return out.stdout.strip().splitlines()[-1]


def fix_one(cand: dict, review: Path | None, stamp: str, n: int) -> tuple[bool, str]:
    """(PR opened?, markdown section)."""
    finding = str(cand.get("finding") or f"candidate {n}").replace("\n", " ")
    head = f"### {n}. {finding}\n\n"
    branch = f"{BRANCH_PREFIX}{stamp}-{n}"
    tree = Path(tempfile.gettempdir()) / f"edge-radar-review-fix-{stamp}-{n}"
    da._git("fetch", "-q", "origin", da.BASE_BRANCH)
    if tree.exists():
        da._git("worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(tree, ignore_errors=True)
    da._git("worktree", "add", "-q", "--detach", str(tree), f"origin/{da.BASE_BRANCH}")
    try:
        inputs = tree / INPUT_DIR  # the session can't read outside the worktree
        inputs.mkdir(parents=True, exist_ok=True)
        (inputs / "candidate.json").write_text(json.dumps(cand, indent=1), encoding="utf-8")
        if review and review.exists():
            shutil.copy2(review, inputs / "review.md")
        baseline = da._collected(tree)
        retry, summary = "", ""
        for attempt_no in (1, 2):
            summary = _claude_fix(tree, retry)
            if not da._changed(tree):
                return False, head + "No code change proposed, so no PR.\n\n" + da._quote(summary)
            reason, tail = _verify(tree, baseline)
            if reason is None:
                url = _commit_and_pr(tree, branch, finding, tail)
                return True, head + f"**Draft PR opened:** {url}\n\n" + da._quote(summary)
            if attempt_no == 1 and reason == "test suite failed":
                retry = (
                    f"\nYOUR PREVIOUS ATTEMPT FAILED THE TEST SUITE:\n```\n{tail}\n```\nFix it.\n"
                )
                continue
            patch = REPORT_DIR / f"review_autofix_{stamp}_{n}.rejected.patch"
            patch.write_text(da._git("diff", cwd=tree, check=False), encoding="utf-8")
            return False, (
                head + f"Fix attempted but **rejected, no PR**: {reason}. "
                f"Diff kept at `{patch.name}`.\n\n" + da._quote(summary)
            )
    except Exception as e:  # noqa: BLE001 -- the report must still go out
        return False, head + f"Stage error, no PR: {type(e).__name__}: {e}\n"
    finally:
        da._git("worktree", "remove", "--force", str(tree), check=False)
        shutil.rmtree(tree, ignore_errors=True)
    return False, head + "No PR.\n"


def run(now: datetime, dry_list: bool = False) -> str:
    stamp = now.strftime("%Y-%m-%d")
    src, data = latest_candidates(now)
    cands = [c for c in (data.get("candidates") or []) if isinstance(c, dict)][:MAX_FIXES]
    review = Path(data["review"]) if data.get("review") else None
    lines = [f"# Review Fix -- {stamp}", ""]
    if dry_list:
        return "\n".join(lines + ([f"- {c.get('finding')}" for c in cands] or ["- none"])) + "\n"

    opened, sections, status = 0, [], "OK"
    open_prs = open_fix_prs()
    if src is None or not data:
        why = "no candidates file" if src is None else f"`{src.name}` is stale or unreadable"
        sections.append(f"Nothing to do: {why}.\n")
        status = "WARN" if src is not None else "OK"
    elif len(open_prs) >= MAX_FIXES:
        sections.append(
            f"Skipped: {len(open_prs)} review-fix PRs are still open; review those first:\n\n"
            + "\n".join(f"- {p['url']} {p['title']}" for p in open_prs)
            + "\n"
        )
    elif not cands:
        sections.append(f"The review listed no autofix candidates (`{src.name}`).\n")
    else:
        for n, cand in enumerate(cands, 1):
            ok, section = fix_one(cand, review, stamp, n)
            opened += ok
            sections.append(section)
        if opened < len(cands):
            status = "WARN"
    lines += [
        f"**Status: {status}** · {opened} draft PR(s) from {len(cands)} candidate(s)",
        "",
        "Fixes for this week's betting-logic review findings, proposed as draft PRs. Nothing",
        "merges itself; operator decisions (`.env`, tuned parameters) are never attempted.",
        "",
        "## Results",
        "",
        *sections,
    ]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-list", action="store_true", help="list candidates, change nothing")
    a = ap.parse_args(argv)
    now = datetime.now()
    report = run(now, a.dry_list)
    if not a.dry_list:
        REPORT_DIR.mkdir(parents=True, exist_ok=True)
        (REPORT_DIR / f"review_autofix_{now:%Y-%m-%d}.md").write_text(report, encoding="utf-8")
    sys.stdout.reconfigure(encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
