"""Select conservative player props from published individual plays."""
import csv
import io
import re
from datetime import datetime
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
import os


class PendingPropReport(ValueError):
    pass


def fetch(sport, path):
    request = Request(
        f"https://api.github.com/repos/eookodik/{sport}-Player-Props/contents/{quote(path)}?ref=main",
        headers={"Accept": "application/vnd.github.raw+json", "User-Agent": "Cross-Sport-Parlay-Builder"},
    )
    request.add_unredirected_header("Authorization", f"Bearer {os.environ['GH_PAT']}")
    try:
        with urlopen(request, timeout=45) as response:
            return response.read().decode("utf-8-sig")
    except HTTPError as error:
        raise ValueError(f"GitHub API contents/{path} returned HTTP {error.code}") from None


def individual_rows(text):
    match = re.search(r"^## Top individual(?: (?:NBA|NHL|NFL))?(?: player prop)? plays\s*$", text, re.I | re.M)
    if not match:
        raise ValueError("Top individual plays section is missing")
    section = re.split(r"^## ", text[match.end():], maxsplit=1, flags=re.M)[0]
    lines = [line.strip().strip("|") for line in section.splitlines() if "|" in line]
    if len(lines) < 2:
        return []
    headers = [field.strip().casefold() for field in lines[0].split("|")]
    result = []
    for line in lines[2:]:
        fields = [field.strip().replace("**", "") for field in line.split("|")]
        if len(fields) != len(headers):
            raise ValueError("Malformed individual plays table")
        result.append(dict(zip(headers, fields)))
    return result


def published_match(pick, row, sport, start, player, market, line, price):
    from build_parlay import ET, matchup_key, numeric

    if "matchup" not in pick:
        if sport == "NBA":
            return (pick["player"] == player and pick["prop"].casefold() == f"{market} over"
                    and numeric(pick["line"]) == line and numeric(pick["odds"]) == price)
        return (pick["player"] == player and pick["market"] == market
                and numeric(pick["over line"]) == line and numeric(pick["fanduel price"]) == price)
    if (pick["player"].casefold() != f"{player} ({row['team']})".casefold()
            or matchup_key(sport, pick["matchup"]) != matchup_key(sport, f"{row['team']} vs {row['opponent']}")
            or numeric(pick["odds"]) != price or pick["tier"] != row.get("tier", row.get("recommendation"))):
        return False
    start_text = pick.get("start et", pick.get("tip-off et", ""))
    try:
        if sport == "NBA":
            published_start = datetime.strptime(start_text, "%b %d, %Y · %I:%M %p ET").replace(tzinfo=ET)
        else:
            published_start = datetime.strptime(start_text[:-4], "%Y-%m-%d %H:%M").replace(tzinfo=ET)
            if start_text[-3:] != published_start.strftime("%Z"):
                return False
    except ValueError:
        return False
    if published_start != start:
        return False
    prop = pick["prop"].casefold()
    if sport == "NBA":
        return prop == f"{market} over {line:g}"
    match = re.fullmatch(r"(\d+)\+\s+(points|shots(?: on goal)?)", prop)
    if not match or line != int(match[1]) - 0.5:
        return False
    return (match[2] == "points" and market in {"player_points", "player_points_alternate"}
            or match[2].startswith("shots") and market in {"player_shots_on_goal", "player_shots_on_goal_alternate"})


