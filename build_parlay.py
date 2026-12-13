"""Publish a cross-sport report from the NFL, NBA, CBB, and NHL model repositories."""
import csv
import io
import json
import math
import os
import re
from datetime import datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zipfile import ZipFile
from zoneinfo import ZoneInfo

ET = ZoneInfo("America/New_York")
BASELINE_PROBABILITY = {"TOP PRIORITY": 0.68, "PLAY": 0.68, "STRONG LEAN": 0.64}
TIERS = BASELINE_PROBABILITY.keys()
CBB_PRIORITY = {"TOP PRIORITY": 3, "PLAY": 2, "STRONG LEAN": 1}
BASELINE_ODDS = -110
NFL_RANK = {}
TEAM_NAMES = dict(zip(
    "ATL BOS BKN CHA CHI CLE DAL DEN DET GS HOU IND LAC LAL MEM MIA MIL MIN NO NY OKC ORL PHI PHX POR SAC SA TOR UTAH WSH".split(),
    "Hawks|Celtics|Nets|Hornets|Bulls|Cavaliers|Mavericks|Nuggets|Pistons|Warriors|Rockets|Pacers|Clippers|Lakers|Grizzlies|Heat|Bucks|Timberwolves|Pelicans|Knicks|Thunder|Magic|76ers|Suns|Trail Blazers|Kings|Spurs|Raptors|Jazz|Wizards".split("|"),
))


def api(sport, path, *, binary=False):
    request = Request(
        f"https://api.github.com/repos/eookodik/{sport}-Scoring-Model/{path}",
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "Cross-Sport-Parlay-Builder"},
    )
    # Do not forward the repository credential to signed artifact download URLs.
    request.add_unredirected_header("Authorization", f"Bearer {os.environ['GH_PAT']}")
    try:
        with urlopen(request, timeout=45) as response:
            data = response.read()
    except HTTPError as error:
        endpoint = path.split("?", 1)[0]
        raise ValueError(f"GitHub API {endpoint} returned HTTP {error.code}") from None
    return data if binary else json.loads(data)


def contents(sport, path, raw=False):
    accept = "application/vnd.github.raw+json" if raw else "application/vnd.github+json"
    path = f"contents/{quote(path)}?ref=main"
    if raw:
        request = Request(
            f"https://api.github.com/repos/eookodik/{sport}-Scoring-Model/{path}",
            headers={"Accept": accept, "User-Agent": "Cross-Sport-Parlay-Builder"},
        )
        request.add_unredirected_header("Authorization", f"Bearer {os.environ['GH_PAT']}")
        with urlopen(request, timeout=45) as response:
            return response.read()
    return api(sport, path)


