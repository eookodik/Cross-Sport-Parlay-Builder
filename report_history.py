"""Reconstruct published selections from committed pregame reports."""
import json
import re
import subprocess
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from picks_tracker import game_id, load_log, update_snapshot

ET = ZoneInfo("America/New_York")
BASELINE = "2026-12-16"


def report_leg(day, cells):
    start_text, sport, matchup, selection, tier = cells[:5]
    start = datetime.strptime(f"{day} {start_text}", "%Y-%m-%d %I:%M %p").replace(tzinfo=ET)
    match = re.match(r"^(Over|Under)\s+(\d+(?:\.\d+)?)", selection)
    odds = re.match(r"^([+-]\d+)", cells[6])
    if sport not in {"CBB", "NBA", "NHL", "NFL", "CFB", "Soccer"} or not match or not odds:
        raise ValueError(f"Unrecognized report selection: {cells}")
    price = None if "*" in cells[6] else float(odds[1])
    if price is None and int(odds[1]) != -140:
        raise ValueError(f"Unsupported estimated price: {cells[6]}")
    return (sport, matchup, start, match[1], float(match[2]), tier, None, price, None, None)


def parse_report(text, published):
    date_match = re.search(r"\*\*Report date\*\*\s*·\s*(\d{4}-\d\d-\d\d)", text)
    if not date_match:
        raise ValueError("Report date missing")
    day = date_match[1]
    if day < BASELINE or published.astimezone(ET).date().isoformat() != day:
        return None
    slate = re.search(r"<!-- daily-slate:(.*?) -->", text)
    if slate:
        rows = json.loads(slate[1])
        choices = {}
        for pick in rows:
            if pick["kind"] != "game":
                continue
            start = datetime.fromisoformat(pick["start"])
            if start.date().isoformat() != day or start <= published:
                continue
            selection = re.match(r"^(Over|Under)\s+(\d+(?:\.\d+)?)", pick["market"], re.I)
            quote = re.search(r"(?<!\d)([+-]\d{3,})(?!\d)", pick["odds"])
            if not selection or not quote:
                continue
            try:
                identifier = game_id(pick["sport"], pick["identity"])
            except ValueError:
                continue
            row = (pick["sport"], pick["identity"], start, selection[1].title(),
                   float(selection[2]), pick["tier"], None, float(quote[1]), None, None)
            choices.setdefault(identifier, []).append(row)
        active = [group[0] for group in choices.values() if len(group) == 1]
        # Sources marked unavailable cannot safely invalidate earlier snapshots.
        missing_match = re.search(r"\*\*INCOMPLETE BOARD\*\* · Unavailable sources: ([^.]+)\.", text)
        missing = tuple(part.strip() for part in missing_match[1].split(",")
                        if part.strip() in {"NBA", "NHL", "NFL", "CFB", "CBB", "Soccer"}) if missing_match else ()
        return day, {"active": active, "allocated": {id(row): 0 for row in active},
                     "paper": set(), "parlays": [(1, [], 0), (2, [], 0)],
                     "era": "v3_daily_waves"}, missing
    missing_match = re.search(r"\*\*INCOMPLETE BOARD\*\* · Missing current source data for ([^.]+)\.", text)
    scoring_sports = {"CBB", "NBA", "NHL", "NFL", "CFB", "Soccer"}
    missing = tuple(part.strip() for part in missing_match[1].split(",")
                    if part.strip() in scoring_sports) if missing_match else ()
    headings = list(re.finditer(r"^## (Wave [1234](?:\b[^\n]*)?|Before Wave 1[^\n]*)$", text, re.M))
    waves = [heading.group(1).split(" ", 2)[1] for heading in headings
             if heading.group(1).startswith("Wave ")]
    if waves not in (["1", "2"], ["1", "2", "3"], ["1", "2", "3", "4"]):
        raise ValueError("Report must contain ordered Wave 1 and Wave 2, with optional Waves 3 and 4")
    active, allocated, paper = [], {}, set()
    for heading in headings:
        end = re.search(r"^## ", text[heading.end():], re.M)
        section = text[heading.end():heading.end() + end.start()] if end else text[heading.end():]
        for line in section.splitlines():
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if re.match(r"^#\d+$", cells[0]):
                if len(cells) not in (9, 10):
                    raise ValueError(f"Unrecognized wave row: {line}")
                cells = cells[1:]
            elif not re.match(r"^\d\d:\d\d [AP]M$", cells[0]):
                continue
            elif len(cells) == 9:
                start, sport, matchup, pick, odds, _, rating, _, stake = cells
                cells = [start, sport, matchup, pick, rating, "", odds, stake]
            elif len(cells) != 8:
                raise ValueError(f"Unrecognized wave row: {line}")
            if "overflow" in cells[-1].lower():
                continue
            row = report_leg(day, [*cells[:5], "", cells[-2]])
            stake_match = re.match(r"^\$(\d+(?:\.\d+)?)", cells[-1])
            if not stake_match:
                raise ValueError(f"Unrecognized wave stake: {line}")
            if row[2] <= published:
                continue
            active.append(row)
            allocated[id(row)] = float(stake_match[1])
            if "paper" in cells[-1].lower():
                paper.add(id(row))
    parlays = []
    for slot in (1, 2):
        match = re.search(rf"^## Ticket {slot}\s*·[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
        if not match:
            parlays.append((slot, [], 0))
            continue
        section = match[1]
        legs = []
        for line in section.split("**Combined Odds**", 1)[0].splitlines():
            if not re.match(r"^\|\s*(?:\d+\s*\|\s*)?\d\d:\d\d [AP]M\s*\|", line):
                continue
            cells = [cell.strip() for cell in line.strip("|").split("|")]
            if len(cells) != 7:
                raise ValueError(f"Unrecognized ticket row: {line}")
            if cells[0].isdigit():
                cells = [*cells[1:6], "", cells[6]]
            legs.append(report_leg(day, cells))
        stake = re.search(r"\*\*Parlay Stake\*\*\s*·\s*\$(\d+(?:\.\d+)?)", section)
        amount = float(stake[1]) if stake else 0
        if not amount or any(leg[2] <= published for leg in legs):
            legs, amount = [], 0
        parlays.append((slot, legs, amount))
    return day, {"active": active, "allocated": allocated, "paper": paper, "parlays": parlays}, missing


def committed_reports():
    shallow = subprocess.run(["git", "rev-parse", "--is-shallow-repository"], check=True,
                             text=True, capture_output=True).stdout.strip()
    if shallow != "false":
        raise ValueError("Full git history is required to reconstruct pregame reports")
    log = subprocess.run(["git", "log", "--reverse", "--format=%H %cI", "--since=2026-12-16T00:00:00Z",
                          "--", "results/README.md"], check=True, text=True, capture_output=True).stdout
    for line in log.splitlines():
        commit, date = line.split(" ", 1)
        published = datetime.fromisoformat(date)
        text = subprocess.run(["git", "show", f"{commit}:results/README.md"],
                              check=True, text=True, capture_output=True).stdout
        yield published, text


def reconstruct(reports):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "picks.csv"
        count = 0
        for published, text in sorted(reports, key=lambda report: report[0]):
            parsed = parse_report(text, published)
            if parsed is None:
                continue
            _, snapshot, missing = parsed
            marker = re.search(r"^<!-- cbb-unavailable: (.+) -->$", text, re.M)
            unavailable = json.loads(marker[1]) if marker else []
            if not isinstance(unavailable, list) or any(
                not isinstance(game, list) or len(game) != 2
                or not all(isinstance(team, str) and team for team in game)
                for game in unavailable
            ):
                raise ValueError("Invalid CBB unavailable matchups in report")
            update_snapshot(published.astimezone(ET), snapshot, missing, path,
                            cbb_unavailable=unavailable)
            count += 1
        if not count:
            raise ValueError("No baseline report commits found")
        rows = load_log(path)
    for row in rows:
        row["provenance"] = "committed_report"
    return rows
