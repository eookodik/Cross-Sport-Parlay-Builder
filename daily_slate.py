"""Parse published model tables and render an uncapped daily slate."""
import json
import math
import re
from datetime import datetime, time, timedelta
from html import escape, unescape
from zoneinfo import ZoneInfo

from picks_tracker import normalize, teams

ET = ZoneInfo("America/New_York")
SOURCES = ("NBA", "NHL", "NFL", "CFB", "CBB", "Soccer")
PROP_SOURCES = ("NBA", "NHL", "NFL")
BIG_FIVE = {
    "epl", "premierleague", "englishpremierleague", "laliga", "spanishlaliga",
    "seriea", "italianseriea", "bundesliga", "germanbundesliga",
    "ligue1", "frenchligue1",
}
TIME_COLUMNS = ("Start ET", "Time (ET)", "Kickoff ET", "Kickoff (ET)",
                "Date / Time (ET)", "Time", "ET", "Kickoff", "Kickoff/Time (ET)",
                "Tip-Off ET", "Puck Drop ET")
GAME_COLUMNS = ("Matchup", "Game", "Match")
PLAYER_COLUMNS = ("Player (Team)", "Player / Team", "Player")
LINE_COLUMNS = ("Pick / Odds", "Line / Odds", "Line/Buy-Down", "Buy-Down",
                "Buy-3", "Line", "Over Line", "Selection / Pick", "Pick")
MARKET_COLUMNS = ("Prop/Market", "Prop", "Market")
DECISION_COLUMNS = ("Tier", "Decision", "Decision/Tier", "Verdict")


def clean(value):
    value = re.sub(r"<br\s*/?>", " ", value, flags=re.I)
    return unescape(re.sub(r"<[^>]*>", "", value).replace("**", "").strip())


def key(value):
    return re.sub(r"[^a-z0-9]+", "", value.casefold())


def field(row, *names):
    for name in names:
        value = row.get(key(name), "").strip()
        if value and value not in {"—", "-", "N/A"}:
            return clean(value)
    return ""


def eligible_odds(value):
    match = re.search(r"(?<!\d)([+-]\d{3,})(?!\d)", value.replace(",", ""))
    return not match or int(match[1]) >= -220


def tier(value):
    match = re.search(r"\b(TOP PRIORITY|STRONG LEAN|TOP|STRONG|PLAY)\b(?:\s*\((\d+(?:\.\d+)?)\))?",
                      value.upper())
    if not match:
        return "", None
    return ("TOP PRIORITY" if match[1] in {"TOP", "TOP PRIORITY", "PLAY"} else "STRONG LEAN",
            float(match[2]) if match[2] else None)


def start_time(value, day):
    value = clean(value).replace("·", " ").strip()
    value = re.sub(r"\s+(?:ET|EST|EDT)$", "", value, flags=re.I)
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return parsed.replace(tzinfo=ET) if parsed.tzinfo is None else parsed.astimezone(ET)
    except ValueError:
        pass
    weekday = re.match(r"^(Mon|Tue|Wed|Thu|Fri|Sat|Sun)\s+", value, flags=re.I)
    if weekday:
        day += timedelta(days=(("mon", "tue", "wed", "thu", "fri", "sat", "sun")
                                .index(weekday[1].casefold()) - day.weekday()) % 7)
        value = value[weekday.end():]
    for fmt in ("%a %b %d %I:%M %p", "%b %d, %Y %I:%M %p", "%Y-%m-%d %I:%M %p",
                "%Y-%m-%d %H:%M", "%b %d %I:%M %p", "%m/%d %H:%M",
                "%I:%M %p", "%H:%M"):
        try:
            parsed = datetime.strptime(value, fmt)
            if "%Y" not in fmt:
                if "%d" in fmt:
                    candidates = [parsed.replace(year=year) for year in
                                  (day.year - 1, day.year, day.year + 1)]
                    parsed = min(candidates, key=lambda candidate: abs((candidate.date() - day).days))
                else:
                    parsed = datetime.combine(day, parsed.time())
            return parsed.replace(tzinfo=ET)
        except ValueError:
            continue
    raise ValueError(f"Unrecognized ET start time: {value!r}")


