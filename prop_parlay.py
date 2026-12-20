"""Select conservative player props from published individual plays."""
import csv
import io
import re
from datetime import datetime
from urllib.parse import quote
from urllib.request import Request, urlopen
import os


def fetch(sport, path):
    request = Request(
        f"https://api.github.com/repos/eookodik/{sport}-Player-Props/contents/{quote(path)}?ref=main",
        headers={"Accept": "application/vnd.github.raw+json", "User-Agent": "Cross-Sport-Parlay-Builder"},
    )
    request.add_unredirected_header("Authorization", f"Bearer {os.environ['GH_PAT']}")
    with urlopen(request, timeout=45) as response:
        return response.read().decode("utf-8-sig")


def individual_rows(text):
    match = re.search(r"^## Top individual(?: player prop)? plays\s*$", text, re.I | re.M)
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


def select(sport, report, data, now):
    from build_parlay import instant, numeric

    if sport == "NHL":
        current = now.strftime("%Y-%m-%d") in report.splitlines()[0]
    elif sport == "NBA":
        current = now.strftime("%b %d, %Y").replace(" 0", " ") in report
    else:
        current = now.strftime("%Y-%m-%d") in report.splitlines()[2]
    if not current:
        raise ValueError(f"{sport} player prop report is not current")
    published = individual_rows(report)
    reader = csv.DictReader(io.StringIO(data))
    if not reader.fieldnames:
        raise ValueError("Player prop CSV header missing")
    rows = list(reader)
    choices = []
    for row in rows:
        if sport == "NBA":
            start = instant(row["game_time"])
            player, market, line = row["player"], row["market"], numeric(row["line"])
            price, projection = numeric(row["odds"]), numeric(row["projection"])
            minutes, probability = numeric(row["minutes"]), numeric(row["probability"])
            tier = row["tier"]
            matching = any(p["player"] == player and p["prop"].casefold() == f"{market} over"
                           and numeric(p["line"]) == line and numeric(p["odds"]) == price for p in published)
            eligible = (row["side"].casefold() == "over" and row["locked"].casefold() == "false"
                        and minutes is not None and minutes >= 28
                        and market in {"points", "rebounds", "assists"}
                        and line is not None and line >= (14.5 if market == "points" else 4.5))
            edge = numeric(row["edge"])
            matchup = f"{row['team']} vs {row['opponent']}"
        elif sport == "NHL":
            start = instant(row["puck_drop"])
            player, market, line = row["player"], row["market"], numeric(row["point"])
            price, projection = numeric(row["american_odds"]), numeric(row["model_projection"])
            minutes, probability = numeric(row["average_toi_minutes"]), numeric(row["model_probability"])
            tier = row["recommendation"]
            matching = any(p["player"] == player and p["market"] == market
                           and numeric(p["over line"]) == line and numeric(p["fanduel price"]) == price
                           for p in published)
            eligible = (row["side"].casefold() == "over" and minutes is not None and minutes >= 19
                        and line is not None and (
                            market in {"player_shots_on_goal", "player_shots_on_goal_alternate"} and line >= 2.5
                            or market in {"player_points", "player_points_alternate"} and line == 0.5))
            edge = numeric(row["edge"])
            matchup = f"{row['team']} vs {row['opponent']}"
        else:
            start = instant(row["kickoff"])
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
        if (start.date() != now.date() or start <= now or not matching or not eligible
                or tier not in {"TOP PRIORITY", "STRONG LEAN"} or price is None or abs(price) < 100
                or projection is None or line is None or projection <= line or edge is None
                or (probability is not None and not 0 <= probability <= 1)):
            continue
        choices.append({"sport": sport, "player": player, "matchup": matchup, "start": start,
                        "market": market, "line": line, "price": price, "projection": projection,
                        "probability": probability, "edge": edge})
    choices.sort(key=lambda pick: (-(pick["probability"] if pick["probability"] is not None else pick["edge"]),
                                   -pick["edge"], pick["start"], pick["player"]))
    selected, used = [], set()
    for pick in choices:
        if pick["player"] not in used:
            selected.append(pick)
            used.add(pick["player"])
        if len(selected) == 5:
            break
    return selected if len(selected) >= 3 else []
