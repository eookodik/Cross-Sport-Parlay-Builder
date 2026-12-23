import unittest
import csv
import io
from datetime import datetime
from unittest.mock import patch
from urllib.error import HTTPError

from build_parlay import ET, contents, leg, report, soccer
from prop_parlay import recommend, select


SOCCER = """# Soccer Sharp Overs Slate — 2026-12-20 06:45 AM ET
## Qualifying Half-Goal Plays
| Rank | Time (ET) | League | Matchup | Market O2.5 | Market O3.5 | Proj xG | Clearance Call | Edge | Decision |
|---|---|---|---|---|---|---|---|---|---|
| 1 | Sun 11:30 AM ET | EPL | A @ B | FanDuel -225 | FanDuel +114 | 3.21 | CLEARS 2.5 (STRONG LEAN) | -2.0% | STRONG LEAN |
| 2 | Mon 03:00 PM ET | EPL | C @ D | FanDuel -196 | FanDuel +130 | 3.1 | CLEARS 2.5 (STRONG LEAN) | -1.7% | STRONG LEAN |
## Parlays
### Pure Over 2.5 Slate Parlay — Total Legs: **3**
| Leg # | Time (ET) | League | Matchup | Pick | Market Price | Proj xG |
|---|---|---|---|---|---|---|
| 1 | Sun 11:30 AM ET | EPL | A @ B | Over 2.5 | FanDuel -225 | 3.21 |
| 2 | Sun 02:45 PM ET | EPL | E @ F | Over 2.5 | FanDuel -360 | 3.21 |
| 3 | Mon 03:00 PM ET | EPL | C @ D | Over 2.5 | FanDuel -185 | 3.21 |
"""


