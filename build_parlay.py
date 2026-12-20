"""Publish a bankroll-aware report from the upstream scoring models."""
import csv
import io
import json
import math
import os
import re
from collections import Counter
from datetime import datetime, time, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zipfile import BadZipFile, ZipFile
from zoneinfo import ZoneInfo

from picks_tracker import cbb_matches, purge_cached_files, teams
import prop_parlay

ET = ZoneInfo("America/New_York")
BASELINE_PROBABILITY = {"TOP PRIORITY": 0.68, "TOP PLAY": 0.68, "PLAY": 0.68, "STRONG LEAN": 0.64}
TIERS = BASELINE_PROBABILITY.keys()
ESTIMATED_ODDS = -140
MAX_JUICE = -145
ALT_TOTAL_MAX_JUICE = -170
NFL_RANK = {}
SOURCE_READS = {}
STAKE_TIERS = (
    (400, {"top_first": 30, "top_other": 25, "strong_lean": 15, "nhl_play": 15, "parlay": 3, "top_parlay": 5}),
    (600, {"top_first": 45, "top_other": 35, "strong_lean": 20, "parlay": 5, "top_parlay": 10}),
    (900, {"top_first": 60, "top_other": 50, "strong_lean": 25, "parlay": 7.5, "top_parlay": 15}),
    (math.inf, {"top_first": 80, "top_other": 65, "strong_lean": 30, "parlay": 10, "top_parlay": 20}),
)
TEAM_NAMES = dict(zip(
    "ATL BOS BKN CHA CHI CLE DAL DEN DET GS HOU IND LAC LAL MEM MIA MIL MIN NO NY OKC ORL PHI PHX POR SAC SA TOR UTAH WSH".split(),
    "Hawks|Celtics|Nets|Hornets|Bulls|Cavaliers|Mavericks|Nuggets|Pistons|Warriors|Rockets|Pacers|Clippers|Lakers|Grizzlies|Heat|Bucks|Timberwolves|Pelicans|Knicks|Thunder|Magic|76ers|Suns|Trail Blazers|Kings|Spurs|Raptors|Jazz|Wizards".split("|"),
))
CBB_MASCOTS = re.compile(
    r"\s+(?:"
    r"black bears|blue demons|blue devils|blue hose|blue jays|blue raiders|"
    r"crimson tide|demon deacons|fighting camels|fighting hawks|fighting illini|fighting irish|"
    r"golden bears|golden eagles|golden flashes|golden gophers|golden griffins|"
    r"golden hurricane|golden lions|golden panthers|golden knights|hokies|"
    r"nittany lions|orange|rainbow warriors|red flash|red foxes|"
    r"purple aces|purple eagles|red dragons|red raiders|red storm|red wolves|"
    r"runnin' bulldogs|runnin' rebels|scarlet knights|screaming eagles|"
    r"tar heels|thundering herd|wolverines|"
    r"aggies|anteaters|argonauts|aztecs|badgers|bearcats|bearkats|bears|"
    r"beavers|bengals|billikens|bisons?|blazers|bobcats|boilermakers|"
    r"braves|broncos|bruins|buc(s|caneers)|bulldogs|bulls|"
    r"camels|cardinals|catamounts|cavaliers|chanticleers|colonels|"
    r"colonials|commodores|cougars|cowboys|crimson|crusaders|"
    r"cyclones|dons|dragons|ducks|dukes|eagles|explorers|falcons|"
    r"flames|flyers|friars|gaels|gamecocks|gauchos|gators|"
    r"hawks|highlanders|hilltoppers|hoosiers|horned frogs|hornets|hurricanes|huskies|"
    r"jaguars|jaspers|jayhawks|knights|lakers|leathernecks|leopards|"
    r"lions|lobos|longhorns|lumberjacks|mastodons|minutemen|"
    r"mocs|mountaineers|musketeers|mustangs|midshipmen|ospreys|owls|"
    r"paladins|panthers|patriots|peacocks|penguins|phoenix|pioneers|"
    r"pirates|pride|quakers|racers|raiders|rams|rattlers|ravens|"
    r"rebels|redhawks|retrievers|revolutionaries|roadrunners|rockets|"
    r"royals|saints|salukis|seahawks|seminoles|sharks|shockers|"
    r"skyhawks|sooners|spartans|spiders|stags|sun devils|sycamores|"
    r"terrapins|texans|thunderbirds|tigers|titans|toreros|trojans|"
    r"utes|vandals|vikings|volunteers|warhawks|warriors|waves|"
    r"wildcats|wolf pack|wolfpack|wolves|yellow jackets|zips"
    r")$", re.I,
)


def api(sport, path, *, binary=False):
    request = Request(
        f"https://api.github.com/repos/eookodik/{sport}-Scoring-Model/{path}",
        headers={"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28",
                 "User-Agent": "Cross-Sport-Parlay-Builder"},
    )
    # Do not forward the repository credential to signed artifact download URLs.
    request.add_unredirected_header("Authorization", f"token {os.environ['GH_PAT']}")
    try:
        with urlopen(request, timeout=45) as response:
            data = response.read()
    except HTTPError as error:
        endpoint = path.split("?", 1)[0]
        raise ValueError(f"GitHub API {endpoint} returned HTTP {error.code}") from None
    return data if binary else json.loads(data)


def contents(sport, path, raw=False):
    accept = "application/vnd.github.raw+json" if raw else "application/vnd.github+json"
    endpoint = f"contents/{quote(path)}?ref=main"
    if raw:
        request = Request(
            f"https://api.github.com/repos/eookodik/{sport}-Scoring-Model/{endpoint}",
            headers={"Accept": accept, "User-Agent": "Cross-Sport-Parlay-Builder"},
        )
        request.add_unredirected_header("Authorization", f"token {os.environ['GH_PAT']}")
        try:
            with urlopen(request, timeout=45) as response:
                data = response.read()
        except HTTPError as error:
            raise ValueError(f"GitHub API {endpoint.split('?', 1)[0]} returned HTTP {error.code}") from None
        record_source_read(sport, path)
        return data
    return api(sport, endpoint)


def record_source_read(sport, path):
    SOURCE_READS.setdefault(sport, []).append((path, datetime.now(timezone.utc)))


def rows(data):
    return list(csv.DictReader(io.StringIO(data.decode("utf-8-sig"))))


