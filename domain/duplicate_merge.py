"""Recommend suspected duplicate machine numbers and merge them after bench verification."""
import json
import unicodedata

from runtime.dispatch import canonical
from runtime.errors import BusinessError

from domain import donor_bench, kit_ranking, part_store, repair_types as data

SLIP_EQUAL_SCORE = 3
SLIP_SIMILAR_SCORE = 2
STAMP_SCORE = 1
MODEL_SCORE = 1
MEASURE_SCORE = 2
SUSPECT_THRESHOLD = 3
# Effort of rerouting the pickup to the other station's lending desk, in the
# same units as one bin restock plus one counted part.
DESK_CHANGE_EFFORT = 2

SCORING = {
    "same_donor_slip": SLIP_EQUAL_SCORE,
    "similar_donor_slip": SLIP_SIMILAR_SCORE,
    "same_maker_stamp": STAMP_SCORE,
    "same_stated_model": MODEL_SCORE,
    "matching_measurements": MEASURE_SCORE,
    "suspect_threshold": SUSPECT_THRESHOLD,
    "desk_change_effort": DESK_CHANGE_EFFORT,
}


def normalized(text):
    return "".join(ch for ch in unicodedata.normalize("NFKC", text).casefold() if ch.isalnum())


def within_one_edit(first, second):
    if abs(len(first) - len(second)) > 1:
        return False
    if len(first) > len(second):
        first, second = second, first
    i = j = edits = 0
    while i < len(first) and j < len(second):
        if first[i] == second[j]:
            i += 1
            j += 1
            continue
        edits += 1
        if edits > 1:
            return False
        if len(first) == len(second):
            i += 1
        j += 1
    edits += (len(first) - i) + (len(second) - j)
    return edits <= 1


def measurement_signal(fit_a, fit_b):
    if fit_a is None or fit_b is None:
        return "unknown"
    if (fit_a["needle_system"] != fit_b["needle_system"] or fit_a["foot_mount"] != fit_b["foot_mount"]
            or fit_a["max_shank"] < fit_b["min_shank"] or fit_b["max_shank"] < fit_a["min_shank"]):
        return "conflict"
    if (abs(fit_a["max_projection"] - fit_b["max_projection"]) <= 3
            and abs(fit_a["max_foot_width"] - fit_b["max_foot_width"]) <= 2):
        return "match"
    return "unknown"


def assess_pair(conn, first, second):
    """Score one unordered pair of machine rows with the reasons the desk will see."""
    reasons = []
    score = 0
    slip_a, slip_b = normalized(first["donor_slip"]), normalized(second["donor_slip"])
    if slip_a == slip_b:
        score += SLIP_EQUAL_SCORE
        reasons.append("same_donor_slip")
    elif within_one_edit(slip_a, slip_b):
        score += SLIP_SIMILAR_SCORE
        reasons.append("similar_donor_slip")
    if normalized(first["maker_stamp"]) == normalized(second["maker_stamp"]):
        score += STAMP_SCORE
        reasons.append("same_maker_stamp")
        if normalized(first["stated_model"]) == normalized(second["stated_model"]):
            score += MODEL_SCORE
            reasons.append("same_stated_model")
    fit_a = donor_bench.observed(conn, first["code"], needed=False)
    fit_b = donor_bench.observed(conn, second["code"], needed=False)
    signal = measurement_signal(fit_a, fit_b)
    if signal == "match":
        score += MEASURE_SCORE
        reasons.append("matching_measurements")
    verdict = "none"
    if signal == "conflict" and reasons:
        # An identical plate can still belong to two different machines.
        verdict = "dismissed"
        reasons.append("conflicting_measurements")
    elif score >= SUSPECT_THRESHOLD:
        verdict = "suspected"
    return {
        "machines": [first["code"], second["code"]],
        "stations": [first["station"], second["station"]],
        "score": score,
        "reasons": reasons,
        "verdict": verdict,
        "signals": {
            "donor_slip": [first["donor_slip"], second["donor_slip"]],
            "maker_stamp": [first["maker_stamp"], second["maker_stamp"]],
            "stated_model": [first["stated_model"], second["stated_model"]],
            "measurement_revision": [fit_a["revision"] if fit_a else None,
                                     fit_b["revision"] if fit_b else None],
        },
    }