def tables(text):
    headings = {}
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        heading = re.match(r"^(#{1,6})\s+(.+)$", lines[i])
        if heading:
            level = len(heading[1])
            headings = {n: title for n, title in headings.items() if n < level}
            headings[level] = clean(heading[2])
        if i + 1 >= len(lines) or "|" not in lines[i]:
            i += 1
            continue
        columns = [clean(cell) for cell in lines[i].strip().strip("|").split("|")]
        divider = [cell.strip() for cell in lines[i + 1].strip().strip("|").split("|")]
        if len(columns) != len(divider) or not all(re.fullmatch(r":?-{3,}:?", c) for c in divider):
            i += 1
            continue
        yield " / ".join(headings.values()), dict.fromkeys(map(key, columns), "")
        i += 2
        while i < len(lines) and "|" in lines[i] and not lines[i].lstrip().startswith("#"):
            cells = [clean(cell) for cell in lines[i].strip().strip("|").split("|")]
            if len(cells) != len(columns):
                raise ValueError("Malformed published table row")
            yield " / ".join(headings.values()), dict(zip(map(key, columns), cells))
            i += 1


def parse(text, sport, now, *, props=False):
    choices = []
    report_date = now.astimezone(ET).date()
    has_table = False
    title = re.search(r"^# .*?(\d{4}-\d\d-\d\d)\b", text, re.M)
    if not title:
        title = re.search(r"^(?:Updated:|_?Generated)\s*(\d{4}-\d\d-\d\d)\b", text, re.M | re.I)
    source_day = datetime.fromisoformat(title[1]).date() if title else None
    if source_day is None:
        generated = re.search(r"Generated\s+([A-Za-z]{3} \d{1,2}, \d{4})", text)
        if generated:
            source_day = datetime.strptime(generated[1], "%b %d, %Y").date()
    for heading, row in tables(text):
        has_table = True
        if re.search(r"\bparlays?\b", heading, re.I):
            continue
        if sport == "NHL" and not props and re.search(r"\bunders?\b", heading, re.I):
            continue
        time_columns = {key(name) for name in TIME_COLUMNS}
        identity_columns = {key(name) for name in (PLAYER_COLUMNS if props else GAME_COLUMNS)}
        market_columns = {key(name) for name in MARKET_COLUMNS + LINE_COLUMNS}
        if not (time_columns.intersection(row) and identity_columns.intersection(row)
                and market_columns.intersection(row)
                and ({key(name) for name in DECISION_COLUMNS}.intersection(row) or tier(heading)[0])):
            continue
        clock = field(row, *TIME_COLUMNS)
        identity = field(row, *(PLAYER_COLUMNS if props else GAME_COLUMNS))
        decision = field(row, *DECISION_COLUMNS)
        if not any(row.values()) or not identity:
            if clock in {"", "None"}:
                continue
        decision = decision or heading
        if not clock or not identity:
            if any(row.values()) and tier(decision)[0]:
                raise ValueError(f"{sport} qualifying row lacks time or identity")
            continue
        rating, score = tier(decision)
        if not rating:
            continue
        if sport == "Soccer":
            league = field(row, "League")
            if not league:
                heading_key = key(heading)
                league = next((name for name in sorted(BIG_FIVE, key=len, reverse=True)
                               if name in heading_key), "")
            if not league:
                raise ValueError("Soccer qualifying row lacks league")
            if key(league) not in BIG_FIVE:
                continue
        table_day = source_day
        heading_date = re.search(r"\b([A-Za-z]{3} \d{1,2}, \d{4})\b", heading)
        if heading_date:
            table_day = datetime.strptime(heading_date[1], "%b %d, %Y").date()
        if source_day and source_day < report_date and not re.search(r"\b\d{4}\b", clock):
            raise ValueError(f"Stale {sport} report dated {source_day}")
        start = start_time(clock, table_day or report_date)
        if start.astimezone(ET).date() != report_date or start <= now:
            continue
        market = field(row, *MARKET_COLUMNS)
        line = field(row, *LINE_COLUMNS)
        odds = field(row, "Odds", "Price", "Market Price")
        if key("Pick / Odds") in row or key("Line / Odds") in row:
            quote = re.search(r"(?:/\s*|\()([+-]\d{3,})", line)
            if quote:
                odds = odds or quote[1]
            line = re.split(r"\s*/\s*|\s*\([+-]\d{3,}\)", line, maxsplit=1)[0].strip()
        if not eligible_odds(odds):
            continue
        if not props:
            line = re.sub(r"^O(?=\d)", "Over ", line)
            line = re.sub(r"^U(?=\d)", "Under ", line)
            if line and re.fullmatch(r"\d+(?:\.\d+)?", line):
                line = "Over " + line
        if line and market and line.casefold() not in market.casefold():
            market += " " + line
        else:
            market = market or line
        if not market:
            raise ValueError(f"{sport} qualifying row lacks a market/line")
        if sport == "NHL" and not props and re.search(r"\bunder\b", market, re.I):
            continue
        explicit_score = field(row, "Score", "Composite Score")
        if explicit_score:
            try:
                score = float(explicit_score)
            except ValueError:
                raise ValueError(f"Invalid composite score: {explicit_score}") from None
            if not math.isfinite(score):
                raise ValueError(f"Invalid composite score: {explicit_score}")
        player, team = "", ""
        matchup = field(row, *GAME_COLUMNS)
        if re.fullmatch(r"[+-]?\d+(?:\.\d+)?%", matchup):
            matchup = ""
        if props:
            match = re.fullmatch(r"(.+?)\s*(?:\(([^()]+)\)|/\s*([^/]+))", identity)
            if match:
                player, team = match[1].strip(), (match[2] or match[3]).strip()
            else:
                game = re.fullmatch(r"([^()]+)\s*\((.+)\)", field(row, "Team (Game)"))
                if game:
                    player, team, matchup = identity, game[1].strip(), game[2].strip()
                elif field(row, "Player") == identity:
                    player, team = identity, field(row, "Team")
                else:
                    raise ValueError(f"Player/team missing: {identity}")
            identity = f"{player} ({team})" if team else player
        pick = {
            "sport": sport, "kind": "prop" if props else "game",
            "start": start.isoformat(), "identity": identity,
            "matchup": matchup, "player": player, "team": team,
            "market": market, "odds": odds,
            "projection": field(row, "Proj", "Projection", "Proj xG", "Proj / L10", "Proj (A-H)", "Proj A-H"),
            "probability": field(row, "Win%", "Win %", "Hit%", "Hit %", "Hit/Win%", "Hit Estimate", "Hit"),
            "score": score, "tier": rating,
        }
        if pick not in choices:
            choices.append(pick)
    if not has_table and not re.search(r"\bNo qualifying\b[^\n]*\bplays\b", text, re.I):
        raise ValueError(f"{sport} {'props' if props else 'scoring'} report has no recognizable table")
    return deduplicate_games(choices)


