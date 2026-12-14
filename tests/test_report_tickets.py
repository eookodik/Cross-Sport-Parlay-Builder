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
        self.assertLess(text.index("## Straight Bets & Exact Stake Sizing"),
                        text.index("## Cross-sport tickets"))
        for previous in (text, text.replace("## Straight Bets & Exact Stake Sizing",
                                           "## Play Table")):
            with self.subTest(legacy="## Play Table" in previous):
                refreshed = report(datetime(2026, 12, 14, 20, tzinfo=ET), [],
                                   [], self.bankroll, previous)
                self.assertIn("| NHL | E @ F | Under 6.5 | PLAY · STARTED | -120 | $15.00 |",
                              refreshed)
                self.assertIn("**Total Daily Risk** · $15.00", refreshed)

    def test_stake_ratings_do_not_skip_strong_leans(self):
        top = [leg(sport, f"{sport} @ team", self.start, "Over", 40, "TOP PRIORITY", .7)
               for sport in ("NBA", "NFL", "CBB")]
        strong = leg("NFL", "I @ J", self.start, "Over", 40, "STRONG LEAN", .6)
        lean = leg("NBA", "K @ L", self.start, "Over", 210, "LEAN", .55)
        stakes = straight_stakes(top + [strong, self.nba1, self.nhl1, lean])
        self.assertEqual([stakes[id(row)][0] for row in top], [25, 25, 25])
        self.assertEqual(stakes[id(strong)][0], 15)
        self.assertEqual(stakes[id(self.nba1)][0], 25)
        self.assertEqual(stakes[id(self.nhl1)][0], 15)
        self.assertEqual(stakes[id(lean)][0], 0)

    def test_actionable_table_excludes_started_and_zero_stakes(self):
        previous = report(self.now, [self.nhl1], [], self.bankroll)
        later = datetime(2026, 12, 14, 20, tzinfo=ET)
        future = leg("NBA", "M @ N", datetime(2026, 12, 14, 21, tzinfo=ET),
                     "Over", 210.5, "PLAY", .7, -110)
        text = report(later, [future], [], self.bankroll, previous)
        table = text.split("## Actionable Bet Slip (Wagers Only)", 1)[1].split(
            "**Total Daily Risk**", 1)[0]
        self.assertIn("| NBA | M @ N | Over 210.5 | PLAY | 70.0% | -110 | $25.00 |", table)
        self.assertNotIn("E @ F", table)
        self.assertNotIn("$0.00", table)
        self.assertIn("**Total Daily Risk** · $40.00", text)
        self.assertIn("PLAY · STARTED", text)


if __name__ == "__main__":
    unittest.main()
