import unittest
from datetime import datetime
from unittest.mock import patch

from build_parlay import ET, leg, nhl, report, straight_stakes


class NHLPlayStakesTest(unittest.TestCase):
    def test_nhl_and_nba_play_stakes(self):
        start = datetime(2026, 12, 14, 19, 30, tzinfo=ET)
        nhl = leg("NHL", "EDM @ MTL", start, "Under", 6.5, "PLAY", 0.5517, -128)
        nba = leg("NBA", "A @ B", start, "Over", 210.5, "PLAY", 0.6, -110)

        stakes = straight_stakes([nhl, nba])
        self.assertEqual(stakes[id(nhl)][0], 15)
        self.assertEqual(stakes[id(nba)][0], 15)

        bankroll = {
            "total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
            "first_goal": 1000, "stretch_goal": 1500,
        }
        rendered = report(datetime(2026, 12, 14, 17, tzinfo=ET), [nhl], [], bankroll)
        self.assertIn("| NHL | EDM @ MTL | Under 6.5 (main total unavailable) | PLAY | -128 | $15.00 |", rendered)
        self.assertIn("| NHL | EDM @ MTL | Under 6.5 (main total unavailable) | PLAY | 55.2% | -128 | $15.00 |", rendered)
        self.assertIn("**Wave 1 initial risk** · $15.00", rendered)

    def test_nhl_top_play_is_not_promoted_to_top_priority(self):
        csv_data = (
            "date,market,away,home,start_et,line,over_tier,under_tier,"
            "over_three_way_win_probability,under_three_way_win_probability,over_american,under_american\n"
            "2026-12-14,fanduel_main,A,B,2026-12-14T19:00:00-05:00,6.5,"
            "TOP PLAY,PLAY,0.6,0.55,-110,-120\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[
                [{"name": "2026-12-14-1.csv", "path": "archive/slate.csv"}], csv_data]):
            picks = nhl("2026-12-14")
        self.assertEqual(len(picks), 1)
        self.assertEqual((picks[0][3], picks[0][5]), ("Under", "PLAY"))


if __name__ == "__main__":
    unittest.main()