def suspects(conn, body, _role):
    data.shape(body, {}, {"station", "limit"})
    site = body.get("station")
    if site is not None:
        site = data.token(site, "station")
        donor_bench.workstation(conn, site)
    cap = data.count(body.get("limit", 50), "limit", 1, 200)
    rows = [dict(row) for row in conn.execute("SELECT * FROM donated_machines ORDER BY code").fetchall()
            if donor_bench.merge_redirect(conn, row["code"]) is None]
    found, dismissed = [], []
    for index, first in enumerate(rows):
        for second in rows[index + 1:]:
            if site is not None and site not in (first["station"], second["station"]):
                continue
            pair = assess_pair(conn, first, second)
            if pair["verdict"] == "suspected":
                found.append(pair)
            elif pair["verdict"] == "dismissed":
                dismissed.append(pair)
    rank = lambda pair: (-pair["score"], pair["machines"])
    return {"scoring": dict(SCORING),
            "suspected": sorted(found, key=rank)[:cap],
            "dismissed": sorted(dismissed, key=rank)[:cap]}


def merge_row(conn, retired):
    return conn.execute("SELECT * FROM machine_merges WHERE merged=?", (retired,)).fetchone()


def present(conn, row):
    kept_phase = None
    if row["kept_reservation"] is not None:
        kept = conn.execute("SELECT phase FROM kit_reservations WHERE ref=?", (row["kept_reservation"],)).fetchone()
        kept_phase = kept["phase"] if kept is not None else None
    return {
        "merged": row["merged"],
        "surviving": row["surviving"],
        "kept_reservation": row["kept_reservation"],
        "kept_reservation_phase": kept_phase,
        "keep_reason": json.loads(row["keep_reason"]),
        "suspected": json.loads(row["suspected_reasons"]),
        "verify_note": row["verify_note"],
        "merged_by": row["merged_by"],
    }


def note(conn, body, _role):
    data.shape(body, {"machine"})
    code = data.token(body["machine"], "machine")
    donor_bench.machine(conn, code)
    row = merge_row(conn, code)
    absorbed = conn.execute("SELECT * FROM machine_merges WHERE surviving=? ORDER BY merged", (code,)).fetchall()
    return {
        "machine": code,
        "merged_into": donor_bench.merge_redirect(conn, code),
        "merge": present(conn, row) if row is not None else None,
        "absorbed": [present(conn, entry) for entry in absorbed],
    }


def compliant(conn, reservation):
    try:
        kit_ranking.current_request(conn, kit_ranking.get(conn, reservation["recommendation"]))
    except BusinessError:
        return False
    return True


def release(conn, ref, role, cause, note_text):
    returned = part_store.restore(conn, ref, role)
    conn.execute("UPDATE kit_reservations SET phase='released' WHERE ref=?", (ref,))
    conn.execute("INSERT INTO reservation_releases VALUES(?,?,?)", (ref, note_text, role))
    return {"reservation": ref, "cause": cause,
            "returned": [{"bin": piece["bin"], "sku": piece["sku"], "units": piece["units"]}
                         for piece in returned]}


def choose_kept(conn, surviving_station, candidates):
    picks = {row["ref"]: part_store.list_picks(conn, row["ref"]) for row in candidates}
    stations = {row["ref"]: donor_bench.machine(conn, row["machine"])["station"] for row in candidates}
    efforts = {ref: len(rows) + sum(piece["units"] for piece in rows) for ref, rows in picks.items()}
    options = []
    for row in candidates:
        ref = row["ref"]
        desk = 0 if stations[ref] == surviving_station else DESK_CHANGE_EFFORT
        others = sum(effort for other, effort in efforts.items() if other != ref)
        options.append({"reservation": ref, "station": stations[ref], "return_effort": efforts[ref],
                        "desk_change": desk, "effort_if_kept": others + desk})
    best = min(options, key=lambda option: (option["effort_if_kept"], option["reservation"]))
    return best, options


