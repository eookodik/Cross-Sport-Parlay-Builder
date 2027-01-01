"""Grade reconstructed legacy and three-wave recommendations against ESPN final scores."""
import csv
import io
import json
import os
import re
import sys
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

from picks_tracker import LOG, game_id, load_log, normalize, save_log, teams
from report_history import committed_reports, reconstruct

ET = ZoneInfo("America/New_York")
PERFORMANCE = Path("results/PERFORMANCE.md")
SPORT_PATHS = {"Soccer": "soccer/all", "NBA": "basketball/nba", "CBB": "basketball/mens-college-basketball",
               "NHL": "hockey/nhl", "NFL": "football/nfl", "CFB": "football/college-football"}
SPORT_URLS = {"Soccer": "soccer", "NBA": "nba", "CBB": "mens-college-basketball", "NHL": "nhl", "NFL": "nfl", "CFB": "college-football"}
UNIT = Decimal("15")
CENT = Decimal(".01")
BASELINE = "2026-12-16"
UPSTREAM_LOG = Path("data/upstream_picks_log.json")
QUALIFYING = {"TOP PRIORITY", "TOP PLAY", "PLAY", "STRONG LEAN"}


def github(sport, path, *, binary=False):
    token = os.environ.get("GH_PAT")
    if not token:
        raise ValueError("GH_PAT is required to read upstream repositories")
    request = Request(
        f"https://api.github.com/repos/eookodik/{sport}-Scoring-Model/{path}",
        headers={"Accept": "application/vnd.github+json",
                 "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "Cross-Sport-Parlay-Builder"})
    request.add_unredirected_header("Authorization", f"Bearer {token}")
    with urlopen(request, timeout=60) as response:
        payload = response.read()
    return payload if binary else json.loads(payload)


def github_file(sport, path, ref="main"):
    import base64
    result = github(sport, f"contents/{quote(path)}?{urlencode({'ref': ref})}")
    if result.get("encoding") != "base64" or "content" not in result:
        raise ValueError(f"{sport} {path}: missing GitHub file content")
    return base64.b64decode(result["content"]).decode("utf-8-sig")


def csv_rows(text):
    return list(csv.DictReader(io.StringIO(text)))


def timestamp(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(ET)


def upstream_pick(sport, matchup, start, published, tier, side, line, source, espn_id=""):
    start, published = timestamp(start), timestamp(published)
    day = start.date().isoformat()
    if day < BASELINE or published >= start:
        return None
    tier = (tier or "").strip().upper().replace("_", " ")
    side = (side or "").strip().title()
    if tier in QUALIFYING and (side not in {"Over", "Under"} or not line):
        raise ValueError(f"Invalid qualifying upstream pick: {sport} {matchup}")
    if tier in QUALIFYING:
        total = Decimal(str(line))
        if not total.is_finite():
            raise ValueError(f"Invalid upstream total: {sport} {matchup}")
    return {"date": day, "game_id": game_id(sport, matchup), "sport": sport,
            "matchup": matchup, "start_et": start.isoformat(), "published": published.isoformat(),
            "tier": tier, "side": side, "line": str(line or ""), "source": source,
            "espn_id": str(espn_id or ""), "result": "", "score": "", "score_source": ""}


def tree_paths(sport):
    tree = github(sport, "git/trees/main?recursive=1")
    if tree.get("truncated"):
        raise ValueError(f"{sport} repository tree is truncated")
    return [entry["path"] for entry in tree["tree"] if entry["type"] == "blob"]


def upstream_cbb():
    paths = [path for path in tree_paths("CBB")
             if re.fullmatch(r"results/\d{4}-\d\d-\d\d/\d+/v16-shadow-predictions/v16_today\.csv", path)
             and path.split("/")[1] >= "2026-12-15"]
    for path in sorted(paths):
        for row in csv_rows(github_file("CBB", path)):
            yield upstream_pick("CBB", f"{row['team_a']} vs {row['team_b']}", row["start"],
                                row["issued"], row.get("decision"), row.get("side"),
                                row.get("line"), path, row.get("game"))


def upstream_nhl():
    paths = [path for path in tree_paths("NHL")
             if re.fullmatch(r"archive/\d{4}-\d\d-\d\d-\d+\.csv", path)
             and path[8:18] >= "2026-12-15"]
    for path in sorted(paths):
        for row in csv_rows(github_file("NHL", path)):
            if row["market"] != "fanduel_main":
                continue
            for side in ("over", "under"):
                yield upstream_pick("NHL", f"{row['away']} @ {row['home']}", row["start_et"],
                                    row["forecast_at_utc"], row.get(f"{side}_tier"), side,
                                    row.get("line"), path)


def upstream_nfl():
    page = 1
    while True:
        params = urlencode({"path": "results/nfl_slate.json", "per_page": 100, "page": page})
        commits = github("NFL", f"commits?{params}")
        if not commits:
            break
        for commit in commits:
            slate = json.loads(github_file("NFL", "results/nfl_slate.json", commit["sha"]))
            published = commit["commit"]["committer"]["date"]
            for row in slate["games"]:
                yield upstream_pick("NFL", row["matchup"], row["kickoff"], published,
                                    row.get("decision"), "Over",
                                    row.get("buy_down_over") or row.get("fd_main"),
                                    f"results/nfl_slate.json@{commit['sha']}")
        page += 1


def upstream_nba():
    from build_parlay import TEAM_NAMES
    page = 1
    while True:
        artifacts = github("NBA", f"actions/artifacts?name=NBA-Model-Reports&per_page=100&page={page}")["artifacts"]
        if not artifacts:
            break
        for artifact in artifacts:
            if timestamp(artifact["created_at"]).date().isoformat() < "2026-12-15":
                continue
            if artifact["expired"]:
                raise ValueError(f"NBA artifact {artifact['id']} expired; historical coverage is incomplete")
            data = github("NBA", f"actions/artifacts/{artifact['id']}/zip", binary=True)
            with ZipFile(io.BytesIO(data)) as archive:
                slate = next(name for name in archive.namelist() if name.endswith("/daily_slate.md"))
                market = next(name for name in archive.namelist() if name.endswith("/daily_market_log.csv"))
                report = archive.read(slate).decode("utf-8")
                games = csv_rows(archive.read(market).decode("utf-8-sig"))
            match = re.search(r"^# NBA daily picks · (\d{4}-\d\d-\d\d)", report, re.M)
            if not match:
                raise ValueError(f"NBA artifact {artifact['id']} has no report date")
            day = match[1]
            picks = {}
            section = report.split("## PLAY and STRONG LEAN", 1)[1].split("\n## ", 1)[0]
            pattern = r"^- \*\*(TOP PRIORITY|TOP PLAY|PLAY|STRONG LEAN)\*\* · (.+?) (Over|Under)(?: \(paper\))? ([\d.]+)"
            for tier, matchup, side, line in re.findall(pattern, section, re.M):
                if matchup in picks:
                    raise ValueError(f"Multiple NBA picks for {matchup}")
                picks[matchup] = (tier, side, line)
            if len(re.findall(r"^- \*\*(?:TOP PRIORITY|TOP PLAY|PLAY|STRONG LEAN)\*\*", section, re.M)) != len(picks):
                raise ValueError(f"Could not parse NBA artifact {artifact['id']}")
            seen = set()
            for row in games:
                if timestamp(row["tip_et"]).date().isoformat() != day:
                    continue
                matchup = " @ ".join(TEAM_NAMES.get(row[key], row[key]) for key in ("away", "home"))
                tier, side, line = picks.get(matchup, ("", "", ""))
                seen.add(matchup)
                yield upstream_pick("NBA", matchup, row["tip_et"], artifact["created_at"],
                                    tier, side, line, f"artifact {artifact['id']}/{slate}")
            if set(picks) - seen:
                raise ValueError(f"NBA artifact {artifact['id']}: report and market log differ")
        page += 1


def collect_upstream(existing, loaders=None):
    """Keep the last published pregame decision for each game and side."""
    loaders = loaders or (upstream_cbb, upstream_nba, upstream_nhl, upstream_nfl)
    states = {(row["date"], row["game_id"], row.get("side_key", "")): row for row in existing}
    for loader in loaders:
        for row in loader():
            if row is None:
                continue
            # Hockey publishes separate independent over and under decisions.
            side_key = row["side"] if row["sport"] == "NHL" else ""
            row["side_key"] = side_key
            key = row["date"], row["game_id"], side_key
            old = states.get(key)
            if old is not None and timestamp(row["published"]) == timestamp(old["published"]):
                if any(row[field] != old[field] for field in ("tier", "side", "line", "start_et")):
                    raise ValueError(f"Conflicting upstream picks at {row['published']}: {row['matchup']}")
            elif old is None or timestamp(row["published"]) > timestamp(old["published"]):
                states[key] = row
    return sorted(states.values(), key=lambda row: (row["date"], row["game_id"], row["side_key"]))


def grade_upstream(rows, today, get_events=None):
    if get_events is None:
        get_events = fetch_scoreboard
    cache, errors = {}, []
    for row in rows:
        if row["tier"] not in QUALIFYING or row["date"] >= today or row["result"]:
            continue
        key = row["sport"], row["date"]
        if key not in cache:
            try:
                cache[key] = get_events(*key)
            except (OSError, ValueError, KeyError) as error:
                cache[key] = None
                errors.append(f"{key[0]} {key[1]}: {error}")
        if cache[key] is None:
            continue
        grade = match_final(row, cache[key], row["date"])
        if grade is None:
            errors.append(f"{key[0]} {key[1]}: no unique completed final for {row['matchup']}")
            continue
        row.update(result=grade[0], score=grade[1], score_source=grade[2])
    return errors


def fetch_scoreboard(sport, day):
    params = {"dates": day.replace("-", ""), "limit": 1000}
    if sport == "CBB":
        params["groups"] = 50
    elif sport == "CFB":
        params["groups"] = 80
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
    if leg["sport"] == "NFL":
        wanted = ["lar" if team == "la" else team for team in wanted]
    matches = []
    for event in events:
        if datetime.fromisoformat(event["date"].replace("Z", "+00:00")).astimezone(ET).date().isoformat() != day:
            continue
        if leg.get("espn_id") and str(event["id"]) != leg["espn_id"]:
            continue
        competitions = event.get("competitions", [])
        if len(competitions) != 1:
            continue
        competition = competitions[0]
        competitors = competition.get("competitors", [])
        if len(competitors) != 2:
            continue
        options = [aliases(competitor["team"]) for competitor in competitors]
        if leg["sport"] == "Soccer":
            wanted = ["atalanta" if name == "atalantabc" else name for name in wanted]
            for names in options:
                if "atalantabc" in names:
                    names.add("atalanta")
        if not leg.get("espn_id") and not (
                (wanted[0] in options[0] and wanted[1] in options[1])
                or (wanted[0] in options[1] and wanted[1] in options[0])):
            continue
        matches.append((event, competition, competitors))
    if len(matches) != 1:
        return None
    event, competition, competitors = matches[0]
    status = competition.get("status", event.get("status", {})).get("type", {})
    final = {"STATUS_FINAL", "STATUS_FULL_TIME"} if leg["sport"] == "Soccer" else {"STATUS_FINAL"}
    if not status.get("completed") or status.get("name") not in final:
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
    if leg["sport"] == "Soccer":
        url = url.replace("/soccer/game/", "/soccer/match/")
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
        if row["kind"] not in {"straight", "parlay", "paper", "model"} or (row["kind"] == "parlay" and len(legs) < 2):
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
        if not stake.is_finite() or stake < 0 or (row["kind"] != "model" and stake == 0):
            raise ValueError(f"Invalid stake for {row['game_id']}")
        multiplier = Decimal(1)
        if row["kind"] == "parlay" and any(not leg.get("odds") for leg in legs):
            if "PUSH" in outcomes and outcome == "WIN":
                raise ValueError(f"Cannot reprice pushed parlay {row['game_id']} without leg odds")
            if outcome == "WIN":
                multiplier = decimal_odds(row["odds"])
        else:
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


def win_rate(rows):
    wins = sum(row["result"] == "WIN" for row in rows)
    losses = sum(row["result"] == "LOSS" for row in rows)
    return Decimal(100) * wins / (wins + losses) if wins + losses else None


def leak_alert(selected, upstream):
    selected_wins = sum(row["result"] == "WIN" for row in selected)
    selected_games = selected_wins + sum(row["result"] == "LOSS" for row in selected)
    source_wins = sum(row["result"] == "WIN" for row in upstream)
    source_games = source_wins + sum(row["result"] == "LOSS" for row in upstream)
    return bool(selected_games and source_games and
                100 * (source_wins * selected_games - selected_wins * source_games)
                > 3 * selected_games * source_games)


def money_record(rows):
    settled = [row for row in rows if row["result"] in {"WIN", "LOSS", "PUSH"}]
    stake = sum((Decimal(row["stake"]) for row in settled), Decimal(0))
    profit = sum((Decimal(row["profit_dollars"]) for row in settled), Decimal(0))
    roi = f"{100 * profit / stake:.2f}%" if stake else "—"
    return f"{record(settled)} | ${stake:.2f} | ${profit:.2f} | {roi}"


def wave_name(row):
    start = datetime.fromisoformat(row["start_et"]).astimezone(ET)
    if row.get("era") == "v3_daily_waves":
        if start.time() < time(14):
            return "Wave 1"
        return "Wave 2" if start.time() <= time(18, 30) else "Wave 3"
    hour = start.hour
    if hour < 15:
        return "Wave 1"
    if hour < 19:
        return "Wave 2"
    return "Wave 3" if hour < 21 else "Wave 4"


def daily_summary(rows, day):
    daily = [row for row in rows if row["date"] == day]
    funded = [row for row in daily if row["kind"] in {"straight", "parlay"}
              and Decimal(row["stake"]) > 0]
    slate = [row for row in daily if row["kind"] in {"straight", "paper", "model"}]
    lines = [f"## Daily grading · {day}", "",
             "Recommendations and published stakes, not confirmed bets. Estimated prices yield estimated ROI. "
             "Historical soccer paper stakes remain excluded from funded results. "
             "Settled amounts exclude pending plays; win rates exclude pushes.", "",
             "### Section A — Funded Real-Money Plays", "",
             "| Category | W-L-P | Win % | Total Wagered | Net Profit | Real ROI |",
             "|---|---:|---:|---:|---:|---:|",
             f"| All funded recommendations | {money_record(funded)} |",
             f"| Straights | {money_record([row for row in funded if row['kind'] == 'straight'])} |",
             f"| Parlays | {money_record([row for row in funded if row['kind'] == 'parlay'])} |",
             f"Pending funded recommendations: {sum(not row['result'] for row in funded)}.", "",
             "### Section B — Full Model Slate (Including $0 LEANs)", "",
             "Game picks only; parlays are counted in Section A. Each game uses the latest available "
             "committed pre-kickoff snapshot. Earlier picks remain frozen once started.", "",
             "| Wave | W-L-P | Win % | Pending |", "|---|---:|---:|---:|"]
    for wave in ("Wave 1", "Wave 2", "Wave 3", "Wave 4"):
        subset = [row for row in slate if wave_name(row) == wave]
        if subset or wave != "Wave 4":
            lines.append(f"| {wave} | {record(subset)} | {sum(not row['result'] for row in subset)} |")
    lines.extend([f"| Full slate | {record(slate)} | {sum(not row['result'] for row in slate)} |", "",
                  "| Wave | Start ET | Sport | Matchup | Pick | Stake | Result |",
                  "|---|---|---|---|---|---:|---|"])
    for row in sorted(slate, key=lambda row: (row["start_et"], row["sport"], row["matchup"])):
        start = datetime.fromisoformat(row["start_et"]).astimezone(ET)
        kind = " (paper)" if row["kind"] == "paper" else ""
        lines.append(f"| {wave_name(row)} | {start:%I:%M %p} | {row['sport']} | {row['matchup']} | "
                     f"{row['side']} {row['line']} | ${Decimal(row['stake']):.2f}{kind} | "
                     f"{row['result'] or 'PENDING'} |")
    return "\n".join(lines)


SUMMARY_START = "<!-- daily-grading:start -->"
SUMMARY_END = "<!-- daily-grading:end -->"


def update_daily_report(text, rows, day):
    section = f"{SUMMARY_START}\n{daily_summary(rows, day)}\n{SUMMARY_END}"
    pattern = re.escape(SUMMARY_START) + r".*?" + re.escape(SUMMARY_END)
    if re.search(pattern, text, re.S):
        return re.sub(pattern, lambda _: section, text, count=1, flags=re.S)
    return text.rstrip() + "\n\n" + section + "\n"


def performance(rows, run_at=None, upstream_rows=None):
    current = [row for row in rows if row["era"] in {"v2_live_rules", "v3_daily_waves"} and row["date"] >= BASELINE]
    paper = [row for row in current if row["kind"] == "paper"]
    settled = [row for row in current if row["kind"] in {"straight", "parlay"}
               and Decimal(row["stake"]) > 0 and row["result"] in {"WIN", "LOSS", "PUSH"}]
    all_settled = settled
    straight = [row for row in settled if row["kind"] == "straight"]
    parlays = [row for row in settled if row["kind"] == "parlay"]
    lines = ["# Performance", "",
             "Recommendations, not confirmed placed bets. "
             "Baseline: December 16, 2026. Recommendations are reconstructed from committed pregame model reports. "
             "Estimated -140 prices and parlays containing them produce estimated profits. "
             "One unit is $15. Win rates exclude pushes.", "",
             "A straight freezes at its scheduled start; a ticket freezes at its first leg's start. "
             "Later valid tickets are tracked separately. Report commits after a selection starts "
             "cannot introduce or alter it.", "",
             "## Cumulative tracked record", "",
             "| Category | W-L-P | Win % |", "|---|---:|---:|",
             f"| All tracked recommendations | {record(all_settled)} |",
             f"| Straights | {record([row for row in all_settled if row['kind'] == 'straight'])} |",
             f"| Parlays | {record([row for row in all_settled if row['kind'] == 'parlay'])} |"]
    lines.extend(["", "## Model vs. Parlay Builder", "",
             "Selected records include only settled straights in the saved log. "
             "A leak alert means the selected win rate is more than 3 percentage points lower; "
             "it does not establish why the results differ.", "",
             "| Sport | Upstream Model Record | Upstream Win % | Parlay Builder Selected Record | Selected Win % | Delta (+/- %) |",
             "|---|---:|---:|---:|---:|---:|"])
    tracked_straights = [row for row in settled if row["kind"] == "straight"]
    for sport in ("CBB", "NBA", "NHL", "NFL", "CFB", "Soccer"):
        selected = [row for row in tracked_straights if row["sport"] == sport]
        if upstream_rows is None or sport in {"Soccer", "CFB"}:
            lines.append(f"| {sport} | Unavailable | — | {record(selected)} | — |")
            continue
        upstream = [row for row in upstream_rows if row["sport"] == sport
                    and row["result"] in {"WIN", "LOSS", "PUSH"}]
        source_rate, selected_rate = win_rate(upstream), win_rate(selected)
        if source_rate is None or selected_rate is None:
            delta = "—"
        else:
            difference = selected_rate - source_rate
            delta = f"{difference:+.1f} pp"
            if leak_alert(selected, upstream):
                delta += " **LEAK ALERT**"
        lines.append(f"| {sport} | {record(upstream)} | {record(selected)} | {delta} |")
    if upstream_rows is None:
        lines.extend(["", "Upstream records are unavailable, so no delta or leak flag can be calculated."])
    else:
        pending_upstream = [row for row in upstream_rows if row["tier"] in QUALIFYING
                            and row["date"] < (run_at.date().isoformat() if run_at else datetime.now(ET).date().isoformat())
                            and not row["result"]]
        lines.extend(["", f"Upstream qualifying picks awaiting a final match: {len(pending_upstream)}. "
                      "Comparison uses the last available pregame upstream decision per game "
                      "(per direction for NHL). Missing or unmatched games are excluded."])
    lines.extend(["", "## Era 2 detail", "",
             "Eras: **v2_live_rules** and **v3_daily_waves** (December 16, 2026 onward).", "",
             "| Category | W-L-P | Win % |", "|---|---:|---:|",
             f"| Overall (straights + parlays) | {record(settled)} |",
             f"| Overall straights | {record(straight)} |"])
    if run_at is not None:
        lines[2:2] = [f"**Last grading run** · {run_at:%Y-%m-%d %I:%M %p %Z}", ""]
    for sport in ("CBB", "NBA", "NHL", "NFL", "CFB", "Soccer"):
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
    pending = sum(not row["result"] for row in current if row["kind"] in {"straight", "parlay"})
    reconstructed = sum(row["provenance"] == "committed_report" for row in current)
    page_scores = sum(row["score_method"] == "espn_page_search" for row in current)
    paper_settled = [row for row in paper if row["result"] in {"WIN", "LOSS", "PUSH"}]
    lines.extend(["", "## Soccer paper tracking", "",
                  "| Category | W-L-P | Win % |", "|---|---:|---:|",
                  f"| Paper recommendations | {record(paper_settled)} |",
                  f"Paper pending: {sum(not row['result'] for row in paper)}. "
                  "Paper results are excluded from the funded recommendation and ROI totals.", "",
                  f"Pending funded recommendations: {pending}. Reconstructed rows: {reconstructed}.",
                  f"Rows graded from ESPN final-score pages via search: {page_scores}; other grades use ESPN scoreboards.",
                  "Final scores include overtime. Parlay pushes remove that leg; all-push tickets refund. "
                  "Profits are rounded to cents per ticket. Game IDs are deterministic sport-and-team identifiers; "
                  "parlay IDs identify daily ticket slots and versions. Pregame snapshots freeze when a game "
                  "or the first parlay leg starts. Unmatched or unfinished games remain pending.", ""])
    if run_at is not None:
        lines.extend(["", daily_summary(current, (run_at.date() - timedelta(days=1)).isoformat()), ""])
    return "\n".join(lines)


def restore_grades(rows, previous):
    old = {(row["date"], row["game_id"]): row for row in previous}
    for row in rows:
        prior = old.get((row["date"], row["game_id"]))
        fields = ("kind", "sport", "matchup", "start_et", "side", "line", "odds", "stake", "legs")
        if (prior and prior["provenance"] == "committed_report"
                and prior["score_method"] == "espn_scoreboard"
                and all(prior[field] == row[field] for field in fields)):
            for field in ("result", "score", "profit_dollars", "profit_units", "score_source", "score_method"):
                row[field] = prior[field]


def main():
    rows = reconstruct(committed_reports())
    restore_grades(rows, load_log(LOG))
    now = datetime.now(ET)
    errors = grade_rows(rows, now.date().isoformat())
    save_log(rows, LOG)
    upstream = None
    try:
        existing = json.loads(UPSTREAM_LOG.read_text(encoding="utf-8")) if UPSTREAM_LOG.exists() else []
        upstream = collect_upstream(existing)
        errors.extend(grade_upstream(upstream, now.date().isoformat()))
        UPSTREAM_LOG.parent.mkdir(parents=True, exist_ok=True)
        UPSTREAM_LOG.write_text(json.dumps(upstream, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    except (OSError, ValueError, KeyError, BadZipFile, StopIteration) as error:
        upstream = None
        errors.append(f"Upstream collection failed: {error}")
    PERFORMANCE.parent.mkdir(parents=True, exist_ok=True)
    PERFORMANCE.write_text(performance(rows, now, upstream), encoding="utf-8")
    report_path = Path("results/README.md")
    report_path.write_text(update_daily_report(report_path.read_text(encoding="utf-8"), rows,
                                                (now.date() - timedelta(days=1)).isoformat()),
                           encoding="utf-8")
    for error in sorted(set(errors)):
        print(error, file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
