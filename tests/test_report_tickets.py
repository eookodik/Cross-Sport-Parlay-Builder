import io
import re
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from zipfile import BadZipFile

from build_parlay import ET, contents, leg, main, report, straight_stakes


class ReportTicketsTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 14, 17, tzinfo=ET)
        self.start = datetime(2026, 12, 14, 19, tzinfo=ET)
        self.bankroll = {
            "total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
            "first_goal": 1000, "stretch_goal": 1500,
        }
        self.nba1 = leg("NBA", "A @ B", self.start, "Over", 210.5, "PLAY", 0.7, -110)
        self.nba2 = leg("NBA", "C @ D", self.start, "Over", 215.5, "PLAY", 0.6, -110)
        self.nhl1 = leg("NHL", "E @ F", self.start, "Over", 6.5, "PLAY", 0.6, -120)
        self.nhl2 = leg("NHL", "G @ H", self.start, "Over", 5.5, "PLAY", 0.55, -110)

    def test_cfb_waves_parlays_audit_and_juice_cap(self):
        early = leg("CFB", "A @ B", self.start, "Over", 47, "TOP PRIORITY", None, None, 5, 50)
        late_top = leg("CFB", "C @ D", datetime(2026, 12, 14, 21, tzinfo=ET),
                       "Over", 47, "TOP PRIORITY", None, None, 5, 50)
        late_strong = leg("CFB", "E @ F", datetime(2026, 12, 14, 21, tzinfo=ET),
                          "Over", 52, "STRONG LEAN", None, -170, 4, 55)
        expensive = leg("CFB", "G @ H", self.start, "Over", 47, "TOP PRIORITY", None, -171, 5, 50)
        snapshot = {}
        text = report(self.now, [early, late_top, late_strong, expensive, self.nba1], [],
                      self.bankroll, source_reads={"CFB": [("data/daily_market_log.csv",
                                                            datetime.now(timezone.utc))]},
                      snapshot=snapshot)
        wave1 = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        wave2 = wave1
        self.assertIn("CFB (3 TOP PRIORITY, 1 STRONG LEAN; data/daily_market_log.csv read", text)
        self.assertIn(r"Verify sportsbook >= -170", wave1)
        self.assertEqual(snapshot["allocated"][id(early)], 30)
        self.assertEqual(snapshot["allocated"][id(late_top)], 25)
        self.assertEqual(snapshot["allocated"][id(late_strong)], 15)
        self.assertIn("C @ D", wave2)
        self.assertNotIn(expensive, snapshot["active"])
        self.assertIn("Pass (Juice > -170)", text)
        self.assertEqual(snapshot["parlays"][0][1], [])
        self.assertLessEqual(sum(snapshot["allocated"][id(row)] for row in snapshot["active"]
                                 if row[2].hour < 21) +
                             sum(stake for _, _, stake in snapshot["parlays"]), 100)

    def test_sync_audit_counts_all_ingested_and_warns_on_failure(self):
        timestamp = datetime(2026, 12, 14, 17, 1, 2, 123456, tzinfo=timezone.utc)
        reads = {
            "NBA": [("artifact 123 (2026-12-14T16:00:00Z)/daily_slate.md", timestamp),
                    ("artifact 123 (2026-12-14T16:00:00Z)/daily_market_log.csv", timestamp)],
            "CBB": [("results/README.md", timestamp), ("results/today/v16_today.csv", timestamp)],
            "NHL": [("archive/today.csv", timestamp)],
        }
        nba = leg("NBA", "Started", datetime(2026, 12, 14, 16, tzinfo=ET),
                  "Over", 210, "STRONG LEAN", .6, -110)
        cbb = leg("CBB", "Priority", self.start, "Over", 150, "TOP PRIORITY", .7, -110)
        text = report(self.now, [nba, cbb, self.nhl1], ["NFL"], self.bankroll,
                      cbb_watchlist=[(self.start, "Watch", 150, 154.5, 4.5)], source_reads=reads)
        date_line, audit = text.splitlines()[2:4]
        self.assertIn("Updated", date_line)
        self.assertIn("**Sync Audit**", audit)
        self.assertIn("NBA (1 STRONG LEAN;", audit)
        self.assertIn("CBB (1 TOP PRIORITY; 1 watchlist only;", audit)
        self.assertIn("NHL (1 PLAY;", audit)
        self.assertIn("NFL (WARNING: source read or parse failed; count unavailable; no file read)", audit)
        self.assertEqual(audit.count("2026-12-14T17:01:02.123456+00:00"), 5)
        for path in ("daily_slate.md", "daily_market_log.csv", "results/README.md", "v16_today.csv", "archive/today.csv"):
            self.assertIn(path, audit)
        self.assertNotIn("Started", text.split("## Wave 1", 1)[1].split("## Wave 2", 1)[0])

    def test_raw_source_read_records_timestamp_only_after_success(self):
        reads = {}
        with patch("build_parlay.SOURCE_READS", reads), \
             patch.dict("os.environ", {"GH_PAT": "test"}), \
             patch("build_parlay.urlopen", return_value=io.BytesIO(b"data")):
            before = datetime.now(timezone.utc)
            self.assertEqual(contents("CBB", "results/README.md", raw=True), b"data")
            after = datetime.now(timezone.utc)
        path, timestamp = reads["CBB"][0]
        self.assertEqual(path, "results/README.md")
        self.assertLessEqual(before, timestamp)
        self.assertLessEqual(timestamp, after)

    def test_main_warns_when_source_artifact_cannot_be_parsed(self):
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "README.md"
            with patch.dict("os.environ", {"GH_PAT": "test"}), \
                 patch("build_parlay.load_bankroll", return_value=self.bankroll), \
                 patch("build_parlay.Path", return_value=output), \
                 patch("build_parlay.nfl", return_value=[]), \
                 patch("build_parlay.cfb", return_value=[]), \
                 patch("build_parlay.nba", side_effect=BadZipFile("invalid artifact")), \
                 patch("build_parlay.cbb", return_value=([], [])), \
                 patch("build_parlay.nhl", return_value=[]), \
                 patch("build_parlay.soccer", return_value=([], [])), \
                 patch("build_parlay.prop_parlay.fetch", side_effect=OSError("unavailable")):
                main()
            audit = output.read_text(encoding="utf-8").splitlines()[3]
        self.assertIn("NBA (WARNING: source read or parse failed; count unavailable", audit)
        self.assertIn("NFL (0 picks;", audit)

    def test_main_removes_cached_cbb_game_even_when_csv_read_fails(self):
        cached = leg("CBB", "Furman Paladins vs Western Carolina Catamounts",
                     self.start, "Over", 150, "PLAY", .7, -110)
        previous = report(self.now, [cached, self.nhl1], [], self.bankroll)
        readme = (
            b"[today](2026-12-14/123/README.md)\n"
            b"| Matchup | Alt Offered |\n|---|---|\n"
            b"| Western Carolina @ Furman | no |\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "README.md"
            output.write_text(previous, encoding="utf-8")
            with patch.dict("os.environ", {"GH_PAT": "test"}), \
                 patch("build_parlay.load_bankroll", return_value=self.bankroll), \
                 patch("build_parlay.Path", return_value=output), \
                 patch("build_parlay.datetime", wraps=datetime) as clock, \
                 patch("build_parlay.nfl", return_value=[]), \
                 patch("build_parlay.cfb", return_value=[]), \
                 patch("build_parlay.nba", return_value=[]), \
                 patch("build_parlay.nhl", return_value=[]), \
                 patch("build_parlay.soccer", return_value=([], [])), \
                 patch("build_parlay.prop_parlay.fetch", side_effect=OSError("unavailable")), \
                 patch("build_parlay.contents", side_effect=[readme, OSError("CSV unavailable")]):
                clock.now.return_value = datetime(2026, 12, 14, 20, tzinfo=ET)
                main()
            text = output.read_text(encoding="utf-8")
        self.assertNotIn(cached[1], text)
        self.assertNotIn("E @ F", text)
        self.assertIn("CBB (WARNING:", text)

    def test_secondary_contains_only_unique_lean_games_not_in_primary(self):
        primary = [
            leg("NFL", "First @ Team", self.start, "Over", 40, "TOP PRIORITY", .7, -110),
            leg("NHL", "Second", self.start.replace(hour=20), "Over", 5.5, "TOP PLAY", .6, -110),
            leg("NBA", "Third", self.start.replace(hour=21), "Over", 210, "STRONG LEAN", .6, -110),
        ]
        lean = leg("CBB", "Fourth", self.start.replace(hour=22), "Over", 150, "LEAN", .6, -110, 3)
        other_lean = leg("NFL", "Away @ Home", self.start, "Over", 37, "LEAN", .6, -110, 3)
        duplicate = leg("NFL", "Home vs Away", self.start, "Over", 36, "LEAN", .6, -110, 3)
        primary_game_lean = leg("NFL", "Team vs First", self.start, "Over", 37, "LEAN", .6, -110, 3)
        snapshot = {}
        text = report(self.now, [lean, other_lean, duplicate, primary_game_lean, *reversed(primary), self.nba1],
                      [], self.bankroll, snapshot=snapshot)
        self.assertEqual(snapshot["parlays"][0][1], primary)
        self.assertEqual(snapshot["parlays"][1][1], [other_lean, lean])
        self.assertEqual(snapshot["parlays"][1][2], 5)
        self.assertIn("Primary Cross-Sport Multi-Leg Parlay (3 legs)", text)
        self.assertIn("Secondary Non-Overlapping LEAN Parlay (2 legs)", text)
        self.assertNotIn("Combined Ladder Reference", text)
        self.assertNotIn("## Ticket 2", report(self.now, [*primary, lean], [], self.bankroll))
        same_sport = leg("CBB", "Fifth", self.start, "Over", 150, "LEAN", .6, -110, 3)
        snapshot = {}
        report(self.now, [lean, same_sport], [], self.bankroll, snapshot=snapshot)
        self.assertEqual(snapshot["parlays"][1][2], 5)

    def test_secondary_rejects_reversed_mascot_normalized_primary_matchup(self):
        primary = [
            leg("CBB", "Florida State Seminoles vs Houston Cougars", self.start,
                "Over", 156, "TOP PRIORITY", .7, -110),
            leg("NBA", "A @ B", self.start, "Over", 210, "TOP PRIORITY", .7, -110),
            leg("NBA", "C @ D", self.start, "Over", 210, "STRONG LEAN", .7, -110),
        ]
        overlap = leg("CBB", "Houston vs Florida State", self.start, "Over", 155, "LEAN", .6, -110, 3)
        other = leg("NFL", "E @ F", self.start, "Over", 37, "LEAN", .6, -110, 3)
        snapshot = {}
        text = report(self.now, [*primary, overlap, other], [], self.bankroll, snapshot=snapshot)
        self.assertEqual(snapshot["parlays"][1][1], [])
        self.assertNotIn("## Ticket 2", text)

    def test_ticket_leg_breakdowns_and_sport_cards(self):
        picks = [
            leg(sport, f"{sport}{index} @ Team{index}", self.start.replace(hour=hour),
                "Over", 150 if sport == "CBB" else 40, tier, .7, -110, 3)
            for sport, index, hour, tier in (
                ("NFL", 1, 21, "TOP PRIORITY"), ("NFL", 2, 19, "STRONG LEAN"),
                ("NFL", 3, 20, "LEAN"), ("CBB", 1, 21, "TOP PRIORITY"),
                ("CBB", 2, 19, "STRONG LEAN"), ("CBB", 3, 20, "LEAN"),
                *((sport, index, hour, "PLAY") for sport in ("NFL", "CBB")
                  for index, hour in ((4, 22), (5, 19), (6, 20))))
        ]
        text = report(self.now, picks, [], self.bankroll)
        self.assertIn("| Parlay | Legs | Combined Odds | Stake | All-Legs Hit Probability |", text)
        for heading, count in (("## Ticket 1", 4), ("## Ticket 2", 2),
                               ("## NFL 3-Leg Parlay", 3), ("## CBB 3-Leg Parlay", 3)):
            section = text.split(heading, 1)[1].split("\n## ", 1)[0]
            self.assertIn("| Leg # | Start ET | Sport | Matchup | Selection | Rating | Odds |", section)
            rows = [line for line in section.splitlines() if line.startswith("| ") and line[2:3].isdigit()]
            self.assertEqual(len(rows), count)
            self.assertEqual([int(line.split("|")[1]) for line in rows], list(range(1, count + 1)))
            starts = [datetime.strptime(line.split("|")[2].strip(), "%I:%M %p") for line in rows]
            self.assertEqual(starts, sorted(starts))

    def test_every_wave_and_ticket_displays_each_legs_sport(self):
        now = self.now.replace(hour=8)
        picks = [
            leg(sport, f"Game {hour}", now.replace(hour=hour), "Over", 150,
                tier, .7, -110, 3, 153)
            for sport, hour, tier in (
                ("NBA", 10, "TOP PRIORITY"), ("CFB", 15, "TOP PRIORITY"),
                ("CBB", 19, "STRONG LEAN"), ("NHL", 21, "STRONG LEAN"),
                ("NFL", 20, "LEAN"), ("CBB", 22, "LEAN"))
        ]
        text = report(now, picks, [], self.bankroll)
        for number, sport in enumerate(("NBA", "CFB", "CBB", "NHL"), 1):
            section = text.split(f"## Wave {number}", 1)[1].split("\n## ", 1)[0]
            self.assertIn("| Start ET | Sport | Matchup |", section)
            self.assertIn(f"| {sport} | Game ", section)
        for number, sports in ((1, ("NBA", "CFB", "CBB", "NHL")), (2, ("NFL", "CBB"))):
            section = text.split(f"## Ticket {number}", 1)[1].split("\n## ", 1)[0]
            self.assertIn("| Leg # | Start ET | Sport | Matchup |", section)
            for sport in sports:
                self.assertIn(f"| {sport} | Game ", section)

    def test_primary_accepts_more_than_six_and_soccer_follows_tickets(self):
        primary = [
            leg("NBA" if i % 2 else "NHL", f"Game {i}", self.start.replace(hour=19 + i // 2),
                "Over", 5.5, "STRONG LEAN", .6, -110)
            for i in range(7)
        ]
        soccer = [
            leg("Soccer", f"Match {i}", self.start.replace(hour=20 + i),
                "Over", 2.5, "PARLAY LEG", None, -200, main_total=2.5)
            for i in range(3)
        ]
        snapshot = {}
        text = report(self.now, list(reversed(primary)), [], self.bankroll,
                      snapshot=snapshot, soccer_parlay=soccer)
        self.assertEqual(len(snapshot["parlays"][0][1]), 7)
        self.assertIn("Primary Cross-Sport Multi-Leg Parlay (7 legs)", text)
        self.assertLess(text.index("## Ticket 1"), text.index("## Soccer ranked Over 2.5 parlay"))
        self.assertLess(text.index("## Soccer ranked Over 2.5 parlay"), text.index("## Recommended Zero-Overlap Player"))

    def test_schedule_uses_local_eastern_time_every_day(self):
        workflow = Path(".github/workflows/daily_parlay.yml").read_text(encoding="utf-8")
        for cron in ("37 10 * * *", "17 11 * * *", "57 13 * * *", "17 18 * * *", "27 20 * * 0-6"):
            self.assertIn(f"- cron: '{cron}'\n      timezone: America/New_York", workflow)
        self.assertEqual(workflow.count("- cron:"), 5)
        self.assertIn("  workflow_dispatch:\n", workflow)
        self.assertIn("  repository_dispatch:\n    types: [model-updated]\n", workflow)

    def test_grading_schedule_remains_aligned_with_dst_guard(self):
        workflow = Path(".github/workflows/grade_results.yml").read_text(encoding="utf-8")
        for cron in ("37 12 * * *", "37 13 * * *"):
            self.assertIn(f"- cron: '{cron}'", workflow)
        self.assertIn('expected = "37 12 * * *" if now.dst().total_seconds() else "37 13 * * *"', workflow)

    def test_wave_boundaries_chronology_and_single_board_rows(self):
        now = datetime(2026, 12, 14, 8, tzinfo=ET)
        picks = [
            leg("NBA", "At 9", now.replace(hour=9), "Over", 210, "PLAY", .7, -110, 3.598),
            leg("NHL", "At 259", now.replace(hour=14, minute=59), "Over", 5.5, "PLAY", .7, -110),
            leg("NBA", "At 3", now.replace(hour=15), "Over", 210, "PLAY", .7, -110),
            leg("NHL", "At 659", now.replace(hour=18, minute=59), "Over", 5.5, "PLAY", .7, -110),
            leg("NBA", "At 7", now.replace(hour=19), "Over", 210, "PLAY", .7, -110),
            leg("NBA", "At 859", now.replace(hour=20, minute=59), "Over", 210, "PLAY", .7, -110),
            leg("NBA", "At 9 PM", now.replace(hour=21), "Over", 210, "PLAY", .7, -110),
        ]
        text = report(now, list(reversed(picks)), [], self.bankroll)
        wave1, rest = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)
        wave2, rest = rest.split("## Wave 3", 1)
        wave3, wave4 = rest.split("## Wave 4", 1)
        wave4 = wave4.split("**Total suggested risk**", 1)[0]
        for wave, names in ((wave1, ("At 9", "At 259")), (wave2, ("At 3", "At 659")),
                            (wave3, ("At 7", "At 859")), (wave4, ("At 9 PM",))):
            self.assertTrue(all(f"| {name} |" in wave for name in names))
            if len(names) == 2:
                self.assertLess(wave.index(f"| {names[0]} |"), wave.index(f"| {names[1]} |"))
        self.assertIn("| 09:00 AM | NBA | At 9 | Over 210 (main total unavailable) | -110 | 70.0% | PLAY |", wave1)
        self.assertNotIn("See ticket below", text)
        self.assertNotIn("Straight Bets & Exact Stake Sizing", text)
        self.assertNotIn("Full qualifying board", text)
        for pick in picks:
            self.assertEqual(text.split("## Cross-sport tickets", 1)[0].count(f"| {pick[1]} |"), 1)

    def test_tickets_never_reuse_a_game_and_are_chronological(self):
        picks = [leg(sport, f"{sport}{i} @ T", self.start.replace(hour=hour), "Over",
                     150 if sport == "CBB" else 40 if sport == "NFL" else 210, tier, .7, -110, 3)
                 for sport, tiers in (("NBA", ("TOP PRIORITY", "STRONG LEAN")),
                                      ("NFL", ("TOP PRIORITY", "STRONG LEAN", "LEAN", "PLAY", "PLAY", "PLAY")),
                                      ("CBB", ("STRONG LEAN", "LEAN", "PLAY", "PLAY", "PLAY", "PLAY")))
                 for i, (tier, hour) in enumerate(zip(tiers, (22, 21, 20, 19, 18, 17)))]
        picks.append(leg("Soccer", "Soc0 @ T", self.start.replace(hour=20), "Over", 2.5,
                         "STRONG LEAN", None, -200))
        soccer = [leg("Soccer", f"Ref{i} @ T", self.start.replace(hour=20 + i), "Over", 2.5,
                      "PARLAY LEG", None, -200, main_total=2.5) for i in range(3)]
        text = report(self.now.replace(hour=8), list(reversed(picks)), [], self.bankroll, soccer_parlay=soccer)
        games, wave_tables = [], text.split("## Cross-sport tickets", 1)[0].split("\n## ")[1:]
        sections = [part for part in text.split("\n## ")
                    if part.startswith(("Ticket ", "Soccer ranked", "NFL 3-Leg", "CBB 3-Leg"))]
        self.assertEqual(len(sections), 5)
        for section in sections + wave_tables:
            rows = [line for line in section.splitlines() if re.search(r"\d\d:\d\d [AP]M \|", line)]
            starts = [datetime.strptime(re.search(r"\d\d:\d\d [AP]M", line)[0], "%I:%M %p") for line in rows]
            self.assertEqual(starts, sorted(starts), section)
        for section in sections:
            games += re.findall(r"\| (\w+ @ T) \|", section)
        self.assertEqual(len(games), len(set(games)))
        self.assertGreaterEqual(len(games), 15)

    def test_morning_soccer_plays_are_sorted_in_wave_one(self):
        now = datetime(2026, 12, 14, 8, tzinfo=ET)
        plays = [leg("Soccer", f"Soc{hour} @ T", now.replace(hour=hour, minute=minute), "Over", 2.5, tier,
                     None, -200)
                 for hour, minute, tier in ((14, 0, "STRONG LEAN"), (9, 0, "TOP PRIORITY"),
                                            (11, 30, "STRONG LEAN"))]
        text = report(now, plays, [], self.bankroll)
        wave1 = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)[0]
        order = [wave1.index(name) for name in ("| 09:00 AM |", "| 11:30 AM |", "| 02:00 PM |")]
        self.assertEqual(order, sorted(order))
        self.assertEqual(wave1.count("| Soccer |"), 3)

    def test_started_picks_leave_the_slate(self):
        text = report(self.now, [self.nhl1], [], self.bankroll)
        self.assertLess(text.index("## Wave 1"),
                        text.index("## Cross-sport tickets"))
        refreshed = report(datetime(2026, 12, 14, 20, tzinfo=ET), [],
                           [], self.bankroll, text)
        self.assertNotIn("E @ F", refreshed)
        self.assertIn("**Total suggested risk** · $0.00", refreshed)

    def test_daily_grading_survives_refresh_without_creating_direction_locks(self):
        previous = (report(self.now, [], [], self.bankroll)
                    + "\n<!-- daily-grading:start -->\n## Daily grading\n"
                    "| Wave 3 | 07:00 PM | NBA | A @ B | Under 220 | $0.00 | LOSS |\n"
                    "<!-- daily-grading:end -->\n")
        rendered = report(self.now, [self.nba1], [], self.bankroll, previous)
        self.assertIn("<!-- daily-grading:start -->", rendered)
        self.assertNotIn("Pass (Direction locked to Under)", rendered)

    def test_stake_ratings_do_not_skip_strong_leans(self):
        top = [leg(sport, f"{sport} @ team", self.start, "Over", 40, "TOP PRIORITY", .7)
               for sport in ("NBA", "NFL", "CBB")]
        strong = leg("NFL", "I @ J", self.start, "Over", 40, "STRONG LEAN", .6)
        lean = leg("NBA", "K @ L", self.start, "Over", 210, "LEAN", .55)
        stakes = straight_stakes(top + [strong, self.nba1, self.nhl1, lean])
        self.assertEqual([stakes[id(row)][0] for row in top], [30, 25, 25])
        self.assertEqual(stakes[id(strong)][0], 15)
        self.assertEqual(stakes[id(self.nba1)][0], 15)
        self.assertEqual(stakes[id(self.nhl1)][0], 15)
        self.assertEqual(stakes[id(lean)][0], 0)

    def test_wave_table_excludes_started(self):
        previous = report(self.now, [self.nhl1], [], self.bankroll)
        later = datetime(2026, 12, 14, 20, tzinfo=ET)
        future = leg("NBA", "M @ N", datetime(2026, 12, 14, 21, tzinfo=ET),
                     "Over", 210.5, "PLAY", .7, -110)
        text = report(later, [future], [], self.bankroll, previous)
        table = text.split("## Wave 4", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| NBA | M @ N | Over 210.5 (main total unavailable) | -110 | 70.0% | PLAY | #1 | $15.00 |", table)
        self.assertNotIn("E @ F", table)
        self.assertIn("**Total suggested risk** · $15.00", text)
        self.assertNotIn("PLAY · STARTED", text)

    def test_nba_unders_are_paper_only_in_both_waves_and_parlays(self):
        early = leg("NBA", "Early Paper @ Team", self.start, "Under", 220, "TOP PRIORITY", .8, -110)
        late = leg("NBA", "Late Paper @ Team", datetime(2026, 12, 14, 21, tzinfo=ET),
                   "Under", 220, "PLAY", .7, -180)
        snapshot = {}
        text = report(self.now, [early, late, self.nba1, self.nhl1], [], self.bankroll, snapshot=snapshot)
        actionable, passed = text.split("## Passed selections", 1)
        self.assertNotIn("Early Paper @ Team", actionable)
        self.assertNotIn("Late Paper @ Team", actionable)
        self.assertIn("Early Paper @ Team", passed)
        self.assertIn("Late Paper @ Team", passed)
        self.assertEqual(passed.count("Pass (NBA Under: paper only)"), 2)
        self.assertNotIn(early, snapshot["active"])
        self.assertNotIn(late, snapshot["active"])
        self.assertTrue(all(early not in picks and late not in picks
                            for _, picks, _ in snapshot["parlays"]))
        self.assertIn("A @ B", actionable)
        self.assertIn("E @ F", actionable)

    def test_late_top_play_uses_30_dollars(self):
        top = leg("NHL", "Late Top @ Team", datetime(2026, 12, 14, 21, tzinfo=ET),
                  "Over", 6.5, "TOP PLAY", .6, -120)
        snapshot = {}
        text = report(self.now, [top], [], self.bankroll, snapshot=snapshot)
        wave4 = text.split("## Wave 4", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| -120 | 60.0% | TOP PLAY | #1 | $30.00 |", wave4)
        self.assertEqual(snapshot["allocated"][id(top)], 30)
        self.assertIn("**Total suggested risk** · $30.00", text)

    def test_waves_are_ranked_and_cap_includes_parlays(self):
        strong = leg("NFL", "I @ J", self.start, "Over", 40, "STRONG LEAN", .95, -110)
        top = leg("NFL", "K @ L", self.start, "Over", 40, "TOP PRIORITY", .5, -110)
        nba3 = leg("NBA", "M @ N", self.start, "Over", 210.5, "PLAY", .65, -110)
        text = report(self.now, [strong, self.nhl1, self.nba2, top, self.nba1, nba3],
                      [], self.bankroll)
        wave1 = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        wave2 = text.split("## Wave 2", 1)[1].split("## Wave 3", 1)[0]
        for name in ("K @ L", "A @ B", "M @ N", "C @ D", "E @ F", "I @ J"):
            self.assertIn(name, wave1)
        self.assertIn("I @ J | Over 40 (main total unavailable) | -110 | 95.0% | STRONG LEAN | #6 | $15.00", wave1)
        self.assertIn("**Total suggested risk** · $105.00 ($105.00 straights + $0.00 parlays", wave1)
        self.assertNotIn("I @ J", wave2)
        self.assertNotIn("**Parlay Stake**", text)

    def test_daily_cap_counts_all_waves_and_funded_parlays(self):
        now = datetime(2026, 12, 14, 10, tzinfo=ET)
        picks = [
            leg("NBA", f"Team {i} @ Opponent {i}",
                datetime(2026, 12, 14, 13 if i < 3 else 21, tzinfo=ET),
                "Over", 210.5, "TOP PRIORITY", .7, -110)
            for i in range(5)
        ]
        strong = leg("NBA", "Strong @ Opponent", self.start, "Over", 210.5, "STRONG LEAN", .7, -110)
        bankroll = dict(self.bankroll, challenge_balance=500)
        text = report(now, [*picks, strong], [], bankroll)
        self.assertIn("**Total suggested risk** · $145.00 ($145.00 straights + $0.00 parlays", text)
        self.assertNotIn("daily cap", text)

        nhl = leg("NHL", "Strong @ Opponent", self.start, "Over", 5.5, "STRONG LEAN", .7, -110)
        extra = [leg("NBA", f"Extra {i} @ Opponent", self.start, "Over", 210.5, "TOP PRIORITY", .7, -110)
                 for i in range(5)]
        text = report(now, [*picks, *extra, nhl], [], bankroll)
        self.assertIn("**Total suggested risk** · $275.00 ($270.00 straights + $5.00 parlays", text)
        self.assertIn("**WARNING: suggested risk is over your $250 daily cap.**", text)
        self.assertNotIn("suggested risk exceeds the challenge balance", text)

    def test_earlier_starts_break_rating_ties_before_probability_and_edge(self):
        now = datetime(2026, 12, 14, 13, tzinfo=ET)
        early = leg("CBB", "Early", datetime(2026, 12, 14, 14, 30, tzinfo=ET),
                    "Over", 150, "PLAY", .5, -110)
        evening = leg("CBB", "Evening", self.start, "Over", 150, "PLAY", .9, -110)
        late = leg("CBB", "Late", datetime(2026, 12, 14, 21, tzinfo=ET),
                   "Over", 150, "LEAN", .5, -110, 2.5)
        later = leg("CBB", "Later", datetime(2026, 12, 14, 22, tzinfo=ET),
                    "Over", 150, "LEAN", .9, -110, 4)
        top = leg("NBA", "Higher Tier", self.start, "Over", 210, "TOP PRIORITY", .5, -110)
        snapshot = {}
        text = report(now, [later, evening, late, early, top], [], self.bankroll, snapshot=snapshot)
        afternoon = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)[0]
        evening_wave = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("Early", afternoon)
        self.assertLess(evening_wave.index("| Higher Tier |"), evening_wave.index("| Evening |"))
        self.assertLess(evening_wave.index("| Late |"), evening_wave.index("| Later |"))
        self.assertEqual(snapshot["parlays"][0][1], [])

    def test_one_sport_cannot_fund_a_cross_sport_parlay(self):
        text = report(self.now, [self.nba1, self.nba2], [], self.bankroll)
        self.assertIn("Requires at least three qualifying priority/strong-lean or NHL Over 5.5 PLAY legs from two sports.", text)
        self.assertIn("**Total suggested risk** · $30.00 ($30.00 straights + $0.00 parlays", text)
        self.assertNotIn("**Parlay Stake**", text)

    def test_partial_parlay_funding_respects_balance(self):
        bankroll = dict(self.bankroll, challenge_balance=3)
        picks = [
            leg("NBA", "A", self.start, "Over", 210, "TOP PRIORITY", .7, -110),
            leg("NBA", "B", self.start, "Over", 210, "STRONG LEAN", .7, -110),
            leg("NHL", "C", self.start, "Over", 5.5, "TOP PLAY", .7, -110),
            leg("CBB", "D", self.start, "Over", 140, "LEAN", .7, -110, 3),
        ]
        text = report(self.now, picks, [], bankroll)
        self.assertIn("**Total suggested risk** · $75.00 ($70.00 straights + $5.00 parlays", text)
        self.assertIn("**WARNING: suggested risk exceeds the challenge balance", text)
        self.assertIn("**Parlay Stake** · $5.00", text)
        self.assertEqual(text.count("**Parlay Stake** · $5.00"), 1)

    def test_stakes_are_full_before_and_after_nine(self):
        early = [leg("NBA", f"Early{i} @ B", datetime(2026, 12, 14, 20, 59, tzinfo=ET),
                     "Over", 210.5, "TOP PRIORITY", .9 - i * .01, -110)
                 for i in range(5)]
        at_cutoff = leg("NBA", "At @ Nine", datetime(2026, 12, 14, 21, tzinfo=ET),
                        "Over", 210.5, "TOP PRIORITY", .95, -110)
        after = leg("NHL", "Late @ Game", datetime(2026, 12, 14, 22, tzinfo=ET),
                    "Over", 6.5, "STRONG LEAN", .6, -120)
        late_lean = leg("CBB", "Late @ Lean", datetime(2026, 12, 14, 22, tzinfo=ET),
                        "Over", 150, "LEAN", .6, -110, 3)
        text = report(self.now, [after, at_cutoff, *early, late_lean], [], self.bankroll)
        wave3, wave4 = text.split("## Wave 3", 1)[1].split("## Wave 4", 1)
        wave4 = wave4.split("**HOLD", 1)[0]
        self.assertIn("Early4 @ B", wave3)
        self.assertNotIn("Overflow", wave3)
        self.assertIn("**Total suggested risk** · $175.00 ($170.00 straights + $5.00 parlays", wave4)
        self.assertIn("| 09:00 PM | NBA | At @ Nine", wave4)
        self.assertIn("| -110 | 95.0% | TOP PRIORITY | #6 | $25.00 |", wave4)
        self.assertIn("| 10:00 PM | NHL | Late @ Game", wave4)
        self.assertIn("| 10:00 PM | CBB | Late @ Lean | Over 150 (main total unavailable) | -110 | 60.0% | LEAN | #8 | $0.00 (LEAN: parlay only)", wave4)

    def test_juice_cap_and_unpriced_picks_are_not_on_any_ticket(self):
        picks = [
            leg("NBA", "Boundary", self.start, "Over", 220, "PLAY", .7, -145),
            leg("NBA", "Expensive", self.start, "Over", 220, "PLAY", .7, -152),
            leg("NHL", "Late", datetime(2026, 12, 14, 21, tzinfo=ET), "Under", 6.5, "PLAY", .7, -190),
            leg("NFL", "Unpriced", self.start, "Over", 40, "PLAY", .7),
        ]
        text = report(self.now, picks, [], self.bankroll)
        actionable = text.split("## Passed selections", 1)[0]
        self.assertIn("Boundary", actionable)
        for name in ("Expensive", "Late", "Unpriced"):
            self.assertNotIn(f"| {name} |", actionable)
        self.assertIn("| NBA | Expensive | Over 220 (main total unavailable) | PLAY | — | -152 | Pass (Juice > -145) |", text)
        self.assertIn("| NHL | Late | Under 6.5 (main total unavailable) | PLAY | — | -190 | Pass (NHL Under: paper only) |", text)
        self.assertIn("Pass (Price unavailable)", text)

    def test_unpriced_cbb_is_conditional_on_card_and_parlay(self):
        cbb = leg("CBB", "CBB @ Team", self.start, "Over", 150, "LEAN", .6, edge=2.5)
        text = report(self.now, [cbb, self.nhl1], [], self.bankroll)
        flag = r"-140\* (Verify FanDuel >= -145)"
        wave = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("CBB @ Team", wave)
        self.assertIn(flag, wave)
        self.assertIn("$0.00 (LEAN: parlay only)", wave)
        self.assertIn("Requires at least three", text)
        self.assertNotIn("Pass (Price unavailable)", text)

    def test_cbb_known_expensive_price_is_not_replaced_by_estimate(self):
        cbb = leg("CBB", "Expensive", self.start, "Under", 150, "PLAY", .7, -152)
        text = report(self.now, [cbb, self.nhl1], [], self.bankroll)
        self.assertNotIn("| CBB | Expensive |", text.split("## Passed selections", 1)[0])
        self.assertIn("| CBB | Expensive | Under 150 (main total unavailable) | PLAY | — | -152 | Pass (Juice > -145) |", text)

    def test_juice_limit_depends_on_sport_direction_and_total(self):
        picks = [
            leg("NBA", "NBA over", self.start, "Over", 217, "PLAY", .7, -165, main_total=220),
            leg("CBB", "CBB under", self.start, "Under", 153, "PLAY", .7, -170, main_total=150),
            leg("CBB", "CBB over", self.start, "Over", 147, "PLAY", .7, -146, main_total=150),
            leg("NBA", "Alt too expensive", self.start, "Over", 217, "PLAY", .7, -171, main_total=220),
            leg("NHL", "Main boundary", self.start, "Over", 6, "PLAY", .7, -145, main_total=6),
            leg("NHL", "Main too expensive", self.start, "Over", 6, "PLAY", .7, -146, main_total=6),
            leg("NBA", "NBA main", self.start, "Over", 220, "PLAY", .7, -150, main_total=220),
            leg("CBB", "Wrong direction", self.start, "Under", 147, "PLAY", .7, -150, main_total=150),
            leg("CBB", "Different adjustment", self.start, "Over", 148, "PLAY", .7, -150, main_total=150),
            leg("NFL", "Other sport", self.start, "Over", 37, "PLAY", .7, -150, main_total=40),
        ]
        text = report(self.now, picks, [], self.bankroll)
        active, passed = text.split("## Passed selections", 1)
        passed = passed.split("<details>", 1)[0]
        for name in ("NBA over", "CBB under", "CBB over", "Main boundary"):
            self.assertIn(name, active)
            self.assertNotIn(name, passed)
        for name in ("Alt too expensive", "Main too expensive", "NBA main",
                     "Wrong direction", "Different adjustment", "Other sport"):
            self.assertNotIn(name, active)
            self.assertIn(name, passed)
        self.assertIn("-171 | Pass (Juice > -170)", passed)
        self.assertIn("-146 | Pass (Juice > -145)", passed)

    def test_under_direction_lock_persists_when_market_flips(self):
        under = leg("NBA", "A @ B", self.start, "Under", 220, "PLAY", .7, -152)
        over = leg("NBA", "A @ B", self.start, "Over", 214, "PLAY", .7, -110)
        first = report(self.now, [under], [], self.bankroll)
        self.assertIn("Pass (NBA Under: paper only)", first)
        second = report(self.now, [over], [], self.bankroll, first)
        self.assertIn("Pass (Direction locked to Under)", second)
        self.assertNotIn("| #1 |", second)
        third = report(self.now, [over], [], self.bankroll, second)
        self.assertIn("Pass (Direction locked to Under)", third)
        next_day = report(datetime(2026, 12, 15, 17, tzinfo=ET),
                          [leg("NBA", "A @ B", datetime(2026, 12, 15, 19, tzinfo=ET),
                               "Over", 214, "PLAY", .7, -110)], [], self.bankroll, third)
        self.assertNotIn("Pass (Direction locked to Under)", next_day)

    def test_cbb_leans_rank_by_edge_below_strong_lean(self):
        picks = [
            leg("CBB", "Small", self.start, "Over", 150, "LEAN", .9, -110, 2.5),
            leg("CBB", "Large", self.start, "Over", 150, "LEAN", .5, -110, 4),
            leg("CBB", "Below", self.start, "Over", 150, "LEAN", .9, -110, 2.49),
            leg("NBA", "Strong", self.start, "Over", 220, "STRONG LEAN", .5, -110),
        ]
        text = report(self.now, picks, [], self.bankroll)
        wave = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("Strong", wave)
        self.assertIn("Large", wave)
        self.assertIn("Small", wave)
        self.assertLess(wave.index("Large"), wave.index("Small"))
        self.assertNotIn("Below", text)
        self.assertIn("Ticket 2 · Secondary Non-Overlapping LEAN Parlay (2 legs)", text)

    def test_edges_in_both_waves_use_source_units_and_missing_values(self):
        early = leg("NFL", "Early", self.start, "Over", 40, "TOP PRIORITY", .7, -110, 3.8)
        late = leg("NHL", "Late", datetime(2026, 12, 14, 21, tzinfo=ET),
                   "Over", 6.5, "TOP PLAY", .6, -120, 3.797)
        text = report(self.now, [early, late, self.nba1], [], self.bankroll)
        wave1 = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        wave2 = text.split("## Wave 4", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| -110 | 70.0% | TOP PRIORITY | #1 | $30.00 |", wave1)
        self.assertIn("| -110 | 70.0% | PLAY | #3 | $15.00 |", wave1)
        self.assertIn("| -120 | 60.0% | TOP PLAY | #2 | $25.00 |", wave2)


if __name__ == "__main__":
    unittest.main()
