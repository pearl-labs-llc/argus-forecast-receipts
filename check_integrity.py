"""Offline checks for the public append-only record; Python standard library only.

Run `python3 check_integrity.py --base <commit>` before publishing. Without
--base, schema, reveal hashes and approved rule pins are still checked, but
append-only history cannot be checked. This verifies commitments, not outcomes
or independence of the confirmer, and does not recompute scientific scores.
"""
import argparse
import csv
from datetime import date, datetime, timedelta
import hashlib
import io
import json
import math
from pathlib import Path
import re
import subprocess

from verify import forecast_hash


RULE_PINS = {
    "SCORING-RULE-v1.md": "49f3dffb2d502a04a6297bb5a1bfcf98cd29199d8f1f8790be6b7d775e119dbb",
    "SCORING-RULE-v1-ADDENDUM-1.md": "c5949b414c08934d709b28621f67b640ed7782a4e088a784eca9692cd1e0a943",
    "advance/SCORING-RULE-ADVANCE-v1.md": "2e78412f4176f1f7defcfc4b198b8c9e8d93559daf3886d89f42cc8d4404e320",
}
RECEIPT_COLUMNS = "forecast_id,forecast_sha256,issued_for_map_date,resolves_on_map_date,{counted},hash_published_utc,status"
SCORE_COLUMNS = {
    "": "forecast_id,counted_under_rule_v1,cells,cells_with_gain,model,brier,log_loss,auc,top10_hits,climatology_brier",
    "advance/": "forecast_id,counted_under_advance_rule_v1,cells,model,crps_km2,mae_log1p_median",
}
TABLES = ("receipts.csv", "scores.csv", "advance/receipts.csv", "advance/scores.csv", "verdict.csv")
# The rule v1 verdict (SCORING-RULE-v1.md section 4, method in ADDENDUM-1): published once, whichever way it goes.
VERDICT_COLUMNS = "rule_version,counted_weeks,mean_diff,ci_low,ci_high,verdict,method_ref,published_utc"
VERDICT_WEEKS = 8
VERDICT_SKILL = "skill over climatology demonstrated (rule v1)"
VERDICT_NO_SKILL = "no demonstrated skill over climatology (rule v1)"
# The all-forecasts scorecard (ARG-1899) is a derived summary rebuilt each cycle from the ARGUS Battle Database
# resolution records; it is not part of the append-only record, so it is checked for shape and honesty, not history.
SCORECARD_COLUMNS = ("stream_id,name,domain,model,metric,scope,question,baseline,counted_weeks,model_lower_weeks,"
                     "latest_forecast_id,latest_model_score,latest_baseline_score,weeks_to_verdict,verdict_status,"
                     "prereg,public,held_reason,headline,labels")
SCORECARD_WEEK_COLUMNS = ("stream,forecast_id,issued,due,status,counted,question,baseline,model_score,baseline_score,"
                          "model_lower,resolution,labels")
SCORECARD_LABELS = "RESEARCH_MODE;NOT_QUOTABLE"
# The weekly multi-domain bundle list (ARG-1919): one row per part of each sealed MDO-WEEK bundle, hashes and times
# only. What a part forecasts stays in the Battle Database until its week resolves, so no column may carry a number.
MDO_WEEK_COLUMNS = ("bundle_id,cycle_sunday,sealed,bundle_sealed_utc,bundle_sha256,part,domain,part_forecast_id,"
                    "part_sha256,part_committed_utc,status,missing_reason,labels")
MDO_WEEK_PARTS = {"G", "ADV", "FC1", "SC-W1", "SW", "IX", "RT-WEEK", "RT-CAL"}
# The forecast league (ARG-1784, FORECAST-LEAGUE-PREREG-v1 in the ARGUS Battle Database): a derived status table, one
# row per entrant per question. Held streams appear by name and reason only; a "proven" leader must be public.
LEAGUE_COLUMNS = ("question,title,state,leader,stream,role,name,model,metric,status,why,floor_results,edge_result,"
                  "edge_mean_gain,counted_weeks,weeks_to_decision,missed_weeks,own_verdict,public,held_reason,labels")
LEAGUE_STATES = {"proven", "leader, own verdict not recorded", "pending", "baseline stands", "led by an internal challenger"}
LEAGUE_STATUSES = {"LEADS", "PROMOTED", "SUPERSEDED", "RETIRED", "STANDALONE", "PENDING"}
UTC_TIME_SHAPE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\+00:00|Z)\Z")


