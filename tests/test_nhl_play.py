import unittest
from datetime import datetime
from unittest.mock import patch

from build_parlay import ET, leg, nhl, ranking, report, straight_stakes


class NHLPlayStakesTest(unittest.TestCase):
    def test_qualifying_over_55_is_promoted_and_funded_at_25(self):
        data = (
            "date,market,away,home,start_et,line,over_tier,under_tier,"
            "over_three_way_win_probability,under_three_way_win_probability,over_american,under_american,"
            "over_model_gap_pp,under_model_gap_pp\n"
            "2026-12-14,fanduel_main,A,B,2026-12-14T21:00:00-05:00,5.5,"
            "PLAY,PLAY,0.6,0.4,-110,-110,3.0,1.0\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[
                [{"name": "2026-12-14-1.csv", "path": "archive/slate.csv"}], data]):
            picks = nhl("2026-12-14")
        self.assertEqual([(row[3], row[5]) for row in picks], [("Over", "TOP PRIORITY"), ("Under", "PLAY")])
        state = {}
        bankroll = {"total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
                    "first_goal": 1000, "stretch_goal": 1500}
        report(datetime(2026, 12, 14, 17, tzinfo=ET), [picks[0]], [], bankroll, snapshot=state)
        self.assertEqual(state["allocated"][id(picks[0])], 25)
        self.assertNotIn(picks[1], state["active"])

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
        self.assertIn("| NHL | EDM @ MTL | Under 6.5 (main total unavailable) | PLAY |", rendered)
        self.assertIn("Pass (NHL Under: paper only)", rendered)
        self.assertIn("**Initial pre-9 PM risk** · $0.00", rendered)

    def test_nhl_top_play_and_literal_top_priority_rank_before_play(self):
        csv_data = (
            "date,market,away,home,start_et,line,over_tier,under_tier,"
            "over_three_way_win_probability,under_three_way_win_probability,over_american,under_american,"
            "over_model_gap_pp,under_model_gap_pp\n"
            "2026-12-14,fanduel_main,A,B,2026-12-14T19:00:00-05:00,6.5,"
            "TOP PLAY,PLAY,0.6,0.65,-110,-120,3.797,-1.23\n"
            "2026-12-14,fanduel_main,C,D,2026-12-14T19:30:00-05:00,5.5,"
            "PASS,TOP PRIORITY,0.4,0.57,110,-115,,2.14\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[
                [{"name": "2026-12-14-1.csv", "path": "archive/slate.csv"}], csv_data]):
            picks = nhl("2026-12-14")
        self.assertEqual([(p[3], p[5], p[8]) for p in picks],
                         [("Over", "TOP PLAY", 3.797), ("Under", "PLAY", -1.23),
                          ("Under", "TOP PRIORITY", 2.14)])
        self.assertEqual([p[5] for p in sorted(picks, key=ranking)],
                         ["TOP PLAY", "TOP PRIORITY", "PLAY"])
        stakes = straight_stakes(picks)
        self.assertEqual([stakes[id(p)][0] for p in picks], [25, 15, 25])
        nba = leg("NBA", "X @ Y", datetime(2026, 12, 14, 20, tzinfo=ET),
                  "Over", 210, "PLAY", .7, -110)
        bankroll = {
            "total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
            "first_goal": 1000, "stretch_goal": 1500,
        }
        rendered = report(datetime(2026, 12, 14, 17, tzinfo=ET),
                          [picks[0], picks[2], nba], [], bankroll)
        wave1 = rendered.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("| NHL | A @ B | Over 6.5 (Main) | TOP PLAY | +3.8 pp | -110 | $25.00 |", wave1)
        self.assertLess(wave1.index("A @ B"), wave1.index("X @ Y"))
        ticket = rendered.split("## Ticket 1", 1)[1]
        self.assertIn("Requires at least three", ticket)

    def test_nhl_edge_uses_push_adjusted_model_minus_break_even(self):
        csv_data = (
            "date,market,away,home,start_et,line,over_tier,under_tier,"
            "over_three_way_win_probability,under_three_way_win_probability,over_american,under_american,"
            "p_over,p_under,p_push,over_model_gap_pp,under_model_gap_pp\n"
            "2026-12-14,fanduel_main,A,B,2026-12-14T19:00:00-05:00,6.5,"
            "PLAY,PLAY,0.6,0.55,-100,-100,0.6,0.3,0.1,-16.6666667,16.6666667\n"
        ).encode()
        with patch("build_parlay.contents", side_effect=[
                [{"name": "2026-12-14-1.csv", "path": "archive/slate.csv"}], csv_data]):
            picks = nhl("2026-12-14")
        self.assertAlmostEqual(picks[0][8], 16.6666667)
        self.assertAlmostEqual(picks[1][8], -16.6666667)
        bankroll = {
            "total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
            "first_goal": 1000, "stretch_goal": 1500,
        }
        rendered = report(datetime(2026, 12, 14, 17, tzinfo=ET), [picks[0]], [], bankroll)
        wave = rendered.split("## Wave 3", 1)[1].split("**HOLD", 1)[0]
        self.assertIn("+16.7 pp", wave)

    def test_top_play_respects_wave1_cap_at_25_dollars(self):
        start = datetime(2026, 12, 14, 19, tzinfo=ET)
        picks = [leg("NHL", f"Team{i} @ B", start, "Over", 5.5, "TOP PLAY", .7, -110)
                 for i in range(5)]
        bankroll = {
            "total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
            "first_goal": 1000, "stretch_goal": 1500,
        }
        rendered = report(datetime(2026, 12, 14, 17, tzinfo=ET), picks, [], bankroll)
        self.assertIn("**Initial pre-9 PM risk** · $100.00", rendered)
        self.assertIn("Team4 @ B | Over 5.5 (main total unavailable) | TOP PLAY | Unavailable | -110 | $0.00 (Cap Overflow)", rendered)


if __name__ == "__main__":
    unittest.main()