def instant(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(ET)


def numeric(value):
    if value is None or str(value).strip() in {"", "—"}:
        return None
    result = float(str(value).replace("−", "-"))
    return result if math.isfinite(result) else None


def leg(sport, matchup, start, side, line, tier, prob, odds=None, edge=None, main_total=None):
    probability = numeric(prob)
    price = numeric(odds)
    return (sport, matchup, start, side.title(), numeric(line), tier,
            probability if probability is None or 0 <= probability <= 1 else None,
            price if price is None or abs(price) >= 100 else None, numeric(edge), numeric(main_total))


def selection(row):
    line, main_total = row[4], row[9]
    if line is None:
        return f"{row[3]} (total unavailable)"
    if main_total is None:
        return f"{row[3]} {line:g} (main total unavailable)"
    delta = Decimal(str(line)) - Decimal(str(main_total))
    if delta == 0:
        adjustment = "Main"
    else:
        delta_text = f"{delta:+f}"
        if "." not in delta_text:
            delta_text += ".0"
        else:
            delta_text = delta_text.rstrip("0").rstrip(".")
            if "." not in delta_text:
                delta_text += ".0"
        adjustment = f"{delta_text} buy"
    return f"{row[3]} {line:g} ({adjustment})"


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
        quote = row.get("buy_down_over_price") if numeric(row.get("buy_down_over")) is not None else None
        if quote is not None:
            quote = numeric(quote)
            if quote is None or abs(quote) < 100:
                raise ValueError("Invalid NFL buy-down price")
        result.append(leg("NFL", row["matchup"], kickoff, "Over", line, tier,
                          None, odds=quote, edge=row.get("edge"), main_total=row.get("fd_main")))
    return result


def cfb(day):
    data = contents("CFB", "data/daily_market_log.csv", raw=True)
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig")))
    required = {"kickoff", "home_team", "away_team", "tier", "current_total",
                "buydown_total", "alternate_available", "edge", "buydown_edge", "flags"}
    if not required.issubset(reader.fieldnames or ()):
        raise ValueError("CFB market log is missing required columns")
    result = []
    for row in reader:
        kickoff = instant(row["kickoff"])
        if kickoff.date().isoformat() != day:
            continue
        tier = row["tier"].strip().upper()
        flags = set(row["flags"].split("|"))
        if tier not in {"TOP PRIORITY", "STRONG LEAN"} or flags.intersection(
                {"QB_OUT", "ANTI_STEAM", "BLOWOUT", "HIGH_WIND", "GAME_LOCK", "RETROSPECTIVE"}):
            continue
        main_total = numeric(row["current_total"])
        offered = row["alternate_available"].strip().lower()
        if main_total is None or offered not in {"yes", "no", "unknown"}:
            raise ValueError("qualifying CFB pick has an invalid total or alternate availability")
        if offered == "yes":
            line = numeric(row["buydown_total"])
            if line is None or Decimal(str(main_total)) - Decimal(str(line)) != 3:
                raise ValueError("qualifying CFB pick has an invalid buy-down total")
            edge = row["buydown_edge"]
        else:
            if "BUY-DOWN" in flags:
                raise ValueError("CFB buy-down tier has no offered alternate")
            line, edge = main_total, row["edge"]
        if not row["away_team"].strip() or not row["home_team"].strip():
            raise ValueError("qualifying CFB pick has missing teams")
        result.append(leg("CFB", f"{row['away_team']} @ {row['home_team']}", kickoff,
                          "Over", line, tier, None, edge=edge, main_total=main_total))
    return result


def nba(day):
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
                report_path = next(name for name in zipped.namelist() if name.split("/")[-1] == "daily_slate.md")
                report_data = zipped.read(report_path)
                record_source_read("NBA", f"artifact {artifact['id']} ({artifact['created_at']})/{report_path}")
                report = report_data.decode("utf-8")
                if f"# NBA daily picks · {day}" not in report:
                    continue
                csv_path = next(name for name in zipped.namelist() if name.split("/")[-1] == "daily_market_log.csv")
                csv_data = zipped.read(csv_path)
                record_source_read("NBA", f"artifact {artifact['id']} ({artifact['created_at']})/{csv_path}")
                games = [row for row in rows(csv_data)
                         if instant(row["tip_et"]).date().isoformat() == day]
            break
        else:
            continue
        break
    else:
        raise ValueError("today's NBA pick CSV is missing")
    section = report.split("## PLAY and STRONG LEAN", 1)[1].split("\n## ", 1)[0]
    pattern = r"^- \*\*(TOP PRIORITY|PLAY|STRONG LEAN)\*\* · (.+?) (Over|Under)(?: \(paper\))? ([\d.]+) · ([\d.]+)%"
    picks = re.findall(pattern, section, re.M)
    if len(re.findall(r"^- \*\*(?:TOP PRIORITY|PLAY|STRONG LEAN)\*\*", section, re.M)) != len(picks):
        raise ValueError("NBA qualifying pick format could not be parsed")
    full_slate = report.split("## Full slate", 1)[1].split("\n## ", 1)[0]
    market_totals = {}
    model_totals = {}
    for line in full_slate.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) >= 4 and cells[2] not in {"Market Total", "---:", "—", "N/A", ""}:
            market_totals[cells[1]] = numeric(cells[2])
            model_totals[cells[1]] = numeric(cells[3]) if cells[3] != "N/A" else None
    index = {" @ ".join(TEAM_NAMES.get(row[key], row[key]) for key in ("away", "home")): row for row in games}
    result = []
    for tier, matchup, side, line, prob in picks:
        if matchup not in index:
            raise ValueError("NBA report and CSV do not cover the same qualifying matchups")
        row = index[matchup]
        key = side.lower()
        odds = row.get(f"fd_api_alt_{key}_price") if numeric(row.get(f"fd_api_alt_{key}_line")) == float(line) else None
        projection = numeric(row.get("four_factors"))
        csv_main = numeric(row.get("fd_total"))
        report_model = model_totals.get(matchup)
        edge = None
        if (projection is not None and csv_main is not None and report_model is not None
                and csv_main == market_totals.get(matchup)
                and float(f"{projection:.1f}") == report_model):
            delta = Decimal(str(projection)) - Decimal(line)
            edge = delta if side == "Over" else -delta
        result.append(leg("NBA", matchup, instant(row["tip_et"]), side, line, tier, float(prob) / 100,
                          odds, edge=edge, main_total=market_totals.get(matchup)))
    return result


