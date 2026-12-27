import json
import io
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from build_parlay import ET, leg, report
from grade_results import (collect_upstream, daily_summary, grade_rows, grade_upstream, match_final, performance,
                           restore_grades, update_daily_report, upstream_cbb, upstream_nba, upstream_nfl,
                           upstream_nhl, upstream_pick)
from picks_tracker import (blank_row, era, load_log, purge_cached_files, save_log,
                           snapshot_leg, update_snapshot)
from report_history import parse_report, reconstruct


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

    def test_upsert_freeze_remove_and_failed_source(self):
        nba = leg("NBA", "A @ B", self.now + timedelta(hours=2), "Over", 210, "PLAY", .7, -150,
                  main_total=213)
        overflow = [leg("CBB", f"Team{i} vs TeamZ", self.now + timedelta(hours=2),
                        "Over", 150, "TOP PRIORITY", .7, -110) for i in range(5)]
        rows = self.snapshot(self.now, [nba, *overflow])
        self.assertEqual(len([r for r in rows if r["kind"] == "straight"]), 6)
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
        nba = leg("NBA", "A @ B", self.now + timedelta(hours=1), "Over", 210, "TOP PRIORITY", .7, -110)
        nhl = leg("NHL", "C @ D", self.now + timedelta(hours=3), "Over", 5.5, "TOP PRIORITY", .7, -120)
        late = leg("NBA", "E @ F", self.now + timedelta(hours=4), "Over", 220, "STRONG LEAN", .7, -110)
        later = leg("NBA", "G @ H", self.now + timedelta(hours=5), "Over", 220, "STRONG LEAN", .7, -110)
        rows = self.snapshot(self.now, [nba, nhl, late, later])
        first = next(row for row in rows if row["kind"] == "parlay")
        self.snapshot(self.now + timedelta(minutes=10), [nba, nhl, late, later])
        rows = self.snapshot(self.now + timedelta(hours=2), [nhl, late, later])
        tickets = [row for row in rows if row["kind"] == "parlay"]
        self.assertEqual(len(tickets), 2)
        self.assertEqual(first, next(row for row in tickets if row["game_id"] == first["game_id"]))
        self.assertEqual(len({row["game_id"] for row in tickets}), 2)
        self.snapshot(self.now + timedelta(hours=2, minutes=5), [nhl, late, later])
        self.assertEqual(len([row for row in load_log(self.path) if row["kind"] == "parlay"]), 2)

    def test_unavailable_cbb_purges_open_cache_even_with_missing_source(self):
        cbb = leg("CBB", "Furman Paladins vs Western Carolina Catamounts",
                  self.now + timedelta(hours=2), "Over", 150, "TOP PRIORITY", .7, -110)
        nba = leg("NBA", "A @ B", self.now + timedelta(hours=3), "Over", 210, "TOP PRIORITY", .7, -110)
        nba2 = leg("NBA", "C @ D", self.now + timedelta(hours=3), "Over", 210, "STRONG LEAN", .7, -110)
        rows = self.snapshot(self.now, [cbb, nba, nba2])
        self.assertEqual(len(rows), 4)
        unavailable = [("western carolina", "furman")]
        state = {}
        report(self.now, [cbb, nba, nba2], ["CBB"], self.bankroll, snapshot=state)
        update_snapshot(self.now, state, ["CBB"], self.path, cbb_unavailable=unavailable)
        rows = load_log(self.path)
        self.assertEqual([(row["kind"], row["sport"]) for row in rows], [("straight", "NBA")] * 2)

    def test_file_purge_preserves_started_other_days_and_unrelated_teams(self):
        cbb = leg("CBB", "Furman New Mascot vs Western Carolina Catamounts",
                  self.now + timedelta(hours=2), "Over", 150, "TOP PRIORITY", .7, -110)
        nba = leg("NBA", "A @ B", self.now + timedelta(hours=3), "Over", 210, "TOP PRIORITY", .7, -110)
        nba2 = leg("NBA", "C @ D", self.now + timedelta(hours=3), "Over", 210, "STRONG LEAN", .7, -110)
        rows = self.snapshot(self.now, [cbb, nba, nba2])
        previous = dict(next(row for row in rows if row["sport"] == "CBB"), date="2026-12-15")
        started = dict(previous, date=self.now.date().isoformat(), game_id="started",
                       start_et=(self.now - timedelta(minutes=1)).isoformat())
        settled = dict(previous, date=self.now.date().isoformat(), game_id="settled", result="win")
        started_ticket = dict(next(row for row in rows if row["kind"] == "parlay"),
                              game_id="started-ticket", start_et=started["start_et"])
        save_log(rows + [previous, started, settled, started_ticket], self.path)
        upstream_path = self.path.with_suffix(".json")
        upstream_path.write_text(json.dumps([
            {"date": self.now.date().isoformat(), "sport": "CBB",
             "matchup": "Western Carolina @ Furman", "start_et": cbb[2].isoformat(), "result": ""},
            {"date": self.now.date().isoformat(), "sport": "CBB",
             "matchup": "Furman vs Samford", "start_et": cbb[2].isoformat(), "result": ""},
        ]), encoding="utf-8")
        purge_cached_files(self.now, [("western carolina", "furman")], self.path, upstream_path)
        remaining = load_log(self.path)
        self.assertEqual({row["game_id"] for row in remaining}, {
            previous["game_id"], "started", "settled", "started-ticket",
            *(row["game_id"] for row in rows if row["sport"] == "NBA")})
        self.assertEqual([row["matchup"] for row in json.loads(upstream_path.read_text())], ["Furman vs Samford"])

    def test_replay_applies_unavailable_marker_when_source_is_incomplete(self):
        cbb = leg("CBB", "Furman Paladins vs Western Carolina Catamounts",
                  self.now + timedelta(hours=2), "Over", 150, "PLAY", .7, -110)
        nba = leg("NBA", "A @ B", self.now + timedelta(hours=3), "Over", 210, "PLAY", .7, -110)
        first = report(self.now, [cbb, nba], [], self.bankroll)
        later = self.now + timedelta(minutes=10)
        second = report(later, [nba], ["CBB"], self.bankroll,
                        cbb_unavailable={("western carolina", "furman")})
        rows = reconstruct([(self.now, first), (later, second)])
        self.assertEqual([(row["kind"], row["sport"]) for row in rows], [("straight", "NBA")])

    def test_snapshot_matches_report_stakes(self):
        picks = [leg("CBB", f"A{i} vs B{i}", self.now + timedelta(hours=1),
                     "Over", 150, "TOP PRIORITY", .7, -110) for i in range(5)]
        state = {}
        text = report(self.now, picks, [], self.bankroll, snapshot=state)
        update_snapshot(self.now, state, path=self.path)
        rows = load_log(self.path)
        self.assertEqual(len(rows), 5)
        self.assertIn("A4 vs B4 | Over 150 (main total unavailable) | -110 | 70.0% | TOP PRIORITY | #5 | $25.00", text)
        self.assertIn("A4 vs B4", {r["matchup"] for r in rows})

    def test_committed_report_replay_freezes_and_rejects_started_legs(self):
        def board(straight_line, ticket_rows, *, missing=""):
            return (f"**Report date** · 2026-12-16\n{missing}\n"
                    "## Wave 1\n"
                    f"| #1 | 07:00 PM | NBA | A @ B | Over {straight_line} | PLAY | 60% | -110 | $15.00 |\n"
                    "## Wave 2\n## Straight Bets\n"
                    "## Ticket 1 · Primary (2 legs)\n" + ticket_rows
                    + "\n**Combined Odds** · +200\n**Parlay Stake** · $3.00\n"
                    "<details>\n| 07:00 PM | NBA | A @ B | Over 999 | PLAY | 60% | -110 |\n")
        first = ("| 07:00 PM | NBA | A @ B | Over 210 | PLAY | 60% | -110 |\n"
                 "| 08:00 PM | NHL | C @ D | Under 6.5 | PLAY | 60% | -120 |")
        late = ("| 07:00 PM | NBA | A @ B | Over 220 | PLAY | 60% | -110 |\n"
                "| 08:00 PM | NHL | C @ D | Under 6.5 | PLAY | 60% | -120 |")
        reports = [(datetime(2026, 12, 16, 18, tzinfo=ET), board("210", first)),
                   (datetime(2026, 12, 16, 19, 5, tzinfo=ET), board("220", late))]
        rows = reconstruct(reports)
        straight = next(row for row in rows if row["kind"] == "straight")
        ticket = next(row for row in rows if row["kind"] == "parlay")
        self.assertEqual(straight["line"], "210.0")
        self.assertEqual(len([row for row in rows if row["kind"] == "parlay"]), 1)
        self.assertEqual([x["line"] for x in json.loads(ticket["legs"])], ["210.0", "6.5"])
        self.assertEqual(ticket["provenance"], "committed_report")

    def test_report_wave_parser_ignores_overflow_and_handles_incomplete_sources(self):
        text = ("**Report date** · 2026-12-16\n"
                "**INCOMPLETE BOARD** · Missing current source data for NBA, NHL.\n"
                "## Wave 1\n| #1 | 07:00 PM | CBB | A vs B | Over 140.5 | PLAY | 60% | -140\\* | $15.00 |\n"
                "## Wave 2\n## Straight Bets\n## Ticket 1 · none\n")
        day, snapshot, missing = parse_report(text, datetime(2026, 12, 16, 17, tzinfo=ET))
        self.assertEqual((day, missing), ("2026-12-16", ("NBA", "NHL")))
        self.assertEqual(snapshot["active"][0][7], None)

    def test_reconstructs_three_waves_with_paper_but_without_reference_rows(self):
        now = datetime(2026, 12, 16, 8, tzinfo=ET)
        early = leg("CBB", "A vs B", now + timedelta(hours=3), "Over", 150, "PLAY", .7, -110)
        afternoon = leg("NBA", "C @ D", now + timedelta(hours=7), "Over", 210, "PLAY", .7, -110)
        evening = leg("NHL", "E @ F", now + timedelta(hours=11), "Over", 5.5, "TOP PRIORITY", .7, -110)
        paper = leg("Soccer", "G @ H", now + timedelta(hours=3), "Over", 2.5, "STRONG LEAN", None, -225)
        text = report(now, [early, afternoon, evening, paper], [], self.bankroll)
        _, current, _ = parse_report(text, now)
        self.assertEqual([current["allocated"][id(row)] for row in current["active"] if row[0] == "Soccer"], [15])
        text = "\n".join(line.replace("$15.00 |", "$5.00 paper only |") if "| Soccer |" in line else line
                         for line in text.split("\n"))
        text = text.replace("## Straight Bets & Exact Stake Sizing",
                            "## Other reference\n| #99 | 10:00 AM | NBA | Bad @ Row | Over 200 | PLAY | 70% | -110 | $15 |\n"
                            "## Straight Bets & Exact Stake Sizing")
        _, snapshot, missing = parse_report(text, now)
        self.assertEqual(missing, ())
        self.assertEqual([row[1] for row in snapshot["active"]], ["A vs B", "G @ H", "C @ D", "E @ F"])
        self.assertEqual([snapshot["allocated"][id(row)] for row in snapshot["active"]], [15, 5, 15, 30])
        reconstructed = reconstruct([(now, text)])
        self.assertEqual({row["matchup"] for row in reconstructed if row["kind"] == "straight"},
                         {"A vs B", "C @ D", "E @ F"})
        self.assertEqual([(row["matchup"], row["stake"]) for row in reconstructed if row["kind"] == "paper"],
                         [("G @ H", "5.00")])

    def test_reconstructs_non_overlapping_multileg_tickets(self):
        picks = [
            leg("NBA", "A @ B", self.now + timedelta(hours=1), "Over", 210, "TOP PRIORITY", .7, -110),
            leg("NHL", "C @ D", self.now + timedelta(hours=2), "Over", 5.5, "TOP PLAY", .7, -110),
            leg("NBA", "E @ F", self.now + timedelta(hours=3), "Over", 210, "STRONG LEAN", .7, -110),
            leg("CBB", "G vs H", self.now + timedelta(hours=4), "Over", 150, "LEAN", .6, -110, 3),
            leg("NFL", "I @ J", self.now + timedelta(hours=5), "Over", 37, "LEAN", .6, -110, 3),
        ]
        state = {}
        text = report(self.now, picks, [], self.bankroll, snapshot=state)
        _, replayed, _ = parse_report(text, self.now)
        self.assertEqual([[row[1] for row in ticket] for _, ticket, _ in replayed["parlays"]],
                         [[row[1] for row in ticket] for _, ticket, _ in state["parlays"]])
        rows = reconstruct([(self.now, text)])
        tickets = [row for row in rows if row["kind"] == "parlay"]
        self.assertEqual(sorted(len(json.loads(row["legs"])) for row in tickets), [2, 3])
        self.assertEqual([row["stake"] for row in tickets], ["5.00", "5.00"])

    def test_props_source_failure_is_not_a_scoring_model_failure(self):
        text = ("**Report date** · 2026-12-16\n"
                "**INCOMPLETE BOARD** · Missing current source data for NBA props, Soccer.\n"
                "## Wave 1\n## Wave 2\n## Wave 3\n## Straight Bets\n")
        _, _, missing = parse_report(text, self.now)
        self.assertEqual(missing, ("Soccer",))

    def test_malformed_wave_sequence_is_rejected(self):
        text = "**Report date** · 2026-12-16\n## Wave 1\n## Wave 3\n"
        with self.assertRaisesRegex(ValueError, "ordered Wave"):
            parse_report(text, self.now)

    def test_cfb_report_reconstruction_and_missing_source(self):
        cfb = leg("CFB", "A @ B", self.now + timedelta(hours=2), "Over", 47,
                  "TOP PRIORITY", None, None, 5, 50)
        text = report(self.now, [cfb], ["CFB"], self.bankroll)
        _, snapshot, missing = parse_report(text, self.now)
        self.assertEqual(missing, ("CFB",))
        self.assertEqual((snapshot["active"][0][0], snapshot["active"][0][7]), ("CFB", None))

    def test_wave_replay_updates_late_additions_freezes_started_and_skips_overflow(self):
        early = datetime(2026, 12, 16, 10, 45, tzinfo=ET)
        noon = early.replace(hour=13, minute=0)
        later = early.replace(hour=16, minute=25)
        def board(time, early_line, late_line, overflow=False):
            picks = [
                leg("NFL", "Early @ Game", noon, "Over", early_line, "TOP PRIORITY", .7, -110),
                leg("NFL", "Late @ Game", later, "Over", late_line, "STRONG LEAN", .7, -110),
                leg("CBB", "Lean vs Game", later, "Over", 150, "LEAN", .6, -110, 3),
            ]
            text = report(time, picks, [], self.bankroll)
            if overflow:
                text = text.replace("$15.00 |", "$0.00 (Cap Overflow) |")
            return text

        midday = early.replace(hour=12)
        afternoon = early.replace(hour=14)
        after = early.replace(hour=17)
        rows = reconstruct([(early, board(early, 40, 42, True)),
                            (midday, board(midday, 41, 43)),
                            (afternoon, board(afternoon, 99, 44)),
                            (after, board(after, 99, 99))])
        selected = {row["matchup"]: row for row in rows if row["kind"] != "parlay"}
        self.assertEqual(selected["Early @ Game"]["line"], "41.0")
        self.assertEqual((selected["Late @ Game"]["line"], selected["Late @ Game"]["stake"]),
                         ("44.0", "15.00"))
        self.assertEqual((selected["Lean vs Game"]["kind"], selected["Lean vs Game"]["stake"]),
                         ("model", "0.00"))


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

    def test_nfl_la_alias_matches_rams_not_chargers(self):
        pick = snapshot_leg(leg("NFL", "DAL @ LA", self.start, "Over", 48.5, "PLAY", .7, -110))
        rams = event("Dallas Cowboys", "Los Angeles Rams", (28, 24))
        rams["competitions"][0]["competitors"][0]["team"]["abbreviation"] = "DAL"
        rams["competitions"][0]["competitors"][1]["team"]["abbreviation"] = "LAR"
        self.assertEqual(match_final(pick, [rams], "2026-12-16")[0], "WIN")
        rams["competitions"][0]["competitors"][1]["team"]["abbreviation"] = "LAC"
        rams["competitions"][0]["competitors"][1]["team"]["displayName"] = "Los Angeles Chargers"
        self.assertIsNone(match_final(pick, [rams], "2026-12-16"))

    def test_cfb_recommendations_grade_and_appear_in_performance(self):
        cfb = snapshot_leg(leg("CFB", "A @ B", self.start, "Over", 47,
                               "TOP PRIORITY", None, None))
        row = self.straight(cfb)
        self.assertEqual(grade_rows([row], "2026-12-17",
                                    lambda sport, day: [event("A", "B", (24, 24))]), [])
        self.assertEqual(row["result"], "WIN")
        self.assertIn("| CFB | Unavailable |", performance([row], upstream_rows=[]))
        self.assertIn("| CFB | 1-0-0 |", performance([row]))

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

    def test_daily_summary_separates_zero_stakes_paper_and_funded_profit(self):
        funded = self.straight(self.nba)
        funded.update(stake="45.00")
        lean = dict(self.straight(self.nhl), kind="model", stake="0.00",
                    tier="LEAN", odds="-120")
        paper = dict(self.straight(self.nba), game_id="paper", kind="paper",
                     stake="5.00", matchup="A @ B")
        ticket = blank_row(date="2026-12-16", game_id="ticket", kind="parlay", stake="5.00",
                           era="v2_live_rules", odds_source="verified", legs=json.dumps([self.nba, self.nhl]))
        events = {"NBA": [event("A", "B", (110, 110))],
                  "NHL": [event("C", "D", (4, 3))]}
        self.assertEqual(grade_rows([funded, lean, paper, ticket], "2026-12-17",
                                    lambda sport, day: events[sport]), [])
        self.assertEqual((lean["result"], lean["profit_dollars"]), ("LOSS", "0.00"))
        text = daily_summary([funded, lean, paper, ticket], "2026-12-16")
        self.assertIn("| All funded recommendations | 1-1-0 | 50.0% | $50.00 | $25.00 | 50.00% |", text)
        self.assertIn("| Full slate | 2-1-0 | 66.7% | 0 |", text)
        self.assertIn("| $0.00 | LOSS |", text)
        updated = update_daily_report("# Report\n", [funded, lean, paper, ticket], "2026-12-16")
        self.assertEqual(update_daily_report(updated, [funded], "2026-12-16").count("## Daily grading"), 1)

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

    def test_performance_uses_live_baseline_without_claiming_upstream_data(self):
        old = self.straight(self.nba)
        old.update(date="2026-12-15", era="v1_setup_bugs", result="LOSS",
                   profit_dollars="-15.00")
        new = self.straight(self.nhl)
        new.update(result="WIN", profit_dollars="12.50")
        summary = performance([old, new])
        self.assertIn("| All tracked recommendations | 1-0-0 | 100.0% |", summary)
        self.assertIn("| NBA | Unavailable | — | 0-0-0 | — | — |", summary)
        self.assertIn("Baseline: December 16, 2026", summary)
        self.assertIn("no delta or leak flag can be calculated", summary)

    def test_comparison_alert_threshold_and_unavailable_rates(self):
        def result(sport, outcome):
            return dict(self.straight(self.nba), sport=sport, result=outcome,
                        profit_dollars="0.00")

        upstream = ([result("NBA", "WIN")] * 50 + [result("NBA", "LOSS")] * 50
                    + [result("NHL", "WIN")] * 50 + [result("NHL", "LOSS")] * 50
                    + [result("CBB", "PUSH")])
        selected = ([result("NBA", "WIN")] * 47 + [result("NBA", "LOSS")] * 53
                    + [result("NHL", "WIN")] * 46 + [result("NHL", "LOSS")] * 54
                    + [result("CBB", "WIN")])
        summary = performance(selected, upstream_rows=upstream)
        self.assertIn("| NBA | 50-50-0 | 50.0% | 47-53-0 | 47.0% | -3.0 pp |", summary)
        self.assertIn("| NHL | 50-50-0 | 50.0% | 46-54-0 | 46.0% | -4.0 pp **LEAK ALERT** |", summary)
        self.assertIn("| CBB | 0-0-1 | — | 1-0-0 | 100.0% | — |", summary)
        self.assertIn("| NFL | 0-0-0 | — | 0-0-0 | — | — |", summary)

    def test_combined_odds_without_leg_prices(self):
        legs = [dict(self.nba), dict(self.nhl)]
        for item in legs:
            item.pop("odds")
        ticket = blank_row(date="2026-12-16", game_id="ticket", kind="parlay", stake="4",
                           odds="+362", legs=json.dumps(legs))
        events = {"NBA": [event("A", "B", (110, 110))],
                  "NHL": [event("C", "D", (2, 3))]}
        self.assertEqual(grade_rows([ticket], "2026-12-17", lambda sport, day: events[sport]), [])
        self.assertEqual(ticket["profit_dollars"], "14.48")
        ticket["result"] = ""
        events["NHL"] = [event("C", "D", (3, 3))]
        with self.assertRaisesRegex(ValueError, "without leg odds"):
            grade_rows([ticket], "2026-12-17", lambda sport, day: events[sport])

    def test_upstream_pregame_updates_and_id_based_grading(self):
        def candidate(published, tier, line):
            return upstream_pick("CBB", "A @ B", "2026-12-16T19:00:00-05:00",
                                 published, tier, "Over", line, "archive", "123")
        first = candidate("2026-12-16T17:00:00-05:00", "PLAY", "200")
        updated = candidate("2026-12-16T18:00:00-05:00", "STRONG LEAN", "210")
        late = candidate("2026-12-16T19:01:00-05:00", "PLAY", "220")
        rows = collect_upstream([], loaders=(lambda: [updated, first, late],))
        self.assertEqual((len(rows), rows[0]["line"]), (1, "210"))
        scores = [event("different name", "other name", (110, 110))]
        self.assertEqual(grade_upstream(rows, "2026-12-17", lambda *_: scores), [])
        self.assertEqual(rows[0]["result"], "WIN")
        self.assertEqual(collect_upstream(rows, loaders=(lambda: [first, updated],))[0]["result"], "WIN")

    def test_restoring_scores_requires_same_committed_report_pick(self):
        row = dict(self.straight(self.nba), provenance="committed_report")
        old = dict(row, result="WIN", score_method="espn_scoreboard", profit_dollars="10.00")
        restore_grades([row], [old])
        self.assertEqual(row["result"], "WIN")
        row["result"] = ""
        restore_grades([row], [dict(old, provenance="user_reported_reconstruction")])
        self.assertEqual(row["result"], "")
        restore_grades([row], [dict(old, line="211")])
        self.assertEqual(row["result"], "")

    def test_cbb_nhl_and_nfl_archives(self):
        cbb = ("team_a,team_b,start,issued,decision,side,line,game\n"
               "A,B,2026-12-17T00:00:00Z,2026-12-16T20:00:00Z,PLAY,OVER,210,123\n")
        nhl = ("away,home,start_et,forecast_at_utc,market,line,over_tier,under_tier\n"
               "A,B,2026-12-17T00:00:00Z,2026-12-16T20:00:00Z,fanduel_main,6,PLAY,PASS\n")
        commit = {"sha": "abc", "commit": {"committer": {"date": "2026-12-16T20:00:00Z"}}}
        slate = {"games": [{"matchup": "A @ B", "kickoff": "2026-12-17T00:00:00Z",
                            "decision": "TOP PLAY", "buy_down_over": 40}]}
        with patch("grade_results.tree_paths", side_effect=[
                ["results/2026-12-16/123/v16-shadow-predictions/v16_today.csv"],
                ["archive/2026-12-16-123.csv"]]), \
                patch("grade_results.github_file", side_effect=[cbb, nhl, json.dumps(slate)]), \
                patch("grade_results.github", side_effect=[[commit], []]):
            c, n, f = list(upstream_cbb()), list(upstream_nhl()), list(upstream_nfl())
        self.assertEqual((c[0]["espn_id"], c[0]["tier"]), ("123", "PLAY"))
        self.assertEqual([(r["side"], r["tier"]) for r in n], [("Over", "PLAY"), ("Under", "PASS")])
        self.assertEqual((f[0]["tier"], f[0]["line"]), ("TOP PLAY", "40"))

    def test_nba_artifact_report_and_market_log(self):
        data = io.BytesIO()
        with ZipFile(data, "w") as archive:
            archive.writestr("reports/daily_slate.md",
                             "# NBA daily picks · 2026-12-16\n## PLAY and STRONG LEAN\n"
                             "- **PLAY** · Cavaliers @ Magic Over 214.5 · 60%\n## Full slate\n")
            archive.writestr("reports/daily_market_log.csv",
                             "tip_et,away,home\n2026-12-17T00:00:00Z,CLE,ORL\n")
        artifact = {"id": 12, "created_at": "2026-12-16T20:00:00Z", "expired": False}
        with patch("grade_results.github", side_effect=[{"artifacts": [artifact]}, data.getvalue(),
                                                        {"artifacts": []}]):
            rows = list(upstream_nba())
        self.assertEqual((rows[0]["matchup"], rows[0]["line"]), ("Cavaliers @ Magic", "214.5"))


if __name__ == "__main__":
    unittest.main()
