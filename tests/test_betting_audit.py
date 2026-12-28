"""Weekly betting audit (2026-10-27): the review battery's detectors."""

from datetime import datetime, timedelta, timezone

import betting_audit as ba

NOW = datetime(2026, 10, 27, tzinfo=timezone.utc)


def _settled(ticker, side, won, fv, px, days_ago=5):
    return {
        "ticker": ticker,
        "side": side,
        "won": won,
        "fair_value": fv,
        "market_price_at_entry": px,
        "contracts": 2,
        "cost": 2 * px,
        "net_pnl": (2 - 2 * px) if won else -2 * px,
        "settled_at": (NOW - timedelta(days=days_ago)).isoformat(),
    }


def test_model_over_claim_shows_as_negative_model_z():
    # 10 big-cover YES bets: model says 30%, market 15%, none win.
    rows = [_settled("KXNHLSPREAD-26OCT24ANAPHI-ANA3", "yes", False, 0.30, 0.15) for _ in range(10)]
    (r,) = ba.calibration_by_series(rows, NOW - timedelta(days=60))
    assert (r["n"], r["wins"]) == (10, 0)
    assert r["z_model"] < -1.5 < r["z_market"]


def test_calibration_window_and_zero_fill_rows_are_excluded():
    rows = [
        _settled("KXNFLSPREAD-26OCT25X-SEA8", "yes", True, 0.4, 0.3, days_ago=90),
        dict(_settled("KXNFLSPREAD-26OCT25X-SEA8", "yes", True, 0.4, 0.3), contracts=0),
    ]
    assert ba.calibration_by_series(rows, NOW - timedelta(days=60)) == []


def test_candidate_skew_reads_totals_as_over_under():
    obs = (NOW - timedelta(days=1)).isoformat()
    shadow = [
        {
            "ticker": "KXMLSTOTAL-26OCT28HOUMIN-6",
            "category": "total",
            "side": "no",
            "edge": 0.06,
            "observed_at": obs,
        }
        for _ in range(9)
    ] + [
        {
            "ticker": "KXMLSTOTAL-26OCT28HOUMIN-2",
            "category": "total",
            "side": "yes",
            "edge": 0.05,
            "observed_at": obs,
        },
        {
            "ticker": "KXMLSTOTAL-26OCT28HOUMIN-3",
            "category": "total",
            "side": "yes",
            "edge": 0.01,
            "observed_at": obs,
        },  # below min edge: not a candidate
    ]
    (r,) = ba.candidate_skew(shadow, NOW - timedelta(days=14))
    assert (r["n"], r["top"], round(r["share"], 2)) == (10, "under", 0.9)


def test_rest_data_on_a_non_rest_sport_is_a_leak():
    obs = (NOW - timedelta(days=1)).isoformat()
    shadow = [
        {
            "ticker": "KXMLSTOTAL-26OCT24HOUMIN-4",
            "details": {"rest": {"is_b2b": True}},
            "observed_at": obs,
        },
        {
            "ticker": "KXNBATOTAL-26OCT28GSWMIN-230",
            "details": {"rest": {"is_b2b": True}},
            "observed_at": obs,
        },
    ]
    leaks = ba.context_leaks(shadow, NOW - timedelta(days=14))
    assert leaks["shadow"] == ["KXMLSTOTAL-26OCT24HOUMIN-4"]


def test_order_health_flags_post_kickoff_and_feeless_settled_rows():
    ts = (NOW - timedelta(days=1)).isoformat()
    trades = [
        {
            "ticker": "A",
            "timestamp": ts,
            "event_start_time": (NOW - timedelta(days=2)).isoformat(),
            "filled_contracts": 1,
            "taker_fees": "0.01",
        },
        {
            "ticker": "B",
            "timestamp": ts,
            "event_start_time": NOW.isoformat(),
            "filled_contracts": 1,
            "taker_fees": "0",
            "closed_at": NOW.isoformat(),
        },
        {
            "ticker": "C",
            "timestamp": ts,
            "event_start_time": NOW.isoformat(),
            "filled_contracts": 1,
            "taker_fees": "0",
        },  # unsettled: fee not stamped yet
        {"ticker": "D", "timestamp": ts, "dry_run": True},
    ]
    h = ba.order_health(trades, NOW - timedelta(days=14))
    assert h["orders"] == 3
    assert h["post_kickoff"] == ["A"]
    assert h["zero_fee_filled"] == ["B"]