def cbb_game(team_a, team_b):
    return tuple(sorted(CBB_MASCOTS.sub("", " ".join(team.casefold().split()))
                        for team in (team_a, team_b)))


def cbb_unavailable_in_report(readme):
    unavailable = set()
    headers = []
    for line in readme.splitlines():
        if not line.strip().startswith("|"):
            headers = []
            continue
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        normalized = [cell.casefold() for cell in cells]
        if "matchup" in normalized:
            headers = normalized
            continue
        if not headers or len(cells) != len(headers):
            continue
        fields = dict(zip(headers, cells))
        if (fields.get("alt offered", "").strip().casefold() == "no"
                or re.match(r"PASS(?:\b|_)", fields.get("decision", "").strip(), re.I)
                or any(re.search(r"\bNO_ALT_LINE\b", cell, re.I) for cell in cells)):
            try:
                matchup_teams = teams(fields["matchup"])
            except ValueError:
                raise ValueError("unavailable CBB matchup could not be parsed") from None
            unavailable.add(cbb_game(*matchup_teams))
    return unavailable


def cbb(day, *, excluded_games=None):
    latest = contents("CBB", "results/README.md", raw=True).decode()
    pointer = re.search(r"\]\((" + re.escape(day) + r"/\d+)/README\.md\)", latest)
    if not pointer:
        raise ValueError("today's published CBB report is missing")
    unavailable = cbb_unavailable_in_report(latest)
    if excluded_games is not None:
        excluded_games.update(unavailable)
    data = rows(contents("CBB", f"results/{pointer[1]}/v16-shadow-predictions/v16_today.csv", raw=True))
    for row in data:
        if row["date"] != day:
            continue
        if (any((row.get(field) or "").strip().casefold() == "no"
                for field in ("alt_offered", "alternate_available"))
                or any(re.match(r"PASS(?:\b|_)", (row.get(field) or "").strip(), re.I)
                       for field in ("priority", "grade", "rating", "decision"))
                or any(re.search(r"\bNO_ALT_LINE\b", value or "", re.I)
                       for value in row.values() if isinstance(value, str))):
            unavailable.add(cbb_game(row["team_a"], row["team_b"]))
    if excluded_games is not None:
        excluded_games.update(unavailable)
    result, watchlist = [], []
    for row in data:
        if row["date"] != day or cbb_matches(f"{row['team_a']} vs {row['team_b']}", unavailable):
            continue
        tier = next((grade for field in ("priority", "grade", "rating", "decision")
                     if (grade := (row.get(field) or "").strip().upper().replace("_", " "))
                     in {"TOP PRIORITY", "PLAY", "STRONG LEAN", "LEAN", "PASS"}), "")
        edge = numeric(row.get("edge"))
        side = (row.get("side") or "").strip().upper()
        line = numeric(row.get("line"))
        main_total = numeric(row.get("main_total"))
        projection = numeric(row.get("total"))
        spread = numeric(row.get("spread"))
        if (tier == "LEAN" and (row.get("decision") or "").strip().upper() == "LEAN"
                and side == "OVER" and edge is not None and 4 < edge
                and edge <= 5
                and line is not None and main_total is not None and projection is not None
                and spread is not None and abs(spread) < 12
                and math.isclose(main_total - line, 3, rel_tol=0, abs_tol=1e-9)
                and math.isclose(projection - line, edge, rel_tol=0, abs_tol=1e-9)):
            if edge <= 4.5:
                watchlist.append((instant(row["start"]), f"{row['team_a']} vs {row['team_b']}",
                                  line, projection, edge))
                continue
            tier = "STRONG LEAN"
        if tier not in TIERS and not (tier == "LEAN" and edge is not None and edge >= 2.5):
            continue
        if side not in {"OVER", "UNDER"} or line is None:
            raise ValueError("qualifying CBB pick has no valid side or line")
        if tier == "STRONG LEAN" and side == "OVER" and edge is not None and 3.5 <= edge <= 4:
            tier = "TOP PRIORITY"
        result.append(leg("CBB", f"{row['team_a']} vs {row['team_b']}", instant(row["start"]),
                          side, line, tier, row.get("prob"), row.get("price"),
                          edge, main_total))
    return result, watchlist


def nhl(day):
    files = contents("NHL", "archive")
    pattern = re.compile(re.escape(day) + r"-(\d+)\.csv")
    versions = [(int(match[1]), item["path"]) for item in files if (match := pattern.fullmatch(item["name"]))]
    _, path = max(versions)
    data = rows(contents("NHL", path, raw=True))
    result = []
    for row in data:
        if row["date"] != day or row["market"] != "fanduel_main":
            continue
        for side in ("over", "under"):
            tier = row[f"{side}_tier"].strip().upper().replace("_", " ")
            if tier in TIERS:
                if side == "over" and numeric(row["line"]) == 5.5:
                    tier = "TOP PRIORITY"
                win = numeric(row.get(f"p_{side}"))
                push = numeric(row.get("p_push"))
                odds = numeric(row.get(f"{side}_american"))
                edge = numeric(row.get(f"{side}_model_gap_pp"))
                if (win is not None and push is not None and 0 <= push < 1
                        and 0 <= win <= 1 - push and odds is not None and abs(odds) >= 100):
                    implied = -odds / (-odds + 100) if odds < 0 else 100 / (odds + 100)
                    edge = 100 * (win / (1 - push) - implied)
                result.append(leg("NHL", f"{row['away']} @ {row['home']}", instant(row["start_et"]), side,
                                  row["line"], tier, row[f"{side}_three_way_win_probability"],
                                  odds, edge=edge,
                                  main_total=row["line"]))
    return result


def markdown_rows(section):
    lines = [line for line in section.splitlines() if line.strip().startswith("|")]
    if len(lines) < 2:
        return []
    headers = [cell.strip() for cell in lines[0].strip().strip("|").split("|")]
    result = []
    for line in lines[2:]:
        cells = [cell.strip().replace("**", "") for cell in line.strip().strip("|").split("|")]
        if len(cells) != len(headers):
            raise ValueError("Malformed upstream table")
        result.append(dict(zip(headers, cells)))
    return result