def sort_key(pick):
    return (datetime.fromisoformat(pick["start"]),
            -(pick["score"] if pick["score"] is not None else float("-inf")),
            pick["sport"], pick["identity"], pick["market"])


def pick_rank(pick):
    return (0 if pick["tier"] == "TOP PRIORITY" else 1,
            -(pick["score"] if pick["score"] is not None else float("-inf")),
            sort_key(pick))


def display_projection(pick):
    projection = pick["projection"]
    if pick["kind"] == "game":
        split = re.fullmatch(r"(.+?)\s*\(([\d.]+)\)", projection)
        if split:
            return f"{split[2]} ({split[1]})"
    return projection


def display_prop(market):
    stat_names = {
        "points": "Pts", "rebounds": "Reb", "assists": "Ast",
        "steals": "Stl", "blocks": "Blk", "turnovers": "TO",
    }
    compact = re.fullmatch(r"(3PM|SOG)\s+(Over|Under)\s+([\d.]+)(?:\s+\(Alt\))?", market, re.I)
    if compact:
        side = "O" if compact[2].casefold() == "over" else "U"
        return f"{side}{compact[3]} {compact[1].upper()}"
    match = re.fullmatch(
        r"(Points|Rebounds|Assists|Steals|Blocks|Turnovers)\s+(Over|Under)\s+"
        r"([\d.]+)(?:\s+\(Alt\))?", market, re.I)
    if match:
        side = "O" if match[2].casefold() == "over" else "U"
        return f"{side}{match[3]} {stat_names[match[1].casefold()]}"
    return market


def deduplicate_games(picks):
    selected = []
    best_games = {}
    for pick in picks:
        if pick["kind"] != "game":
            selected.append(pick)
            continue
        matchup = pick["matchup"] or pick["identity"]
        try:
            sides = teams(matchup)
        except ValueError:
            sides = (matchup,)
        game = (pick["sport"], tuple(sorted(normalize(side) for side in sides)))
        previous = best_games.get(game)
        if previous is None:
            best_games[game] = pick
        elif pick_rank(pick) < pick_rank(previous):
            best_games[game] = pick
    selected.extend(best_games.values())
    return selected


