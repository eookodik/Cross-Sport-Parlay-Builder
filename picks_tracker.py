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


def update_snapshot(now, snapshot, missing=(), path=LOG):
    """Replace unstarted recommendations; retain snapshots once a game starts."""
    day = now.date().isoformat()
    rows = load_log(path)
    by_key = {(row["date"], row["game_id"]): row for row in rows}
    current = {}
    for row in snapshot["active"]:
        stake = snapshot["allocated"].get(id(row), 0)
        if not stake:
            continue
        leg = snapshot_leg(row)
        key = (day, leg["game_id"])
        if key in current:
            raise ValueError(f"Multiple funded selections for {leg['matchup']}")
        current[key] = blank_row(date=day, kind="straight", stake=f"{stake:.2f}", era=era(day),
                                 provenance="live_snapshot", legs="", **leg)
    for key, old in list(by_key.items()):
        if (key[0] == day and old["kind"] == "straight" and not old["result"] and old["sport"] not in missing
                and datetime.fromisoformat(old["start_et"]) > now and key not in current):
            del by_key[key]
    for key, row in current.items():
        old = by_key.get(key)
        if old is None or (not old["result"] and datetime.fromisoformat(old["start_et"]) > now):
            by_key[key] = row

    # An incomplete board cannot safely replace a cross-sport ticket.
    if not missing:
        for slot, picks, stake in snapshot["parlays"]:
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
                stake=f"{stake:.2f}", era=era(day), provenance="live_snapshot",
                odds_source="estimated" if any(leg["odds_source"] == "estimated" for leg in legs) else "verified",
                legs=json.dumps(legs, separators=(",", ":"), sort_keys=True))
    save_log(list(by_key.values()), path)