def rows(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(ET)


def numeric(value):
    if value is None or str(value).strip() in {"", "—"}:
        return None
    result = float(str(value).replace("−", "-"))
    return result if math.isfinite(result) else None


def leg(sport, matchup, start, side, line, tier, prob, odds=None, edge=None):
    probability = numeric(prob)
    price = numeric(odds)
    return (sport, matchup, start, side.title(), numeric(line), tier,
            probability if probability is None or 0 <= probability <= 1 else None,
            price if price is None or abs(price) >= 100 else None, numeric(edge))


def nfl(day):
    payload = contents("NFL", "results/nfl_slate.json", raw=True)
    slate = json.loads(payload)
    readme = contents("NFL", "results/README.md", raw=True).decode()
    NFL_RANK.clear()
    for rank, matchup in re.findall(r"\|\s*#(\d+)\s*\|\s*([^|]+?)\s*\|", readme):
        NFL_RANK[matchup.strip()] = int(rank)
    result = []
    for row in slate["games"]:
        kickoff = instant(row["kickoff"])
        if kickoff.date().isoformat() != day:
            continue
        tier = (row.get("decision") or "").strip().upper()
        if tier not in {"TOP PRIORITY", "PLAY", "STRONG LEAN"}:
            continue
        line = numeric(row.get("buy_down_over"))
        if line is None:
            line = numeric(row.get("fd_main"))
        if line is None:
            continue
        result.append(leg("NFL", row["matchup"], kickoff, "Over", line, tier,
                          None, edge=row.get("edge")))
    return result


def nba(day):
    report = contents("NBA", "results/README.md", raw=True).decode()
    if f"# NBA daily picks · {day}" not in report:
        raise ValueError("today's published NBA report is missing")
    section = report.split("## PLAY and STRONG LEAN", 1)[1].split("\n## ", 1)[0]
    pattern = r"^- \*\*(PLAY|STRONG LEAN)\*\* · (.+?) (Over|Under)(?: \(paper\))? ([\d.]+) · ([\d.]+)%"
    picks = re.findall(pattern, section, re.M)
    for page in range(1, 6):
        payload = api("NBA", f"actions/artifacts?name=NBA-Model-Reports&per_page=30&page={page}")
        artifacts = sorted(payload["artifacts"], key=lambda a: (a["created_at"], a["id"]), reverse=True)
        for artifact in artifacts:
            if instant(artifact["created_at"]).date().isoformat() < day:
                raise ValueError("today's NBA pick CSV is missing")
            if artifact["expired"]:
                continue
            archive = api("NBA", f"actions/artifacts/{artifact['id']}/zip", binary=True)
            with ZipFile(io.BytesIO(archive)) as zipped:
                path = next(name for name in zipped.namelist() if name.split("/")[-1] == "daily_market_log.csv")
                games = [row for row in rows(zipped.read(path))
                         if instant(row["tip_et"]).date().isoformat() == day]
            if games or (not picks and instant(artifact["created_at"]).date().isoformat() == day):
                break
        else:
            continue
        break
    else:
        raise ValueError("today's NBA pick CSV is missing")
    index = {" @ ".join(TEAM_NAMES.get(row[key], row[key]) for key in ("away", "home")): row for row in games}
    result = []
    for tier, matchup, side, line, prob in picks:
        if matchup not in index:
            raise ValueError("NBA report and CSV do not cover the same qualifying matchups")
        row = index[matchup]
        key = side.lower()
        odds = row.get(f"fd_api_alt_{key}_price") if numeric(row.get(f"fd_api_alt_{key}_line")) == float(line) else None
        result.append(leg("NBA", matchup, instant(row["tip_et"]), side, line, tier, float(prob) / 100, odds))
    return result


def cbb_grade(row):
    for field in ("priority", "grade", "rating", "decision"):
        grade = (row.get(field) or "").strip().upper().replace("_", " ")
        if grade in CBB_PRIORITY or grade in {"LEAN", "PASS"}:
            return grade
    return ""


def cbb_edge(row):
    for field in ("edge", "pts_edge", "model_edge"):
        value = numeric(row.get(field))
        if value is not None:
            return value
    projection = numeric(row.get("projected_total") or row.get("total"))
    line = numeric(row.get("buy_down_total") or row.get("buydown_total"))
    if projection is None or line is None:
        return None
    return line - projection if row["side"].strip().upper() == "UNDER" else projection - line


def cbb(day):
    latest = contents("CBB", "results/README.md", raw=True).decode()
    pointer = re.search(r"\]\((" + re.escape(day) + r"/\d+)/README\.md\)", latest)
    if pointer:
        directory = pointer.group(1)
    else:
        runs = contents("CBB", f"results/{day}")
        run = max(int(item["name"]) for item in runs if item["type"] == "dir" and item["name"].isdigit())
        directory = f"{day}/{run}"
    data = rows(contents("CBB", f"results/{directory}/v16-shadow-predictions/v16_today.csv", raw=True))
    return [leg("CBB", f"{r['team_a']} @ {r['team_b']}", instant(r["start"]), r["side"],
                r["line"], grade, r.get("prob"), edge=cbb_edge(r))
            for r in data if r["date"] == day
            if (grade := cbb_grade(r)) in CBB_PRIORITY]


def nhl(day):
    files = contents("NHL", "archive")
    pattern = re.compile(re.escape(day) + r"-(\d+)\.csv")
    versions = [(int(match[1]), item["path"]) for item in files if (match := pattern.fullmatch(item["name"]))]
    _, path = max(versions)
    data = rows(contents("NHL", path, raw=True))
    return [leg("NHL", f"{r['away']} @ {r['home']}", instant(r["start_et"]), side,
                r["line"], r[f"{side}_tier"], r[f"{side}_three_way_win_probability"], r[f"{side}_american"])
            for r in data if r["date"] == day and r["market"] == "fanduel_main"
            for side in ("over", "under") if r[f"{side}_tier"] in TIERS]


def percent(value, estimated=False, digits=1):
    if value is None:
        return "Unavailable"
    return f"{value:.{digits}%}" + (r"\*" if estimated else "")


def probability(row):
    return row[6] if row[6] is not None else BASELINE_PROBABILITY.get(row[5], BASELINE_PROBABILITY["STRONG LEAN"])


def odds(legs):
    if not legs:
        return "Unavailable"
    prices = [row[7] if row[7] is not None else BASELINE_ODDS for row in legs]
    decimal = math.prod(1 + (price / 100 if price > 0 else 100 / -price) for price in prices)
    american = 100 * (decimal - 1) if decimal >= 2 else -100 / (decimal - 1)
    marker = r"\*" if any(row[7] is None for row in legs) else ""
    return f"{american:+.0f} ({decimal:.2f} decimal){marker}"


def distribution(legs):
    counts = [1.0]
    for row in legs:
        p = probability(row)
        counts = [a * (1 - p) + b * p for a, b in zip(counts + [0], [0] + counts)]
    return counts


def hit_probability(legs, target):
    if not legs:
        return "Unavailable"
    if target > len(legs):
        return "0.0%"
    return percent(sum(distribution(legs)[target:]), any(row[6] is None for row in legs), digits=4)


def ranking(row):
    edge = row[8]
    edge_value = edge if edge is not None else -math.inf
    if row[0] == "CBB":
        return (CBB_PRIORITY[row[5]], 3.0 <= edge_value <= 4.0, edge_value,
                probability(row), row[2], row[1], row[3])
    if row[0] == "NFL":
        rank = NFL_RANK.get(row[1], 999)
        return (-rank, edge_value, probability(row), row[2], row[1], row[3])
    tier_priority = {"PLAY": 2, "STRONG LEAN": 1}[row[5]]
    return (tier_priority, probability(row), row[6] is not None, edge_value)


def ticket_table(legs):
    lines = ["| Start ET | Sport | Matchup | Selection | Decision | Win % | Odds |",
             "|---|---|---|---|---|---:|---:|"]
    for row in sorted(legs, key=lambda leg: leg[2]):
        sport, matchup, start, side, line, tier, p, price, edge = row
        win_text = percent(probability(row), p is None)
        if sport == "CBB" and p is None and edge is not None:
            win_text += f" (edge {edge:+.2f})"
        price_text = f"{price:+.0f}" if price is not None else rf"{BASELINE_ODDS:+d}\*"
        lines.append(f"| {start:%I:%M %p} | {sport} | {matchup} | {side} {line:g} | {tier} | {win_text} | {price_text} |")
    return lines


def report(now, legs, missing):
    active = sorted((row for row in legs if row[2] > now and (row[5] in TIERS or (row[0] == "CBB" and row[5] == "TOP PRIORITY"))),
                    key=ranking, reverse=True)
    by_sport = {"NFL": [], "NBA": [], "CBB": [], "NHL": []}
    for sport in by_sport:
        seen_games = set()
        for row in active:
            if row[0] != sport or row[1] in seen_games:
                continue
            seen_games.add(row[1])
            by_sport[sport].append(row)
    core = [pool[0] for pool in by_sport.values() if pool]
    core_games = {row[1] for row in core}
    secondary = []
    for pool in by_sport.values():
        if len(pool) >= 2:
            choice = next((row for row in pool[1:] if row[1] not in core_games), None)
            if choice is not None:
                secondary.append(choice)
    card = secondary
    combined = core + card
    lines = [f"# Cross-sport parlay · {now.date()}", "", f"Updated {now:%Y-%m-%d %I:%M %p %Z}", ""]
    if missing:
        lines.extend(["**INCOMPLETE BOARD** · Missing current source data for " + ", ".join(missing) + ".", ""])
    if not core and not card and not missing:
        lines.extend(["**NO PARLAY TODAY**", ""])
    lines.extend([f"## Ticket 1 · Primary Cross-Sport Core ({len(core)} leg{'s' if len(core) != 1 else ''})", ""])
    if core:
        lines.extend([*ticket_table(core), "", f"**Combined Odds** · {odds(core)}", "",
                      f"**All-Legs Hit Probability** · {hit_probability(core, len(core))}"])
    else:
        lines.append("No upcoming qualifying legs.")
    lines.extend(["", f"## Ticket 2 · Zero-Overlap Secondary Card ({len(card)} leg{'s' if len(card) != 1 else ''})", ""])
    if card:
        lines.extend([*ticket_table(card), "", f"**Combined Odds** · {odds(card)}",
                      "", f"**All-Legs Hit Probability** · {hit_probability(card, len(card))}"])
    else:
        lines.append("No zero-overlap secondary leg available.")
    if len(combined) >= 3:
        lines.extend(["", "## Combined Ladder Reference", "",
                      f"**Combined Odds** · {odds(combined)}", "",
                      "### Hit Probability Breakdown", "",
                      "| Outcome | Probability |", "|---|---:|"])
        for target in (3, 4, 5):
            if len(combined) >= target:
                lines.append(f"| {target}+ legs hit | {hit_probability(combined, target)} |")
        lines.append(f"| All legs hit ({len(combined)} legs) | {hit_probability(combined, len(combined))} |")

    lines.extend(["", "An asterisk marks a fallback input or a calculation using one. The defaults are 68% for PLAY, 64% for STRONG LEAN or CBB TOP PRIORITY, and -110 for a missing price. Combined odds are arithmetic estimates. Hit probabilities assume independent outcomes.", "",
                  "<details>", "<summary>Full qualifying board (reference only)</summary>", ""])
    lines.extend(ticket_table(active) if active else ["No upcoming qualifying legs."])
    lines.extend(["", "</details>"])
    return "\n".join(lines) + "\n"


def main():
    if not os.environ.get("GH_PAT"):
        raise SystemExit("Add the GH_PAT repository Actions secret before running.")
    now = datetime.now(ET)
    day = now.date().isoformat()
    legs, missing = [], []
    for sport, loader in (("NFL", nfl), ("NBA", nba), ("CBB", cbb), ("NHL", nhl)):
        try:
            legs.extend(loader(day))
        except (HTTPError, OSError, ValueError, KeyError, IndexError, StopIteration) as error:
            detail = str(error) if isinstance(error, ValueError) and str(error).startswith("GitHub API ") else type(error).__name__
            print(f"{sport} source unavailable ({detail}).")
            missing.append(sport)
    if len(missing) == 3:
        raise SystemExit("No current source was readable. Check secret access and source publications.")
    output = Path("results/README.md")
    output.parent.mkdir(exist_ok=True)
    output.write_text(report(datetime.now(ET), legs, missing), encoding="utf-8")


if __name__ == "__main__":
    main()
