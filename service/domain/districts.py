"""Disambiguate districts that share one search name with landmark questions."""

import json
from itertools import permutations

from . import events
from .aggregation import timestamp, window_start
from .context import code, integer, stamp

GROUP_LIMIT = 8
LANDMARK_LIMIT = 8
UNIVERSE_LIMIT = 16
QUESTION_LIMIT = 3
DEFAULT_WINDOW_HOURS = 48


def _signature(district, plan):
    nearby = set(district["landmarks"])
    return tuple(landmark in nearby for landmark in plan)


def _questions_needed(districts, plan):
    """Prefix length at which each district becomes the only match, if any."""
    needs = []
    for index, district in enumerate(districts):
        needed = None
        for length in range(1, len(plan) + 1):
            signature = _signature(district, plan[:length])
            unique = True
            for other_index, other in enumerate(districts):
                if other_index != index and _signature(other, plan[:length]) == signature:
                    unique = False
                    break
            if unique:
                needed = length
                break
        needs.append(needed)
    return needs


def plan_for(districts):
    """Pick up to three ordered landmarks, separating popular districts soonest."""
    universe = sorted({landmark for district in districts for landmark in district["landmarks"]})
    if len(districts) <= 1 or not universe:
        return []
    best = None
    for length in range(1, QUESTION_LIMIT + 1):
        for ordered in permutations(universe, length):
            needs = _questions_needed(districts, list(ordered))
            unresolved = sum(needed is None for needed in needs)
            answers = sum(
                (district["search_count"] + 1) * (needed if needed is not None else length)
                for district, needed in zip(districts, needs)
            )
            key = (unresolved, answers, length, ordered)
            if best is None or key < best[0]:
                best = (key, list(ordered))
    return best[1]