def soccer(day):
    text = contents("Soccer", "results/README.md", raw=True).decode("utf-8")
    title = re.search(r"^# .*?(\d{4}-\d\d-\d\d)\b", text, re.M)
    if not title or title[1] != day:
        raise ValueError("Today's soccer report is missing")
    base = datetime.fromisoformat(day).date()

    def kickoff(value):
        match = re.fullmatch(r"(Mon|Tue|Wed|Thu|Fri|Sat|Sun) (\d{1,2}:\d\d [AP]M) ET", value)
        if not match:
            raise ValueError("Invalid soccer kickoff")
        weekday = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun").index(match[1])
        date = base + timedelta(days=(weekday - base.weekday()) % 7)
        return datetime.combine(date, datetime.strptime(match[2], "%I:%M %p").time(), ET)

    def market(value):
        match = re.fullmatch(r"(.+?)\s+([+-]\d+)", value)
        if not match:
            raise ValueError("Invalid soccer price")
        return int(match[2])

    try:
        straight_section = text.split("## Qualifying Half-Goal Plays", 1)[1].split("\n## ", 1)[0]
    except IndexError:
        raise ValueError("Soccer report sections missing") from None
    parlay_section = (re.split(r"\n#{1,3} ", text.split("### Pure Over 2.5 Slate Parlay", 1)[1], maxsplit=1)[0]
                      if "### Pure Over 2.5 Slate Parlay" in text else "")
    plays = []
    for row in markdown_rows(straight_section):
        if not ({"Verdict", "Selection / Pick", "Market Price"} <= row.keys() or
                {"Decision", "Clearance Call", "Market O2.5", "Market O3.5"} <= row.keys()):
            raise ValueError("Soccer qualifying table is missing required columns")
        verdict = row.get("Verdict", row.get("Decision", "")).upper()
        tier_match = re.search(r"\b(TOP PRIORITY|STRONG LEAN)\b", verdict)
        if not tier_match:
            continue
        tier = tier_match[1]
        selected = row.get("Selection / Pick")
        selected = (re.fullmatch(r"Over (2\.5|3\.5)", selected, re.I) if selected is not None
                    else re.search(r"CLEARS (2\.5|3\.5)", row["Clearance Call"]))
        if not selected:
            raise ValueError("Qualifying soccer play has no clear total")
        line = float(selected[1])
        start = kickoff(row["Time (ET)"])
        if start.date() == base:
            plays.append(leg("Soccer", row["Matchup"], start, "Over", line, tier, None,
                             market(row["Market Price"] if "Market Price" in row else row[f"Market O{line:g}"]),
                             main_total=line))
    parlay = []
    for row in markdown_rows(parlay_section):
        price = market(row["Market Price"])
        if row["Pick"] != "Over 2.5" or not -360 <= price <= -185:
            raise ValueError("Soccer parlay contains an ineligible leg")
        parlay.append(leg("Soccer", row["Matchup"], kickoff(row["Time (ET)"]), "Over",
                          2.5, "PARLAY LEG", None, price, main_total=2.5))
    if parlay and (not 3 <= len(parlay) <= 8 or len({row[1] for row in parlay}) != len(parlay)):
        raise ValueError("Soccer parlay must have 3–8 distinct matches")
    return plays, parlay


def percent(value, estimated=False, digits=1):
    if value is None:
        return "Unavailable"
    return f"{value:.{digits}%}" + (r"\*" if estimated else "")


def probability(row):
    return row[6] if row[6] is not None else BASELINE_PROBABILITY.get(row[5], BASELINE_PROBABILITY["STRONG LEAN"])


def price(row):
    if row[7] is not None:
        return row[7]
    if estimated_price_available(row):
        return ESTIMATED_ODDS
    raise ValueError(f"{row[0]} selection has no verified price")


def is_three_point_buydown(row):
    if row[4] is None or row[9] is None:
        return False
    adjustment = Decimal(str(row[4])) - Decimal(str(row[9]))
    return (row[3] == "Over" and adjustment == -3) or (row[3] == "Under" and adjustment == 3)


def estimated_price_available(row):
    return (row[0] in {"CBB", "NBA", "CFB"} or
            (row[0] == "NFL" and row[3] == "Over" and
             row[5] in {"TOP PRIORITY", "STRONG LEAN"} and is_three_point_buydown(row)))


def max_juice(row):
    if (row[0] in {"CBB", "NBA", "CFB"} or
            (row[0] == "NFL" and row[3] == "Over" and row[5] in {"TOP PRIORITY", "STRONG LEAN"})):
        if is_three_point_buydown(row):
            return ALT_TOTAL_MAX_JUICE
    return MAX_JUICE


def price_text(row):
    if row[7] is None:
        book = "sportsbook" if row[0] == "CFB" else "FanDuel"
        return rf"{price(row):+d}\* (Verify {book} >= {max_juice(row)})"
    return f"{row[7]:+.0f}"


def odds(legs):
    if not legs:
        return "Unavailable"
    prices = [price(row) for row in legs]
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
    tier_order = {"TOP PRIORITY": 0, "TOP PLAY": 0, "PLAY": 1, "STRONG LEAN": 2, "LEAN": 3}
    edge_rank = -(row[8] if row[8] is not None else -math.inf) if row[5] == "LEAN" else 0
    return (tier_order[row[5]], row[2], edge_rank, -probability(row), row[0], row[1], row[3])


def edge_text(row):
    if row[8] is None:
        return "Unavailable"
    unit = "pp" if row[0] == "NHL" else "pts"
    return f"{row[8]:+} {unit}"


def ticket_table(legs):
    lines = ["| Start ET | Sport | Matchup | Selection | Decision | Win % | Odds |",
             "|---|---|---|---|---|---:|---:|"]
    for row in sorted(legs, key=lambda leg: leg[2]):
        sport, matchup, start, side, line, tier, p, price, edge, main_total = row
        win_text = percent(probability(row), p is None)
        lines.append(f"| {start:%I:%M %p} | {sport} | {matchup} | {selection(row)} | {tier} | {win_text} | {price_text(row)} |")
    return lines


def bankroll_tier(balance):
    if balance < 400:
        return "< $400", STAKE_TIERS[0][1]
    if balance < 600:
        return "$400–$599", STAKE_TIERS[1][1]
    if balance < 900:
        return "$600–$899", STAKE_TIERS[2][1]
    return "≥ $900", STAKE_TIERS[3][1]


