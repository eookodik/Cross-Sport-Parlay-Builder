"""Grade saved recommendations against ESPN final scores and publish performance."""
import json
import sys
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from picks_tracker import LOG, load_log, normalize, save_log, teams

ET = ZoneInfo("America/New_York")
PERFORMANCE = Path("results/PERFORMANCE.md")
SPORT_PATHS = {"NBA": "basketball/nba", "CBB": "basketball/mens-college-basketball",
               "NHL": "hockey/nhl", "NFL": "football/nfl"}
SPORT_URLS = {"NBA": "nba", "CBB": "mens-college-basketball", "NHL": "nhl", "NFL": "nfl"}
UNIT = Decimal("15")
CENT = Decimal(".01")


def fetch_scoreboard(sport, day):
    params = {"dates": day.replace("-", ""), "limit": 1000}
    if sport == "CBB":
        params["groups"] = 50
    url = f"https://site.api.espn.com/apis/site/v2/sports/{SPORT_PATHS[sport]}/scoreboard?{urlencode(params)}"
    with urlopen(Request(url, headers={"User-Agent": "Cross-Sport-Parlay-Builder"}), timeout=30) as response:
        payload = json.load(response)
    if not isinstance(payload.get("events"), list):
        raise ValueError(f"ESPN {sport} {day}: events missing")
    return payload["events"]


def aliases(team):
    return {normalize(str(team.get(key, ""))) for key in
            ("displayName", "shortDisplayName", "name", "nickname", "abbreviation", "location")} - {""}


def match_final(leg, events, day):
    wanted = [normalize(team) for team in teams(leg["matchup"])]
    matches = []
    for event in events:
        if datetime.fromisoformat(event["date"].replace("Z", "+00:00")).astimezone(ET).date().isoformat() != day:
            continue
        competitions = event.get("competitions", [])
        if len(competitions) != 1:
            continue
        competition = competitions[0]
        competitors = competition.get("competitors", [])
        if len(competitors) != 2:
            continue
        options = [aliases(competitor["team"]) for competitor in competitors]
        if not ((wanted[0] in options[0] and wanted[1] in options[1])
                or (wanted[0] in options[1] and wanted[1] in options[0])):
            continue
        matches.append((event, competition, competitors))
    if len(matches) != 1:
        return None
    event, competition, competitors = matches[0]
    status = competition.get("status", event.get("status", {})).get("type", {})
    if not status.get("completed") or status.get("name") != "STATUS_FINAL":
        return None
    scores = [Decimal(str(competitor["score"])) for competitor in competitors]
    if any(not score.is_finite() or score < 0 for score in scores):
        raise ValueError(f"Invalid ESPN scores for {event['id']}")
    total = sum(scores)
    line = Decimal(leg["line"])
    if leg["side"] not in {"Over", "Under"} or not line.is_finite():
        raise ValueError(f"Invalid selection: {leg}")
    result = "PUSH" if total == line else (
        "WIN" if (total > line) == (leg["side"] == "Over") else "LOSS")
    score = " + ".join(f"{competitor['team']['displayName']} {value}"
                       for competitor, value in zip(competitors, scores))
    url = event.get("source_url") or f"https://www.espn.com/{SPORT_URLS[leg['sport']]}/game/_/gameId/{event['id']}"
    return result, score, url


def decimal_odds(value):
    odds = Decimal(value)
    if not odds.is_finite() or abs(odds) < 100:
        raise ValueError(f"Invalid American odds: {value}")
    return 1 + (odds / 100 if odds > 0 else Decimal(100) / -odds)


def grade_rows(rows, today, get_events=fetch_scoreboard, source_method="espn_scoreboard"):
    cache, errors = {}, []
    for row in rows:
        if row["date"] >= today or row["result"]:
            continue
        legs = json.loads(row["legs"]) if row["kind"] == "parlay" else [row]
        if row["kind"] not in {"straight", "parlay"} or (row["kind"] == "parlay" and len(legs) < 2):
            raise ValueError(f"Invalid ticket {row['game_id']}")
        grades = []
        for leg in legs:
            key = (leg["sport"], row["date"])
            if key not in cache:
                try:
                    cache[key] = get_events(*key)
                except (OSError, ValueError, KeyError) as error:
                    cache[key] = None
                    errors.append(f"{key[0]} {key[1]}: {error}")
            if cache[key] is None:
                break
            grade = match_final(leg, cache[key], row["date"])
            if grade is None:
                errors.append(f"{key[0]} {key[1]}: no unique completed final for {leg['matchup']}")
                break
            grades.append(grade)
        if len(grades) != len(legs):
            continue
        outcomes = [grade[0] for grade in grades]
        outcome = "LOSS" if "LOSS" in outcomes else ("PUSH" if all(x == "PUSH" for x in outcomes) else "WIN")
        stake = Decimal(row["stake"])
        if not stake.is_finite() or stake <= 0:
            raise ValueError(f"Invalid stake for {row['game_id']}")
        multiplier = Decimal(1)
        for leg, result in zip(legs, outcomes):
            if result != "PUSH":
                multiplier *= decimal_odds(leg["odds"])
        profit = -stake if outcome == "LOSS" else stake * (multiplier - 1)
        profit = profit.quantize(CENT, rounding=ROUND_HALF_UP)
        row.update(result=outcome, score="; ".join(grade[1] for grade in grades),
                   profit_dollars=f"{profit:.2f}", profit_units=f"{profit / UNIT:.4f}",
                   score_source="; ".join(grade[2] for grade in grades), score_method=source_method)
    return errors


