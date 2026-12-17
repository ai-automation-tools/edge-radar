@echo off
REM ============================================================================
REM  Weekly-Review-Fix: fix stage of the weekly betting-logic review
REM
REM  Recommended run time: Mon 01:00 PT (after Weekly-Analysis, Sun 23:45, which
REM  writes reports\Maintenance\betting-audit\autofix_candidates_<date>.json).
REM  For each candidate (max 3) a headless opus session edits a throwaway worktree;
REM  only a fix whose new test fails on the old code and whose full suite passes
REM  becomes a DRAFT PR (review-fix/<date>-<n>) into mike_desktop. Never merges,
REM  never touches .env, .bat files, the executor, the Kalshi client or app/config.py.
REM
REM  Output: reports\Maintenance\betting-audit\review_autofix_<date>.md (emailed by
REM          the task's second action); log logs\review_autofix.log
REM ============================================================================

cd /d "%~dp0..\..\.."

.venv\Scripts\python.exe scripts\backtest\review_autofix.py >> logs\review_autofix.log 2>&1