def utc_time_ok(text):
    """A lock time must be UTC in the fixed shape AND a real date and time."""
    if not UTC_TIME_SHAPE.match(text):
        return False
    try:
        datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    return True


PLAIN_TEXT = re.compile(r"[^\x00-\x1f<>]{0,160}\Z")
HEX_SHA = re.compile(r"[0-9a-f]{64}\Z")
# A forecast may gain later status lines (pending -> confirmed -> resolved/missed); the newest line wins, the first
# line is the commitment and every commitment field stays identical. Mirrors the ARGUS app's receipts parser.
STATUS_RANK = {"pending": 0, "confirmed": 1, "resolved": 2, "missed": 2}
COMMITMENT_FIELDS = ("forecast_sha256", "issued_for_map_date", "resolves_on_map_date", "hash_published_utc")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def regular_file(root, filename):
    path = root / filename
    current = root
    for part in Path(filename).parts:
        current = current / part
        require(not current.is_symlink(), f"{filename}: symlinks cannot store published records")
    require(path.is_file(), f"{filename}: published record deleted or replaced")
    return path


def read_rows(root, filename, columns, allow_empty=False):
    raw = regular_file(root, filename).read_bytes()
    require(raw.endswith(b"\n"), f"{filename}: must end in a newline before appending")
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8"), newline=""), strict=True)
    require(reader.fieldnames == columns.split(","), f"{filename}: unexpected CSV header")
    rows = list(reader)
    for row in rows:
        require(None not in row and None not in row.values(), f"{filename}: wrong column count")
        require(allow_empty or all(value.strip() for key, value in row.items() if key != "auc"),
                f"{filename}: empty required field")
    return rows


def status_kind(status):
    head = status.split(";")[0].strip().lower()
    return head if head in STATUS_RANK else "other"


def is_revealed(status):
    return any(segment.strip().lower() == "revealed" for segment in status.split(";"))


def counted(value):
    require(value == "yes" or value == "no" or value.startswith(("yes (", "no (")),
            "counted field must explicitly start with yes or no")
    return value.startswith("yes")


def number(value, label, minimum=0, maximum=None, integer=False):
    n = int(value) if integer else float(value)
    require(math.isfinite(n) and n >= minimum and (maximum is None or n <= maximum),
            f"{label}: out-of-range or non-finite value")
    return n


def reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"reveal JSON: duplicate key {key}")
        result[key] = value
    return result


def finite_tree(value):
    if isinstance(value, dict):
        for item in value.values():
            finite_tree(item)
    elif isinstance(value, list):
        for item in value:
            finite_tree(item)
    elif isinstance(value, float):
        require(math.isfinite(value), "reveal: non-finite number")


def check_advance_cell(cell, fid):
    require(isinstance(cell, dict) and set(cell) == {"AB", "A", "CLIM", "PERS"},
            f"{fid}: advance cell must contain sealed AB/A/CLIM/PERS")
    for model in ("AB", "A", "CLIM"):
        fields = {"q", "p_gain", "mean_km2"} if model == "A" else {"q"}
        require(isinstance(cell[model], dict) and set(cell[model]) == fields,
                f"{fid}/{model}: unexpected advance fields")
        q = cell[model]["q"]
        require(isinstance(q, list) and len(q) == 19, f"{fid}/{model}: expected 19 quantiles")
        for value in q:
            require(isinstance(value, (int, float)) and not isinstance(value, bool),
                    f"{fid}/{model}: quantile must be numeric")
            number(value, f"{fid}/{model}: quantile")
        require(q == sorted(q), f"{fid}/{model}: quantiles must be nondecreasing")
    for model, field, maximum in (("A", "p_gain", 1), ("A", "mean_km2", None), ("PERS", "value", None)):
        if model == "PERS":
            require(isinstance(cell[model], dict) and set(cell[model]) == {"value"}, f"{fid}/PERS: unexpected fields")
        value = cell[model][field]
        require(isinstance(value, (int, float)) and not isinstance(value, bool), f"{fid}/{field}: value must be numeric")
        number(value, f"{fid}/{field}", maximum=maximum)


