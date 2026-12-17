import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from build_parlay import ET, leg, report
from grade_results import grade_rows, match_final, performance
from picks_tracker import blank_row, era, load_log, snapshot_leg, update_snapshot


def event(first, second, scores, *, completed=True, event_id="123"):
    return {"id": event_id, "date": "2026-12-17T00:00:00Z",
            "competitions": [{"status": {"type": {"completed": completed,
                                                    "name": "STATUS_FINAL" if completed else "STATUS_IN_PROGRESS"}},
                              "competitors": [
                                  {"team": {"displayName": first}, "score": str(scores[0])},
                                  {"team": {"displayName": second}, "score": str(scores[1])}]}]}


class TrackingTest(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "log.csv"
        self.now = datetime(2026, 12, 16, 17, tzinfo=ET)
        self.bankroll = {"total_account": 540, "safe_reserve": 340, "challenge_balance": 200,
                         "first_goal": 1000, "stretch_goal": 1500}

    def snapshot(self, now, picks, missing=()):
        state = {}
        report(now, picks, missing, self.bankroll, snapshot=state)
        update_snapshot(now, state, missing, self.path)
        return load_log(self.path)

    def test_upsert_freeze_remove_overflow_and_failed_source(self):
        nba = leg("NBA", "A @ B", self.now + timedelta(hours=2), "Over", 210, "PLAY", .7, -150,
                  main_total=213)
        overflow = [leg("CBB", f"Team{i} vs TeamZ", self.now + timedelta(hours=2),
                        "Over", 140, "TOP PRIORITY", .7, -110) for i in range(5)]
        rows = self.snapshot(self.now, [nba, *overflow])
        self.assertEqual(len([r for r in rows if r["kind"] == "straight"]), 4)
        self.assertTrue(all(r["era"] == "v2_live_rules" for r in rows))
        later_nba = leg("NBA", "A @ B", self.now + timedelta(hours=2), "Over", 211,
                        "PLAY", .7, -155, main_total=214)
        rows = self.snapshot(self.now + timedelta(minutes=5), [later_nba])
        straight = [r for r in rows if r["kind"] == "straight"]
        self.assertEqual(len(straight), 1)
        self.assertEqual((straight[0]["line"], straight[0]["odds"]), ("211.0", "-155.0"))
        rows = self.snapshot(self.now + timedelta(minutes=10), [], missing=("NBA",))
        self.assertEqual(len([r for r in rows if r["kind"] == "straight"]), 1)
        rows = self.snapshot(self.now + timedelta(hours=3), [])
        self.assertEqual(len([r for r in rows if r["kind"] == "straight"]), 1)
        self.assertEqual(era("2026-12-15"), "v1_setup_bugs")

    def test_parlay_freezes_then_later_suggestion_gets_new_key(self):
        nba = leg("NBA", "A @ B", self.now + timedelta(hours=1), "Over", 210, "PLAY", .7, -110)
        nhl = leg("NHL", "C @ D", self.now + timedelta(hours=3), "Over", 5.5, "PLAY", .7, -120)
        late = leg("NBA", "E @ F", self.now + timedelta(hours=4), "Over", 220, "PLAY", .7, -110)
        rows = self.snapshot(self.now, [nba, nhl])
        first = next(row for row in rows if row["kind"] == "parlay")
        self.snapshot(self.now + timedelta(minutes=10), [nba, nhl])
        rows = self.snapshot(self.now + timedelta(hours=2), [nhl, late])
        tickets = [row for row in rows if row["kind"] == "parlay"]
        self.assertEqual(len(tickets), 2)
        self.assertEqual(first, next(row for row in tickets if row["game_id"] == first["game_id"]))
        self.assertEqual(len({row["game_id"] for row in tickets}), 2)
        self.snapshot(self.now + timedelta(hours=2, minutes=5), [nhl, late])
        self.assertEqual(len([row for row in load_log(self.path) if row["kind"] == "parlay"]), 2)

    def test_snapshot_matches_report_and_skips_zero_stakes(self):
        picks = [leg("CBB", f"A{i} vs B{i}", self.now + timedelta(hours=1),
                     "Over", 140, "TOP PRIORITY", .7, -110) for i in range(5)]
        state = {}
        text = report(self.now, picks, [], self.bankroll, snapshot=state)
        update_snapshot(self.now, state, path=self.path)
        rows = load_log(self.path)
        self.assertEqual(len(rows), 4)
        self.assertIn("A4 vs B4", text.split("## Early Slate Cap Overflow", 1)[1])
        self.assertNotIn("A4 vs B4", {r["matchup"] for r in rows})


class GradingTest(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 12, 16, 19, tzinfo=ET)
        self.nba = snapshot_leg(leg("NBA", "A @ B", self.start, "Over", 210,
                                    "PLAY", .7, -150))
        self.nhl = snapshot_leg(leg("NHL", "C @ D", self.start, "Under", 6,
                                    "TOP PLAY", .7, -120))

    def straight(self, leg):
        return blank_row(date="2026-12-16", kind="straight", stake="15.00",
                         era="v2_live_rules", provenance="live_snapshot", **leg)

    def test_score_matching_requires_unique_final_and_supports_aliases(self):
        good = event("Team Alpha", "Team Beta", (110, 110))
        good["competitions"][0]["competitors"][0]["team"]["abbreviation"] = "A"
        good["competitions"][0]["competitors"][1]["team"]["nickname"] = "B"
        self.assertEqual(match_final(self.nba, [good], "2026-12-16")[0], "WIN")
        self.assertIsNone(match_final(self.nba, [good, good], "2026-12-16"))
        self.assertIsNone(match_final(self.nba, [event("A", "B", (110, 110), completed=False)], "2026-12-16"))
        self.assertIsNone(match_final(self.nba, [good], "2026-12-17"))

    def test_grading_push_parlay_profit_and_idempotence(self):
        rows = [self.straight(self.nba), self.straight(self.nhl),
                blank_row(date="2026-12-16", game_id="parlay:1:1", kind="parlay",
                          stake="3.00", era="v2_live_rules", odds_source="verified",
                          legs=json.dumps([self.nba, self.nhl]))]
        events = {"NBA": [event("A", "B", (110, 110))],
                  "NHL": [event("C", "D", (3, 3))]}
        calls = []
        def fetch(sport, day):
            calls.append((sport, day))
            return events[sport]
        self.assertEqual(grade_rows(rows, "2026-12-17", fetch), [])
        self.assertEqual([r["result"] for r in rows], ["WIN", "PUSH", "WIN"])
        self.assertEqual([r["profit_dollars"] for r in rows], ["10.00", "0.00", "2.00"])
        self.assertEqual(rows[0]["profit_units"], "0.6667")
        self.assertEqual(len(calls), 2)
        self.assertEqual(grade_rows(rows, "2026-12-17", fetch), [])
        self.assertEqual(len(calls), 2)
        summary = performance(rows)
        self.assertIn("| Overall (straights + parlays) | 2-0-1 | 100.0% |", summary)
        self.assertIn("| Overall straights | 1-0-1 | 100.0% |", summary)
        self.assertIn("| Parlays | 1-0-0 | 100.0% |", summary)
        self.assertIn("| All (includes estimates) | $33.00 | $12.00", summary)
        self.assertIn("**Last grading run** · 2026-12-17 08:30 AM EST",
                      performance(rows, datetime(2026, 12, 17, 8, 30, tzinfo=ET)))

    def test_losses_estimates_future_rows_and_unavailable_scores(self):
        losing = self.straight(self.nba)
        losing["odds_source"] = "estimated"
        future = dict(losing, date="2026-12-17", game_id="future")
        errors = grade_rows([losing, future], "2026-12-17",
                            lambda sport, day: [event("A", "B", (90, 90))])
        self.assertEqual(errors, [])
        self.assertEqual((losing["result"], losing["profit_dollars"]), ("LOSS", "-15.00"))
        self.assertEqual(future["result"], "")
        self.assertIn("Estimated prices | $15.00 | $-15.00", performance([losing, future]))
        pending = self.straight(self.nhl)
        with patch("grade_results.fetch_scoreboard", side_effect=OSError("network")) as fetch:
            errors = grade_rows([pending], "2026-12-17", fetch)
        self.assertIn("network", errors[0])
        self.assertEqual(pending["result"], "")

    def test_parlay_loss_and_all_push_refund(self):
        nba = dict(self.nba, side="Under", line="220")
        nhl = dict(self.nhl, line="6")
        def ticket():
            return blank_row(date="2026-12-16", game_id="parlay:1:1", kind="parlay",
                             stake="3.00", era="v2_live_rules", odds_source="verified",
                             legs=json.dumps([nba, nhl]))
        events = {"NBA": [event("A", "B", (110, 110))],
                  "NHL": [event("C", "D", (3, 3))]}
        push = ticket()
        self.assertEqual(grade_rows([push], "2026-12-17", lambda sport, day: events[sport]), [])
        self.assertEqual((push["result"], push["profit_dollars"]), ("PUSH", "0.00"))
        events["NHL"] = [event("C", "D", (4, 3))]
        loss = ticket()
        self.assertEqual(grade_rows([loss], "2026-12-17", lambda sport, day: events[sport]), [])
        self.assertEqual((loss["result"], loss["profit_dollars"]), ("LOSS", "-3.00"))


if __name__ == "__main__":
    unittest.main()
