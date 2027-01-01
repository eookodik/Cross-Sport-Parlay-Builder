import unittest
import io
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from daily_slate import ET, game_teams, parse, render, start_time, ticket, wave
from grade_results import wave_name
from report_history import parse_report, reconstruct
from build_parlay import main


NOW = datetime(2026, 12, 20, 9, tzinfo=ET)
PRODUCTION_NOW = datetime(2027, 1, 1, 11, 40, tzinfo=ET)
FIXTURES = Path(__file__).parent / "fixtures" / "production"
TOTAL_HEADER = ("| Time (ET) | Matchup | Line/Buy-Down | Odds | Proj | Win% | Edge | Decision | Reason |\n"
                "|---|---|---|---|---|---|---|---|---|\n")
PROP_HEADER = ("| Kickoff/Time (ET) | Player (Team) | Matchup | Prop/Market | Odds | Proj | Edge | Hit/Win% | Score | Tier | Reason |\n"
               "|---|---|---|---|---|---|---|---|---|---|---|\n")


def total(sport, matchup, clock, decision="TOP PRIORITY (84.3)"):
    heading = "## Overs" if sport == "NHL" else "## Plays"
    return (f"# {sport} — 2026-12-20\n{heading}\n" + TOTAL_HEADER +
            f"| {clock} | {matchup} | Over 5.5 | -110 | 6.1 | 70% | 1 | {decision} | Value |\n")


def prop(sport, player, team, opponent, clock, decision):
    return (f"# {sport} Props — 2026-12-20\n## TOP PRIORITY\n" + PROP_HEADER +
            f"| {clock} | {player} ({team}) | {team} @ {opponent} | Points Over 1.5 | -120 | 2 | 0.5 | 70% | 82 | {decision} | Value |\n")