def check_lane(root, prefix):
    count_column = "counted_under_advance_rule_v1" if prefix else "counted_under_rule_v1"
    receipts = read_rows(root, prefix + "receipts.csv", RECEIPT_COLUMNS.format(counted=count_column))
    by_id = {}
    latest = {}
    for row in receipts:
        fid = row["forecast_id"]
        if fid in by_id:
            first, previous = by_id[fid], latest[fid]
            require(all(row[key] == first[key] for key in COMMITMENT_FIELDS + (count_column,)),
                    f"{prefix}receipts.csv: duplicate forecast {fid} changes its commitment")
            old_kind, new_kind = status_kind(previous["status"]), status_kind(row["status"])
            require(old_kind != "other" and new_kind != "other" and STATUS_RANK[new_kind] > STATUS_RANK[old_kind],
                    f"{prefix}receipts.csv: duplicate forecast {fid} without a status progression")
            latest[fid] = row
            continue
        require(HEX_SHA.fullmatch(row["forecast_sha256"]), f"{fid}: invalid sha256")
        issue, resolution = (date.fromisoformat(row[key]) for key in ("issued_for_map_date", "resolves_on_map_date"))
        require(resolution - issue == timedelta(days=7), f"{fid}: resolution must be seven days after issue")
        require(re.fullmatch(r"[A-Za-z0-9_-]+", fid), f"{fid}: unsafe forecast identifier")
        published = datetime.fromisoformat(row["hash_published_utc"].replace("Z", "+00:00"))
        require(published.date() >= issue, f"{fid}: publication predates issue")
        is_counted = counted(row[count_column])
        if prefix and is_counted:
            require(issue >= date(2026, 10, 25), f"{fid}: advance counting begins 2026-10-25")
        by_id[fid] = row
        latest[fid] = row

    reveals = {}
    reveal_dir = root / (prefix + "reveals")
    require(not reveal_dir.is_symlink(), f"{prefix}reveals: symlinks cannot store published records")
    for entry in reveal_dir.rglob("*"):
        require(not entry.is_symlink(), f"{entry.name}: symlinks cannot store published records")
        require(entry.parent == reveal_dir and entry.is_file(),
                f"{entry.name}: JSON must be published in the flat reveal directory")
    for path in sorted(reveal_dir.glob("*.json")):
        regular_file(root, path.relative_to(root))
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=reject_duplicate_keys)
        require(set(data) == {"forecast_id", "issued_for_map_date", "resolves_on_map_date", "cells"},
                f"{path.name}: reveal must contain exactly the four published keys")
        fid = data["forecast_id"]
        require(fid in by_id and path.stem == fid, f"{path.name}: missing matching receipt")
        row = by_id[fid]
        require(all(data[key] == row[key] for key in ("issued_for_map_date", "resolves_on_map_date")),
                f"{fid}: reveal dates differ from receipt")
        require(isinstance(data["cells"], dict) and data["cells"], f"{fid}: cells must be a nonempty object")
        finite_tree(data["cells"])
        if not prefix:
            for cell in data["cells"].values():
                require(isinstance(cell, dict) and {"G", "M"} <= set(cell), f"{fid}: missing G/M probabilities")
                for model, probability in cell.items():
                    require(isinstance(probability, (int, float)) and not isinstance(probability, bool),
                            f"{fid}/{model}: probability must be numeric")
                    number(probability, f"{fid}/{model}", maximum=1)
        else:
            for cell in data["cells"].values():
                check_advance_cell(cell, fid)
        require(forecast_hash(data) == row["forecast_sha256"], f"{fid}: reveal hash differs from commitment")
        reveals[fid] = data

    for fid, row in latest.items():
        if is_revealed(row["status"]):
            require(fid in reveals, f"{fid}: status says revealed but no reveal is published")

    score_keys = set()
    scores = read_rows(root, prefix + "scores.csv", SCORE_COLUMNS[prefix])
    for row in scores:
        fid, model = row["forecast_id"], row["model"]
        require(fid in by_id, f"{prefix}scores.csv: score has no receipt {fid}")
        require(fid in reveals, f"{fid}: publish a verified reveal before scores")
        if not prefix:
            require(status_kind(latest[fid]["status"]) == "resolved",
                    f"{fid}: scores for an unresolved forecast; append a resolved status line first")
        key = (fid, model)
        require(key not in score_keys, f"{fid}/{model}: duplicate score")
        score_keys.add(key)
        require(counted(row[count_column]) == counted(by_id[fid][count_column]), f"{fid}: inconsistent counted status")
        cells = number(row["cells"], f"{fid}: cells", minimum=1, integer=True)
        require(cells == len(reveals[fid]["cells"]), f"{fid}: score/reveal cell count differs")
        if prefix:
            require(model in {"AB", "A", "CLIM", "PERS", "ZERO"}, f"{fid}: unknown advance model")
            for field in ("crps_km2", "mae_log1p_median"):
                number(row[field], f"{fid}: {field}")
        else:
            require(all(model in cell for cell in reveals[fid]["cells"].values()), f"{fid}: score model absent from reveal")
            positives = number(row["cells_with_gain"], f"{fid}: gains", maximum=cells, integer=True)
            for field in ("brier", "climatology_brier"):
                number(row[field], f"{fid}: {field}", maximum=1)
            number(row["log_loss"], f"{fid}: log_loss")
            if row["auc"]:
                number(row["auc"], f"{fid}: auc", maximum=1)
            number(row["top10_hits"], f"{fid}: top10_hits", maximum=min(10, positives), integer=True)