def wave(pick):
    clock = datetime.fromisoformat(pick["start"]).astimezone(ET).time()
    return 1 if clock < time(14) else 2 if clock <= time(18, 30) else 3


def team_key(sport, name):
    normalized = normalize(name)
    if sport != "NBA":
        return normalized
    from build_parlay import TEAM_NAMES

    aliases = {normalize(team): normalize(code) for code, team in TEAM_NAMES.items()}
    return aliases.get(normalized, normalized)


def game_teams(pick, games):
    matchup = pick["matchup"] or (pick["identity"] if pick["kind"] == "game" else "")
    if matchup:
        try:
            teams(matchup)
        except ValueError:
            matchup = ""
    if not matchup and pick["team"]:
        matches = []
        for game in games:
            if game["sport"] != pick["sport"] or game["start"] != pick["start"]:
                continue
            try:
                sides = teams(game["identity"])
            except ValueError:
                continue
            if team_key(pick["sport"], pick["team"]) in {
                    team_key(pick["sport"], side) for side in sides}:
                matches.append(sides)
        if len(matches) == 1:
            return matches[0]
        return None
    try:
        sides = teams(matchup)
        if pick["kind"] == "prop":
            if team_key(pick["sport"], pick["team"]) not in {
                    team_key(pick["sport"], side) for side in sides}:
                return None
        return sides
    except ValueError:
        return None


def ticket(candidates, games, *, require_mix=False, require_cross=False):
    if require_mix:
        for game in candidates:
            if game["kind"] != "game":
                continue
            for prop in candidates:
                if prop["kind"] != "prop" or prop["sport"] == game["sport"]:
                    continue
                result = ticket([game, prop] + [p for p in candidates if p is not game and p is not prop],
                                games, require_cross=require_cross)
                if game in result and prop in result:
                    return result
        return []
    selected, sports, used_teams, used_players = [], set(), set(), set()
    for pick in candidates:
        sides = game_teams(pick, games)
        if not sides or pick["sport"] in sports:
            continue
        side_ids = {normalize(side) for side in sides}
        player = normalize(pick["player"])
        if len(side_ids) != 2 or side_ids & used_teams or player and player in used_players:
            continue
        selected.append(pick)
        sports.add(pick["sport"])
        used_teams.update(side_ids)
        if player:
            used_players.add(player)
    if len(selected) < 2 or (require_cross and len(sports) < 2):
        return []
    return selected