def _group(data):
    name = code(data.get("name"), "name")
    revision = integer(data.get("revision"), "revision", 1)
    raw = data.get("districts")
    if not isinstance(raw, list) or not 1 <= len(raw) <= GROUP_LIMIT:
        raise ValueError(f"districts must list one to {GROUP_LIMIT} same-name districts")
    seen = set()
    entries = []
    for item in raw:
        if not isinstance(item, dict):
            raise ValueError("each district must be an object")
        district = code(item.get("district"), "district")
        if district in seen:
            raise ValueError("district codes must be distinct")
        seen.add(district)
        search_count = integer(item.get("search_count", 0), "search_count", 0)
        raw_landmarks = item.get("landmarks", [])
        if not isinstance(raw_landmarks, list) or len(raw_landmarks) > LANDMARK_LIMIT:
            raise ValueError(f"landmarks must list at most {LANDMARK_LIMIT} codes")
        landmarks = sorted({code(value, "landmark") for value in raw_landmarks})
        if len(landmarks) != len(raw_landmarks):
            raise ValueError("landmarks cannot repeat a code")
        entries.append({"district": district, "search_count": search_count, "landmarks": landmarks})
    universe = {landmark for entry in entries for landmark in entry["landmarks"]}
    if len(universe) > UNIVERSE_LIMIT:
        raise ValueError(f"a district group may use at most {UNIVERSE_LIMIT} distinct landmarks")
    preferred = data.get("default")
    if preferred is not None:
        preferred = code(preferred, "default")
        if preferred not in seen:
            raise ValueError("default must name one of the group's districts")
    entries.sort(key=lambda entry: (-entry["search_count"], entry["district"]))
    plan = plan_for(entries)
    return {
        "name": name,
        "revision": revision,
        "districts": entries,
        "default": preferred,
        "plan": plan,
        "distinguishable": len(entries) <= 1 or all(
            needed is not None for needed in _questions_needed(entries, plan)
        ),
    }


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS rental_district_groups(
            name TEXT NOT NULL, revision INTEGER NOT NULL, payload TEXT NOT NULL,
            PRIMARY KEY(name, revision)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS rental_disambiguations(
            session TEXT NOT NULL, name TEXT NOT NULL, group_revision INTEGER NOT NULL,
            payload TEXT NOT NULL, answers TEXT NOT NULL, resolution TEXT,
            as_of TEXT NOT NULL, window_hours INTEGER NOT NULL,
            PRIMARY KEY(session, name)
        )
    """)


def _encode(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def publish(db, data):
    group = _group(data)
    existing = db.execute(
        "SELECT payload FROM rental_district_groups WHERE name=? AND revision=?",
        (group["name"], group["revision"]),
    ).fetchone()
    if existing:
        if json.loads(existing["payload"]) == group:
            return group
        raise ValueError("district group revision already has a different contract")
    latest = db.execute(
        "SELECT MAX(revision) AS revision FROM rental_district_groups WHERE name=?",
        (group["name"],),
    ).fetchone()["revision"] or 0
    if group["revision"] != latest + 1:
        raise ValueError("district group revision must be consecutive")
    db.execute("INSERT INTO rental_district_groups VALUES(?, ?, ?)",
               (group["name"], group["revision"], _encode(group)))
    return group


def _latest_group(db, name):
    row = db.execute(
        "SELECT payload FROM rental_district_groups WHERE name=? ORDER BY revision DESC LIMIT 1",
        (name,),
    ).fetchone()
    if not row:
        raise ValueError("unknown district group")
    return json.loads(row["payload"])


def _remaining(districts, answers):
    return [
        district for district in districts
        if all((answer["landmark"] in district["landmarks"]) == answer["nearby"] for answer in answers)
    ]


def _fallback(districts, preferred):
    if preferred is not None and any(entry["district"] == preferred for entry in districts):
        return preferred
    return min(districts, key=lambda entry: (-entry["search_count"], entry["district"]))["district"]


def _resolve(db, session, district, source, as_of, window_hours):
    start = timestamp(window_start(stamp(as_of, "as_of"), window_hours))
    rows = events.history(db, session, start, as_of)
    matched = sum(row["district"] == district for row in rows)
    return {
        "district": district,
        "source": source,
        "sort_district": district,
        "same_district_share": round(matched / len(rows), 6) if rows else 0.0,
        "interaction_events": len(rows),
        "matched_events": matched,
    }


def _state(session, payload, answers, resolution):
    remaining = _remaining(payload["districts"], answers)
    question = None
    if resolution is None and len(remaining) > 1:
        number = len(answers) + 1
        if number <= min(QUESTION_LIMIT, len(payload["plan"])):
            question = {"number": number, "landmark": payload["plan"][number - 1]}
    return {
        "session": session,
        "name": payload["name"],
        "group_revision": payload["revision"],
        "districts": remaining,
        "question": question,
        "answers": answers,
        "questions_answered": len(answers),
        "resolved": resolution,
        "defaulted": bool(resolution and resolution["source"] == "default"),
    }


def _row(db, session, name):
    row = db.execute(
        "SELECT * FROM rental_disambiguations WHERE session=? AND name=?",
        (session, name),
    ).fetchone()
    if not row:
        raise ValueError("no disambiguation session for this search name")
    return row


def _render(row):
    return _state(
        row["session"],
        json.loads(row["payload"]),
        json.loads(row["answers"]),
        json.loads(row["resolution"]) if row["resolution"] else None,
    )


def start(db, data):
    session = code(data.get("session"), "session")
    name = code(data.get("name"), "name")
    stamp(data.get("as_of"), "as_of")
    window_hours = integer(data.get("window_hours", DEFAULT_WINDOW_HOURS),
                           "window_hours", 1, 720)
    existing = db.execute(
        "SELECT * FROM rental_disambiguations WHERE session=? AND name=?",
        (session, name),
    ).fetchone()
    if existing:
        return _render(existing)
    payload = _latest_group(db, name)
    districts = payload["districts"]
    answers = []
    resolution = None
    if len(districts) == 1:
        resolution = _resolve(db, session, districts[0]["district"], "single",
                              data["as_of"], window_hours)
    elif not payload["plan"]:
        resolution = _resolve(db, session, _fallback(districts, payload["default"]), "default",
                              data["as_of"], window_hours)
    db.execute(
        "INSERT INTO rental_disambiguations VALUES(?, ?, ?, ?, ?, ?, ?, ?)",
        (session, name, payload["revision"], _encode(payload), _encode(answers),
         _encode(resolution) if resolution else None, data["as_of"], window_hours),
    )
    return _state(session, payload, answers, resolution)


def read(db, data):
    session = code(data.get("session"), "session")
    name = code(data.get("name"), "name")
    return _render(_row(db, session, name))


def answer(db, data):
    session = code(data.get("session"), "session")
    name = code(data.get("name"), "name")
    number = integer(data.get("question"), "question", 1, QUESTION_LIMIT)
    nearby = data.get("nearby")
    if type(nearby) is not bool:
        raise ValueError("nearby must be boolean")
    landmark = code(data.get("landmark"), "landmark")
    row = _row(db, session, name)
    payload = json.loads(row["payload"])
    answers = json.loads(row["answers"])
    resolution = json.loads(row["resolution"]) if row["resolution"] else None
    state = _state(session, payload, answers, resolution)
    current = len(answers) + 1
    plan = payload["plan"]
    if number > current:
        raise ValueError("that question has not been asked yet")
    if number < current:
        if landmark != plan[number - 1]:
            raise ValueError("landmark does not match the asked question")
        prior = answers[number - 1]
        if prior["nearby"] == nearby:
            return {**state, "accepted": False, "replayed": True, "reason": "already-answered"}
        return {**state, "accepted": False, "replayed": False, "reason": "first-answer-won"}
    if resolution is not None:
        return {**state, "accepted": False, "replayed": False, "reason": "resolved"}
    if landmark != plan[number - 1]:
        raise ValueError("landmark does not match the asked question")
    answers = answers + [{"number": number, "landmark": landmark, "nearby": nearby}]
    remaining = _remaining(payload["districts"], answers)
    if len(remaining) == 1:
        resolution = _resolve(db, session, remaining[0]["district"], "single",
                              row["as_of"], row["window_hours"])
    elif not remaining or len(answers) >= min(QUESTION_LIMIT, len(plan)):
        resolution = _resolve(db, session,
                              _fallback(remaining or payload["districts"], payload["default"]),
                              "default",
                              row["as_of"], row["window_hours"])
    db.execute(
        "UPDATE rental_disambiguations SET answers=?, resolution=? WHERE session=? AND name=?",
        (_encode(answers), _encode(resolution) if resolution else None, session, name),
    )
    state = _state(session, payload, answers, resolution)
    return {**state, "accepted": True, "replayed": False, "reason": "answered"}
