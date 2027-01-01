"""Persist pregame recommendation snapshots, not records of bets placed."""
import csv
import hashlib
import json
import os
import re
import tempfile
import unicodedata
from datetime import datetime
from pathlib import Path

LOG = Path("data/settled_picks_log.csv")
UPSTREAM_LOG = Path("data/upstream_picks_log.json")
FIELDS = ("date", "game_id", "kind", "sport", "matchup", "start_et", "side", "line",
          "tier", "odds", "odds_source", "stake", "era", "provenance", "legs",
          "result", "score", "profit_dollars", "profit_units", "score_source", "score_method")


def era(day):
    return "v2_live_rules" if day >= "2026-12-16" else "v1_setup_bugs"


def normalize(value):
    value = unicodedata.normalize("NFKD", value).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", "", value)


def teams(matchup):
    parts = re.split(r"\s+(?:@|vs\.?)\s+", matchup, flags=re.I)
    if len(parts) != 2 or not all(normalize(part) for part in parts):
        raise ValueError(f"Cannot identify both teams in matchup: {matchup}")
    return parts


def cbb_matches(matchup, unavailable):
    """Compare both schools in either order, allowing an added mascot suffix."""
    names = [" ".join(part.casefold().split()) for part in teams(matchup)]

    def same_school(a, b):
        if a == b:
            return True
        short, long = sorted((a, b), key=len)
        if not long.startswith(short + " "):
            return False
        suffix = long[len(short):].strip()
        return suffix.split()[0] not in {"state", "university", "college", "tech", "a&m"}

    return any((same_school(names[0], a) and same_school(names[1], b))
               or (same_school(names[0], b) and same_school(names[1], a))
               for a, b in unavailable)


def purge_unavailable(rows, now, unavailable):
    """Drop unstarted, unsettled CBB recommendations and tickets containing them."""
    def ineligible(leg):
        line = leg.get("line")
        return (leg.get("sport") == "CBB"
                and (line not in (None, "") and float(line) < 146.5
                     or bool(unavailable) and cbb_matches(leg["matchup"], unavailable)))

    def invalid(row):
        if row.get("date") != now.date().isoformat() or row.get("result"):
            return False
        if datetime.fromisoformat(row["start_et"]) <= now:
            return False
        if row.get("kind") == "parlay":
            return any(ineligible(leg) for leg in json.loads(row["legs"]))
        return ineligible(row)

    return [row for row in rows if not invalid(row)]


def purge_cached_files(now, unavailable, log_path=LOG, upstream_path=UPSTREAM_LOG):
    if log_path.exists():
        rows = load_log(log_path)
        filtered = purge_unavailable(rows, now, unavailable)
        if filtered != rows:
            save_log(filtered, log_path)
    if upstream_path.exists():
        with upstream_path.open(encoding="utf-8") as source:
            rows = json.load(source)
        filtered = purge_unavailable(rows, now, unavailable)
        if filtered != rows:
            name = None
            try:
                with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=upstream_path.parent,
                                                 delete=False) as target:
                    name = target.name
                    json.dump(filtered, target, indent=2, ensure_ascii=False)
                    target.write("\n")
                os.replace(name, upstream_path)
            finally:
                if name and os.path.exists(name):
                    os.unlink(name)


def game_id(sport, matchup):
    identities = sorted(normalize(part) for part in teams(matchup))
    digest = hashlib.sha256("|".join((sport, *identities)).encode()).hexdigest()[:20]
    return f"{sport.lower()}:{digest}"


def load_log(path=LOG):
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as source:
        reader = csv.DictReader(source)
        if tuple(reader.fieldnames or ()) != FIELDS:
            raise ValueError(f"Unexpected log columns in {path}")
        rows = list(reader)
    keys = [(row["date"], row["game_id"]) for row in rows]
    if len(keys) != len(set(keys)):
        raise ValueError(f"Duplicate date/game_id in {path}")
    return rows


