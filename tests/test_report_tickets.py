import io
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
        self.assertEqual(snapshot["allocated"][id(early)], 25)
        self.assertEqual(snapshot["allocated"][id(late_top)], 25)
        self.assertEqual(snapshot["allocated"][id(late_strong)], 15)
        self.assertIn("C @ D", wave2)
        self.assertNotIn(expensive, snapshot["active"])
        self.assertIn("Pass (Juice > -170)", text)
        self.assertIn(early, snapshot["parlays"][0][1])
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
        cbb = leg("CBB", "Priority", self.start, "Over", 140, "TOP PRIORITY", .7, -110)
        text = report(self.now, [nba, cbb, self.nhl1], ["NFL"], self.bankroll,
                      cbb_watchlist=[(self.start, "Watch", 140, 144.5, 4.5)], source_reads=reads)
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
                     self.start, "Over", 140, "PLAY", .7, -110)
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
        self.assertIn("E @ F", text)
        self.assertIn("CBB (WARNING:", text)

    def test_secondary_requires_two_distinct_leftover_legs(self):
        for legs in ([self.nba1, self.nhl1], [self.nba1, self.nba2, self.nhl1]):
            with self.subTest(legs=len(legs)):
                text = report(self.now, legs, [], self.bankroll)
                self.assertNotIn("## Ticket 2", text)
                self.assertNotIn("## Combined Ladder Reference", text)

        text = report(self.now, [self.nba1, self.nba2, self.nhl1, self.nhl2],
                      [], self.bankroll)
        self.assertIn("## Ticket 2 · Zero-Overlap Secondary Card (2 legs)", text)
        secondary = text.split("## Ticket 2", 1)[1].split("## Combined Ladder", 1)[0]
        self.assertIn("C @ D", secondary)
        self.assertIn("G @ H", secondary)
        self.assertNotIn("A @ B", secondary)
        self.assertNotIn("E @ F", secondary)
        self.assertIn("**Parlay Stake** · $3.00", secondary)

    def test_started_picks_survive_old_and_new_table_headings(self):
        text = report(self.now, [self.nhl1], [], self.bankroll)
        self.assertLess(text.index("## Wave 1"),
                        text.index("## Cross-sport tickets"))
        for previous in (text, text.replace("## Straight Bets & Exact Stake Sizing",
                                           "## Play Table")):
            with self.subTest(legacy="## Play Table" in previous):
                refreshed = report(datetime(2026, 12, 14, 20, tzinfo=ET), [],
                                   [], self.bankroll, previous)
                self.assertIn("| NHL | E @ F | Over 6.5 (main total unavailable) | PLAY · STARTED | -120 | $15.00 |",
                              refreshed)
                self.assertIn("**Initial pre-9 PM risk** · $0.00", refreshed)

    def test_stake_ratings_do_not_skip_strong_leans(self):
        top = [leg(sport, f"{sport} @ team", self.start, "Over", 40, "TOP PRIORITY", .7)
               for sport in ("NBA", "NFL", "CBB")]
        strong = leg("NFL", "I @ J", self.start, "Over", 40, "STRONG LEAN", .6)
        lean = leg("NBA", "K @ L", self.start, "Over", 210, "LEAN", .55)
        stakes = straight_stakes(top + [strong, self.nba1, self.nhl1, lean])
        self.assertEqual([stakes[id(row)][0] for row in top], [25, 25, 25])
        self.assertEqual(stakes[id(strong)][0], 15)
        self.assertEqual(stakes[id(self.nba1)][0], 15)
        self.assertEqual(stakes[id(self.nhl1)][0], 15)
        self.assertEqual(stakes[id(lean)][0], 15)

    def test_wave_table_excludes_started(self):
        previous = report(self.now, [self.nhl1], [], self.bankroll)
        later = datetime(2026, 12, 14, 20, tzinfo=ET)
        future = leg("NBA", "M @ N", datetime(2026, 12, 14, 21, tzinfo=ET),
                     "Over", 210.5, "PLAY", .7, -110)
        text = report(later, [future], [], self.bankroll, previous)
        table = text.split("## Wave 2", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| NBA | M @ N | Over 210.5 (main total unavailable) | PLAY | 70.0% | Unavailable | -110 | $15.00 |", table)
        self.assertNotIn("E @ F", table)
        self.assertIn("**Initial pre-9 PM risk** · $0.00", text)
        self.assertIn("PLAY · STARTED", text)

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

    def test_late_top_play_uses_25_dollars(self):
        top = leg("NHL", "Late Top @ Team", datetime(2026, 12, 14, 21, tzinfo=ET),
                  "Over", 6.5, "TOP PLAY", .6, -120)
        snapshot = {}
        text = report(self.now, [top], [], self.bankroll, snapshot=snapshot)
        wave2 = text.split("## Wave 2", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| TOP PLAY | 60.0% | Unavailable | -120 | $25.00 |", wave2)
        self.assertEqual(snapshot["allocated"][id(top)], 25)
        self.assertIn("**Initial pre-9 PM risk** · $0.00", text)

    def test_waves_are_ranked_and_cap_includes_parlays(self):
        strong = leg("NFL", "I @ J", self.start, "Over", 40, "STRONG LEAN", .95, -110)
        top = leg("NFL", "K @ L", self.start, "Over", 40, "TOP PRIORITY", .5, -110)
        nba3 = leg("NBA", "M @ N", self.start, "Over", 210.5, "PLAY", .65, -110)
        text = report(self.now, [strong, self.nhl1, self.nba2, top, self.nba1, nba3],
                      [], self.bankroll)
        wave1 = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        wave2 = text.split("## Wave 2", 1)[1].split("## Wave 3", 1)[0]
        self.assertIn("| #1 | 07:00 PM | NFL | K @ L", wave1)
        self.assertIn("| #2 | 07:00 PM | NBA | A @ B", wave1)
        self.assertIn("| #3 | 07:00 PM | NBA | M @ N", wave1)
        self.assertIn("| #4 | 07:00 PM | NBA | C @ D", wave1)
        self.assertIn("| #5 | 07:00 PM | NHL | E @ F", wave1)
        self.assertNotIn("I @ J", wave1)
        self.assertIn("I @ J", text.split("## Early Slate Cap Overflow ($0)", 1)[1])
        self.assertIn("**Initial pre-9 PM risk** · $91.00 ($85.00 straights + $6.00 parlays", wave1)
        self.assertNotIn("I @ J", wave2)
        self.assertIn("**Parlay Stake** · $3.00", text)

    def test_earlier_starts_break_rating_ties_before_probability_and_edge(self):
        now = datetime(2026, 12, 14, 13, tzinfo=ET)
        early = leg("CBB", "Early", datetime(2026, 12, 14, 14, 30, tzinfo=ET),
                    "Over", 140, "PLAY", .5, -110)
        evening = leg("CBB", "Evening", self.start, "Over", 140, "PLAY", .9, -110)
        late = leg("CBB", "Late", datetime(2026, 12, 14, 21, tzinfo=ET),
                   "Over", 140, "LEAN", .5, -110, 2.5)
        later = leg("CBB", "Later", datetime(2026, 12, 14, 22, tzinfo=ET),
                    "Over", 140, "LEAN", .9, -110, 4)
        top = leg("NBA", "Higher Tier", self.start, "Over", 210, "TOP PRIORITY", .5, -110)
        snapshot = {}
        text = report(now, [later, evening, late, early, top], [], self.bankroll, snapshot=snapshot)
        afternoon = text.split("## Wave 2", 1)[1].split("## Wave 3", 1)[0]
        evening_wave = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("Early", afternoon)
        self.assertLess(evening_wave.index("| Higher Tier |"), evening_wave.index("| Evening |"))
        self.assertLess(evening_wave.index("| Late |"), evening_wave.index("| Later |"))
        self.assertIn(early, snapshot["parlays"][0][1])
        self.assertNotIn(evening, snapshot["parlays"][0][1])

    def test_one_sport_cannot_fund_a_cross_sport_parlay(self):
        text = report(self.now, [self.nba1, self.nba2], [], self.bankroll)
        self.assertIn("Requires qualifying legs from at least two sports.", text)
        self.assertIn("**Initial pre-9 PM risk** · $30.00 ($30.00 straights + $0.00 parlays", text)
        self.assertNotIn("**Parlay Stake**", text)

    def test_partial_parlay_funding_respects_balance(self):
        bankroll = dict(self.bankroll, challenge_balance=3)
        text = report(self.now, [self.nba1, self.nba2, self.nhl1, self.nhl2], [], bankroll)
        self.assertIn("**Initial pre-9 PM risk** · $3.00 ($0.00 straights + $3.00 parlays", text)
        self.assertIn("**Parlays not funded: the challenge balance is insufficient.**", text)
        self.assertIn("**Parlay Stake** · $3.00", text)
        self.assertIn("**Parlay Stake** · $0.00", text)

    def test_wave_boundaries_and_cap_overflow(self):
        early = [leg("NBA", f"Early{i} @ B", datetime(2026, 12, 14, 20, 59, tzinfo=ET),
                     "Over", 210.5, "TOP PRIORITY", .9 - i * .01, -110)
                 for i in range(5)]
        at_cutoff = leg("NBA", "At @ Nine", datetime(2026, 12, 14, 21, tzinfo=ET),
                        "Over", 210.5, "TOP PRIORITY", .95, -110)
        after = leg("NHL", "Late @ Game", datetime(2026, 12, 14, 22, tzinfo=ET),
                    "Over", 6.5, "STRONG LEAN", .6, -120)
        text = report(self.now, [after, at_cutoff, *early], [], self.bankroll)
        wave1 = text.split("## Wave 3", 1)[1].split("## Early Slate Cap Overflow", 1)[0]
        wave2 = wave1
        self.assertNotIn("Early4 @ B", wave1)
        self.assertNotIn("$0.00 (Cap Overflow)", wave1)
        overflow = text.split("## Early Slate Cap Overflow ($0)", 1)[1].split("## Straight Bets", 1)[0]
        self.assertIn("Early4 @ B", overflow)
        self.assertIn("$0.00 (Cap Overflow)", overflow)
        self.assertNotIn("At @ Nine", overflow)
        self.assertNotIn("Late @ Game", overflow)
        self.assertNotIn("Early4 @ B", wave2)
        self.assertIn("**Initial pre-9 PM risk** · $78.00", wave1)
        self.assertIn("| #4 | 09:00 PM | NBA | At @ Nine", wave2)
        self.assertIn("| TOP PRIORITY | 95.0% | Unavailable | -110 | $15.00 |", wave2)
        self.assertIn("| #5 | 10:00 PM | NHL | Late @ Game", wave2)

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
        cbb = leg("CBB", "CBB @ Team", self.start, "Over", 140, "LEAN", .6, edge=2.5)
        text = report(self.now, [cbb, self.nhl1], [], self.bankroll)
        flag = r"-140\* (Verify FanDuel >= -145)"
        wave = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        straight = text.split("## Straight Bets", 1)[1].split("## Cross-sport tickets", 1)[0]
        ticket = text.split("## Ticket 1", 1)[1].split("<details>", 1)[0]
        self.assertNotIn("CBB @ Team", wave)
        for section in (straight, ticket):
            self.assertIn("CBB @ Team", section)
            self.assertIn(flag, section)
        self.assertIn("$0.00 (LEAN: no Wave 1 straight)", straight)
        self.assertIn(r"**Combined Odds** · +214 (3.14 decimal)\*", ticket)
        self.assertNotIn("Pass (Price unavailable)", text)

    def test_cbb_known_expensive_price_is_not_replaced_by_estimate(self):
        cbb = leg("CBB", "Expensive", self.start, "Under", 140, "PLAY", .7, -152)
        text = report(self.now, [cbb, self.nhl1], [], self.bankroll)
        self.assertNotIn("| CBB | Expensive |", text.split("## Passed selections", 1)[0])
        self.assertIn("| CBB | Expensive | Under 140 (main total unavailable) | PLAY | — | -152 | Pass (Juice > -145) |", text)

    def test_juice_limit_depends_on_sport_direction_and_total(self):
        picks = [
            leg("NBA", "NBA over", self.start, "Over", 217, "PLAY", .7, -165, main_total=220),
            leg("CBB", "CBB under", self.start, "Under", 143, "PLAY", .7, -170, main_total=140),
            leg("CBB", "CBB over", self.start, "Over", 137, "PLAY", .7, -146, main_total=140),
            leg("NBA", "Alt too expensive", self.start, "Over", 217, "PLAY", .7, -171, main_total=220),
            leg("NHL", "Main boundary", self.start, "Over", 6, "PLAY", .7, -145, main_total=6),
            leg("NHL", "Main too expensive", self.start, "Over", 6, "PLAY", .7, -146, main_total=6),
            leg("NBA", "NBA main", self.start, "Over", 220, "PLAY", .7, -150, main_total=220),
            leg("CBB", "Wrong direction", self.start, "Under", 137, "PLAY", .7, -150, main_total=140),
            leg("CBB", "Different adjustment", self.start, "Over", 138, "PLAY", .7, -150, main_total=140),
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
            leg("CBB", "Small", self.start, "Over", 140, "LEAN", .9, -110, 2.5),
            leg("CBB", "Large", self.start, "Over", 140, "LEAN", .5, -110, 4),
            leg("CBB", "Below", self.start, "Over", 140, "LEAN", .9, -110, 2.49),
            leg("NBA", "Strong", self.start, "Over", 220, "STRONG LEAN", .5, -110),
        ]
        text = report(self.now, picks, [], self.bankroll)
        wave = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("Strong", wave)
        self.assertNotIn("Large", wave)
        self.assertNotIn("Small", wave)
        reference = text.split("<summary>Full qualifying board", 1)[1]
        self.assertLess(reference.index("Large"), reference.index("Small"))
        self.assertNotIn("Below", text)
        self.assertIn("Ticket 1 · Primary Cross-Sport Core (2 legs)", text)

    def test_edges_in_both_waves_use_source_units_and_missing_values(self):
        early = leg("NFL", "Early", self.start, "Over", 40, "TOP PRIORITY", .7, -110, 3.8)
        late = leg("NHL", "Late", datetime(2026, 12, 14, 21, tzinfo=ET),
                   "Over", 6.5, "TOP PLAY", .6, -120, 3.797)
        text = report(self.now, [early, late, self.nba1], [], self.bankroll)
        wave1 = text.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        wave2 = wave1
        self.assertIn("| Win % | Edge | Odds |", wave1)
        self.assertIn("| 70.0% | +3.8 pts | -110 | $25.00 |", wave1)
        self.assertIn("| 70.0% | Unavailable | -110 | $15.00 |", wave1)
        self.assertIn("| 60.0% | +3.797 pp | -120 | $25.00 |", wave2)


if __name__ == "__main__":
    unittest.main()