def check_history(root, base):
    # Resolve a commit first so --base can never become a Git option or path.
    revision = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "--verify", "--end-of-options", base + "^{commit}"], text=True,
        stderr=subprocess.PIPE,
    ).strip()
    files = subprocess.check_output(["git", "-C", str(root), "ls-tree", "-r", "--name-only", revision], text=True).splitlines()
    for filename in files:
        immutable = filename in RULE_PINS or (filename.startswith(("reveals/", "advance/reveals/")) and filename.endswith(".json"))
        if filename not in TABLES and not immutable:
            continue
        old = subprocess.check_output(["git", "-C", str(root), "show", f"{revision}:{filename}"])
        path = regular_file(root, filename)
        new = path.read_bytes()
        if immutable:
            require(new == old, f"{filename}: published bytes are immutable; publish a new version or erratum")
        else:
            require(new.startswith(old), f"{filename}: existing CSV bytes changed; append only")


def check_verdict(root):
    """Optional verdict.csv: one row, its mean recomputed from the first 8 counted weeks in scores.csv, and wording that
    follows from its own numbers. The bootstrap interval needs numpy, so it is not recomputed here."""
    if not (root / "verdict.csv").exists():
        return
    rows = read_rows(root, "verdict.csv", VERDICT_COLUMNS)
    require(len(rows) == 1, "verdict.csv: the rule v1 verdict is published once")
    row = rows[0]
    require(row["rule_version"] == "v1" and row["counted_weeks"] == str(VERDICT_WEEKS), "verdict.csv: rule version or week count")
    require(row["method_ref"] == "SCORING-RULE-v1-ADDENDUM-1.md", "verdict.csv: method must be addendum 1")
    require(utc_time_ok(row["published_utc"]), "verdict.csv: publication time")
    issued = {r["forecast_id"]: r["issued_for_map_date"] for r in read_rows(root, "receipts.csv", RECEIPT_COLUMNS.format(counted="counted_under_rule_v1"))}
    weeks = sorted((issued[r["forecast_id"]], float(r["climatology_brier"]) - float(r["brier"]))
                   for r in read_rows(root, "scores.csv", SCORE_COLUMNS[""])
                   if r["model"] == "G" and counted(r["counted_under_rule_v1"]))[:VERDICT_WEEKS]
    require(len(weeks) == VERDICT_WEEKS, "verdict.csv: fewer than 8 counted weeks are published")
    mean, low, high = (number(row[k], f"verdict.csv: {k}", minimum=-1, maximum=1) for k in ("mean_diff", "ci_low", "ci_high"))
    # scores.csv carries 6 decimals, the verdict full precision: two roundings of 5e-7 each.
    require(abs(mean - sum(d for _, d in weeks) / VERDICT_WEEKS) <= 1.1e-6, "verdict.csv: mean_diff differs from scores.csv")
    require(low <= mean <= high, "verdict.csv: the interval does not contain the mean")
    require(row["verdict"] == (VERDICT_SKILL if mean > 0 and low > 0 else VERDICT_NO_SKILL),
            "verdict.csv: wording does not follow from the numbers")


