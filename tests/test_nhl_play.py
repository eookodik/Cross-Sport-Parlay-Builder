import unittest
from datetime import datetime

from build_parlay import ET, bankroll_tier, leg, report, straight_stakes


class NHLPlayStakesTest(unittest.TestCase):
    def test_nhl_play_stake_is_limited_to_lower_tier(self):
        start = datetime(2026, 12, 14, 19, 30, tzinfo=ET)
        nhl = leg("NHL", "EDM @ MTL", start, "Under", 6.5, "PLAY", 0.5517, -128)
        nba = leg("NBA", "A @ B", start, "Over", 210.5, "PLAY", 0.6, -110)

        stakes = straight_stakes([nhl, nba], bankroll_tier(200)[1])
        self.assertEqual(stakes[id(nhl)][0], 15)
        self.assertEqual(stakes[id(nba)][0], 0)
        self.assertEqual(straight_stakes([nhl], bankroll_tier(400)[1])[id(nhl)][0], 0)

        bankroll = {
            "total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
            "first_goal": 1000, "stretch_goal": 1500,
        }
        rendered = report(datetime(2026, 12, 14, 17, tzinfo=ET), [nhl], [], bankroll)
        self.assertIn("| NHL | EDM @ MTL | Under 6.5 | PLAY | -128 | $15.00 |", rendered)
        self.assertIn("**Total Daily Risk** · $15.00", rendered)


if __name__ == "__main__":
    unittest.main()
