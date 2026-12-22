"""Choose places that differ from each other out of a ranked list of rows."""
import math


def spread_rows(rows, limit, reach_m, clock_s=None):
    """Choose up to ``limit`` rows to refine, from different places and aircraft.

    ``rows`` are ordered best first. A row within ``reach_m`` of a chosen row of
    the same aircraft is left out, because refining that one covers its place.
    With ``clock_s``, refinement also stays with one flyover and within that many
    seconds of the row's start time, so rows that differ in either are kept.
    Half of the choices (rounded down) go to aircraft that have none yet. A
    flyover often fits a wrong aircraft over a wide area, whose rows would
    otherwise take every place before the right aircraft is refined at all.
    """
    places, leaders, points = [], {}, {}
    for index, row in enumerate(rows):
        flights = tuple(row["flight_ids"])
        near = points.setdefault((flights, tuple(row.get("event_indices", ()))), [])
        if any(_covers(other, row, reach_m, clock_s) for other in near):
            continue
        near.append(row)
        places.append(index)
        leaders.setdefault(frozenset(flights), index)
    chosen = places[:limit - limit // 2]
    covered = {frozenset(rows[index]["flight_ids"]) for index in chosen}
    chosen += [index for flights, index in leaders.items() if flights not in covered][:limit // 2]
    rest = sorted(set(places) - set(chosen))
    chosen += rest[:limit - len(chosen)]
    return [rows[index] for index in sorted(chosen)]


def _covers(chosen, row, reach_m, clock_s):
    distance = _distance_m(chosen, row)
    if distance > reach_m or clock_s is None:
        return distance <= reach_m
    # Two rows at one point are different flyovers or start times. Moving the
    # receiver shifts the closest approach by at most distance / aircraft speed.
    return (distance > 0 and abs(chosen["recording_start_time_s"] - row["recording_start_time_s"]) <= clock_s
            and all(abs(a - b) <= clock_s + distance / 30.0 for a, b in
                    zip(chosen.get("pass_emission_times_s", ()), row.get("pass_emission_times_s", ()))))


def _distance_m(first, second):
    """Distance between two nearby rows, accurate to well under 1 % within 100 km."""
    north = math.radians(second["lat"] - first["lat"])
    east = math.radians((second["lon"] - first["lon"] + 180) % 360 - 180)
    return 6371008.8 * math.hypot(north, east * math.cos(math.radians((first["lat"] + second["lat"]) / 2)))


def distinct_places(candidates, limit=6, events=()):
    """The first candidate and the best others that name another place or aircraft.

    A flyover fits at many neighbouring points, so the next candidates by score
    are usually within a few hundred metres of the first one. ``fit`` needs the
    events, and is left out where it is not known.
    """
    rows = [dict(rank=rank, lat=item["lat"], lon=item["lon"], flight_ids=sorted(set(item["flight_ids"])))
            for rank, item in enumerate(candidates, 1)]
    places = []
    for row in spread_rows(rows, limit, 1000.0):
        place = dict(rank=row["rank"], distance_m=round(_distance_m(rows[0], row)))
        fit = flyover_fit(candidates[row["rank"] - 1], events)
        places.append(place if fit is None else dict(place, fit=fit))
    return places


def flyover_fit(candidate, events):
    """The score for each matched flyover, where 1 is a perfect fit. None if it is not known.

    All curves with one harmonic group ID belong to one flyover and count once.
    """
    if candidate.get("score_kind") != "matched_group_support_minus_normalized_residual":
        return None
    groups = {event["event_id"]: event.get("harmonic_group_id") or event["event_id"] for event in events}
    matched = {groups.get(event_id) for event_id in candidate.get("event_ids", ())}
    return None if not matched or None in matched else round(candidate["score"] / len(matched), 2)


def aircraft_label(flight_id):
    """"N2933A (a30361)" for "a30361:7": the registration, where the address gives it.

    Flights of a downloaded archive also name their release, "a30361@v2026.05.17-...:7".
    """
    address = flight_id.split(":")[0].split("@")[0]
    registration = us_registration(address)
    return f"{registration} ({address})" if registration else address


_LETTERS = "ABCDEFGHJKLMNPQRSTUVWXYZ"  # US registrations use neither I nor O


def us_registration(address):
    """The N-number of a US transponder address, or None for any other address.

    The United States number addresses a00001 to adf7c7 in the order of the
    registrations: N1, N1A, N1AA to N1ZZ, N10, N10A and so on to N99999.
    """
    try:
        offset = int(address, 16) - 0xA00001
    except ValueError:
        return None
    if len(address) != 6 or not 0 <= offset < 915399:
        return None
    digit, offset = divmod(offset, 101711)
    text = f"N{digit + 1}"
    for block in (10111, 951, 35):
        if offset < 601:  # no letter, or one or two letters
            if offset:
                letter, second = divmod(offset - 1, 25)
                text += _LETTERS[letter] + (_LETTERS[second - 1] if second else "")
            return text
        digit, offset = divmod(offset - 601, block)
        text += str(digit)
    # After four digits, one more letter or digit fits.
    return text + (_LETTERS + "0123456789")[offset - 1] if offset else text
