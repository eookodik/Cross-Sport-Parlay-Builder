import unittest
from datetime import datetime

from build_parlay import ET, leg, report, straight_stakes


class ReportTicketsTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 14, 17, tzinfo=ET)
        self.start = datetime(2026, 12, 14, 19, tzinfo=ET)
        self.bankroll = {
            "total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
            "first_goal": 1000, "stretch_goal": 1500,
        }
        self.nba1 = leg("NBA", "A @ B", self.start, "Over", 210.5, "PLAY", 0.7, -110)
        self.nba2 = leg("NBA", "C @ D", self.start, "Under", 215.5, "PLAY", 0.6, -110)
        self.nhl1 = leg("NHL", "E @ F", self.start, "Under", 6.5, "PLAY", 0.6, -120)
        self.nhl2 = leg("NHL", "G @ H", self.start, "Over", 5.5, "PLAY", 0.55, -110)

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
                self.assertIn("| NHL | E @ F | Under 6.5 (main total unavailable) | PLAY · STARTED | -120 | $15.00 |",
                              refreshed)
                self.assertIn("**Wave 1 initial risk** · $0.00", refreshed)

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
        self.assertEqual(stakes[id(lean)][0], 0)

    def test_wave_table_excludes_started(self):
        previous = report(self.now, [self.nhl1], [], self.bankroll)
        later = datetime(2026, 12, 14, 20, tzinfo=ET)
        future = leg("NBA", "M @ N", datetime(2026, 12, 14, 21, tzinfo=ET),
                     "Over", 210.5, "PLAY", .7, -110)
        text = report(later, [future], [], self.bankroll, previous)
        table = text.split("## Wave 2", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| NBA | M @ N | Over 210.5 (main total unavailable) | PLAY | 70.0% | -110 | $15.00 |", table)
        self.assertNotIn("E @ F", table)
        self.assertIn("**Wave 1 initial risk** · $0.00", text)
        self.assertIn("PLAY · STARTED", text)

    def test_waves_are_ranked_and_cap_includes_parlays(self):
        strong = leg("NFL", "I @ J", self.start, "Over", 40, "STRONG LEAN", .95)
        top = leg("NFL", "K @ L", self.start, "Over", 40, "TOP PRIORITY", .5)
        nba3 = leg("NBA", "M @ N", self.start, "Over", 210.5, "PLAY", .65, -110)
        text = report(self.now, [strong, self.nhl1, self.nba2, top, self.nba1, nba3],
                      [], self.bankroll)
        wave1 = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)[0]
        wave2 = text.split("## Wave 2", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| #1 | 07:00 PM | NFL | K @ L", wave1)
        self.assertIn("| #2 | 07:00 PM | NBA | A @ B", wave1)
        self.assertIn("| #3 | 07:00 PM | NBA | M @ N", wave1)
        self.assertIn("| #4 | 07:00 PM | NBA | C @ D", wave1)
        self.assertIn("| #5 | 07:00 PM | NHL | E @ F", wave1)
        self.assertNotIn("I @ J", wave1)
        self.assertIn("I @ J", text.split("## Not Recommended (Cap Reached)", 1)[1])
        self.assertIn("**Wave 1 initial risk** · $91.00 ($85.00 straights + $6.00 parlays", wave1)
        self.assertNotIn("I @ J", wave2)
        self.assertIn("**Parlay Stake** · $3.00", text)

    def test_one_sport_cannot_fund_a_cross_sport_parlay(self):
        text = report(self.now, [self.nba1, self.nba2], [], self.bankroll)
        self.assertIn("Requires qualifying legs from at least two sports.", text)
        self.assertIn("**Wave 1 initial risk** · $30.00 ($30.00 straights + $0.00 parlays", text)
        self.assertNotIn("**Parlay Stake**", text)

    def test_partial_parlay_funding_respects_balance(self):
        bankroll = dict(self.bankroll, challenge_balance=3)
        text = report(self.now, [self.nba1, self.nba2, self.nhl1, self.nhl2], [], bankroll)
        self.assertIn("**Wave 1 initial risk** · $3.00 ($0.00 straights + $3.00 parlays", text)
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
                    "Under", 6.5, "STRONG LEAN", .6, -120)
        text = report(self.now, [after, at_cutoff, *early], [], self.bankroll)
        wave1 = text.split("## Wave 1", 1)[1].split("## Wave 2", 1)[0]
        wave2 = text.split("## Wave 2", 1)[1].split("**HOLD", 1)[0]
        self.assertNotIn("Early4 @ B", wave1)
        self.assertNotIn("$0.00 (Cap Overflow)", wave1)
        self.assertIn("## Not Recommended (Cap Reached)", text)
        self.assertIn("Early4 @ B", text.split("## Not Recommended (Cap Reached)", 1)[1])
        self.assertIn("**Wave 1 initial risk** · $78.00", wave1)
        self.assertNotIn("At @ Nine", wave1)
        self.assertIn("| #6 | 09:00 PM | NBA | At @ Nine", wave2)
        self.assertIn("| TOP PRIORITY | 95.0% | -110 | $15.00 |", wave2)
        self.assertIn("| #7 | 10:00 PM | NHL | Late @ Game", wave2)


if __name__ == "__main__":
    unittest.main()
