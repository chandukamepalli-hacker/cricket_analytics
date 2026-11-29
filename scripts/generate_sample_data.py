"""Generate the bundled SYNTHETIC sample payload used for offline demos and tests.

Why this file exists
--------------------
The real pipeline needs a Cricket Database API key.  A student demo, a marker or
a CI run cannot depend on a key or on live data, so this script produces a
fixture that is *structurally identical* to the real API responses (same keys,
same nesting, same types) but whose numbers are invented.  It is committed to
the repository as ``data/raw/sample/raw_cricket_data.json`` and is clearly
labelled ``"synthetic": true`` in its provenance block.

**No result in this fixture is real cricket data.**  Player names are invented,
the competition is called "Sample T20I Series", every match key starts with
``sample-``, and the data deliberately contains quality defects so the cleaning
and validation stages have something to find.

Run it with:
    python scripts/generate_sample_data.py
"""

from __future__ import annotations

import itertools
import json
import random
from datetime import date
from pathlib import Path

SEED = 20261129
OUTPUT = Path(__file__).resolve().parents[1] / "data" / "raw" / "sample" / "raw_cricket_data.json"

TEAMS: dict[str, dict] = {
    "india": {
        "name": "India",
        "players": [
            "A Rao", "V Pillai", "S Dutta", "R Menon", "M Chauhan", "N Bhat",
            "T Varma", "D Sengupta", "P Nair", "H Rathore", "G Desai",
        ],
    },
    "australia": {
        "name": "Australia",
        "players": [
            "B Hale", "C Whitlock", "D Mercer", "E Farrow", "F Quinn", "G Halstead",
            "H Byrne", "J Corrigan", "L Paxton", "M Ridgeway", "N Tulloch",
        ],
    },
    "sri-lanka": {
        "name": "Sri Lanka",
        "players": [
            "P Weerakoon", "D Liyanage", "K Bandara", "N Jayasooriya", "T Ekanayake",
            "S Wickrama", "R Abeysekara", "M Dissanayake", "A Kumarasinghe", "L Fernando", "C Rajapaksa",
        ],
    },
    "england": {
        "name": "England",
        "players": [
            "J Ashdown", "T Bramley", "O Chadwick", "R Denholm", "S Ellery", "H Fanshawe",
            "M Grafton", "C Hensley", "W Ingram", "B Kirkby", "F Latham",
        ],
    },
}

VENUES = [
    {"venue": "wankhede-stadium", "name": "Wankhede Stadium", "city": "Mumbai"},
    {"venue": "eden-gardens", "name": "Eden Gardens", "city": "Kolkata"},
    {"venue": "m-chinnaswamy-stadium", "name": "M Chinnaswamy Stadium", "city": "Bengaluru"},
    {"venue": "arun-jaitley-stadium", "name": "Arun Jaitley Stadium", "city": "Delhi"},
    {"venue": "narendra-modi-stadium", "name": "Narendra Modi Stadium", "city": "Ahmedabad"},
]

DISMISSALS = ["c {fielder} b {bowler}", "b {bowler}", "lbw b {bowler}", "st {keeper} b {bowler}", "run out"]


def slug(name: str) -> str:
    return name.lower().replace(" ", "-")


def player_address(name: str) -> str:
    return slug(name)


def overs_text(balls: int) -> str:
    return f"{balls // 6}.{balls % 6}"


def _distribute(rng: random.Random, total: int, parts: int, minimum: int = 1, maximum: int | None = None) -> list[int]:
    """Split *total* into *parts* integers, each within [minimum, maximum]."""
    values = [minimum] * parts
    remaining = total - minimum * parts
    guard = 0
    while remaining > 0 and guard < 10_000:
        index = rng.randrange(parts)
        if maximum is None or values[index] < maximum:
            values[index] += 1
            remaining -= 1
        guard += 1
    return values