def kept_detail(best, options):
    rivals = [option for option in options if option["reservation"] != best["reservation"]]
    if best["desk_change"] == 0:
        desk = "no pickup-desk change"
    else:
        desk = f"a pickup-desk change of effort {best['desk_change']}"
    text = (f"Kept {best['reservation']} at {best['station']}: releasing the other prepared kit(s) "
            f"plus {desk} totals effort {best['effort_if_kept']}")
    if rivals:
        text += f"; the cheapest alternative totals {min(o['effort_if_kept'] for o in rivals)}"
    return text + "."


def merge(conn, body, role):
    data.shape(body, {"surviving", "retired", "verify_note"})
    keep_code = data.token(body["surviving"], "surviving")
    retire_code = data.token(body["retired"], "retired")
    note_text = data.wording(body["verify_note"], "verify_note", minimum=5, maximum=180)
    if keep_code == retire_code:
        raise BusinessError("A machine number cannot merge into itself", 422)
    keep = donor_bench.machine(conn, keep_code)
    retire = donor_bench.machine(conn, retire_code)
    existing = merge_row(conn, retire_code)
    if existing is not None:
        if existing["surviving"] != keep_code:
            raise BusinessError("The retired number is already merged into another record", code="merge_conflict")
        # A timed-out merge retried without its key must not return stock twice.
        return {"merge": present(conn, existing),
                "surviving_status": donor_bench.machine(conn, keep_code)["status"],
                "already_merged": True}
    if merge_row(conn, keep_code) is not None:
        raise BusinessError("The surviving number is itself retired; merge into the final record instead",
                            code="merge_conflict")
    pair = assess_pair(conn, dict(keep), dict(retire))
    if pair["verdict"] != "suspected":
        raise BusinessError("This pair is not a suspected duplicate; review the suspicion reasons first",
                            code="not_suspected")
    held = conn.execute(
        "SELECT * FROM kit_reservations WHERE machine IN (?,?) AND phase='held' ORDER BY ref",
        (keep_code, retire_code),
    ).fetchall()
    handed_code = None
    if keep["status"] == "handed":
        handed_code = keep_code
    elif retire["status"] == "handed":
        handed_code = retire_code
    releases = []
    kept_ref = None
    options = []
    if handed_code is not None:
        decision = "prior_handoff_blocks_issue"
        detail = (f"{handed_code} already handed over a repair kit; every held reservation was returned "
                  "to its bins and no further kit may be issued for the merged record.")
        for row in held:
            releases.append(release(conn, row["ref"], role, "handed",
                                    f"Merged into {keep_code}: a kit was already handed over"))
    else:
        good = [row for row in held if compliant(conn, row)]
        stale = [row for row in held if not compliant(conn, row)]
        for row in stale:
            releases.append(release(conn, row["ref"], role, "stale",
                                    f"Merged into {keep_code}: reservation no longer compliant"))
        if good:
            decision = "kept"
            best, options = choose_kept(conn, keep["station"], good)
            kept_ref = best["reservation"]
            detail = kept_detail(best, options)
            for row in good:
                if row["ref"] != kept_ref:
                    releases.append(release(conn, row["ref"], role, "not_kept",
                                            f"Merged into {keep_code}: duplicate prepared kit returned"))
        else:
            decision = "no_compliant_reservation"
            detail = ("No held reservation was still compliant; all prepared materials returned to their "
                      "original bins." if held else
                      "Neither number held a prepared kit; nothing needed returning.")
    if handed_code is not None:
        outcome = "handed"
    elif kept_ref is not None:
        outcome = "reserved"
    else:
        outcome = donor_bench.resting_status(conn, keep_code)
    reason = {"decision": decision, "kept": kept_ref, "desk_change_effort": DESK_CHANGE_EFFORT,
              "candidates": options, "released": releases, "detail": detail}
    suspected = {"score": pair["score"], "reasons": pair["reasons"], "signals": pair["signals"]}
    conn.execute(
        "INSERT INTO machine_merges(merged,surviving,kept_reservation,keep_reason,suspected_reasons,"
        "verify_note,merged_by) VALUES(?,?,?,?,?,?,?)",
        (retire_code, keep_code, kept_ref, canonical(reason), canonical(suspected), note_text, role),
    )
    conn.execute("UPDATE donated_machines SET status=? WHERE code=?", (outcome, keep_code))
    return {"merge": present(conn, merge_row(conn, retire_code)), "surviving_status": outcome,
            "already_merged": False}