def check_scorecard(root):
    """Optional scorecard/: labels on every row, no AUC, no numbers for held streams, and rule v1 G scores that
    match scores.csv exactly."""
    folder = root / "scorecard"
    if not folder.exists():
        return
    rows = read_rows(root, "scorecard/scorecard.csv", SCORECARD_COLUMNS, allow_empty=True)
    weeks = read_rows(root, "scorecard/weeks.csv", SCORECARD_WEEK_COLUMNS, allow_empty=True)
    for name in ("scorecard/scorecard.csv", "scorecard/weeks.csv"):
        require(not re.search(r"\bauc\b", (root / name).read_text(encoding="utf-8"), re.I), f"{name}: AUC is never published")
    public = set()
    for row in rows:
        require(row["labels"] == SCORECARD_LABELS, f"scorecard: {row['stream_id']} lacks {SCORECARD_LABELS}")
        require(row["public"] in {"yes", "no"}, f"scorecard: {row['stream_id']} public must be yes or no")
        numbers = ("counted_weeks", "model_lower_weeks", "latest_model_score", "latest_baseline_score", "weeks_to_verdict")
        if row["public"] == "no":
            require(row["held_reason"] and all(row[k] == "" for k in numbers),
                    f"scorecard: held stream {row['stream_id']} must give a reason and no numbers")
        else:
            public.add(row["stream_id"])
            require(int(row["model_lower_weeks"]) <= int(row["counted_weeks"]), f"scorecard: {row['stream_id']} counts")
    scores = {(r["forecast_id"], r["model"]): r for r in read_rows(root, "scores.csv", SCORE_COLUMNS[""])}
    for row in weeks:
        require(row["labels"] == SCORECARD_LABELS, f"scorecard weeks: {row['forecast_id']} lacks {SCORECARD_LABELS}")
        require(row["stream"] in public, f"scorecard weeks: {row['stream']} is not a public stream")
        if row["stream"] == "front-g" and row["status"] == "resolved" and row["baseline"] == "climatology":
            published = scores.get((row["forecast_id"], "G"))
            require(published is not None, f"scorecard weeks: {row['forecast_id']} has no G row in scores.csv")
            require(float(row["model_score"]) == float(published["brier"])
                    and float(row["baseline_score"]) == float(published["climatology_brier"]),
                    f"scorecard weeks: {row['forecast_id']} G or climatology Brier differs from scores.csv")
    for row in rows:
        if row["stream_id"] == "front-g" and row["baseline"] == "climatology" and row["latest_forecast_id"]:
            published = scores.get((row["latest_forecast_id"], "G"))
            require(published is not None, f"scorecard: {row['latest_forecast_id']} has no G row in scores.csv")
            require(float(row["latest_model_score"]) == float(published["brier"])
                    and float(row["latest_baseline_score"]) == float(published["climatology_brier"]),
                    f"scorecard: front-g latest G or climatology Brier differs from scores.csv")


def check_league(root):
    """Optional scorecard/league.csv: shape, labels, no AUC, no shadow streams, no numbers for held streams, and a
    proven leader only when that stream is public and its own verdict is recorded as PASS."""
    if not (root / "scorecard/league.csv").exists():
        return
    rows = read_rows(root, "scorecard/league.csv", LEAGUE_COLUMNS, allow_empty=True)
    require(not re.search(r"\bauc\b", (root / "scorecard/league.csv").read_text(encoding="utf-8"), re.I),
            "scorecard/league.csv: AUC is never published")
    by_stream = {}
    for row in rows:
        sid = row["stream"]
        require(row["labels"] == SCORECARD_LABELS, f"league: {sid} lacks {SCORECARD_LABELS}")
        require(not sid.startswith("shadow-"), f"league: shadow stream {sid} is never published")
        require(row["state"] in LEAGUE_STATES and row["status"] in LEAGUE_STATUSES, f"league: {sid} state or status")
        require(row["public"] in {"yes", "no"} and row["role"] in {"incumbent", "challenger"}, f"league: {sid} public or role")
        require(all(PLAIN_TEXT.match(row[k]) for k in ("title", "name", "why", "held_reason")), f"league: {sid} text")
        numbers = ("floor_results", "edge_result", "edge_mean_gain", "counted_weeks", "weeks_to_decision", "missed_weeks")
        if row["public"] == "no":
            require(row["held_reason"] and all(row[k] == "" for k in numbers),
                    f"league: held stream {sid} must give a reason and no numbers")
        require(row["status"] != "RETIRED" or all(row[k] == "" for k in numbers),
                f"league: retired stream {sid} is out of the track record (no numbers)")
        members = by_stream.setdefault(row["question"], {})
        require(sid not in members, f"league: {row['question']} lists {sid} twice")
        members[sid] = row
    for q, members in by_stream.items():
        states = {r["state"] for r in members.values()}
        leaders = {r["leader"] for r in members.values()}
        require(len(states) == 1 and len(leaders) == 1, f"league: rows of {q} disagree")
        if states == {"proven"}:
            lead = members.get(leaders.pop())
            require(lead is not None and lead["public"] == "yes" and lead["own_verdict"] == "PASS",
                    f"league: {q} is proven only with a public leader whose own verdict is PASS")


