import io
import json
import unittest
from datetime import datetime
from unittest.mock import patch
from zipfile import ZipFile

from build_parlay import ET, leg, nba, nfl, nhl, selection


class MarketTotalTest(unittest.TestCase):
    def test_selection_formats_signed_adjustment_main_and_missing(self):
        start = datetime(2026, 12, 14, 20, tzinfo=ET)
        for side, target, main, expected in (
            ("Under", 227.5, 225.5, "Under 227.5 (+2.0 buy)"),
            ("Over", 207.5, 210, "Over 207.5 (-2.5 buy)"),
            ("Under", 6.5, 6.5, "Under 6.5 (Main)"),
            ("Over", 210.25, 210, "Over 210.25 (+0.25 buy)"),
            ("Over", 40, None, "Over 40 (main total unavailable)"),
        ):
            with self.subTest(expected=expected):
                pick = leg("NBA", "A @ B", start, side, target, "PLAY", .6, main_total=main)
                self.assertEqual(selection(pick), expected)

    def test_nba_uses_main_total_from_same_report_as_pick(self):
        report = (
            "# NBA daily picks · 2026-12-14\n"
            "## PLAY and STRONG LEAN\n"
            "- **PLAY** · Hawks @ Celtics Under (paper) 227.5 · 60.0%\n"
            "## Full slate\n"
            "| Tip ET | Matchup | Market Total | Model Total |\n"
            "|---|---|---:|---:|\n"
            "| 8:00 PM | Hawks @ Celtics | 225.5 | 220 |\n"
            "## Suggested daily parlays\n"
        )
        archive = io.BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr("daily_market_log.csv",
                            "tip_et,away,home,fd_api_alt_under_line,fd_api_alt_under_price\n"
                            "2026-12-14T20:00:00-05:00,ATL,BOS,227.5,-120\n")
        artifact = {"artifacts": [{"created_at": "2026-12-14T20:00:00Z",
                                   "id": 1, "expired": False}]}
        with patch("build_parlay.contents", return_value=report.encode()), \
             patch("build_parlay.api", side_effect=[artifact, archive.getvalue()]):
            picks = nba("2026-12-14")
        self.assertEqual(selection(picks[0]), "Under 227.5 (+2.0 buy)")
        self.assertEqual(picks[0][7], -120)

    def test_nfl_main_and_nhl_main_are_taken_from_source(self):
        slate = {"games": [{"kickoff": "2026-12-14T20:15:00-05:00", "decision": "PLAY",
                            "matchup": "PIT @ JAX", "fd_main": 37.5,
                            "buy_down_over": 34.5}]}
        with patch("build_parlay.contents", side_effect=[json.dumps(slate).encode(), b""]):
            picks = nfl("2026-12-14")
        self.assertEqual(selection(picks[0]), "Over 34.5 (-3.0 buy)")

        csv_data = (
            "date,market,away,home,start_et,line,over_tier,under_tier,"
            "over_three_way_win_probability,under_three_way_win_probability,over_american,under_american\n"
            "2026-12-14,fanduel_main,A,B,2026-12-14T19:00:00-05:00,6.5,"
            "PASS,PLAY,0.4,0.55,110,-120\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[
                [{"name": "2026-12-14-1.csv", "path": "archive/slate.csv"}], csv_data]):
            picks = nhl("2026-12-14")
        self.assertEqual(selection(picks[0]), "Under 6.5 (Main)")


if __name__ == "__main__":
    unittest.main()