class NewSlateTests(unittest.TestCase):
    def setUp(self):
        self.bankroll = dict(total_account=540, safe_reserve=340, challenge_balance=200,
                             first_goal=1000, stretch_goal=1500)

    def test_soccer_ingests_today_and_full_ranked_ticket(self):
        with patch("build_parlay.contents", return_value=SOCCER.encode()):
            plays, ticket = soccer("2026-12-20")
        self.assertEqual([row[1] for row in plays], ["A @ B"])
        self.assertEqual(len(ticket), 3)
        self.assertEqual(ticket[-1][2].date().isoformat(), "2026-12-21")
        with patch("build_parlay.contents", return_value=SOCCER.replace("-360", "-361").encode()):
            with self.assertRaises(ValueError):
                soccer("2026-12-20")

    def test_soccer_fetch_uses_authenticated_github_raw_api(self):
        with patch.dict("os.environ", {"GH_PAT": "test-token"}), \
             patch("build_parlay.urlopen", return_value=io.BytesIO(SOCCER.encode())) as fetch:
            plays, ticket = soccer("2026-12-20")
        request = fetch.call_args.args[0]
        self.assertEqual(request.full_url,
                         "https://api.github.com/repos/eookodik/Soccer-Scoring-Model/contents/results/README.md?ref=main")
        self.assertEqual(request.get_header("Accept"), "application/vnd.github.raw+json")
        self.assertEqual(request.unredirected_hdrs["Authorization"], "token test-token")
        self.assertNotIn("Authorization", request.headers)
        self.assertEqual((len(plays), len(ticket)), (1, 3))

    def test_soccer_fetch_reports_http_status_without_recording_read(self):
        reads = {}
        error = HTTPError("https://api.github.com/", 404, "Not Found", {}, None)
        with patch.dict("os.environ", {"GH_PAT": "test-token"}), \
             patch("build_parlay.SOURCE_READS", reads), \
             patch("build_parlay.urlopen", side_effect=error):
            with self.assertRaisesRegex(ValueError, "GitHub API contents/results/README.md returned HTTP 404"):
                contents("Soccer", "results/README.md", raw=True)
        self.assertEqual(reads, {})

    def test_soccer_current_table_and_separate_parlay_tables(self):
        source = """# Soccer Sharp Overs Slate — 2026-12-20 06:45 AM ET
## Qualifying Half-Goal Plays
| Rank | Time (ET) | League | Matchup | Selection / Pick | Market Price | Proj xG | Edge | Verdict |
|---|---|---|---|---|---|---|---|---|
| 1 | Sun 11:30 AM ET | EPL | A @ B | Over 2.5 | FanDuel -225 | 3.21 | -2.0% | STRONG LEAN |
| 2 | Sun 02:45 PM ET | Serie A | C @ D | Over 3.5 | FanDuel +110 | 4.1 | +2.0% | CLEARS 3.5 (TOP PRIORITY) |
| 3 | Sun 03:00 PM ET | La Liga | E @ F | Over 2.5 | FanDuel -320 | 3.48 | -2.5% | PARLAY LEG |
| 4 | Mon 03:00 PM ET | EPL | G @ H | Over 2.5 | FanDuel -196 | 3.1 | -1.7% | STRONG LEAN |
## Parlays
### Pure Over 2.5 Slate Parlay
| Leg # | Time (ET) | League | Matchup | Pick | Market Price | Proj xG |
|---|---|---|---|---|---|---|
| 1 | Sun 11:30 AM ET | EPL | A @ B | Over 2.5 | FanDuel -225 | 3.21 |
| 2 | Sun 02:45 PM ET | Serie A | C @ D | Over 2.5 | FanDuel -240 | 3.27 |
| 3 | Mon 03:00 PM ET | EPL | G @ H | Over 2.5 | FanDuel -196 | 3.1 |
### Mixed Parlay
| Different | Headers |
|---|---|
| ignored | ignored |
"""
        with patch("build_parlay.contents", return_value=source.encode()):
            plays, ticket = soccer("2026-12-20")
        self.assertEqual([(p[1], p[4], p[5], p[7]) for p in plays],
                         [("A @ B", 2.5, "STRONG LEAN", -225),
                          ("C @ D", 3.5, "TOP PRIORITY", 110)])
        self.assertEqual([p[1] for p in ticket], ["A @ B", "C @ D", "G @ H"])
        text = report(datetime(2026, 12, 20, 8, tzinfo=ET), plays, [], self.bankroll,
                      soccer_parlay=ticket)
        wave1, rest = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)
        wave2 = rest.split("## Wave 3", 1)[0]
        self.assertIn("A @ B", wave1)
        self.assertNotIn("See ticket below", wave1)
        self.assertIn("C @ D", wave2)
        self.assertIn("G @ H", text.split("## Soccer ranked Over 2.5 parlay", 1)[1])
        self.assertIn("| Soccer | G @ H |", text.split("## Soccer ranked Over 2.5 parlay", 1)[1])
        with patch("build_parlay.contents", return_value=source.replace("Over 3.5", "Under 3.5", 1).encode()):
            with self.assertRaises(ValueError):
                soccer("2026-12-20")

    def test_waves_and_nhl_unders(self):
        now = datetime(2026, 12, 20, 8, tzinfo=ET)
        picks = [
            leg("NBA", "First", datetime(2026, 12, 20, 13, 59, tzinfo=ET), "Over", 210, "PLAY", .7, -110),
            leg("NBA", "Second", datetime(2026, 12, 20, 14, tzinfo=ET), "Over", 210, "PLAY", .7, -110),
            leg("NBA", "Third", datetime(2026, 12, 20, 18, tzinfo=ET), "Over", 210, "PLAY", .7, -110),
            leg("NHL", "Excluded", datetime(2026, 12, 20, 19, tzinfo=ET), "Under", 5.5, "PLAY", .7, -110),
        ]
        snapshot = {}
        text = report(now, picks, [], self.bankroll, snapshot=snapshot)
        wave1, remainder = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)
        wave2, wave3 = remainder.split("## Wave 3", 1)
        self.assertIn("First", wave1)
        self.assertIn("Second", wave1)
        self.assertIn("Third", wave2)
        self.assertNotIn(picks[-1], snapshot["active"])
        self.assertIn("Pass (NHL Under: paper only)", text)

    def test_props_exclude_100_yard_milestones_and_low_snap_players(self):
        names = ["One", "Two", "Three", "Milestone", "HighAlternate", "Backup"]
        rows = []
        report = ["# NFL Player Props", "", "Updated: 2026-12-20 08:00 AM EST", "",
                  "## Top Individual Player Prop Plays", "",
                  "Kickoff | Player | Prop | Odds | Projection | Edge | Def. rank | Tier",
                  "--- | --- | --- | --- | --- | --- | --- | ---"]
        for name in names:
            line = {"Milestone": 99.5, "HighAlternate": 100.5}.get(name, 49.5)
            snap = .3 if name == "Backup" else .85
            report.append(f"Sun Dec 20 01:00 PM ET | {name} (SEA) | Over {line} receiving yards | "
                          "-120 | 80 | +50% | 5 | TOP PRIORITY")
            rows.append(dict(kickoff="2026-12-20T18:00:00Z", player=name, market="player_reception_yds_alternate",
                             line=line, odds=-120, projection=80 if line < 99 else 140, snap_share=snap,
                             tier="TOP PRIORITY", stat="receiving_yards", edge_pct=50,
                             team="SEA", opponent="PHI"))
        output = io.StringIO()
        writer = csv.DictWriter(output, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
        ticket = select("NFL", "\n".join(report), output.getvalue(), datetime(2026, 12, 20, 8, tzinfo=ET))
        self.assertEqual({row["player"] for row in ticket}, {"One", "Two", "Three"})

    def test_nhl_point_props_require_established_scoring_floor(self):
        source = """# NHL Player Props 2026-12-20
## Top individual player prop plays
| Player | Market | Over line | FanDuel price |
|---|---|---|---|
| Veteran | player_points_alternate | 0.5 | -172 |
| Rookie | player_points_alternate | 0.5 | -172 |
| No sample | player_points_alternate | 0.5 | -172 |
"""
        rows = []
        for player, projection, sample in (("Veteran", 1.1, 30), ("Rookie", .92, 33),
                                           ("No sample", 1.1, "")):
            rows.append(dict(puck_drop="2026-12-21T00:00:00Z", player=player,
                             market="player_points_alternate", point=.5, american_odds=-172,
                             model_projection=projection, average_toi_minutes=20, model_probability=.7,
                             recommendation="STRONG LEAN", side="Over", edge=.3, team="ANA",
                             opponent="EDM", season_average=1.1, sample_games=sample))
        data = io.StringIO()
        writer = csv.DictWriter(data, fieldnames=rows[0].keys())
        writer.writeheader()
        writer.writerows(rows)
        picks = select("NHL", source, data.getvalue(), datetime(2026, 12, 20, 8, tzinfo=ET))
        self.assertEqual([pick["player"] for pick in picks], ["Veteran"])

    def test_recommendation_weights_game_environment_and_limits_one_player_per_game(self):
        start = datetime(2026, 12, 20, 19, tzinfo=ET)
        def pick(sport, matchup, player, line, projection):
            return dict(sport=sport, matchup=matchup, player=player, start=start,
                        line=line, projection=projection, price=-120, market="points")

        picks = [
            pick("NFL", "CAR vs CIN", "High", 100, 125),
            pick("NFL", "CIN vs CAR", "Same game", 100, 120),
            pick("NFL", "BAL vs PIT", "Grinder", 100, 140),
            pick("NBA", "DET vs BOS", "Basketball", 20, 24),
            pick("NHL", "WPG vs DAL", "Hockey", 2.5, 3.2),
            pick("NHL", "EDM vs ANA", "No context", 2.5, 3),
            pick("NFL", "SEA vs SF", "Extra", 100, 120),
        ]
        games = [
            leg("NFL", "CIN @ CAR", start, "Over", 52.5, "TOP PRIORITY", .7, -110, main_total=55.5),
            leg("NFL", "BAL @ PIT", start, "Over", 36.5, "LEAN", .6, -110, main_total=39.5),
            leg("NBA", "Pistons @ Celtics", start, "Over", 210.5, "PLAY", .7, -110, main_total=225),
            leg("NHL", "DAL @ WPG", start, "Over", 5.5, "TOP PRIORITY", .7, -110, main_total=6.5),
        ]
        ticket = recommend(picks, games)
        self.assertEqual(len(ticket), 5)
        players = [pick["player"] for pick in ticket]
        self.assertIn("High", players)
        self.assertNotIn("Same game", players)
        self.assertNotIn("Grinder", players)
        self.assertIn("Market total 225; Over signal",
                      next(pick["game_context"] for pick in ticket if pick["player"] == "Basketball"))
        self.assertEqual(next(pick["game_context"] for pick in ticket if pick["player"] == "No context"),
                         "Unavailable")
        self.assertEqual(recommend(picks[:2], games), [])
        text = report(datetime(2026, 12, 20, 8, tzinfo=ET), games, ["NFL props"], self.bankroll,
                      prop_tickets={"all": picks})
        self.assertIn("## Recommended Zero-Overlap Player Prop Parlay", text)
        self.assertIn("**Incomplete prop board** · NFL data unavailable.", text)
        self.assertNotIn("### NFL player props", text)
        self.assertNotIn("| Same game |", text)


if __name__ == "__main__":
    unittest.main()