def check_mdo_week(root):
    """Optional scorecard/mdo-week.csv: shape, labels, hashes and times only, one row per bundle part."""
    if not (root / "scorecard/mdo-week.csv").exists():
        return
    rows = read_rows(root, "scorecard/mdo-week.csv", MDO_WEEK_COLUMNS, allow_empty=True)
    require(not re.search(r"\bauc\b", (root / "scorecard/mdo-week.csv").read_text(encoding="utf-8"), re.I),
            "scorecard/mdo-week.csv: AUC is never published")
    bundles, seen = {}, set()
    for row in rows:
        bid = row["bundle_id"]
        require(row["labels"] == SCORECARD_LABELS, f"mdo-week: {bid} {row['part']} lacks {SCORECARD_LABELS}")
        try:
            sunday = date.fromisoformat(row["cycle_sunday"])
        except ValueError:
            raise ValueError(f"mdo-week: {bid} cycle_sunday is not a date")
        require(sunday.weekday() == 6 and bid == f"mdo-week-{row['cycle_sunday']}", f"mdo-week: {bid} is not mdo-week-<Sunday>")
        require(row["sealed"] in {"yes", "no"}, f"mdo-week: {bid} sealed must be yes or no")
        require(utc_time_ok(row["bundle_sealed_utc"]) and HEX_SHA.match(row["bundle_sha256"]), f"mdo-week: {bid} time or hash")
        head = (row["sealed"], row["bundle_sealed_utc"], row["bundle_sha256"])
        require(bundles.setdefault(bid, head) == head, f"mdo-week: rows of {bid} disagree")
        require(row["part"] in MDO_WEEK_PARTS, f"mdo-week: {bid} unknown part {row['part']}")
        require((bid, row["part"]) not in seen, f"mdo-week: {bid} lists {row['part']} twice")
        seen.add((bid, row["part"]))
        require(PLAIN_TEXT.match(row["domain"]) and PLAIN_TEXT.match(row["missing_reason"]), f"mdo-week: {bid} text")
        if row["status"] == "sealed":
            require(re.fullmatch(r"[a-z0-9][a-z0-9.-]{0,60}", row["part_forecast_id"]) and HEX_SHA.match(row["part_sha256"])
                    and utc_time_ok(row["part_committed_utc"]) and row["missing_reason"] == "",
                    f"mdo-week: {bid} sealed part {row['part']} is incomplete")
        else:
            require(row["status"] == "missing", f"mdo-week: {bid} {row['part']} status must be sealed or missing")
            require(row["part_forecast_id"] == row["part_sha256"] == row["part_committed_utc"] == "",
                    f"mdo-week: {bid} missing part {row['part']} carries a hash")


def check_integrity(root, base=None):
    root = Path(root)
    for filename, digest in RULE_PINS.items():
        require(hashlib.sha256(regular_file(root, filename).read_bytes()).hexdigest() == digest,
                f"{filename}: approved scoring rule hash changed")
    for prefix in ("", "advance/"):
        check_lane(root, prefix)
    if base:
        check_history(root, base)
    check_verdict(root)
    check_scorecard(root)
    check_mdo_week(root)
    check_league(root)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", help="Git base commit for byte-preserving append-only checks")
    args = parser.parse_args()
    try:
        check_integrity(Path(__file__).resolve().parent, args.base)
    except (ValueError, KeyError, TypeError, OSError, subprocess.CalledProcessError, csv.Error) as exc:
        parser.exit(1, f"Integrity check failed: {exc}\n")
    print("Receipt schemas, reveal hashes and approved scoring-rule pins verified." +
          (" Published history is append-only." if args.base else " Use --base to verify append-only history."))


if __name__ == "__main__":
    main()