def test_drift_age_comes_from_the_probe_filename():
    now = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)
    assert ba.drift_age_days({"_file": "drift_2026-12-21.json"}, now) == 6
    assert ba.drift_age_days({"_file": "drift_latest.json"}, now) is None
    assert ba.drift_age_days({"_file": "drift_2026-13-45.json"}, now) is None
    assert ba.drift_age_days({}, now) is None


def test_stale_drift_probe_is_flagged_not_reported_as_current(monkeypatch):
    # The probe crashed 12-22 to 12-25; the 12-27 audit still read 12-21 as current.
    now = datetime(2026, 12, 27, 12, tzinfo=timezone.utc)
    for name in ("load_settlement_log", "load_trade_log", "load_shadow"):
        monkeypatch.setattr(ba, name, lambda: [])
    monkeypatch.setattr(ba, "_floors", lambda: {})
    monkeypatch.setattr(ba, "unfitted_stdevs", lambda: [])
    monkeypatch.setattr(ba, "log_noise", lambda: [])
    monkeypatch.setattr(ba, "context_leaks", lambda *a: {"shadow": [], "log": {}})
    monkeypatch.setattr(
        ba, "book_coverage", lambda: {"seen": {}, "weighted_missing": [], "unweighted": []}
    )

    def audit(file):
        monkeypatch.setattr(ba, "latest_drift", lambda: {"status": "OK", "_file": file})
        return ba.build(now)

    status, report, payload = audit("drift_2026-12-21.json")
    assert status == ba.WARN
    assert any("drift_2026-12-21" in f and "6 days old" in f for f in payload["flags"])
    assert "`drift_2026-12-21.json` (6d old)" in report

    status, report, payload = audit("drift_2026-12-27.json")
    assert (status, payload["flags"]) == (ba.OK, [])
    assert "`drift_2026-12-27.json` (0d old)" in report


def test_taker_fee_rounds_up_per_order():
    assert ba.taker_fee(10, 0.50) == 0.18  # 0.175 -> 18c
    assert ba.taker_fee(100, 0.50) == 1.75  # exact: no float creep to 1.76
    assert ba.taker_fee(1, 0.01) == 0.01


def test_money_by_category_sums_stake_pnl_and_fees():
    rows = [
        dict(
            _settled("KXNHLTOTAL-X-5", "yes", True, 0.5, 0.5),
            category="total",
            fees="0.02",
        ),
        dict(
            _settled("KXNHLTOTAL-X-6", "no", False, 0.5, 0.5),
            category="total",
            fees="0.02",
        ),
        dict(
            _settled("KXNHLGAME-X-ANA", "yes", True, 0.5, 0.5, days_ago=90),
            category="game",
        ),
    ]
    (r,) = ba.money_by_category(rows, NOW - timedelta(days=60))
    assert (r["category"], r["n"], r["stake"], r["pnl"]) == ("total", 2, 2.0, 0.0)
    assert (round(r["fees"], 2), round(r["taker_fees"], 2)) == (0.04, 0.08)


REVIEW = (
    "# Edge-Radar Betting-Logic Review -- 2026-12-20\n\nScope.\n\n"
    "## Summary\n\n- 2 High: NHL totals | over-claim\n- other\n\n"
    "## Issues (severity-ranked)\n\n| # | Sev |\n\n## What is *not* broken\n\n- fees\n"
)
INDEX = (
    "# Repo Reviews\n\n## Reports\n\n| Date | Report | Scope | Headline |\n"
    "|------|--------|-------|----------|\n| 2026-11-17 | [Betting-logic review](x.md) | a | b |\n"
)


def test_weekly_review_lands_first_in_the_index_once_per_day():
    once = ba.index_with_row(INDEX, "2026-12-20", ba.review_headline(REVIEW))
    twice = ba.index_with_row(once, "2026-12-20", "rerun")
    rows = [ln for ln in twice.splitlines() if ln.startswith("| 2026-")]
    assert rows[0].startswith("| 2026-12-20 | [Betting-logic review](2026-12-20-betting")
    assert rows[0].endswith("| rerun |") and len(rows) == 2
    assert "NHL totals / over-claim" in once  # a pipe would break the table


def test_review_digest_keeps_summary_and_issues_under_one_email_heading():
    d = ba.review_digest(REVIEW, ba.REVIEW_DIR / "2026-12-20-betting-logic-review.md")
    assert d.startswith(ba.REVIEW_HEADING + "\n")
    assert "### Summary" in d and "### Issues" in d and "not* broken" not in d
    assert [ln for ln in d.splitlines() if ln.startswith("## ")] == [ba.REVIEW_HEADING]
