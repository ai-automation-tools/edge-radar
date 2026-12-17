"""Weekly-Review-Fix (2026-12-17): the deterministic gates around the fix session."""

import json
import os
import time
from datetime import datetime

import betting_audit as ba
import review_autofix as ra


def test_allowlist_keeps_the_order_path_and_config_out():
    ok = ["scripts/kalshi/edge_detector.py", "scripts/shared/ticker_display.py", "tests/test_x.py"]
    no = [
        "scripts/kalshi/kalshi_executor.py",
        "scripts/kalshi/kalshi_client.py",
        "app/config.py",
        ".env",
        ".env.example",
        "scripts/schedulers/maintenance/shadow_book.bat",
        "scripts/backtest/review_autofix.py",  # it must not loosen its own gates
    ]
    assert all(ra.ALLOWED.match(p) for p in ok)
    assert not any(ra.ALLOWED.match(p) for p in no)


def test_classify_needs_a_source_change_and_a_test():
    src, test = ("M", "scripts/kalshi/edge_detector.py"), ("M", "tests/test_edge_detection.py")
    assert ra.classify([src, test])[0] is None
    assert "no regression test" in ra.classify([src])[0]
    assert "tests only" in ra.classify([test])[0]
    assert "new source file" in ra.classify([("??", "scripts/shared/odds_api.py"), test])[0]
    assert "disallowed" in ra.classify([("D", "tests/test_edge_detection.py"), src])[0]
    assert "disallowed" in ra.classify([("M", "app/config.py"), test])[0]


def test_only_a_failing_or_uncollectable_test_pins_the_defect():
    assert ra.pins_the_defect(1) and ra.pins_the_defect(2)
    assert not ra.pins_the_defect(0)  # passes on the old code: proves nothing
    assert not ra.pins_the_defect(5)  # no tests collected


def test_review_candidates_block_is_parsed_or_reported_missing():
    good = (
        "# R\n\n## Issues\n\n| x |\n\n## Autofix candidates\n\n```json\n"
        '[{"finding": "#3 weather cache", "files": ["scripts/kalshi/edge_detector.py"]}]\n```\n'
    )
    assert ba.autofix_candidates(good)[0]["finding"] == "#3 weather cache"
    assert ba.autofix_candidates("## Autofix candidates\n\n```json\n[]\n```\n") == []
    assert ba.autofix_candidates("# R\n\n## Summary\n") is None
    assert ba.autofix_candidates("## Autofix candidates\n\n```json\n[{oops\n```\n") is None


def _stage(monkeypatch, tmp_path, cands, open_prs=()):
    monkeypatch.setattr(ra, "REPORT_DIR", tmp_path)
    monkeypatch.setattr(ra, "open_fix_prs", lambda: list(open_prs))
    attempted = []
    monkeypatch.setattr(ra, "fix_one", lambda c, r, s, n: (attempted.append(c) or (True, "ok\n")))
    if cands is not None:
        f = tmp_path / "autofix_candidates_2026-12-20.json"
        f.write_text(json.dumps({"review": "", "candidates": cands}), encoding="utf-8")
    return attempted


def test_stage_attempts_at_most_max_fixes(monkeypatch, tmp_path):
    attempted = _stage(monkeypatch, tmp_path, [{"finding": f"#{i}"} for i in range(5)])
    out = ra.run(datetime.now())
    assert len(attempted) == ra.MAX_FIXES and "**Status: OK**" in out


def test_stage_skips_when_the_pr_backlog_is_full(monkeypatch, tmp_path):
    prs = [{"title": "t", "url": "u", "headRefName": "review-fix/x"}] * ra.MAX_FIXES
    attempted = _stage(monkeypatch, tmp_path, [{"finding": "#1"}], prs)
    assert "Skipped" in ra.run(datetime.now()) and attempted == []


def test_stage_ignores_a_stale_candidates_file(monkeypatch, tmp_path):
    attempted = _stage(monkeypatch, tmp_path, [{"finding": "#1"}])
    old = time.time() - 5 * 86400
    os.utime(tmp_path / "autofix_candidates_2026-12-20.json", (old, old))
    assert "stale" in ra.run(datetime.now()) and attempted == []