def record(rows):
    wins = sum(row["result"] == "WIN" for row in rows)
    losses = sum(row["result"] == "LOSS" for row in rows)
    pushes = sum(row["result"] == "PUSH" for row in rows)
    rate = f"{100 * wins / (wins + losses):.1f}%" if wins + losses else "—"
    return f"{wins}-{losses}-{pushes} | {rate}"


def performance(rows, run_at=None):
    current = [row for row in rows if row["era"] == "v2_live_rules"]
    settled = [row for row in current if row["result"] in {"WIN", "LOSS", "PUSH"}]
    straight = [row for row in settled if row["kind"] == "straight"]
    parlays = [row for row in settled if row["kind"] == "parlay"]
    lines = ["# Performance", "", "Era: **v2_live_rules** (December 16, 2026 onward).",
             "Recommendations, not confirmed placed bets; Wave 2 stakes are conditional. "
             "Historical reconstructed snapshots are not verified final pregame records. "
             "Estimated -140 prices and parlays containing them produce estimated profits. "
             "One unit is $15. Win rates exclude pushes.", "",
             "| Category | W-L-P | Win % |", "|---|---:|---:|",
             f"| Overall (straights + parlays) | {record(settled)} |",
             f"| Overall straights | {record(straight)} |"]
    if run_at is not None:
        lines[2:2] = [f"**Last grading run** · {run_at:%Y-%m-%d %I:%M %p %Z}", ""]
    for sport in ("CBB", "NBA", "NHL", "NFL"):
        lines.append(f"| {sport} | {record([row for row in straight if row['sport'] == sport])} |")
    for tier in ("TOP PRIORITY", "TOP PLAY", "STRONG LEAN"):
        lines.append(f"| {tier} | {record([row for row in straight if row['tier'] == tier])} |")
    lines.append(f"| Parlays | {record(parlays)} |")
    lines.extend(["", "| Settled recommendations | Stake | Net profit | ROI |",
                  "|---|---:|---:|---:|"])
    for label, subset in (("All (includes estimates)", settled),
                          ("Verified prices", [row for row in settled if row["odds_source"] == "verified"]),
                          ("Estimated prices", [row for row in settled if row["odds_source"] == "estimated"])):
        stake = sum((Decimal(row["stake"]) for row in subset), Decimal(0))
        profit = sum((Decimal(row["profit_dollars"]) for row in subset), Decimal(0))
        roi = f"{100 * profit / stake:.2f}%" if stake else "—"
        lines.append(f"| {label} | ${stake:.2f} | ${profit:.2f} ({profit / UNIT:+.4f} units) | {roi} |")
    pending = sum(not row["result"] for row in current)
    reconstructed = sum(row["provenance"] == "historical_reconstruction" for row in current)
    page_scores = sum(row["score_method"] == "espn_page_search" for row in current)
    lines.extend(["", f"Pending: {pending}. Reconstructed rows: {reconstructed}.",
                  f"Rows graded from ESPN final-score pages via search: {page_scores}; other grades use ESPN scoreboards.",
                  "Final scores include overtime. Parlay pushes remove that leg; all-push tickets refund. "
                  "Profits are rounded to cents per ticket. Game IDs are deterministic sport-and-team identifiers; "
                  "parlay IDs identify daily ticket slots and versions. Pregame snapshots freeze when a game "
                  "or the first parlay leg starts. Unmatched or unfinished games remain pending.", ""])
    return "\n".join(lines)


def main():
    rows = load_log(LOG)
    now = datetime.now(ET)
    errors = grade_rows(rows, now.date().isoformat())
    save_log(rows, LOG)
    PERFORMANCE.parent.mkdir(parents=True, exist_ok=True)
    PERFORMANCE.write_text(performance(rows, now), encoding="utf-8")
    for error in sorted(set(errors)):
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