def render(now, picks, missing, previous="", cbb_unavailable=()):
    report_date = now.astimezone(ET).date()
    marker = re.search(r"<!-- daily-slate:(.*?) -->", previous)
    old = json.loads(marker[1]) if marker else []
    if not marker:
        updated = re.search(r"\*\*Report date\*\* · (\d{4}-\d\d-\d\d) · Updated "
                            r"(\d{4}-\d\d-\d\d \d\d:\d\d [AP]M)", previous)
        if updated and updated[1] == now.date().isoformat():
            from report_history import parse_report
            published = datetime.strptime(updated[2], "%Y-%m-%d %I:%M %p").replace(tzinfo=ET)
            parsed = parse_report(previous, published)
            if parsed:
                for row in parsed[1]["active"]:
                    old.append({"sport": row[0], "kind": "game", "start": row[2].isoformat(),
                                "identity": row[1], "matchup": row[1], "player": "", "team": "",
                                "market": f"{row[3]} {row[4]:g}", "odds": "",
                                "projection": "", "probability": "", "score": None, "tier": row[5]})
    started = [p for p in old if datetime.fromisoformat(p["start"]).astimezone(ET).date() == report_date
               and datetime.fromisoformat(p["start"]) <= now]
    eligible = (p for p in picks
                if datetime.fromisoformat(p["start"]).astimezone(ET).date() == report_date
                and datetime.fromisoformat(p["start"]) > now
                and eligible_odds(p["odds"]))
    upcoming = sorted(deduplicate_games(eligible), key=sort_key)
    archive = sorted(started, key=sort_key)
    games = [p for p in upcoming if p["kind"] == "game"]
    tickets = [
        ("Cross-Sport TOP PRIORITY Core", ticket(sorted(
            (p for p in upcoming if p["tier"] == "TOP PRIORITY"), key=pick_rank), games, require_cross=True)),
        ("Multi-Sport Prop & Total Mix", ticket(sorted(upcoming, key=pick_rank), games,
                                               require_cross=True, require_mix=True)),
        ("Evening Wave Parlay", ticket(sorted((p for p in upcoming if wave(p) == 3), key=pick_rank), games)),
    ]
    state = json.dumps(archive + upcoming, ensure_ascii=True, separators=(",", ":")).replace("--", "\\u002d\\u002d")
    unavailable_state = json.dumps(sorted(cbb_unavailable), separators=(",", ":")).replace("--", "\\u002d\\u002d")
    lines = ["# Daily Cross-Sport Slate", "",
             f"**Report date** · {now.date()} · Updated {now:%Y-%m-%d %I:%M %p %Z}",
             f"<!-- daily-slate:{state} -->",
             f"<!-- cbb-unavailable: {unavailable_state} -->", ""]
    if missing:
        lines += ["**INCOMPLETE BOARD** · Unavailable sources: " + ", ".join(missing) + ".", ""]
    lines += ["All selections are unverified source recommendations, not guaranteed bets. "
              "Unknown odds, projections, probabilities and scores are shown as —. "
              "The historical grader tracks only uniquely identifiable, priced game totals for the report date; "
              "props and reference parlays are not graded.", ""]
    titles = ("Early / Morning (Before 2:00 PM ET)",
              "Mid-Afternoon (2:00 PM – 6:30 PM ET)",
              "Late Evening (After 6:30 PM ET)")
    for n, title in enumerate(titles, 1):
        lines += [f"## Wave {n} — {title}", ""]
        for rating in ("TOP PRIORITY", "STRONG LEAN"):
            for kind, label in (("game", "Games"), ("prop", "Player Props")):
                section = [p for p in upcoming if wave(p) == n and p["kind"] == kind
                           and p["tier"] == rating]
                if not section:
                    continue
                lines += [f"#### {rating} — {label}", ""]
                columns = (("Time", "Sport", "Matchup", "Pick", "Odds", "Proj", "Win%", "Score")
                           if kind == "game" else
                           ("Time", "Sport", "Player (Team)", "Prop", "Odds", "Proj", "Win%", "Score"))
                lines += ["| " + " | ".join(columns) + " |",
                          "|" + "|".join("---" for _ in columns) + "|"]
                for p in section:
                    start = datetime.fromisoformat(p["start"]).astimezone(ET)
                    stamp = start.strftime("%I:%M %p").lstrip("0")
                    identity = p["identity"]
                    market = display_prop(p["market"]) if kind == "prop" else p["market"]
                    values = (stamp, p["sport"], identity, market, p["odds"],
                              display_projection(p), p["probability"],
                              p["score"] if p["score"] is not None else "")
                    def safe(value):
                        return escape(str(value)).replace("|", "&#124;") if value is not None and value != "" else "—"
                    lines.append("| " + " | ".join(safe(value) for value in values) + " |")
                lines.append("")
    lines += ["## Ranked Parlays", "",
              "Reference only; one leg per sport is used conservatively when team aliases cannot be verified. "
              "Props without an identifiable game are excluded. Odds and outcomes may change.", ""]
    for index, (title, selected) in enumerate(tickets, 1):
        lines += [f"### Parlay {index}: {title}", ""]
        if not selected:
            lines += ["Not enough identifiable, non-overlapping legs.", ""]
            continue
        for p in sorted(selected, key=sort_key):
            start = datetime.fromisoformat(p["start"]).astimezone(ET)
            lines.append(f'- {start:%b %d %I:%M %p ET} · {escape(p["sport"])} · '
                         f'{escape(p["identity"])} · {escape(p["market"])} · {escape(p["odds"] or "—")}')
        lines.append("")
    if archive:
        lines += ["## Completed-wave log", "",
                  "Previously published plays whose games have started; not current recommendations.", ""]
        for p in archive:
            start = datetime.fromisoformat(p["start"]).astimezone(ET)
            lines.append(f'- Wave {wave(p)} · {start:%I:%M %p ET} · {escape(p["sport"])} · '
                         f'{escape(p["identity"])} · {escape(p["market"])} · {escape(p["tier"])}')
        lines.append("")
    grading = re.search(r"<!-- daily-grading:start -->.*?<!-- daily-grading:end -->", previous, re.S)
    if grading:
        lines += [grading.group(), ""]
    return "\n".join(lines)