def select(sport, report, data, now):
    from build_parlay import instant, numeric

    if sport == "NHL":
        date_match = re.search(r"^# NHL Player Props.*?(\d{4}-\d{2}-\d{2})", report, re.M)
        date_format = "%Y-%m-%d"
    elif sport == "NBA":
        date_match = re.search(r"^_?Generated\s+([A-Za-z]{3} \d{1,2}, \d{4})\b", report, re.M)
        date_format = "%b %d, %Y"
    else:
        date_match = re.search(r"^Updated:\s*(\d{4}-\d{2}-\d{2})\b", report, re.M)
        date_format = "%Y-%m-%d"
    if not date_match:
        raise ValueError(f"{sport} player prop report date is missing")
    report_date = datetime.strptime(date_match[1], date_format).date()
    if report_date != now.date():
        raise PendingPropReport(f"waiting for {sport} player prop report for {now.date()} (source date {report_date})")
    published = individual_rows(report)
    reader = csv.DictReader(io.StringIO(data))
    if not reader.fieldnames:
        raise ValueError("Player prop CSV header missing")
    rows = list(reader)
    choices = []
    for row in rows:
        start = instant(row[{"NBA": "game_time", "NHL": "puck_drop", "NFL": "kickoff"}[sport]])
        if start.date() != now.date() or start <= now:
            continue
        if sport == "NBA":
            player, market, line = row["player"], row["market"], numeric(row["line"])
            price, projection = numeric(row["odds"]), numeric(row["projection"])
            minutes, probability = numeric(row["minutes"]), numeric(row["probability"])
            tier = row["tier"]
            matching = line is not None and any(published_match(
                p, row, sport, start, player, market, line, price) for p in published)
            eligible = (row["side"].casefold() == "over" and row["locked"].casefold() == "false"
                        and minutes is not None and minutes >= 28
                        and market in {"points", "rebounds", "assists"}
                        and line is not None and line >= (14.5 if market == "points" else 4.5))
            edge = numeric(row["edge"])
            matchup = f"{row['team']} vs {row['opponent']}"
        elif sport == "NHL":
            player, market, line = row["player"], row["market"], numeric(row["point"])
            price, projection = numeric(row["american_odds"]), numeric(row["model_projection"])
            minutes, probability = numeric(row["average_toi_minutes"]), numeric(row["model_probability"])
            tier = row["recommendation"]
            matching = line is not None and any(published_match(
                p, row, sport, start, player, market, line, price) for p in published)
            eligible = (row["side"].casefold() == "over" and minutes is not None and minutes >= 19
                        and line is not None and (
                            market in {"player_shots_on_goal", "player_shots_on_goal_alternate"} and line >= 2.5
                            or market in {"player_points", "player_points_alternate"} and line == 0.5
                            and projection is not None and projection >= 1))
            sample = numeric(row.get("sample_games"))
            season_average = numeric(row.get("season_average"))
            eligible = (eligible and sample is not None and sample >= 20
                        and season_average is not None
                        and season_average >= (3 if "shots_on_goal" in market else 0.9))
            edge = numeric(row["edge"])
            matchup = f"{row['team']} vs {row['opponent']}"
        else:
            player, market, line = row["player"], row["market"], numeric(row["line"])
            price, projection = numeric(row["odds"]), numeric(row["projection"])
            snap, probability = numeric(row["snap_share"]), None
            tier = row["tier"]
            stat = row["stat"].replace("_", " ")
            matching = any(p["player"].startswith(player + " (")
                           and p["prop"].casefold() == f"over {line:g} {stat}" and numeric(p["odds"]) == price
                           for p in published) if line is not None else False
            eligible = (snap is not None and snap >= .7 and line is not None
                        and stat in {"passing yards", "receiving yards", "rushing yards"}
                        and (stat not in {"receiving yards", "rushing yards"} or 49.5 <= line < 99.5)
                        and ("alternate" not in market or line == 49.5))
            edge = numeric(row["edge_pct"])
            matchup = f"{row['team']} vs {row['opponent']}"
        if (not matching or not eligible
                or tier not in {"TOP PRIORITY", "STRONG LEAN"} or price is None or abs(price) < 100
                or projection is None or line is None or projection <= line or edge is None
                or (probability is not None and not 0 <= probability <= 1)):
            continue
        choices.append({"sport": sport, "player": player, "matchup": matchup, "start": start,
                        "market": market, "line": line, "price": price, "projection": projection,
                        "probability": probability, "edge": edge})
    return choices


def recommend(choices, game_legs):
    from build_parlay import matchup_key

    scales = {"NBA": (220, 15), "NFL": (44, 7), "NHL": (5.5, 1.5)}
    ranked = []
    for pick in choices:
        game = matchup_key(pick["sport"], pick["matchup"])
        matches = [row for row in game_legs if matchup_key(row[0], row[1]) == game
                   and abs((row[2] - pick["start"]).total_seconds()) <= 3600]
        context = "Unavailable"
        environment = 0
        if matches:
            row = max(matches, key=lambda row: (row[9] is not None, row[9] or 0, row[3] == "Over"))
            total = row[9]
            if total is not None:
                baseline, spread = scales[pick["sport"]]
                environment = max(-1, min(1, (total - baseline) / spread))
                context = f"Market total {total:g}"
            if row[3] == "Over":
                environment += 0.25
                context = f"{context}; Over signal" if total is not None else "Over signal"
            elif row[3] == "Under":
                environment -= 0.25
                context = f"{context}; Under signal" if total is not None else "Under signal"
        cushion = min(0.6, (pick["projection"] - pick["line"]) / pick["line"])
        ranked.append((cushion + 0.6 * environment, pick, game, context))
    ranked.sort(key=lambda item: (-item[0], item[1]["start"], item[1]["player"]))
    selected, used_games, used_players = [], set(), set()
    for _, pick, game, context in ranked:
        player = (pick["sport"], pick["player"].casefold())
        if game in used_games or player in used_players:
            continue
        selected.append({**pick, "game_context": context})
        used_games.add(game)
        used_players.add(player)
        if len(selected) == 5:
            break
    return selected if len(selected) >= 3 else []