def load_bankroll(path="bankroll.json"):
    with open(path, encoding="utf-8") as source:
        data = json.load(source)
    required = ("total_account", "safe_reserve", "challenge_balance", "first_goal", "stretch_goal")
    if any(not isinstance(data.get(key), (int, float)) or isinstance(data.get(key), bool)
           or not math.isfinite(data[key]) or data[key] < 0 for key in required):
        raise ValueError("bankroll.json must contain non-negative numeric account, reserve, balance, and goal values.")
    return data


def straight_stakes(active):
    result = {}
    for row in active:
        if row[5] in {"TOP PRIORITY", "TOP PLAY"}:
            result[id(row)] = (25, row[5])
        elif row[5] in {"PLAY", "STRONG LEAN", "LEAN"}:
            result[id(row)] = (15, row[5])
        else:
            raise ValueError(f"Unrecognized straight-bet rating: {row[5]}")
    return result


def parlay_stake(legs):
    return 3 if len(legs) >= 2 and len({row[0] for row in legs}) >= 2 else 0


def started_entries(now, previous_report):
    report_date = re.search(r"^\*\*Report date\*\* · (\d{4}-\d{2}-\d{2})", previous_report, re.M)
    if not report_date or report_date[1] != now.date().isoformat():
        return []
    section = re.split(r"^## (?:Play Table|Straight Bets & Exact Stake Sizing)\s*$",
                       previous_report, maxsplit=1, flags=re.M)
    if len(section) < 2:
        return []
    table = re.split(r"\n(?:\*\*Total Daily Risk\*\*|## )", section[1], maxsplit=1)[0]
    started = []
    for line in table.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if len(cells) != 7 or not re.fullmatch(r"\d{2}:\d{2} [AP]M ET", cells[0]):
            continue
        start = datetime.strptime(
            f"{report_date[1]} {cells[0][:-3]}", "%Y-%m-%d %I:%M %p"
        ).replace(tzinfo=ET)
        if start > now:
            continue
        stake = re.search(r"\$([\d,]+(?:\.\d{2})?)", cells[6])
        started.append({
            "start": start,
            "sport": cells[1],
            "matchup": cells[2],
            "selection": (cells[3] if re.search(r"\((?:Main|main total unavailable|[+-][\d.]+ buy)\)$", cells[3])
                          else f"{cells[3]} (main total unavailable)"),
            "decision": cells[4].removesuffix(" · STARTED"),
            "odds": cells[5],
            "stake_text": cells[6],
            "stake": float(stake[1].replace(",", "")) if stake else 0,
        })
    return started


def under_locks(now, previous_report):
    date = re.search(r"^\*\*Report date\*\* · (\d{4}-\d{2}-\d{2})", previous_report, re.M)
    if not date or date[1] != now.date().isoformat():
        return {}
    locks = {}
    for line in previous_report.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        for i, cell in enumerate(cells):
            if cell in {"NFL", "CFB", "NBA", "CBB", "NHL"} and i + 2 < len(cells):
                if cells[i + 2].startswith("Under "):
                    locks[(cell, cells[i + 1])] = cells[i + 2]
                break
    return locks


def sync_audit(legs, missing, source_reads, cbb_watchlist):
    entries = []
    for sport in ("NBA", "NFL", "CFB", "CBB", "NHL", "Soccer"):
        files = "; ".join(f"{path} read {when.isoformat(timespec='microseconds')}"
                          for path, when in source_reads.get(sport, ())) or "no file read"
        if sport in missing:
            status = "WARNING: source read or parse failed; count unavailable"
        else:
            counts = Counter(row[5] for row in legs if row[0] == sport)
            tiers = ("TOP PRIORITY", "TOP PLAY", "PLAY", "STRONG LEAN", "LEAN")
            status = ", ".join(f"{counts[tier]} {tier}" for tier in tiers if counts[tier]) or "0 picks"
            if sport == "CBB" and cbb_watchlist:
                status += f"; {len(cbb_watchlist)} watchlist only"
        entries.append(f"{sport} ({status}; {files})")
    for sport in ("NBA props", "NHL props", "NFL props"):
        if sport not in source_reads and sport not in missing:
            continue
        files = "; ".join(f"{path} read {when.isoformat(timespec='microseconds')}"
                          for path, when in source_reads.get(sport, ())) or "no file read"
        status = "WARNING: source read or parse failed" if sport in missing else "read"
        entries.append(f"{sport} ({status}; {files})")
    return "**Sync Audit** (ingested before start/price filters; UTC read times) · " + " | ".join(entries)


