import unittest
from datetime import datetime

from build_parlay import ET, leg, report, straight_stakes


class NHLPlayStakesTest(unittest.TestCase):
    def test_nhl_and_nba_play_stakes(self):
        start = datetime(2026, 12, 14, 19, 30, tzinfo=ET)
        nhl = leg("NHL", "EDM @ MTL", start, "Under", 6.5, "PLAY", 0.5517, -128)
        nba = leg("NBA", "A @ B", start, "Over", 210.5, "PLAY", 0.6, -110)

        stakes = straight_stakes([nhl, nba])
        self.assertEqual(stakes[id(nhl)][0], 15)
        self.assertEqual(stakes[id(nba)][0], 25)

        bankroll = {
            "total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
            "first_goal": 1000, "stretch_goal": 1500,
        }
        rendered = report(datetime(2026, 12, 14, 17, tzinfo=ET), [nhl], [], bankroll)
        self.assertIn("| NHL | EDM @ MTL | Under 6.5 | PLAY | -128 | $15.00 |", rendered)
        self.assertIn("| NHL | EDM @ MTL | Under 6.5 | PLAY | 55.2% | -128 | $15.00 |", rendered)
        self.assertIn("**Wave 1 initial risk** · $15.00", rendered)


if __name__ == "__main__":
    unittest.main()
