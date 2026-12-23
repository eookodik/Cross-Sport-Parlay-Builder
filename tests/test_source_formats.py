import csv
import io
import json
import unittest
from datetime import datetime
from unittest.mock import patch
from urllib.error import HTTPError

from build_parlay import ET, cbb, cbb_game, leg, nhl, report, sync_audit
from picks_tracker import purge_unavailable
from prop_parlay import PendingPropReport, fetch, select
from report_history import parse_report


def csv_text(records):
    output = io.StringIO()
    writer = csv.DictWriter(output, fieldnames=records[0])
    writer.writeheader()
    writer.writerows(records)
    return output.getvalue()


class SourceFormatTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 21, 17, tzinfo=ET)
        self.start = datetime(2026, 12, 21, 19, tzinfo=ET)
        self.bankroll = dict(total_account=540, safe_reserve=340, challenge_balance=200,
                             first_goal=1000, stretch_goal=1500)

    def test_nhl_over_tiers_are_ingested_funded_and_on_primary(self):
        header = ("date,market,away,home,start_et,line,over_tier,under_tier,"
                  "over_three_way_win_probability,over_american\n")
        data = header + "".join(
            f"2026-12-21,fanduel_main,Team{i},Home{i},2026-12-21T19:00:00-05:00,"
            f"5.5,{tier},PASS,0.6,-138\n"
            for i, tier in enumerate(("PLAY", "STRONG LEAN", "TOP PRIORITY")))
        with patch("build_parlay.contents", side_effect=[
                [{"name": "2026-12-21-1.csv", "path": "archive/slate.csv"}], data.encode()]):
            picks = nhl("2026-12-21")
        nba = leg("NBA", "A @ B", self.start, "Over", 210, "TOP PRIORITY", .7, -110)
        plain_play = leg("NHL", "C @ D", self.start, "Over", 5.5, "PLAY", .6, -138)
        state = {}
        text = report(self.now, [*picks, nba, plain_play], [], self.bankroll, snapshot=state)
        self.assertEqual([state["allocated"][id(p)] for p in picks], [45, 45, 45])
        self.assertEqual(state["allocated"][id(plain_play)], 25)
        self.assertTrue(all(p in state["parlays"][0][1] for p in [*picks, plain_play]))
        self.assertIn("Team0 @ Home0 | Over 5.5 (Main)", text.split("## Ticket 1")[1])

    def test_cbb_paper_and_below_floor_excluded_from_all_tickets(self):
        readme = """[today](2026-12-21/123/README.md)
| Matchup | Alt Offered | Decision | Reason |
|---|---|---|---|
| Paper Away @ Paper Home | yes | LEAN (PAPER ONLY) | |
## Paper-track only
| Matchup | Buy-Down Over | Decision |
|---|---|---|
| Section Away @ Section Home | 160.5 | LEAN |
"""
        names = [("Paper Away", "Paper Home", "160.5", "False"),
                 ("Section Away", "Section Home", "160.5", "False"),
                 ("Flag Away", "Flag Home", "160.5", "True"),
                 ("Low Away", "Low Home", "146.0", "False"),
                 ("Boundary Away", "Boundary Home", "146.5", "False")]
        rows = [dict(date="2026-12-21", start="2026-12-21T19:00:00-05:00",
                     team_a=a, team_b=b, side="OVER", line=line, main_total="165",
                     decision="STRONG LEAN", edge="3", prob=".7", price="-110",
                     paper_track_only=paper) for a, b, line, paper in names]
        excluded = set()
        with patch("build_parlay.contents", side_effect=[readme.encode(), csv_text(rows).encode()]):
            picks, watchlist = cbb("2026-12-21", excluded_games=excluded)
        self.assertEqual([pick[1] for pick in picks], ["Boundary Away vs Boundary Home"])
        self.assertEqual(watchlist, [])
        self.assertTrue(all(cbb_game(a, b) in excluded for a, b, _, _ in names[:-1]))
        bypass = leg("CBB", "Low2 @ Home2", self.start, "Over", 130.5, "LEAN", .7, -110, 3)
        state = {}
        text = report(self.now, [*picks, bypass], [], self.bankroll, snapshot=state)
        self.assertNotIn(bypass, state["active"])
        self.assertTrue(all(bypass not in ticket for _, ticket, _ in state["parlays"]))
        self.assertNotIn("Low2 @ Home2", text)

    def test_incomplete_primary_shows_unfunded_preview_without_recording_ticket(self):
        nhl_pick = leg("NHL", "CBJ @ PHI", self.start, "Over", 5.5, "PLAY", .6, -138)
        cbb_pick = leg("CBB", "Iowa @ Alabama", self.start, "Over", 151.5, "STRONG LEAN", .6, -156)
        state = {}
        text = report(self.now, [nhl_pick, cbb_pick], [], self.bankroll, snapshot=state)
        ticket = text.split("## Ticket 1", 1)[1].split("\n## ", 1)[0]
        self.assertIn("Unfunded preview", ticket)
        self.assertIn("CBJ @ PHI", ticket)
        self.assertEqual(state["parlays"][0], (1, [], 0))
        _, replayed, _ = parse_report(text, self.now)
        self.assertEqual(replayed["parlays"][0], (1, [], 0))

    def test_updated_prop_tables_match_game_player_line_price_and_start(self):
        nba = dict(game_time="2026-12-21T19:30:00-05:00", player="Jrue Holiday",
                   market="rebounds", line="4.5", odds="128", projection="7.77", minutes="32",
                   probability=".8", tier="TOP PRIORITY", side="over", locked="false", edge="3.27",
                   team="POR", opponent="BKN")
        nhl_row = dict(puck_drop="2026-12-22T00:00:00Z", player="Seth Jones",
                       market="player_points_alternate", point="0.5", american_odds="-136",
                       model_projection="1.045", average_toi_minutes="24", model_probability=".65",
                       recommendation="TOP PRIORITY", side="Over", edge="1.08", team="FLA",
                       opponent="STL", sample_games="36", season_average=".972")
        header = "| Start ET | Matchup | Player | Prop | Odds | Projection | Edge | Hit Estimate | Tier |\n|---|---|---|---|---|---|---|---|---|\n"
        nba_report = ("# NBA Player Props\n_Generated Dec 21, 2026 11:36 AM ET_\n"
                      "## Top Individual NBA Player Prop Plays\n" + header +
                      "| Dec 21, 2026 · 7:30 PM ET | POR @ BKN | Jrue Holiday (POR) | Rebounds Over 4.5 | 128.0 | 7.77 | 3.27 | 100% | TOP PRIORITY |\n")
        nhl_report = ("# NHL Player Props — 2026-12-21\n"
                      "## Top Individual NHL Player Prop Plays\n" + header +
                      "| 2026-12-21 19:00 EST | STL @ FLA | Seth Jones (FLA) | 1+ Points | -136 | 1.04 | 109% | 65% | TOP PRIORITY |\n")
        self.assertEqual(len(select("NBA", nba_report, csv_text([nba]), self.now)), 1)
        self.assertEqual(len(select("NHL", nhl_report, csv_text([nhl_row]), self.now)), 1)
        for altered in (nhl_report.replace("STL @ FLA", "CAR @ FLA"),
                        nhl_report.replace("19:00 EST", "20:00 EST"),
                        nhl_report.replace("1+ Points", "2+ Points"),
                        nhl_report.replace("-136", "-137"),
                        nhl_report.replace("Jones (FLA)", "Jones (STL)")):
            self.assertEqual(select("NHL", altered, csv_text([nhl_row]), self.now), [])
        self.assertEqual(select("NBA", nba_report.replace("Over 4.5", "Over 5.5"),
                                csv_text([nba]), self.now), [])

    def test_props_skip_archived_rows_before_parsing_values(self):
        nba = dict(game_time="2026-12-21T19:30:00-05:00", player="Jrue Holiday",
                   market="rebounds", line="4.5", odds="128", projection="7.77", minutes="32",
                   probability=".8", tier="TOP PRIORITY", side="over", locked="false", edge="3.27",
                   team="POR", opponent="BKN")
        archived = dict(nba, game_time="2026-12-20T19:30:00-05:00", line="not a number")
        source = ("# NBA Player Props\n_Generated Dec 21, 2026 11:36 AM ET_\n"
                  "## Top Individual NBA Player Prop Plays\n"
                  "| Tip-Off ET | Matchup | Player | Prop | Odds | Tier |\n"
                  "|---|---|---|---|---|---|\n"
                  "| Dec 21, 2026 · 7:30 PM ET | POR @ BKN | Jrue Holiday (POR) | Rebounds Over 4.5 | 128 | TOP PRIORITY |\n")
        self.assertEqual([pick["player"] for pick in select("NBA", source, csv_text([archived, nba]), self.now)],
                         ["Jrue Holiday"])

    def test_stale_prop_reports_are_pending_even_if_today_appears_elsewhere(self):
        sources = {
            "NBA": "# NBA Player Props\n_Generated Dec 20, 2026 11:36 AM ET_\n2026-12-21 Dec 21, 2026",
            "NHL": "# NHL Player Props — 2026-12-26\n",
            "NFL": "# NFL Player Props\n\nUpdated: 2026-12-20 06:28 PM EST\n",
        }
        for sport, source in sources.items():
            with self.subTest(sport=sport), self.assertRaisesRegex(
                    PendingPropReport, f"waiting for {sport} player prop report for 2026-12-21"):
                select(sport, source, "", self.now)

    def test_pending_props_audit_distinguishes_stale_report_from_read_failure(self):
        reason = "waiting for NHL player prop report for 2026-12-21 (source date 2026-12-26)"
        audit = sync_audit([], ["NHL props", "NBA props"],
                           {"NHL props": [("results/README.md", self.now), (reason, self.now)]}, [])
        self.assertIn(f"NHL props ({reason};", audit)
        self.assertIn("NBA props (WARNING: source read or parse failed;", audit)

    def test_prop_missing_file_reports_source_path_and_status(self):
        error = HTTPError("https://api.github.com/", 404, "Not Found", {}, None)
        with patch.dict("os.environ", {"GH_PAT": "test-token"}), \
             patch("prop_parlay.urlopen", side_effect=error):
            with self.assertRaisesRegex(ValueError, "GitHub API contents/data/daily_props_log.csv returned HTTP 404"):
                fetch("NBA", "data/daily_props_log.csv")

    def test_low_cbb_cached_straights_and_tickets_are_purged_when_source_unavailable(self):
        low = dict(date="2026-12-21", start_et=self.start.isoformat(), sport="CBB",
                   matchup="Low @ Home", line="130.5", kind="straight", result="")
        ticket = dict(date="2026-12-21", start_et=self.start.isoformat(), kind="parlay", result="",
                      legs=json.dumps([dict(sport="CBB", matchup="Low @ Home", line="130.5")]))
        valid = dict(low, matchup="Valid @ Home", line="146.5")
        started = dict(low, start_et=self.now.isoformat())
        self.assertEqual(purge_unavailable([low, ticket, valid, started], self.now, []),
                         [valid, started])


if __name__ == "__main__":
    unittest.main()