def report(now, legs, missing, bankroll, previous_report="", cbb_watchlist=(), source_reads=None,
           snapshot=None, cbb_unavailable=(), soccer_parlay=(), prop_tickets=None):
    prop_tickets = prop_tickets or {}
    def excluded(sport, matchup):
        return (sport == "CBB" and bool(cbb_unavailable)
                and cbb_matches(matchup, cbb_unavailable))

    legs = [row for row in legs if not excluded(row[0], row[1])]
    cbb_watchlist = [row for row in cbb_watchlist if not excluded("CBB", row[1])]
    candidates = [row for row in legs if row[2] > now and
                  (row[5] in TIERS or (row[0] == "CBB" and row[5] == "LEAN"
                                       and row[8] is not None and row[8] >= 2.5))]
    locks = under_locks(now, previous_report)
    for row in candidates:
        if row[3] == "Under":
            locks.setdefault((row[0], row[1]), selection(row))
    blocked_direction = [row for row in candidates if row[3] == "Over" and
                         (row[0], row[1]) in locks]
    candidates = [row for row in candidates if row not in blocked_direction]
    paper_unders = [row for row in candidates if row[0] in {"NBA", "NHL"} and row[3] == "Under"]
    candidates = [row for row in candidates if row not in paper_unders]
    soccer_paper = [row for row in candidates if row[0] == "Soccer"]
    candidates = [row for row in candidates if row[0] != "Soccer"]
    expensive = [row for row in candidates if row[7] is not None and row[7] < max_juice(row)]
    unpriced = [row for row in candidates if row[7] is None and not estimated_price_available(row)]
    active = sorted((row for row in candidates if (row[7] is None and estimated_price_available(row))
                     or (row[7] is not None and row[7] >= max_juice(row))),
                    key=ranking)
    started = [row for row in started_entries(now, previous_report)
               if not excluded(row["sport"], row["matchup"])]
    tier_name, _ = bankroll_tier(bankroll["challenge_balance"])
    stakes = straight_stakes(active)
    by_sport = {"NFL": [], "CFB": [], "NBA": [], "CBB": [], "NHL": []}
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
    card = secondary if len(secondary) >= 2 else []
    combined = core + card
    initial_cap = min(100, bankroll["challenge_balance"])
    core_stake = parlay_stake(core) if parlay_stake(core) <= initial_cap else 0
    card_stake = parlay_stake(card) if core_stake + parlay_stake(card) <= initial_cap else 0
    parlay_total = core_stake + card_stake
    early = [row for row in active if row[5] in TIERS and row[2].astimezone(ET).time() < time(21)]
    late = [row for row in active if row[2].astimezone(ET).time() >= time(21)]
    allocated = {}
    initial_risk = parlay_total
    for row in early:
        amount = stakes[id(row)][0]
        if initial_risk + amount > initial_cap:
            allocated[id(row)] = 0
        else:
            allocated[id(row)] = amount
            initial_risk += amount
    for row in late:
        allocated[id(row)] = 25 if row[5] == "TOP PLAY" or (
            row[0] == "NHL" and row[5] == "TOP PRIORITY") or (
            row[0] == "CFB" and row[5] == "TOP PRIORITY") else 15
    if snapshot is not None:
        snapshot.update(active=active, allocated=allocated,
                        parlays=[(1, core, core_stake), (2, card, card_stake)])
    lines = ["# Daily Challenge Bet Slip", "",
             f"**Report date** · {now.date()} · Updated {now:%Y-%m-%d %I:%M %p %Z}<br>",
             (sync_audit(legs, missing, source_reads, cbb_watchlist) if source_reads is not None
              else "**Sync Audit** · WARNING: audit data unavailable") + "<br>",
             f"<!-- cbb-unavailable: {json.dumps(sorted(cbb_unavailable), separators=(',', ':'))} -->",
             f"**Total account** · ${bankroll['total_account']:.2f}",
             f"**Safe Reserve** · ${bankroll['safe_reserve']:.2f}",
             f"**Challenge Balance** · ${bankroll['challenge_balance']:.2f}",
             f"**First Goal** · ${bankroll['first_goal']:.2f} (${max(0, bankroll['first_goal'] - bankroll['challenge_balance']):.2f} to go)",
             f"**Stretch Goal** · ${bankroll['stretch_goal']:.2f} (${max(0, bankroll['stretch_goal'] - bankroll['challenge_balance']):.2f} to go)",
             f"**Active Tier** · {tier_name}", ""]

    def wave_rows(rows, start_rank):
        for rank, row in enumerate(rows, start_rank):
            displayed_price = price_text(row)
            amount = allocated.get(id(row), 0)
            stake_text = f"${amount:.2f}" if amount else "$0.00 (Cap Overflow)"
            yield (f"| #{rank} | {row[2].astimezone(ET):%I:%M %p} | {row[0]} | {row[1]} | {selection(row)} | "
                   f"{row[5]} | {percent(probability(row), row[6] is None)} | {edge_text(row)} | {displayed_price} | "
                   f"{stake_text} |")

    overflow = [row for row in early if allocated[id(row)] == 0]
    windows = (("Wave 1 — Morning / Early Afternoon (9:00 AM–1:59 PM ET)", time(9), time(14)),
               ("Wave 2 — Afternoon (2:00 PM–5:59 PM ET)", time(14), time(18)),
               ("Wave 3 — Evening / Night (6:00 PM+ ET)", time(18), time.max))
    soccer_parlay = list(soccer_parlay) if all(row[2] > now for row in soccer_parlay) else []
    for title, begin, end in windows:
        lines.extend([f"## {title}", "",
                      "| Rank | Start ET | Sport | Matchup | Selection | Rating | Win % | Edge | Odds | Stake |",
                      "|---:|---|---|---|---|---|---:|---:|---:|---:|"])
        window_rows = [row for row in active if begin <= row[2].astimezone(ET).time() < end
                       and allocated.get(id(row), 0) > 0]
        events = [(row[2], rendered) for row, rendered in
                  zip(sorted(window_rows, key=lambda row: row[2]),
                      wave_rows(sorted(window_rows, key=lambda row: row[2]), 1))]
        for row in sorted(soccer_paper, key=lambda row: row[2]):
            if begin <= row[2].time() < end and row[7] is not None and row[7] >= -240:
                events.append((row[2], f"| — | {row[2]:%I:%M %p} | Soccer | {row[1]} | {selection(row)} | "
                               f"{row[5]} | Unavailable | Unavailable | {row[7]:+.0f} | $5.00 paper only |"))
        for label, ticket in (("Ticket 1", core if core_stake else ()), ("Ticket 2", card if card_stake else ()), ("Soccer ranked parlay", soccer_parlay)):
            start = min((row[2] for row in ticket), default=None)
            if start and start.date() == now.date() and begin <= start.astimezone(ET).time() < end:
                events.append((start, f"| — | {start:%I:%M %p} | Parlay | {label} | See ticket below | — | — | — | — | — |"))
        for sport, ticket in prop_tickets.items():
            if ticket and begin <= min(pick["start"] for pick in ticket).time() < end:
                start = min(pick["start"] for pick in ticket)
                events.append((start, f"| — | {start:%I:%M %p} | Parlay | {sport} props | See ticket below | — | — | — | — | — |"))
        lines.extend(rendered for _, rendered in sorted(events))
        lines.append("")
    before_waves = [row for row in active if row[2].astimezone(ET).time() < time(9)]
    if before_waves:
        lines.extend(["## Before Wave 1 (before 9:00 AM ET)", "",
                      "| Rank | Start ET | Sport | Matchup | Selection | Rating | Win % | Edge | Odds | Stake |",
                      "|---:|---|---|---|---|---|---:|---:|---:|---:|"])
        lines.extend(wave_rows(sorted(before_waves, key=lambda row: row[2]), 1))
        lines.append("")
    lines.extend([f"**Initial pre-9 PM risk** · ${initial_risk:.2f} "
                  f"(${initial_risk - parlay_total:.2f} straights + ${parlay_total:.2f} parlays; cap ${initial_cap:.2f})", ""])
    lines.extend(["", "**HOLD ALL STRAIGHTS TO FINAL — NO EARLY CASH-OUTS.**", "",
                  "Stakes from 9 PM onward are conditional suggestions and are not included in initial risk. Soccer straights are paper-only and are not yet tracked in a separate performance sample. This is a new recommendation, not a record of bets placed: subtract any existing exposure from the cap before wagering.",
                  "Within each rating tier, earlier start times rank first. CBB games marked PASS, NO_ALT_LINE, or Alt Offered: no are excluded using mascot-normalized, order-independent matchups. Unstarted cached picks and tickets containing them are invalidated even if the remaining CBB feed is unavailable. NHL TOP PLAY is the model's highest tier and is ranked with TOP PRIORITY; its exact label receives a $25 straight stake. NHL edge is the source model's push-adjusted win probability minus the odds-implied break-even, in percentage points (pp); the displayed win percentage is a separate three-way average. Other edges are model points versus the selected total; NBA edge is shown only when the report and artifact projections and main totals agree.", ""])
    if overflow:
        lines.extend(["## Early Slate Cap Overflow ($0)", "",
                      "These pre-9:00 PM ET selections exceed the initial risk cap.", ""])
        for row in overflow:
            lines.append(f"- {row[2].astimezone(ET):%I:%M %p} ET · {row[0]} · {row[1]} · {selection(row)} · $0.00 (Cap Overflow)")
        lines.append("")
    if parlay_stake(core) + parlay_stake(card) > parlay_total:
        lines.extend(["**Parlays not funded: the challenge balance is insufficient.**", ""])
    lines.extend(["## Straight Bets & Exact Stake Sizing", "",
             "| Tip-off (America/New_York) | Sport | Matchup | Selection | Decision | Odds | Dollar Stake |",
             "|---|---|---|---|---|---:|---:|"])
    play_rows = []
    for row in active:
        amount = allocated.get(id(row), 0)
        displayed_price = price_text(row)
        stake_text = f"${amount:.2f}" if amount else "$0.00"
        if not amount and row[5] == "LEAN" and row[2].astimezone(ET).time() < time(21):
            stake_text += " (LEAN: no Wave 1 straight)"
        elif not amount:
            stake_text += " (Cap Overflow)"
        play_rows.append((
            row[2],
            f"| {row[2]:%I:%M %p ET} | {row[0]} | {row[1]} | "
            f"{selection(row)} | {row[5]} | {displayed_price} | {stake_text} |",
        ))
    play_rows.extend(
        (row["start"], f"| {row['start']:%I:%M %p ET} | {row['sport']} | {row['matchup']} | "
         f"{row['selection']} | {row['decision']} · STARTED | {row['odds']} | {row['stake_text']} |")
        for row in started
    )
    for _, line in sorted(play_rows):
        lines.append(line)
    if not play_rows:
        lines.append("| — | — | No upcoming qualifying picks | — | — | — | $0.00 |")
    lines.append("")
    if missing:
        lines.extend(["**INCOMPLETE BOARD** · Missing current source data for " + ", ".join(missing) + ".", ""])
    if not core and not card and not missing:
        lines.extend(["**NO PARLAY TODAY**", ""])
    lines.extend([f"## Cross-sport tickets · {now.date()}", ""])
    if soccer_parlay:
        lines.extend(["## Soccer ranked Over 2.5 parlay · source reference", "",
                      "Unfunded reference; prices may be from different sportsbooks.", "",
                      "| Start ET | Matchup | Selection | Odds |", "|---|---|---|---:|"])
        for row in soccer_parlay:
            lines.append(f"| {row[2]:%Y-%m-%d %I:%M %p} | {row[1]} | Over 2.5 | {row[7]:+.0f} |")
        lines.extend(["", f"**Combined Odds** · {odds(soccer_parlay)}", ""])
    lines.extend(["## Player prop parlay research", "",
                  "Unfunded references, not guarantees. Only source top individual plays are eligible; "
                  "playing time and snap share are role proxies, not confirmed starter status.", ""])
    for sport in ("NBA", "NHL", "NFL"):
        ticket = prop_tickets.get(sport, [])
        lines.extend([f"### {sport} player props", ""])
        if not ticket:
            lines.extend(["No eligible three-leg ticket or current source unavailable.", ""])
            continue
        lines.extend(["| Start ET | Matchup | Player | Market | Over | Projection | Price |",
                      "|---|---|---|---|---:|---:|---:|"])
        for pick in sorted(ticket, key=lambda pick: pick["start"]):
            lines.append(f"| {pick['start']:%I:%M %p} | {pick['matchup']} | {pick['player']} | "
                         f"{pick['market']} | {pick['line']:g} | {pick['projection']:g} | {pick['price']:+g} |")
        lines.append("")
    lines.extend([f"## Ticket 1 · Primary Cross-Sport Core ({len(core)} leg{'s' if len(core) != 1 else ''})", ""])
    if len(core) >= 2:
        lines.extend([*ticket_table(core), "", f"**Combined Odds** · {odds(core)}",
                      f"**Parlay Stake** · ${core_stake:.2f}", "",
                      f"**All-Legs Hit Probability** · {hit_probability(core, len(core))}"])
    else:
        lines.append("Requires qualifying legs from at least two sports.")
    if card:
        lines.extend(["", f"## Ticket 2 · Zero-Overlap Secondary Card ({len(card)} legs)", "",
                      *ticket_table(card), "", f"**Combined Odds** · {odds(card)}",
                      f"**Parlay Stake** · ${card_stake:.2f}",
                      "", f"**All-Legs Hit Probability** · {hit_probability(card, len(card))}"])
    if card and len(combined) >= 3:
        lines.extend(["", "## Combined Ladder Reference", "",
                      f"**Combined Odds** · {odds(combined)}", "",
                      "### Hit Probability Breakdown", "",
                      "| Outcome | Probability |", "|---|---:|"])
        for target in (3, 4, 5):
            if len(combined) >= target:
                lines.append(f"| {target}+ legs hit | {hit_probability(combined, target)} |")
        lines.append(f"| All legs hit ({len(combined)} legs) | {hit_probability(combined, len(combined))} |")

    lines.extend(["", "CBB, NBA, and CFB three-point buy-down alternate totals and NFL TOP PRIORITY or STRONG LEAN three-point buy-down overs require a price of -170 or better; all other selections require -145 or better. Unpriced NBA, CBB, and CFB selections and qualifying NFL buy-down overs use an assumed -140, not an actual quote: verify the exact line and its applicable price limit before placing any straight or parlay. CFB includes qualifying games on the report date; bowl/playoff status is not supplied by the source. Asterisks mark estimated prices or fallback probabilities (68% for TOP PRIORITY, TOP PLAY, or PLAY; 64% for STRONG LEAN or LEAN). Combined odds are arithmetic estimates. Hit probabilities assume independent outcomes.", "",
                  "<details>", "<summary>Full qualifying board (reference only)</summary>", ""])
    lines.extend(ticket_table(active) if active else ["No upcoming qualifying legs."])
    lines.extend(["", "</details>"])
    if expensive or unpriced or blocked_direction or paper_unders or soccer_paper:
        lines.extend(["", "## Passed selections", "",
                      "| Sport | Matchup | Selection | Rating | Edge | Odds | Decision |",
                      "|---|---|---|---|---:|---:|---|"])
        for rows, reason in ((expensive, None),
                             (unpriced, "Pass (Price unavailable)"),
                             (blocked_direction, "Pass (Direction locked to Under)"),
                             ([row for row in paper_unders if row[0] == "NBA"], "Pass (NBA Under: paper only)"),
                             ([row for row in paper_unders if row[0] == "NHL"], "Pass (NHL Under: paper only)"),
                             ([row for row in soccer_paper if row[7] is None or row[7] < -240],
                              "Pass (Soccer paper price unavailable or worse than -240)")):
            for row in sorted(rows, key=ranking):
                price = f"{row[7]:+.0f}" if row[7] is not None else "Unavailable"
                edge = f"{row[8]:+.2f}" if row[8] is not None else "—"
                decision = reason if reason is not None else f"Pass (Juice > {max_juice(row)})"
                lines.append(f"| {row[0]} | {row[1]} | {selection(row)} | {row[5]} | {edge} | {price} | {decision} |")
    if locks:
        lines.extend(["", "<details>", "<summary>Under direction locks for this report date</summary>", "",
                      "| Sport | Matchup | Original Under |", "|---|---|---|"])
        for (sport, matchup), selected in sorted(locks.items()):
            lines.append(f"| {sport} | {matchup} | {selected} |")
        lines.extend(["", "</details>"])
    lines.extend(["", "## 3. CBB High-Edge Watchlist (4.00 < edge <= 4.50 pts — Manual Review)", "",
                  "| Start ET | Matchup | Buy-Down Selection | Projected Total | Edge | Note |",
                  "|---|---|---|---:|---:|---|"])
    for start, matchup, line, projection, edge in sorted(cbb_watchlist):
        started = " · Started" if start <= now else ""
        lines.append(f"| {start:%I:%M %p} | {matchup} | Over {line:g} | {projection:.2f} | "
                     f"+{edge:.12g} pts | $0.00 (Watchlist Only){started} — review pace/defense before betting |")
    if not cbb_watchlist:
        message = "Today's CBB feed unavailable" if "CBB" in missing else "No qualifying watchlist games"
        lines.append(f"| — | {message} | — | — | — | $0.00 (Watchlist Only) |")
    return "\n".join(lines) + "\n"


