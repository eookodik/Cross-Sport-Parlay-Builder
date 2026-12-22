import unittest
from unittest.mock import patch
from datetime import datetime
import build_parlay as b
from grade_results import grade_rows, match_final, performance
from report_history import reconstruct


class WaveSources(unittest.TestCase):
    def test_wave_four_boundary_and_reconstruction(self):
        now = datetime(2026, 12, 20, 10, tzinfo=b.ET)
        rows = [
            b.leg("Soccer", name, now.replace(hour=hour, minute=minute),
                  "Over", 2.5, "STRONG LEAN", None, -240, main_total=2.5)
            for hour, minute, name in [(20, 59, "A @ B"), (21, 0, "C @ D"),
                                       (22, 30, "E @ F")]
        ]
        text = b.report(now, rows, [], b.load_bankroll())
        wave3 = text.split("## Wave 3", 1)[1].split("## Wave 4", 1)[0]
        wave4 = text.split("## Wave 4", 1)[1].split("## ", 1)[0]
        self.assertIn("A @ B", wave3)
        self.assertNotIn("C @ D", wave3)
        self.assertIn("C @ D", wave4)
        self.assertIn("E @ F", wave4)
        self.assertEqual({row["matchup"] for row in reconstruct([(now, text)])},
                         {"A @ B", "C @ D", "E @ F"})

    def test_missing_artifact(self):
        source = """# NBA daily picks · 2026-12-20
## PLAY and STRONG LEAN
- **PLAY** · Pistons @ Celtics Over 210.5 · 64.2%
## Full slate
| Tip ET | Matchup | Market Total | Over Rating | Actual Alt Price |
|---|---|---|---|---|
| 8:00 PM | Pistons @ Celtics | 213.5 | PLAY | — |
"""
        with patch.object(b, "nba_artifact", side_effect=OSError), patch.object(b, "contents", return_value=source.encode()):
            row, = b.nba("2026-12-20")
            self.assertEqual((row[2].hour, row[4], row[7]), (20, 210.5, None))
            self.assertAlmostEqual(row[6], .642)
            with self.assertRaises(b.PendingReport):
                b.nba("2026-12-21")

    def test_missing_archive(self):
        source = """# NHL V2.5 picks — 2026-12-20
| Start ET | Matchup | Side | FanDuel odds | 3-Way Win % | Decision |
|---|---|---|---|---|---|
| 5:00 PM | DAL @ WPG | Over 5.5 | -122 | 55.29% | PLAY |
"""
        with patch.object(b, "nhl_archive", side_effect=ValueError), patch.object(b, "contents", return_value=source.encode()):
            row, = b.nhl("2026-12-20")
            self.assertEqual((row[2].hour, row[4], row[7]), (17, 5.5, -122))
            with self.assertRaises(b.PendingReport):
                b.nhl("2026-12-21")

    def test_soccer_straights_use_new_funded_stakes(self):
        now = datetime(2026, 12, 20, 10, tzinfo=b.ET)
        rows = [b.leg("Soccer", name, now.replace(hour=hour), "Over", 2.5, "STRONG LEAN", None, -240, main_total=2.5)
                for hour, name in [(11, "Napoli @ Atalanta BC"), (15, "C @ D")]]
        text = b.report(now, rows, [], dict(b.load_bankroll(), challenge_balance=9))
        entries = reconstruct([(now, text)])
        self.assertEqual(len(entries), 2)
        self.assertTrue(all(entry["kind"] == "straight" for entry in entries))
        entry = next(entry for entry in entries if entry["matchup"] == "Napoli @ Atalanta BC")
        self.assertEqual(entry["stake"], "15.00")
        self.assertIn("**Total suggested risk** · $30.00", text)
        self.assertNotIn("Overflow", text)
        event = dict(date="2026-12-20T16:00:00Z", id=1, competitions=[dict(
            competitors=[dict(team=dict(displayName=name), score=score)
                         for name, score in [("Atalanta", 2), ("Napoli", 1)]],
            status=dict(type=dict(completed=True, name="STATUS_FULL_TIME")))])
        self.assertEqual(match_final(entry, [event], entry["date"])[0], "WIN")
        self.assertEqual(grade_rows([entry], "2026-12-21", get_events=lambda *_: [event]), [])
        self.assertEqual(entry["result"], "WIN")
        result = performance([entry])
        self.assertIn("| Paper recommendations | 0-0-0 |", result)
        self.assertIn("| Overall (straights + parlays) | 1-0-0 |", result)

    def test_props_do_not_flag_totals(self):
        text = b.report(datetime(2026, 12, 20, 10, tzinfo=b.ET), [], ["NHL props", "NBA props"], b.load_bankroll())
        self.assertNotIn("INCOMPLETE BOARD", text)
        self.assertIn("**Incomplete prop board** · NBA, NHL data unavailable.", text)