class DailySlateTests(unittest.TestCase):
    def test_production_snapshots_keep_only_report_date_rows(self):
        expected = {
            "NBA-Scoring-Model": 3, "NHL-Scoring-Model": 1, "NFL-Scoring-Model": 0,
            "CFB-Scoring-Model": 0, "CBB-Scoring-Model": 0, "Soccer-Scoring-Model": 0,
            "NBA-Player-Props": 3, "NHL-Player-Props": 6, "NFL-Player-Props": 0,
        }
        parsed = {}
        for repo, count in expected.items():
            with self.subTest(repo=repo):
                parsed[repo] = parse((FIXTURES / f"{repo}.md").read_text(),
                                     repo.split("-")[0], PRODUCTION_NOW, props="Player" in repo)
                self.assertEqual(len(parsed[repo]), count)
        cfb = parsed["CFB-Scoring-Model"]
        self.assertEqual(cfb, [])
        nhl = parsed["NHL-Scoring-Model"]
        self.assertEqual((nhl[0]["start"], nhl[0]["market"], nhl[0]["odds"]),
                         ("2027-01-01T16:00:00-05:00", "Over 6.5", "-134"))
        self.assertTrue(all(p["market"].startswith("Over ") for p in nhl))
        self.assertEqual(parsed["Soccer-Scoring-Model"], [])
        self.assertEqual((parsed["NBA-Player-Props"][0]["player"],
                          parsed["NBA-Player-Props"][0]["market"]),
                         ("Mitchell Robinson", "Rebounds Over 5.5 (Alt)"))
        nba_game = parse(total("NBA", "Celtics @ Jazz", "9:30 PM").replace("2026-12-20", "2027-01-01"),
                         "NBA", PRODUCTION_NOW)
        nba_prop = parsed["NBA-Player-Props"][0]
        self.assertEqual(nba_prop["matchup"], "")
        self.assertEqual(game_teams(nba_prop, nba_game), ["Celtics", "Jazz"])
        self.assertEqual((parsed["NHL-Player-Props"][0]["team"],
                          parsed["NHL-Player-Props"][0]["matchup"],
                          parsed["NHL-Player-Props"][0]["odds"]),
                         ("FLA", "FLA @ NSH", "-215"))

    def test_requested_header_aliases_and_play_decision(self):
        for clock in ("Start ET", "Time (ET)", "Kickoff ET", "Date / Time (ET)", "Time"):
            for identity in ("Matchup", "Game", "Match", "Player", "Player (Team)"):
                for market in ("Pick / Odds", "Buy-Down", "Line", "Over Line", "Prop", "Market"):
                    for decision, label in (("Tier", "TOP PRIORITY"), ("Decision", "STRONG LEAN"),
                                            ("Tier", "TOP"), ("Decision", "STRONG"), ("Tier", "PLAY")):
                        with self.subTest(clock=clock, identity=identity, market=market, label=label):
                            props = identity.startswith("Player")
                            name = "A Player (BOS)" if props else "A @ B"
                            source = (f"| {clock} | {identity} | {market} | {decision} |\n"
                                      "|---|---|---|---|\n"
                                      f"| 7:00 PM | {name} | Over 2.5 | {label} |\n")
                            pick, = parse(source, "NBA", NOW, props=props)
                            self.assertEqual(pick["market"], "Over 2.5")

    def test_empty_slate_notices_and_unrelated_valid_tables(self):
        for text in ("No qualifying CBB Over plays on today's slate.",
                     "| Decision | W-L |\n|---|---|\n| PLAY | 0-0 |\n",
                     "# NFL Props\n" + PROP_HEADER):
            self.assertEqual(parse(text, "CBB", NOW), [])
        with self.assertRaisesRegex(ValueError, "no recognizable table"):
            parse("Not a model report", "NBA", NOW)
        source = total("NBA", "A @ B", "1:00 PM").replace("Over 5.5", "")
        with self.assertRaisesRegex(ValueError, "lacks a market"):
            parse(source, "NBA", NOW)
        with self.assertRaisesRegex(ValueError, "Malformed"):
            parse(total("NBA", "A @ B", "1:00 PM") + "| broken | row |\n", "NBA", NOW)

    def test_production_dates_do_not_roll_started_games_into_today(self):
        self.assertEqual(start_time("Dec 31 8:00 PM", PRODUCTION_NOW.date()),
                         datetime(2026, 12, 31, 20, tzinfo=ET))
        self.assertEqual(start_time("01/02 19:00", PRODUCTION_NOW.date()),
                         datetime(2027, 1, 2, 19, tzinfo=ET))
        nba = (FIXTURES / "NBA-Player-Props.md").read_text()
        with self.assertRaisesRegex(ValueError, "Stale"):
            parse(nba, "NBA", PRODUCTION_NOW.replace(day=2), props=True)
        soccer = (FIXTURES / "Soccer-Scoring-Model.md").read_text()
        remaining = parse(soccer, "Soccer", PRODUCTION_NOW.replace(day=3, hour=0))
        self.assertEqual(len(remaining), 5)
        self.assertTrue(all(p["start"][:10] == "2027-01-03" for p in remaining))

    def test_parse_keeps_only_report_date_and_prices_at_or_better_than_minus_220(self):
        source = ("# NBA — 2026-12-20\n## Plays\n" + TOTAL_HEADER
                  + "| 1:00 PM | A @ B | Over 5.5 | -200 | 220 | 70% | 20 | STRONG LEAN (99) | |\n"
                  + "| 1:00 PM | B vs A | Over 6.5 | -150 | 220 | 70% | 20 | TOP PRIORITY (70) | |\n"
                  + "| 1:00 PM | A @ B | Over 7.5 | -160 | 220 | 70% | 20 | TOP PRIORITY (75) | |\n"
                  + "| 2:00 PM | C @ D | Over 5.5 | -220 | 220 | 70% | 20 | STRONG LEAN | |\n"
                  + "| 3:00 PM | E @ F | Over 5.5 | DraftKings -221 | 220 | 70% | 20 | TOP PRIORITY | |\n"
                  + "| 2026-12-21T13:00:00-05:00 | G @ H | Over 5.5 | -110 | 220 | 70% | 20 | TOP PRIORITY | |\n")
        picks = parse(source, "NBA", NOW)
        self.assertEqual([(pick["identity"], pick["market"], pick["tier"]) for pick in picks],
                         [("A @ B", "Over 7.5", "TOP PRIORITY"),
                          ("C @ D", "Over 5.5", "STRONG LEAN")])
        rendered = render(NOW, picks + [
            {**picks[0], "identity": "Tomorrow @ Team", "matchup": "Tomorrow @ Team",
             "start": "2026-12-21T13:00:00-05:00"},
            {**picks[0], "identity": "Expensive @ Team", "matchup": "Expensive @ Team",
             "odds": "DraftKings -221"},
        ], [])
        self.assertNotIn("Tomorrow @ Team", rendered)
        self.assertNotIn("Expensive @ Team", rendered)
        self.assertLess(rendered.index("## Wave 1 — Early / Morning"), rendered.index("## Wave 2"))
        self.assertLess(rendered.index("## Wave 3"), rendered.index("## Ranked Parlays"))

        props = ("# NBA Props — 2026-12-20\n## TOP PRIORITY\n" + PROP_HEADER
                 + "| 7:00 PM | Player One (A) | A @ B | Points Over 1.5 | -220 | 2 | 0.5 | 70% | 82 | TOP PRIORITY | |\n"
                 + "| 7:00 PM | Player Two (A) | A @ B | Points Over 1.5 | -221 | 2 | 0.5 | 70% | 82 | TOP PRIORITY | |\n"
                 + "| 2026-12-21T19:00:00-05:00 | Player Three (A) | A @ B | Points Over 1.5 | -110 | 2 | 0.5 | 70% | 82 | TOP PRIORITY | |\n")
        self.assertEqual([pick["player"] for pick in parse(props, "NBA", NOW, props=True)],
                         ["Player One"])

    def test_main_still_fails_when_every_source_is_unreadable(self):
        with patch.dict("os.environ", {"GH_PAT": "fixture"}), \
             patch("build_parlay.contents", side_effect=OSError("unavailable")), \
             patch("build_parlay.prop_parlay.fetch", side_effect=OSError("unavailable")), \
             patch("sys.stdout", io.StringIO()):
            with self.assertRaisesRegex(SystemExit, "No current source was readable"):
                main()

    def test_main_production_snapshots_and_all_empty_sources_exit_successfully(self):
        for empty in (False, True):
            with self.subTest(empty=empty), TemporaryDirectory() as directory:
                output = Path(directory) / "README.md"
                def source(sport, props):
                    if empty:
                        return f"No qualifying {sport} plays today."
                    repo = f"{sport}-{'Player-Props' if props else 'Scoring-Model'}"
                    return (FIXTURES / f"{repo}.md").read_text()
                stdout = io.StringIO()
                with patch.dict("os.environ", {"GH_PAT": "fixture"}), \
                     patch("build_parlay.datetime", wraps=datetime) as clock, \
                     patch("build_parlay.Path", return_value=output), \
                     patch("build_parlay.purge_cached_files"), \
                     patch("build_parlay.contents", side_effect=lambda sport, *_a, **_kw: source(sport, False).encode()), \
                     patch("build_parlay.prop_parlay.fetch", side_effect=lambda sport, *_a: source(sport, True)), \
                     patch("build_parlay.urlopen", side_effect=AssertionError("HTTP forbidden")), \
                     patch("prop_parlay.urlopen", side_effect=AssertionError("HTTP forbidden")), \
                     patch("sys.stdout", stdout):
                    clock.now.return_value = PRODUCTION_NOW
                    main()
                text = output.read_text()
                self.assertNotIn("INCOMPLETE BOARD", text)
                self.assertIn("CBB: 0 active plays", stdout.getvalue())
                if empty:
                    self.assertEqual(stdout.getvalue().count(": 0 active plays"), 9)
                else:
                    self.assertIn("Magic @ Pistons", text)
                    self.assertIn("Mitchell Robinson", text)

    def test_nine_source_schemas_and_tier_variants(self):
        picks = []
        for sport in ("NBA", "NHL", "NFL", "CFB", "CBB"):
            picks.extend(parse(total(sport, f"{sport}A @ {sport}B", "1:00 PM"), sport, NOW))
        soccer = ("# Soccer — 2026-12-20\n## Matches\n"
                  "| Time (ET) | League | Matchup | Line | Proj | Win% | Decision | Reason |\n"
                  "|---|---|---|---|---|---|---|---|\n" +
                  "".join(f"| 1:00 PM | {league} | {league} A @ {league} B | Over 2.5 | 3 | 70% | STRONG LEAN (72.5) | Value |\n"
                          for league in ("EPL", "La Liga", "Serie A", "Bundesliga", "Ligue 1", "MLS")))
        picks.extend(parse(soccer, "Soccer", NOW))
        for sport, label in (("NBA", "TOP"), ("NHL", "STRONG"), ("NFL", "TOP PRIORITY (80.7)")):
            picks.extend(parse(prop(sport, "Player " + sport, sport + "A", sport + "B",
                                    "7:00 PM", label), sport, NOW, props=True))
        self.assertEqual(len(picks), 13)
        self.assertEqual(sum(p["sport"] == "Soccer" for p in picks), 5)
        self.assertEqual(picks[0]["score"], 84.3)
        self.assertEqual(picks[-2]["tier"], "STRONG LEAN")

    def test_all_upcoming_no_caps_wave_edges_and_score_tiebreak(self):
        source = "# NBA — 2026-12-20\n## Plays\n" + TOTAL_HEADER
        source += "".join(f"| 1:00 PM | A{i} @ B{i} | Over 200 | -200 | 220 | 70% | 20 | "
                          f"TOP PRIORITY ({i}.0) | Value |\n" for i in range(100))
        source += ("| 9:00 AM | Started @ Game | Over 200 | -110 | 220 | 70% | 20 | TOP PRIORITY (99) | |\n"
                   "| 2:00 PM | Mid @ One | Over 200 | -110 | 220 | 70% | 20 | STRONG LEAN (72.5) | |\n"
                   "| 6:30 PM | Mid @ Two | Over 200 | -110 | 220 | 70% | 20 | TOP PRIORITY (90) | |\n"
                   "| 6:31 PM | Late @ Three | Over 200 | -110 | 220 | 70% | 20 | TOP PRIORITY (90) | |\n"
                   "| 7:00 PM | Lean @ Pass | Over 200 | -110 | 220 | 70% | 20 | LEAN (61.5) | |\n")
        picks = parse(source, "NBA", NOW)
        text = render(NOW, picks, [])
        self.assertEqual(len(picks), 103)
        self.assertNotIn("Started @ Game", text)
        self.assertNotIn("Lean @ Pass", text)
        early = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)[0]
        self.assertLess(early.index("A99 @ B99"), early.index("A0 @ B0"))
        self.assertEqual([wave(p) for p in picks[-3:]], [2, 2, 3])

    def test_render_uses_compact_tables_and_separates_tiers(self):
        picks = [
            {"sport": "NBA", "kind": "game", "start": "2026-12-20T19:30:00-05:00",
             "identity": "Magic @ Pistons", "matchup": "Magic @ Pistons", "player": "", "team": "",
             "market": "Over 207.5", "odds": "-148",
             "projection": "213.3", "probability": "62.7%", "score": 75.3,
             "tier": "TOP PRIORITY"},
            {"sport": "NBA", "kind": "game", "start": "2026-12-20T20:30:00-05:00",
             "identity": "Mavericks @ Rockets", "matchup": "Mavericks @ Rockets", "player": "", "team": "",
             "market": "Over 216.5", "odds": "-150",
             "projection": "221.3", "probability": "60.5%", "score": 68.8,
             "tier": "STRONG LEAN"},
            {"sport": "NHL", "kind": "game", "start": "2026-12-20T21:30:00-05:00",
             "identity": "Celtics @ Jazz", "matchup": "Celtics @ Jazz", "player": "", "team": "",
             "market": "Over 222.5", "odds": "-148",
             "projection": "4.46–2.80 (7.39)", "probability": "64.6%", "score": 79.8,
             "tier": "TOP PRIORITY"},
            {"sport": "NBA", "kind": "prop", "start": "2026-12-20T21:30:00-05:00",
             "identity": "Mitchell Robinson (BOS)", "matchup": "", "player": "Mitchell Robinson",
             "team": "BOS", "market": "Rebounds Over 5.5 (Alt)",
             "odds": "-155", "projection": "7.35", "probability": "75.5%", "score": 55.7,
             "tier": "TOP PRIORITY"},
            {"sport": "NBA", "kind": "prop", "start": "2026-12-20T21:30:00-05:00",
             "identity": "Lauri Markkanen (UTAH)", "matchup": "", "player": "Lauri Markkanen",
             "team": "UTAH", "market": "3PM Over 3.5 (Alt)",
             "odds": "+100", "projection": "4.68", "probability": "71.3%", "score": 54.1,
             "tier": "STRONG LEAN"},
        ]
        text = render(NOW, picks, [])
        wave_text = text.split("## Wave 3", 1)[1].split("## Ranked Parlays", 1)[0]
        wave_one = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)[0]
        self.assertNotIn("<br", wave_text)
        self.assertNotIn("####", wave_one)
        self.assertIn("| Time | Sport | Matchup | Pick | Odds | Proj | Win% | Score |", wave_text)
        self.assertIn("| Time | Sport | Player (Team) | Prop | Odds | Proj | Win% | Score |", wave_text)
        self.assertIn("| 9:30 PM | NHL | Celtics @ Jazz | Over 222.5 | -148 | 7.39 (4.46–2.80) | 64.6% | 79.8 |",
                      wave_text)
        self.assertIn("| 9:30 PM | NBA | Mitchell Robinson (BOS) | O5.5 Reb | -155 | 7.35 | 75.5% | 55.7 |",
                      wave_text)
        self.assertIn("| 9:30 PM | NBA | Lauri Markkanen (UTAH) | O3.5 3PM | +100 | 4.68 | 71.3% | 54.1 |",
                      wave_text)
        self.assertLess(wave_text.index("#### TOP PRIORITY — Games"),
                        wave_text.index("#### TOP PRIORITY — Player Props"))
        self.assertLess(wave_text.index("#### TOP PRIORITY — Player Props"),
                        wave_text.index("#### STRONG LEAN — Games"))

    def test_nhl_overs_only_and_uncertain_game_excluded_from_ticket(self):
        source = total("NHL", "A @ B", "1:00 PM")
        source += "## Unders\n" + TOTAL_HEADER + "| 2:00 PM | C @ D | Under 5.5 | -110 | 5 | 70% | 1 | TOP | |\n"
        self.assertEqual(len(parse(source, "NHL", NOW)), 1)
        no_game = prop("NBA", "A Player", "LAL", "BOS", "7:00 PM", "TOP").replace("LAL @ BOS", "")
        one = parse(no_game, "NBA", NOW, props=True)
        other = parse(total("NHL", "C @ D", "7:00 PM"), "NHL", NOW)
        self.assertEqual(ticket(one + other, other), [])

    def test_props_are_uncapped_and_mixed_ticket_requires_distinct_games(self):
        source = "# NBA Props — 2026-12-20\n## TOP PRIORITY\n" + PROP_HEADER
        source += "".join(f"| 7:00 PM | Player{i} (A) | A @ B | Points Over 1.5 | -120 | 2 | 0.5 | 70% | {i} | TOP | |\n"
                          for i in range(35))
        props = parse(source, "NBA", NOW, props=True)
        game = parse(total("NFL", "C @ D", "7:00 PM"), "NFL", NOW)
        self.assertEqual(len(props), 35)
        text = render(NOW, props + game, [])
        self.assertIn("Player34 (A)", text.split("#### TOP PRIORITY — Player Props")[-1])
        selected = ticket(game + props, game, require_mix=True, require_cross=True)
        self.assertEqual({p["kind"] for p in selected}, {"game", "prop"})
        self.assertEqual(len(selected), 2)

    def test_tickets_do_not_repeat_sport_game_team_or_player(self):
        picks = []
        for sport, matchup in (("NBA", "A @ B"), ("NBA", "B @ C"), ("NFL", "D @ E"),
                               ("NHL", "F @ G"), ("CFB", "A @ H")):
            picks += parse(total(sport, matchup, "7:00 PM"), sport, NOW)
        chosen = ticket(picks, picks, require_cross=True)
        self.assertEqual([p["identity"] for p in chosen], ["A @ B", "D @ E", "F @ G"])

    def test_started_log_and_grading_compatibility(self):
        picks = parse(total("NBA", "A @ B", "1:00 PM"), "NBA", NOW)
        original = render(NOW, picks, [])
        later = NOW.replace(hour=14)
        updated = render(later, [], [], original)
        self.assertIn("A @ B", updated.split("## Completed-wave log")[1])
        self.assertNotIn("A @ B", updated.split("## Wave 1")[1].split("## Ranked Parlays")[0])
        third = render(later.replace(hour=15), [], [], updated)
        self.assertEqual(third.count("- Wave 1 ·"), 1)
        parsed = parse_report(original, NOW)
        self.assertEqual(len(parsed[1]["active"]), 1)
        self.assertEqual(parsed[1]["allocated"][id(parsed[1]["active"][0])], 0)
        replayed = reconstruct([(NOW, original)])
        self.assertEqual(replayed[0]["era"], "v3_daily_waves")

    def test_grading_uses_new_boundaries_without_reclassifying_history(self):
        for clock, expected in (("13:59:00", "Wave 1"), ("14:00:00", "Wave 2"),
                                ("18:30:00", "Wave 2"), ("18:30:01", "Wave 3"),
                                ("21:00:00", "Wave 3")):
            row = {"start_et": f"2026-12-20T{clock}-05:00", "era": "v3_daily_waves"}
            self.assertEqual(wave_name(row), expected)
        row["era"] = "v2_live_rules"
        self.assertEqual(wave_name(row), "Wave 4")

    def test_empty_recognized_table_and_stale_report(self):
        self.assertEqual(parse("# NBA — 2026-12-20\n## Plays\n" + TOTAL_HEADER, "NBA", NOW), [])
        with self.assertRaisesRegex(ValueError, "Stale"):
            parse(total("NBA", "A @ B", "1:00 PM").replace("2026-12-20", "2026-12-19"), "NBA", NOW)
        with self.assertRaisesRegex(ValueError, "lacks time"):
            parse(total("NBA", "A @ B", "1:00 PM").replace("1:00 PM", ""), "NBA", NOW)

    def test_main_reads_all_nine_fixtures_without_http(self):
        source = {sport: total(sport, f"{sport}A @ {sport}B", "1:00 PM")
                  for sport in ("NBA", "NHL", "NFL", "CFB", "CBB")}
        source["Soccer"] = ("# Soccer — 2026-12-20\n## Plays\n"
                            "| Time (ET) | League | Matchup | Line | Decision |\n"
                            "|---|---|---|---|---|\n"
                            "| 1:00 PM | EPL | SoccerA @ SoccerB | Over 2.5 | TOP |\n")
        props = {sport: prop(sport, sport + " Player", sport + "A", sport + "B",
                             "7:00 PM", "STRONG") for sport in ("NBA", "NHL", "NFL")}
        with TemporaryDirectory() as directory:
            output = Path(directory) / "README.md"
            with patch.dict("os.environ", {"GH_PAT": "fixture"}), \
                 patch("build_parlay.datetime", wraps=datetime) as clock, \
                 patch("build_parlay.Path", return_value=output), \
                 patch("build_parlay.purge_cached_files"), \
                 patch("build_parlay.contents", side_effect=lambda sport, *_a, **_kw: source[sport].encode()), \
                 patch("build_parlay.prop_parlay.fetch", side_effect=lambda sport, *_a: props[sport]), \
                 patch("build_parlay.urlopen", side_effect=AssertionError("HTTP forbidden")), \
                 patch("prop_parlay.urlopen", side_effect=AssertionError("HTTP forbidden")):
                clock.now.return_value = NOW
                main()
            text = output.read_text()
        self.assertNotIn("INCOMPLETE BOARD", text)
        for sport in source:
            self.assertIn(f"{sport}A @ {sport}B", text)
        for sport in props:
            self.assertIn(sport + " Player", text)


if __name__ == "__main__":
    unittest.main()