def main():
    if not os.environ.get("GH_PAT"):
        raise SystemExit("Add the GH_PAT repository Actions secret before running.")
    try:
        bankroll = load_bankroll()
    except (OSError, json.JSONDecodeError, ValueError) as error:
        raise SystemExit(f"Could not load bankroll.json: {error}") from None
    now = datetime.now(ET)
    day = now.date().isoformat()
    legs, missing, cbb_watchlist, soccer_parlay = [], [], [], []
    cbb_unavailable = set()
    SOURCE_READS.clear()
    for sport, loader in (("NFL", nfl), ("CFB", cfb), ("NBA", nba), ("CBB", cbb), ("NHL", nhl), ("Soccer", soccer)):
        try:
            loaded = loader(day, excluded_games=cbb_unavailable) if sport == "CBB" else loader(day)
            if sport == "CBB":
                picks, cbb_watchlist = loaded
                legs.extend(picks)
            elif sport == "Soccer":
                picks, soccer_parlay = loaded
                legs.extend(picks)
            else:
                legs.extend(loaded)
        except (HTTPError, OSError, ValueError, KeyError, IndexError, StopIteration, TypeError,
                BadZipFile, csv.Error) as error:
            detail = str(error) if isinstance(error, ValueError) and str(error).startswith("GitHub API ") else type(error).__name__
            print(f"{sport} source unavailable ({detail}).")
            missing.append(sport)
    prop_tickets = {}
    for sport in ("NBA", "NHL", "NFL"):
        try:
            source = prop_parlay.fetch(sport, "results/README.md")
            record_source_read(f"{sport} props", "results/README.md")
            data = prop_parlay.fetch(sport, "data/daily_props_log.csv")
            record_source_read(f"{sport} props", "data/daily_props_log.csv")
            prop_tickets[sport] = prop_parlay.select(sport, source, data, now)
        except (HTTPError, OSError, ValueError, KeyError, IndexError, TypeError, csv.Error) as error:
            print(f"{sport} props source unavailable ({type(error).__name__}).")
            missing.append(f"{sport} props")
    if all(sport in missing for sport in ("NFL", "CFB", "NBA", "CBB", "NHL", "Soccer")):
        raise SystemExit("No current source was readable. Check secret access and source publications.")
    output = Path("results/README.md")
    output.parent.mkdir(exist_ok=True)
    previous_report = output.read_text(encoding="utf-8") if output.exists() else ""
    now = datetime.now(ET)
    text = report(now, legs, missing, bankroll, previous_report, cbb_watchlist,
                  SOURCE_READS, cbb_unavailable=cbb_unavailable, soccer_parlay=soccer_parlay,
                  prop_tickets=prop_tickets)
    purge_cached_files(now, cbb_unavailable)
    output.write_text(text, encoding="utf-8")


if __name__ == "__main__":
    main()