def build_innings(rng: random.Random, batting: dict, bowling: dict, venue_bias: float) -> dict:
    """Create one innings with batting lines, bowling lines and totals that add up."""
    target_balls = rng.choice([96, 102, 108, 114, 120, 120, 120])
    wickets_fallen = rng.randint(3, 9)
    batters_used = wickets_fallen + 1

    weights = [rng.uniform(0.6, 1.7) for _ in range(batters_used)]
    total_weight = sum(weights)
    balls = [max(1, round(target_balls * weight / total_weight)) for weight in weights]
    while sum(balls) > target_balls:
        index = max(range(batters_used), key=lambda i: balls[i])
        if balls[index] <= 1:
            break
        balls[index] -= 1
    while sum(balls) < target_balls:
        index = min(range(batters_used), key=lambda i: balls[i])
        balls[index] += 1

    batting_lines = []
    for position in range(batters_used):
        name = batting["players"][position]
        balls_faced = balls[position]
        strike = max(60.0, min(220.0, rng.gauss(118 + venue_bias, 28)))
        boundaries_budget = int(balls_faced * rng.uniform(0.05, 0.28))
        fours = max(0, boundaries_budget)
        sixes = max(0, min(int(balls_faced * rng.uniform(0.0, 0.18)), boundaries_budget // 2))
        boundary_runs = 4 * fours + 6 * sixes
        # Runs are built on top of the boundary runs so the two can never disagree.
        rotation = rng.randint(0, max(1, int(balls_faced * strike / 100) - boundary_runs + 4))
        runs = boundary_runs + rotation
        if balls_faced >= 12 and runs < 4 and rng.random() < 0.15:
            runs = 4
            fours = 1
            sixes = 0
        is_out = position < wickets_fallen
        dismissal = None
        if is_out:
            template = rng.choice(DISMISSALS)
            dismissal = template.format(
                fielder=bowling["players"][rng.randrange(len(bowling["players"]))],
                bowler=bowling["players"][rng.randrange(5, len(bowling["players"]))],
                keeper=bowling["players"][rng.randrange(len(bowling["players"]))],
            )
        batting_lines.append(
            {
                "player": player_address(name),
                "name": name,
                "dismissal": dismissal if is_out else "not out",
                "out": is_out,
                "runs": runs,
                "balls": balls_faced,
                "fours": fours,
                "sixes": sixes,
            }
        )

    extras = rng.randint(2, 14)
    total_runs = sum(line["runs"] for line in batting_lines) + extras

    # ---- bowling ---------------------------------------------------------- #
    bowler_count = rng.randint(5, 6)
    bowlers = bowling["players"][-bowler_count:]
    total_overs = target_balls // 6
    overs_each = _distribute(rng, total_overs, bowler_count, minimum=1, maximum=4)
    balls_each = [value * 6 for value in overs_each]
    remainder = target_balls - sum(balls_each)
    balls_each[-1] += remainder

    runouts = 1 if wickets_fallen >= 5 and rng.random() < 0.5 else 0
    bowling_wickets = max(0, wickets_fallen - runouts)
    wickets_each = _distribute(rng, bowling_wickets, bowler_count, minimum=0, maximum=4) if bowling_wickets else [0] * bowler_count
    # _distribute adds the minimum everywhere; redo it without a minimum.
    wickets_each = [0] * bowler_count
    remaining_wickets = bowling_wickets
    while remaining_wickets > 0:
        index = rng.randrange(bowler_count)
        if wickets_each[index] < 4:
            wickets_each[index] += 1
            remaining_wickets -= 1

    total_bowling_balls = sum(balls_each)
    conceded: list[int] = []
    for balls_bowled in balls_each:
        share = total_runs * balls_bowled / total_bowling_balls
        conceded.append(max(0, int(round(share + rng.gauss(0, 2.5)))))
    drift = total_runs - sum(conceded)
    conceded[0] = max(0, conceded[0] + drift)

    bowling_lines = []
    for index, name in enumerate(bowlers):
        balls_bowled = balls_each[index]
        runs_conceded = conceded[index]
        economy = round(6 * runs_conceded / balls_bowled, 2) if balls_bowled else None
        bowling_lines.append(
            {
                "player": player_address(name),
                "name": name,
                "overs": overs_text(balls_bowled),
                "maidens": 1 if balls_bowled >= 18 and rng.random() < 0.2 else 0,
                "runs": runs_conceded,
                "wickets": wickets_each[index],
                "economy": f"{economy:.2f}" if economy is not None else None,
                "dots": int(balls_bowled * rng.uniform(0.25, 0.55)),
                "fours": int(runs_conceded // 9),
                "sixes": int(runs_conceded // 22),
                "wides": rng.randint(0, 3),
                "no_balls": 1 if rng.random() < 0.1 else 0,
            }
        )

    fall_of_wickets = []
    cumulative = 0
    for wicket in range(1, wickets_fallen + 1):
        cumulative = min(total_runs, cumulative + rng.randint(4, 30))
        fall_of_wickets.append(
            {"wicket": wicket, "runs": cumulative, "player": batting_lines[wicket - 1]["name"]}
        )

    did_not_bat = [
        {"player": player_address(name), "name": name}
        for name in batting["players"][batters_used:]
    ]

    return {
        "team": batting["key"],
        "name": batting["name"],
        "runs": total_runs,
        "wickets": wickets_fallen,
        "overs": overs_text(target_balls),
        "run_rate": round(total_runs * 6 / target_balls, 2),
        "extras": extras,
        "extras_detail": f"b {extras // 3}, lb {extras // 4}, w {extras - extras // 3 - extras // 4}",
        "is_super_over": False,
        "batting": batting_lines,
        "did_not_bat": did_not_bat,
        "fall_of_wickets": fall_of_wickets,
        "bowling": bowling_lines,
        "_balls": target_balls,
        "_batting_team": batting["key"],
        "_bowling_team": bowling["key"],
    }


def build_match(rng: random.Random, index: int, team_a: str, team_b: str, season: str) -> tuple[dict, dict, dict]:
    match_date = date(int(season), rng.choice([3, 4, 5]), rng.randint(1, 27))
    venue = rng.choice(VENUES)
    competition = f"Sample T20I Series {season}"
    match_key = f"sample-{match_date.isoformat()}-{team_a}-v-{team_b}"
    toss_winner = rng.choice([team_a, team_b])
    toss_decision = rng.choice(["bat", "field"])

    batting_first = toss_winner if toss_decision == "bat" else (team_b if toss_winner == team_a else team_a)
    bowling_first = team_b if batting_first == team_a else team_a

    first = build_innings(rng, {"key": batting_first, **TEAMS[batting_first]}, {"key": bowling_first, **TEAMS[bowling_first]}, rng.uniform(-12, 14))
    second = build_innings(rng, {"key": bowling_first, **TEAMS[bowling_first]}, {"key": batting_first, **TEAMS[batting_first]}, rng.uniform(-12, 14))

    innings = [first, second]
    special = None

    # A couple of non-completed results so status handling is exercised.
    if index == 4:
        # A tie: the chasing side finishes level.  The last batter's score absorbs
        # the difference so the batting lines still add up to the innings total.
        delta = first["runs"] - second["runs"]
        last = second["batting"][-1]
        adjusted = last["runs"] + delta
        if adjusted >= 4 * last["fours"] + 6 * last["sixes"]:
            last["runs"] = adjusted
        else:
            last.update({"runs": max(0, adjusted), "fours": 0, "sixes": 0})
        second["runs"] = sum(line["runs"] for line in second["batting"]) + second["extras"]
        second["run_rate"] = round(second["runs"] * 6 / second["_balls"], 2)
        special = "tied"
    elif index == 7:
        innings = [first]  # abandoned before the chase began
        special = "no_result"

    if special == "tied":
        result_text = "Match tied"
    elif special == "no_result":
        result_text = "No result"
    elif first["runs"] > second["runs"]:
        result_text = f"{TEAMS[first['_batting_team']]['name']} won by {first['runs'] - second['runs']} runs"
    elif second["runs"] > first["runs"]:
        result_text = f"{TEAMS[second['_batting_team']]['name']} won by {10 - second['wickets']} wickets"
    else:
        result_text = "Match tied"
        special = "tied"

    winner_key = None
    if special is None:
        winner_key = first["_batting_team"] if first["runs"] > second["runs"] else second["_batting_team"]

    # ---- list row --------------------------------------------------------- #
    def score_for(team_key: str) -> tuple[str, str]:
        for innings_block in innings:
            if innings_block["_batting_team"] == team_key:
                return f"{innings_block['runs']}/{innings_block['wickets']}", innings_block["overs"]
        return "", ""

    teams_payload = []
    for team_key in (team_a, team_b):
        score, overs = score_for(team_key)
        teams_payload.append(
            {
                "team": team_key,
                "name": TEAMS[team_key]["name"],
                "score": score,
                "overs": overs,
                "won": bool(winner_key == team_key),
            }
        )

    list_row = {
        "match": match_key,
        "date": match_date.isoformat(),
        "format": "t20i",
        "gender": "male",
        "coverage": "full",
        "competition": competition,
        "stage": f"Match {index + 1}",
        "ground": None,
        "official_number": 1000 + index,
        "teams": teams_payload,
        "result": result_text,
    }

    detail = {
        "match": match_key,
        "date": match_date.isoformat(),
        "end_date": match_date.isoformat(),
        "format": "t20i",
        "gender": "male",
        "teams": [{"team": team_key, "name": TEAMS[team_key]["name"]} for team_key in (team_a, team_b)],
        "result": result_text,
        "coverage": "full",
        "competition": {"competition": slug(competition), "name": competition},
        "season": season,
        "stage": f"Match {index + 1}",
        "official_number": 1000 + index,
        "venue": venue,
        "toss": f"{TEAMS[toss_winner]['name']}, chose to {toss_decision}",
        "rain_rule": None,
        "innings": [
            {
                "team": block["_batting_team"],
                "runs": block["runs"],
                "wickets": block["wickets"],
                "overs": block["overs"],
                "innings_declared": False,
                "is_super_over": False,
                "chase_target": None if position == 0 else first["runs"] + 1,
            }
            for position, block in enumerate(innings)
        ],
        "player_of_the_match": [],
        "officials": {"on_field_umpires": ["Sample Umpire One", "Sample Umpire Two"], "third_umpire": [], "fourth_umpire": [], "referee": []},
    }

    # Player of the match: the top scorer of the winning side (or of innings 1).
    winning_key = winner_key or first["_batting_team"]
    candidates = [block for block in innings if block["_batting_team"] == winning_key] or innings
    top = max(candidates[0]["batting"], key=lambda line: line["runs"])
    detail["player_of_the_match"] = [{"player": top["player"], "name": top["name"]}]

    scorecard = {
        "match": match_key,
        "result": result_text,
        "innings": [
            {
                "innings": position + 1,
                "team": block["_batting_team"],
                "name": TEAMS[block["_batting_team"]]["name"],
                "runs": block["runs"],
                "wickets": block["wickets"],
                "overs": block["overs"],
                "run_rate": block["run_rate"],
                "extras": block["extras"],
                "extras_detail": block["extras_detail"],
                "is_super_over": False,
                "batting": block["batting"],
                "did_not_bat": block["did_not_bat"],
                "fall_of_wickets": block["fall_of_wickets"],
                "bowling": block["bowling"],
            }
            for position, block in enumerate(innings)
        ],
        "weather": [],
    }

    return list_row, detail, scorecard


# --------------------------------------------------------------------------- #
# Deliberate quality defects (documented, so the cleaning stage is verifiable)
# --------------------------------------------------------------------------- #
def inject_defects(rng: random.Random, rows: list[dict], details: dict, scorecards: dict) -> list[str]:
    notes: list[str] = []

    # 1. The list endpoint can repeat a match across format filters.
    rows.append(json.loads(json.dumps(rows[3])))
    notes.append("duplicate match row (list endpoint repeat) -> dropped by transform")

    # 2. A team written with a variant address and name.
    key = rows[5]["match"]
    rows[5]["teams"][0]["team"] = "srilanka"
    rows[5]["teams"][0]["name"] = "Srilanka"
    details[key]["teams"][0]["team"] = "srilanka"
    details[key]["teams"][0]["name"] = "Sri Lanka "
    notes.append("team 'srilanka' / 'Sri Lanka ' -> standardised to 'sri-lanka' / 'Sri Lanka'")

    # 3. A player name with a stray period and a double space.
    key = rows[7]["match"]
    original = scorecards[key]["innings"][0]["batting"][2]["name"]
    scorecards[key]["innings"][0]["batting"][2]["name"] = f"{original[0]}.  {original.split(' ', 1)[1]}"
    notes.append(f"player '{original}' written as '{scorecards[key]['innings'][0]['batting'][2]['name']}' -> standardised back")

    # 4. Blank fours/sixes on a scorecard (means zero).
    key = rows[8]["match"]
    scorecards[key]["innings"][0]["batting"][1]["fours"] = None
    scorecards[key]["innings"][0]["batting"][1]["sixes"] = None
    notes.append("blank fours/sixes -> filled with 0")

    # 5. Runs off a no-ball with no legal delivery faced (valid but unusual).
    #    A batter with a small, boundary-free score is chosen so the innings total
    #    stays consistent - the point is the odd shape, not a broken total.
    for match_key, scorecard in scorecards.items():
        for innings_block in scorecard["innings"]:
            for line in innings_block["batting"]:
                if 1 <= (line.get("runs") or 0) <= 6 and not line.get("fours") and not line.get("sixes"):
                    line["balls"] = 0
                    notes.append(
                        f"runs={line['runs']} with balls=0 for {line['name']} (no-ball runs) -> kept, flagged suspicious"
                    )
                    break
            else:
                continue
            break
        else:
            continue
        break

    # 6. A negative run count (impossible).
    key = rows[11]["match"]
    scorecards[key]["innings"][0]["batting"][-1]["runs"] = -5
    notes.append("runs=-5 -> rejected by validation")

    # 7. Boundary runs larger than the batter's total (impossible).
    key = rows[13]["match"]
    line = scorecards[key]["innings"][1]["batting"][0]
    line.update({"fours": 25, "sixes": 5})
    notes.append("fours=25, sixes=5 with a small total -> rejected by validation")

    # 8. A match with no date (impossible to place in a season).
    key = rows[15]["match"]
    rows[15]["date"] = None
    details[key]["date"] = None
    notes.append("match without a date -> rejected, children become orphans and are dropped")

    # 9. A bowling line without a wickets value (blank means zero).
    key = rows[16]["match"]
    scorecards[key]["innings"][0]["bowling"][0]["wickets"] = None
    notes.append("blank wickets -> filled with 0")

    # 10. A batting line without balls faced, with runs scored.
    key = rows[17]["match"]
    scorecards[key]["innings"][1]["batting"][-1]["balls"] = None
    notes.append("balls missing on a scoring batter -> kept, strike_rate NULL")

    return notes


def main() -> None:
    rng = random.Random(SEED)
    rows: list[dict] = []
    details: dict[str, dict] = {}
    scorecards: dict[str, dict] = {}

    index = 0
    for season in ("2025", "2026"):
        for team_a, team_b in itertools.permutations(list(TEAMS), 2):
            list_row, detail, scorecard = build_match(rng, index, team_a, team_b, season)
            rows.append(list_row)
            details[list_row["match"]] = detail
            scorecards[list_row["match"]] = scorecard
            index += 1

    notes = inject_defects(rng, rows, details, scorecards)

    payload = {
        "provenance": {
            "provider": "bundled sample fixture (synthetic)",
            "base_url": "n/a - fixture generated offline",
            "extracted_at": None,
            "synthetic": True,
            "generated_by": "scripts/generate_sample_data.py",
            "seed": SEED,
            "shape_matches": [
                "GET /v1/matches",
                "GET /v1/matches/{match}",
                "GET /v1/matches/{match}/scorecard",
            ],
            "note": (
                "Synthetic fixture for offline demonstration and tests. Player names, scores and results "
                "are invented; no number here is a real cricket result."
            ),
            "injected_defects": notes,
        },
        "matches": rows,
        "match_details": {key: {"data": value, "meta": {"plan": "sample", "detail": "full"}} for key, value in details.items()},
        "scorecards": {key: {"data": value, "meta": {"plan": "sample"}} for key, value in scorecards.items()},
        "failures": [],
    }

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"Wrote {OUTPUT} - {len(rows)} match rows, {len(details)} details, {len(scorecards)} scorecards")
    print("Injected defects:")
    for note in notes:
        print(f"  - {note}")


if __name__ == "__main__":
    main()
