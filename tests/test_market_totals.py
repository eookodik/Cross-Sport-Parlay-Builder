import io
import json
import unittest
from datetime import datetime
from unittest.mock import patch
from zipfile import ZipFile

from build_parlay import ET, GAME_ENVIRONMENTS, cbb, cbb_game, cfb, leg, nba, nfl, nhl, report, selection


class MarketTotalTest(unittest.TestCase):
    def test_cfb_loads_current_date_qualifying_totals_and_guardrails(self):
        source = (
            "kickoff,home_team,away_team,tier,current_total,buydown_total,"
            "alternate_available,edge,buydown_edge,flags\n"
            "2026-12-14T20:00:00-05:00,B,A,TOP PRIORITY,50,47,yes,2,5,BUY-DOWN\n"
            "2026-12-14T21:00:00-05:00,D,C,STRONG LEAN,55,52,no,3,6,\n"
            "2026-12-14T21:00:00-05:00,F,E,LEAN,55,52,yes,2,5,\n"
            "2026-12-14T21:00:00-05:00,H,G,TOP PRIORITY,55,52,yes,5,8,HIGH_WIND\n"
            "2026-12-15T21:00:00-05:00,J,I,TOP PRIORITY,55,52,yes,5,8,\n"
        ).encode()
        with patch("build_parlay.contents", return_value=source) as get:
            picks = cfb("2026-12-14")
        get.assert_called_once_with("CFB", "data/daily_market_log.csv", raw=True)
        self.assertEqual([(p[1], p[5], selection(p), p[8]) for p in picks], [
            ("A @ B", "TOP PRIORITY", "Over 47 (-3.0 buy)", 5),
            ("C @ D", "STRONG LEAN", "Over 55 (Main)", 3),
        ])

    def test_cfb_rejects_bad_qualifying_alt_and_schema(self):
        header = ("kickoff,home_team,away_team,tier,current_total,buydown_total,"
                  "alternate_available,edge,buydown_edge,flags\n")
        for row in ("2026-12-14T20:00:00-05:00,B,A,TOP PRIORITY,50,48,yes,2,4,BUY-DOWN\n",
                    "2026-12-14T20:00:00-05:00,B,A,TOP PRIORITY,50,47,no,2,5,BUY-DOWN\n"):
            with self.subTest(row=row), patch("build_parlay.contents", return_value=(header + row).encode()):
                with self.assertRaises(ValueError):
                    cfb("2026-12-14")
        with patch("build_parlay.contents", return_value=b"kickoff,tier\n"):
            with self.assertRaises(ValueError):
                cfb("2026-12-14")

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
            zipped.writestr("daily_slate.md", report)
            zipped.writestr("daily_market_log.csv",
                            "tip_et,away,home,fd_total,four_factors,fd_api_alt_under_line,fd_api_alt_under_price\n"
                            "2026-12-14T20:00:00-05:00,ATL,BOS,225.5,220.037,227.5,-120\n")
        artifact = {"artifacts": [{"created_at": "2026-12-14T20:00:00Z",
                                   "id": 1, "expired": False}]}
        with patch("build_parlay.contents", return_value=report.encode()), \
             patch("build_parlay.api", side_effect=[artifact, archive.getvalue()]):
            picks = nba("2026-12-14")
        self.assertEqual(selection(picks[0]), "Under 227.5 (+2.0 buy)")
        self.assertEqual(picks[0][7], -120)
        self.assertEqual(picks[0][8], 7.463)

    def test_nba_does_not_use_mismatched_artifact_projection(self):
        report = (
            "# NBA daily picks · 2026-12-14\n## PLAY and STRONG LEAN\n"
            "- **PLAY** · Hawks @ Celtics Over 207.5 · 60.0%\n"
            "## Full slate\n| 8:00 PM | Hawks @ Celtics | 210 | 215.0 |\n"
            "## Suggested daily parlays\n"
        )
        archive = io.BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr("daily_slate.md", report)
            zipped.writestr("daily_market_log.csv",
                            "tip_et,away,home,fd_total,four_factors\n"
                            "2026-12-14T20:00:00-05:00,ATL,BOS,210,216.0\n")
        artifact = {"artifacts": [{"created_at": "2026-12-14T20:00:00Z", "id": 1, "expired": False}]}
        with patch("build_parlay.contents", return_value=report.encode()), \
             patch("build_parlay.api", side_effect=[artifact, archive.getvalue()]):
            picks = nba("2026-12-14")
        self.assertIsNone(picks[0][8])

    def test_nba_uses_artifact_picks_and_conditional_unpriced_lines(self):
        slate = (
            "# NBA daily picks · 2026-12-14\n## PLAY and STRONG LEAN\n"
            "- **STRONG LEAN** · Clippers @ Hornets Over 209.5 · 58.5%\n"
            "- **STRONG LEAN** · Cavaliers @ Magic Over 214.5 · 60.5%\n"
            "- **PLAY** · Hawks @ Celtics Over 207.5 · 64.0%\n"
            "## Full slate\n"
            "| 7:00 PM | Clippers @ Hornets | 212.5 | 215.9 |\n"
            "| 7:00 PM | Cavaliers @ Magic | 217.5 | 222.1 |\n"
            "| 7:00 PM | Hawks @ Celtics | 210.5 | 215.0 |\n"
            "## Suggested daily parlays\n"
        )
        archive = io.BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr("reports/ppp/daily_slate.md", slate)
            zipped.writestr("reports/ppp/daily_market_log.csv",
                            "tip_et,away,home,fd_total,four_factors,fd_api_alt_over_line,fd_api_alt_over_price\n"
                            "2026-12-14T19:00:00-05:00,LAC,CHA,212.5,215.9,,\n"
                            "2026-12-14T19:00:00-05:00,CLE,ORL,217.5,222.1,214.5,-145\n"
                            "2026-12-14T19:00:00-05:00,ATL,BOS,210.5,215.0,207.5,-171\n")
        artifact = {"artifacts": [{"created_at": "2026-12-14T20:00:00Z", "id": 1, "expired": False}]}
        with patch("build_parlay.api", side_effect=[artifact, archive.getvalue()]):
            picks = nba("2026-12-14")
        self.assertEqual([p[1] for p in picks], ["Clippers @ Hornets", "Cavaliers @ Magic", "Hawks @ Celtics"])
        bankroll = {"total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
                    "first_goal": 1000, "stretch_goal": 1500}
        text = report(datetime(2026, 12, 14, 17, tzinfo=ET), picks, [], bankroll)
        wave = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("Clippers @ Hornets", wave)
        self.assertIn(r"-140\* (Verify FanDuel >= -170)", wave)
        self.assertIn("Cavaliers @ Magic", wave)
        self.assertIn("| -145 | 60.5% | STRONG LEAN | #1 | $15.00 |", wave)
        self.assertIn("-145", wave)
        self.assertNotIn("Hawks @ Celtics", wave)
        self.assertIn("Pass (Juice > -170)", text)
        self.assertIn("not an actual quote", text)

    def test_nba_reports_unparseable_qualifying_pick(self):
        slate = ("# NBA daily picks · 2026-12-14\n## PLAY and STRONG LEAN\n"
                 "- **STRONG LEAN** · unsupported pick format\n## Full slate\n"
                 "## Suggested daily parlays\n")
        archive = io.BytesIO()
        with ZipFile(archive, "w") as zipped:
            zipped.writestr("daily_slate.md", slate)
            zipped.writestr("daily_market_log.csv", "tip_et,away,home\n")
        artifact = {"artifacts": [{"created_at": "2026-12-14T20:00:00Z", "id": 1, "expired": False}]}
        with patch("build_parlay.api", side_effect=[artifact, archive.getvalue()]):
            with self.assertRaisesRegex(ValueError, "qualifying pick format"):
                nba("2026-12-14")

    def test_cbb_top_priority_edge_bounds_require_qualifying_over(self):
        source = (
            "date,start,team_a,team_b,side,line,main_total,decision,edge,prob,price\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Lower,A,OVER,150,153,STRONG LEAN,3.5,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Troy,B,OVER,150,153,STRONG LEAN,3.77,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Upper,C,OVER,150,153,STRONG LEAN,4,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Below,D,OVER,150,153,STRONG LEAN,3.499,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Lean,E,OVER,150,153,LEAN,3.77,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Under,F,UNDER,150,153,STRONG LEAN,3.77,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Pass,G,OVER,150,153,PASS,3.77,,\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[b"[today](2026-12-14/123/README.md)", source]):
            picks, _ = cbb("2026-12-14")
        self.assertEqual([row[5] for row in picks], ["TOP PRIORITY"] * 3 + ["STRONG LEAN", "LEAN", "STRONG LEAN"])
        bankroll = {"total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
                    "first_goal": 1000, "stretch_goal": 1500}
        text = report(datetime(2026, 12, 14, 17, tzinfo=ET), [picks[1], picks[3]], [], bankroll)
        wave = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| 08:00 PM | CBB | Troy vs B |", wave)
        self.assertIn(r"| -140\* (Verify FanDuel >= -170) | 68.0%\* | TOP PRIORITY | #1 | $30.00 |", wave)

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

    def test_nonqualifying_games_supply_market_context_without_becoming_picks(self):
        slate = {"games": [{"kickoff": "2026-12-14T20:15:00-05:00", "decision": "PASS",
                            "matchup": "PIT @ JAX", "fd_main": 37.5}]}
        with patch("build_parlay.contents", side_effect=[json.dumps(slate).encode(), b""]):
            self.assertEqual(nfl("2026-12-14"), [])
        self.assertEqual([(row[1], row[9]) for row in GAME_ENVIRONMENTS["NFL"]], [("PIT @ JAX", 37.5)])

        csv_data = (
            "date,market,away,home,start_et,line,over_tier,under_tier\n"
            "2026-12-14,fanduel_main,A,B,2026-12-14T19:00:00-05:00,6.5,PASS,PASS\n"
            "2026-12-14,hypothetical,C,D,2026-12-14T19:00:00-05:00,7.5,PASS,PASS\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[
                [{"name": "2026-12-14-1.csv", "path": "archive/slate.csv"}], csv_data]):
            self.assertEqual(nhl("2026-12-14"), [])
        self.assertEqual([(row[1], row[9]) for row in GAME_ENVIRONMENTS["NHL"]], [("A @ B", 6.5)])

    def test_nfl_buydown_fallback_and_explicit_quotes(self):
        slate = {"games": [
            {"kickoff": "2026-12-20T13:00:00-05:00", "decision": tier, "matchup": matchup,
             "fd_main": main, "buy_down_over": main - 3}
            for matchup, main, tier in (("CIN @ CAR", 55.5, "TOP PRIORITY"),
                                         ("DAL @ LA", 51.5, "TOP PRIORITY"),
                                         ("DEN @ LV", 44.5, "STRONG LEAN"),
                                         ("BAL @ PIT", 39.5, "LEAN"))
        ]}
        slate["games"].extend([
            {"kickoff": "2026-12-20T16:00:00-05:00", "decision": "TOP PRIORITY",
             "matchup": "Quoted", "fd_main": 50, "buy_down_over": 47, "buy_down_over_price": -171},
            {"kickoff": "2026-12-20T16:00:00-05:00", "decision": "TOP PRIORITY",
             "matchup": "Main", "fd_main": 50, "buy_down_over": None},
            {"kickoff": "2026-12-20T16:00:00-05:00", "decision": "PLAY",
             "matchup": "Play", "fd_main": 50, "buy_down_over": 47},
        ])
        with patch("build_parlay.contents", side_effect=[json.dumps(slate).encode(), b""]):
            picks = nfl("2026-12-20")
        bankroll = {"total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
                    "first_goal": 1000, "stretch_goal": 1500}
        text = report(datetime(2026, 12, 20, 8, tzinfo=ET), picks, [], bankroll)
        active, passed = text.split("## Passed selections", 1)
        for matchup in ("CIN @ CAR", "DAL @ LA", "DEN @ LV", "BAL @ PIT"):
            self.assertIn(matchup, active)
            self.assertNotIn(matchup, passed)
        self.assertIn(r"-140\* (Verify FanDuel >= -170)", active)
        self.assertIn("| NFL | Quoted | Over 47 (-3.0 buy) | TOP PRIORITY | — | -171 | Pass (Juice > -170) |", passed)
        self.assertIn("| NFL | Main |", passed)
        self.assertIn("| NFL | Play |", passed)
        self.assertIn("BAL @ PIT | Over 36.5 (-3.0 buy) | -140\* (Verify FanDuel >= -170) | 64.0%\* | LEAN | #4 |", active)
        self.assertIn("$0.00 (LEAN: parlay only)", active)
        slate["games"][4]["buy_down_over_price"] = -50
        with patch("build_parlay.contents", side_effect=[json.dumps(slate).encode(), b""]):
            with self.assertRaises(ValueError):
                nfl("2026-12-20")

    def test_cbb_loads_today_v16_and_filters_lean_edge(self):
        source = (
            "date,start,team_a,team_b,side,line,main_total,decision,edge,prob,price\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,A,B,OVER,150,153,TOP PRIORITY,4,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,C,D,UNDER,150,147,LEAN,2.5,,-145\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,E,F,OVER,150,153,LEAN,2.49,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,G,H,OVER,150,153,PASS,5,,\n"
            "2026-12-13,2026-12-13T20:00:00-05:00,I,J,OVER,150,153,PLAY,5,,\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[
                b"[today](2026-12-14/123/README.md)", source]) as get:
            picks, watchlist = cbb("2026-12-14")
        self.assertEqual([row[5] for row in picks], ["TOP PRIORITY", "LEAN"])
        self.assertEqual(watchlist, [])
        self.assertEqual((picks[1][3], picks[1][7], picks[1][8]), ("Under", -145, 2.5))
        get.assert_any_call("CBB", "results/2026-12-14/123/v16-shadow-predictions/v16_today.csv", raw=True)

    def test_cbb_excludes_unavailable_games_from_both_sources_and_all_tickets(self):
        readme = (
            "[today](2026-12-14/123/README.md)\n"
            "| Time (ET) | Matchup | Alt Offered | Decision | Reason |\n"
            "|---|---|---|---|---|\n"
            "| 2:30 PM | Report Away @ Report Home | no | PLAY | |\n"
            "| 9:00 PM | Reason Away @ Reason Home | yes | PLAY | NO_ALT_LINE |\n"
            "| 8:00 PM | Watch Away @ Watch Home | no | LEAN | |\n"
            "| 7:00 PM | Passed Away vs Passed Home | yes | Pass (Juice > -170) | |\n"
        ).encode()
        source = (
            "date,start,team_a,team_b,side,line,main_total,total,spread,decision,edge,prob,price,alt_offered,decision_reason\n"
            "2026-12-14,2026-12-14T14:30:00-05:00,Report Home,Report Away,OVER,150,153,154,5,PLAY,4,.9,-110,yes,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,Reason Home,Reason Away,OVER,150,153,154,5,PLAY,4,.9,-110,yes,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Watch Home,Watch Away,OVER,150,153,154.2,5,LEAN,4.2,.9,-110,yes,\n"
            "2026-12-14,2026-12-14T19:00:00-05:00,Passed Home,Passed Away,OVER,150,153,154,5,PLAY,4,.9,-110,yes,\n"
            "2026-12-14,2026-12-14T15:00:00-05:00,Csv No,C,OVER,150,153,154,5,PLAY,4,.9,-110, No ,\n"
            "2026-12-14,2026-12-14T21:30:00-05:00,Csv Reason,D,OVER,150,153,154,5,PLAY,4,.9,-110,yes,NO_ALT_LINE\n"
            "2026-12-14,2026-12-14T19:00:00-05:00,Duplicate,E,OVER,150,153,154,5,PLAY,4,.9,-110,yes,\n"
            "2026-12-14,2026-12-14T19:00:00-05:00,Duplicate,E,OVER,150,153,154,5,PASS,4,.9,-110,no,\n"
            "2026-12-14,2026-12-14T19:00:00-05:00,Available,F,OVER,150,153,154,5,PLAY,4,.7,-110,yes,\n"
            "2026-12-14,2026-12-14T22:00:00-05:00,Unknown,G,OVER,150,153,154,5,PLAY,4,.7,-110,,\n"
            "2026-12-13,2026-12-13T19:00:00-05:00,Available,F,OVER,150,153,154,5,PASS,4,.7,-110,no,\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[readme, source]):
            picks, watchlist = cbb("2026-12-14")
        self.assertEqual([row[1] for row in picks], ["Available vs F", "Unknown vs G"])
        self.assertEqual(watchlist, [])
        nba = [
            leg("NBA", "NBA Early", datetime(2026, 12, 14, 19, tzinfo=ET), "Over", 210, "PLAY", .7, -110),
            leg("NBA", "NBA Late", datetime(2026, 12, 14, 22, tzinfo=ET), "Over", 210, "PLAY", .7, -110),
        ]
        bankroll = {"total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
                    "first_goal": 1000, "stretch_goal": 1500}
        snapshot = {}
        text = report(datetime(2026, 12, 14, 13, tzinfo=ET), picks + nba, [], bankroll,
                      cbb_watchlist=watchlist, snapshot=snapshot)
        self.assertIn("Available vs F", text)
        self.assertIn("Unknown vs G", text)
        self.assertEqual(len(snapshot["parlays"]), 2)
        self.assertTrue(all(not ticket for _, ticket, _ in snapshot["parlays"]))
        for name in ("Report Home", "Reason Home", "Watch Home", "Passed Home",
                     "Csv No", "Csv Reason", "Duplicate"):
            self.assertNotIn(name, text)

    def test_cbb_fails_on_unparseable_unavailable_report_matchup(self):
        readme = (b"[today](2026-12-14/123/README.md)\n"
                  b"| Matchup | Alt Offered |\n|---|---|\n| Bad format | no |\n")
        with patch("build_parlay.contents", side_effect=[readme, b"date,team_a,team_b\n"]):
            with self.assertRaisesRegex(ValueError, "unavailable CBB matchup"):
                cbb("2026-12-14")

    def test_cbb_csv_pass_overrides_a_qualifying_priority(self):
        readme = b"[today](2026-12-14/123/README.md)"
        for decision in ("PASS", "PASS_SPREAD"):
            source = (
                "date,start,team_a,team_b,side,line,main_total,priority,decision,edge,alt_offered\n"
                f"2026-12-14,2026-12-14T19:00:00-05:00,Furman,Western Carolina,"
                f"OVER,140,143,PLAY,{decision},4,yes\n"
            ).encode()
            excluded = set()
            with self.subTest(decision=decision), patch("build_parlay.contents", side_effect=[readme, source]):
                picks, watchlist = cbb("2026-12-14", excluded_games=excluded)
                self.assertEqual((picks, watchlist), ([], []))
                self.assertIn(cbb_game("Furman", "Western Carolina"), excluded)

    def test_furman_paladins_vs_western_carolina_catamounts_alt_offered_no(self):
        bankroll = {"total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
                    "first_goal": 1000, "stretch_goal": 1500}
        names = [
            ("Furman Paladins", "Western Carolina Catamounts"),
            ("Sacramento State Hornets", "Fresno State Bulldogs"),
        ]
        for marker in ("no | PLAY |", "yes | PASS |", "yes | PLAY | NO_ALT_LINE",
                       "yes | PASS_SPREAD |"):
            for hour in (16, 22):
                with self.subTest(marker=marker, hour=hour):
                    readme = (
                        "[today](2026-12-14/123/README.md)\n"
                        "| Matchup | Alt Offered | Decision | Reason |\n|---|---|---|---|\n"
                        f"| Western Carolina @ Furman | {marker} |\n"
                        f"| Fresno State @ Sacramento State | {marker} |\n"
                    ).encode()
                    source = (
                        "date,start,team_a,team_b,side,line,main_total,decision,edge,alt_offered\n"
                        + "".join(
                            f"2026-12-14,2026-12-14T{hour}:00:00-05:00,{a},{b},OVER,150,153,PLAY,4,yes\n"
                            for a, b in names + [("Furman Paladins", "Samford Bulldogs")]
                        )
                    ).encode()
                    excluded = set()
                    with patch("build_parlay.contents", side_effect=[readme, source]):
                        picks, watchlist = cbb("2026-12-14", excluded_games=excluded)
                    self.assertEqual([row[1] for row in picks], ["Furman Paladins vs Samford Bulldogs"])
                    self.assertEqual(watchlist, [])
                    cached = [
                        leg("CBB", f"{a} vs {b}", datetime(2026, 12, 14, hour, tzinfo=ET),
                            "Over", 150, "PLAY", .7, -110)
                        for a, b in names
                    ]
                    nba_pick = leg("NBA", "Other @ Game", cached[0][2], "Over", 210, "PLAY", .7, -110)
                    previous = report(datetime(2026, 12, 14, 13, tzinfo=ET),
                                      cached + [nba_pick], [], bankroll)
                    self.assertIn("Furman Paladins vs Western Carolina Catamounts", previous)
                    for now_hour in (13, hour + 1):
                        snapshot = {}
                        text = report(datetime(2026, 12, 14, now_hour, tzinfo=ET),
                                      picks + cached + [nba_pick], [], bankroll, previous,
                                      cbb_unavailable=excluded, snapshot=snapshot)
                        for a, b in names:
                            self.assertNotIn(f"{a} vs {b}", text)
                            self.assertTrue(all(row[1] != f"{a} vs {b}"
                                                for _, ticket, _ in snapshot["parlays"] for row in ticket))
                        if now_hour == 13:
                            self.assertIn("Furman Paladins vs Samford Bulldogs", text)
                            self.assertEqual(snapshot["parlays"][0][1], [])

    def test_cbb_normalization_preserves_school_identity(self):
        self.assertEqual(cbb_game("  FURMAN   Paladins ", "Western Carolina Catamounts"),
                         cbb_game("Western Carolina", "Furman"))
        self.assertEqual(cbb_game("Sacramento State Hornets", "Fresno State Bulldogs"),
                         cbb_game("Fresno State", "Sacramento State"))
        self.assertEqual(cbb_game("North Carolina Tar Heels", "Duke Blue Devils"),
                         cbb_game("Duke", "North Carolina"))
        self.assertNotEqual(cbb_game("North Carolina State Wolfpack", "Duke Blue Devils"),
                            cbb_game("Duke", "North Carolina"))

    def test_cbb_watchlist_requires_cap_and_does_not_enter_bets(self):
        source = (
            "date,start,team_a,team_b,side,line,main_total,total,spread,decision,edge,prob,price\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Cap,A,OVER,150,153,154.01,5,LEAN,4.01,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Limit,B,OVER,150,153,155,-11.9,LEAN,5.0,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Floor,M,OVER,150,153,154.5,5,LEAN,4.5,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Promote,N,OVER,150,153,154.501,5,LEAN,4.501,,\n"
            "2026-12-14,2026-12-14T20:00:00-05:00,Boundary,C,OVER,150,153,154,5,STRONG LEAN,4,,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,Exact,L,OVER,150,153,154,5,LEAN,4,,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,Middle,D,OVER,150,153,154.301,5,LEAN,4.301,,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,Above,J,OVER,150,153,155.001,5,LEAN,5.001,,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,Spread,E,OVER,150,153,154.2,12,LEAN,4.2,,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,NegSpread,K,OVER,150,153,154.9,-12,LEAN,4.9,,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,Under,F,UNDER,150,153,145.8,5,LEAN,4.2,,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,NotBuy,G,OVER,150,152,154.2,5,LEAN,4.2,,\n"
            "2026-12-14,2026-12-14T21:00:00-05:00,Mismatch,H,OVER,150,153,154.1,5,LEAN,4.2,,\n"
            "2026-12-13,2026-12-13T21:00:00-05:00,Old,I,OVER,150,153,154.2,5,LEAN,4.2,,\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[b"[today](2026-12-14/123/README.md)", source]):
            picks, watchlist = cbb("2026-12-14")
        self.assertEqual([row[1] for row in watchlist], ["Cap vs A", "Floor vs M", "Middle vs D"])
        self.assertFalse(any(row[1] in {"Cap vs A", "Floor vs M", "Middle vs D"} for row in picks))
        self.assertEqual({row[1]: row[5] for row in picks if row[1] in {"Limit vs B", "Promote vs N"}},
                         {"Limit vs B": "STRONG LEAN", "Promote vs N": "STRONG LEAN"})
        for name in ("NegSpread vs K", "Above vs J", "NotBuy vs G", "Mismatch vs H"):
            self.assertEqual(next(row[5] for row in picks if row[1] == name), "LEAN")
        bankroll = {"total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
                    "first_goal": 1000, "stretch_goal": 1500}
        nba_pick = leg("NBA", "X @ Y", datetime(2026, 12, 14, 19, tzinfo=ET),
                       "Over", 210, "PLAY", .7, -110)
        promoted = [row for row in picks if row[1] in {"Boundary vs C", "Limit vs B"}]
        text = report(datetime(2026, 12, 14, 17, tzinfo=ET), promoted + [nba_pick], [], bankroll,
                      cbb_watchlist=watchlist)
        other_sections, section = text.split("## 3. CBB High-Edge Watchlist", 1)
        self.assertNotIn("Cap vs A", other_sections)
        self.assertNotIn("Floor vs M", other_sections)
        self.assertNotIn("Middle vs D", other_sections)
        self.assertIn("| 08:00 PM | Cap vs A | Over 150 | 154.01 | +4.01 pts | $0.00 (Watchlist Only)", section)
        self.assertIn("| 08:00 PM | Floor vs M | Over 150 | 154.50 | +4.5 pts | $0.00 (Watchlist Only)", section)
        self.assertIn("| 09:00 PM | Middle vs D | Over 150 | 154.30 | +4.301 pts | $0.00 (Watchlist Only)", section)
        wave = other_sections.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertLess(wave.index("Boundary vs C"), wave.index("Limit vs B"))
        self.assertRegex(wave, r"Limit vs B \|.*STRONG LEAN.*\$15\.00")
        ticket_text = report(datetime(2026, 12, 14, 17, tzinfo=ET),
                             [next(row for row in promoted if row[1] == "Limit vs B"), nba_pick], [], bankroll)
        ticket = ticket_text.split("## Ticket 1", 1)[1].split("## Ticket 2", 1)[0]
        self.assertIn("Requires at least three", ticket)
        self.assertNotIn("Boundary", section)
        self.assertNotIn("Exact", section)
        self.assertNotIn("Above", section)
        self.assertNotIn("Spread", section)
        self.assertNotIn("Under", section)
        self.assertNotIn("NotBuy", section)
        self.assertNotIn("Mismatch", section)

    def test_cbb_rejects_stale_pointer(self):
        with patch("build_parlay.contents", return_value=b"[old](2026-12-13/123/README.md)"):
            with self.assertRaises(ValueError):
                cbb("2026-12-14")


if __name__ == "__main__":
    unittest.main()