def save_log(rows, path=LOG):
    path.parent.mkdir(parents=True, exist_ok=True)
    name = None
    try:
        with tempfile.NamedTemporaryFile("w", newline="", encoding="utf-8",
                                         dir=path.parent, delete=False) as target:
            name = target.name
            writer = csv.DictWriter(target, fieldnames=FIELDS, lineterminator="\n")
            writer.writeheader()
            writer.writerows(sorted(rows, key=lambda row: (row["date"], row["game_id"])))
        os.replace(name, path)
    finally:
        if name and os.path.exists(name):
            os.unlink(name)


def blank_row(**values):
    return dict.fromkeys(FIELDS, "") | values


def snapshot_leg(row):
    sport, matchup, start, side, line, tier, _, odds, _, _ = row
    if line is None:
        raise ValueError(f"Missing total for {sport} {matchup}")
    return {"game_id": game_id(sport, matchup), "sport": sport, "matchup": matchup,
            "start_et": start.isoformat(), "side": side, "line": str(line), "tier": tier,
            "odds": str(odds if odds is not None else -140),
            "odds_source": "verified" if odds is not None else "estimated"}


def update_snapshot(now, snapshot, missing=(), path=LOG, *, cbb_unavailable=()):
    """Replace unstarted recommendations; retain snapshots once a game starts."""
    day = now.date().isoformat()
    snapshot_era = snapshot.get("era", era(day))
    rows = purge_unavailable(load_log(path), now, cbb_unavailable)
    by_key = {(row["date"], row["game_id"]): row for row in rows}
    current = {}
    for row in snapshot["active"]:
        if row[0] == "CBB" and cbb_matches(row[1], cbb_unavailable):
            continue
        stake = snapshot["allocated"].get(id(row), 0)
        leg = snapshot_leg(row)
        key = (day, leg["game_id"])
        if key in current:
            raise ValueError(f"Multiple selections for {leg['matchup']}")
        kind = ("model" if not stake else
                "paper" if id(row) in snapshot.get("paper", ()) else "straight")
        current[key] = blank_row(date=day, kind=kind, stake=f"{stake:.2f}", era=snapshot_era,
                                 provenance="live_snapshot", legs="", **leg)
    for key, old in list(by_key.items()):
        if (key[0] == day and old["kind"] in {"straight", "paper", "model"} and not old["result"] and old["sport"] not in missing
                and datetime.fromisoformat(old["start_et"]) > now and key not in current):
            del by_key[key]
    for key, row in current.items():
        old = by_key.get(key)
        if old is None or (not old["result"] and datetime.fromisoformat(old["start_et"]) > now):
            by_key[key] = row

    # An incomplete board cannot safely replace a cross-sport ticket.
    if not missing:
        for slot, picks, stake in snapshot["parlays"]:
            if any(pick[0] == "CBB" and cbb_matches(pick[1], cbb_unavailable) for pick in picks):
                picks, stake = [], 0
            prefix = f"parlay:{slot}:"
            existing = [row for row in by_key.values() if row["date"] == day
                        and row["kind"] == "parlay" and row["game_id"].startswith(prefix)]
            open_rows = [row for row in existing if not row["result"]
                         and datetime.fromisoformat(row["start_et"]) > now]
            if len(open_rows) > 1:
                raise ValueError(f"Multiple open parlays for slot {slot} on {day}")
            old = open_rows[0] if open_rows else None
            if not stake or len(picks) < 2:
                if old:
                    del by_key[(day, old["game_id"])]
                continue
            legs = [snapshot_leg(pick) for pick in picks]
            if len({leg["game_id"] for leg in legs}) != len(legs):
                raise ValueError("A parlay cannot contain the same game twice")
            sequence = max((int(row["game_id"].removeprefix(prefix)) for row in existing), default=0) + 1
            identifier = old["game_id"] if old else f"{prefix}{sequence}"
            start = min(datetime.fromisoformat(leg["start_et"]) for leg in legs)
            by_key[(day, identifier)] = blank_row(
                date=day, game_id=identifier, kind="parlay", start_et=start.isoformat(),
                stake=f"{stake:.2f}", era=snapshot_era, provenance="live_snapshot",
                odds_source="estimated" if any(leg["odds_source"] == "estimated" for leg in legs) else "verified",
                legs=json.dumps(legs, separators=(",", ":"), sort_keys=True))
    save_log(list(by_key.values()), path)
