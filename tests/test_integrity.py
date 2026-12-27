"""Mutation coverage using the exact public record bytes in an isolated directory."""
import io
import csv
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

from check_integrity import check_integrity, check_history, TABLES
from verify import forecast_hash


SOURCE = Path(__file__).resolve().parents[1]


class IntegrityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        for name in ("receipts.csv", "scores.csv", "SCORING-RULE-v1.md", "SCORING-RULE-v1-ADDENDUM-1.md"):
            shutil.copyfile(SOURCE / name, self.root / name)
        for name in ("reveals", "advance"):
            shutil.copytree(SOURCE / name, self.root / name)
        # The scorecard is rebuilt every cycle, so the mutation tests below run on a fixed copy of the 2026-12-08
        # publication (its rule v1 G scores are in the append-only scores.csv for good) plus a fixed bundle list.
        shutil.copytree(SOURCE / "tests/fixtures/scorecard-2026-12-08", self.root / "scorecard")
        subprocess.run(["git", "init", "-q", str(self.root)], check=True)
        self.git("add", ".")
        self.git("-c", "user.name=Integrity tests", "-c", "user.email=tests@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "exact public baseline")

    def git(self, *args):
        return subprocess.check_output(["git", "-C", str(self.root), *args])

    def replace(self, name, old, new):
        path = self.root / name
        data = path.read_bytes()
        self.assertIn(old, data)
        path.write_bytes(data.replace(old, new, 1))

    def append(self, name, row):
        with (self.root / name).open("a", encoding="utf-8", newline="") as stream:
            stream.write(row + "\n")

    def reject(self, message):
        with self.assertRaisesRegex((ValueError, FileNotFoundError), message):
            check_integrity(self.root, "HEAD")

    def reveal(self):
        return self.root / "reveals/mdo-front-2026-10-02.json"

    def test_existing_public_record_and_hash_unchanged(self):
        tables = [name for name in TABLES if (self.root / name).exists()]  # verdict.csv exists only once published
        before = {name: (self.root / name).read_bytes() for name in tables}
        check_integrity(self.root, "HEAD")
        self.assertEqual(before, {name: (self.root / name).read_bytes() for name in tables})
        self.assertEqual(forecast_hash(json.loads(self.reveal().read_text())),
                         "d4ddcd56f41b97191166ee5b949c346fa716df4d0fca8944e2b1a52c2790821b")

    # Synthetic ids far in the future so the tests never collide with a real, later-published week.
    FUTURE = "mdo-front-2099-01-04"

    def test_append_receipt_allowed(self):
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,pending")
        check_integrity(self.root, "HEAD")

    def test_score_edit_fails_even_when_schema_valid(self):
        self.replace("scores.csv", b"0.021439", b"0.021438")
        self.reject("existing CSV bytes changed")

    def test_receipt_deletion_fails(self):
        path = self.root / "receipts.csv"
        path.write_bytes(path.read_bytes().splitlines(keepends=True)[0])
        self.reject("no receipt|missing matching receipt")

    def test_csv_header_change_fails(self):
        self.replace("scores.csv", b"brier,", b"other,")
        self.reject("unexpected CSV header")

    def test_csv_extra_column_fails(self):
        self.replace("scores.csv", b"0.023933\n", b"0.023933,extra\n")
        self.reject("wrong column count")

    def test_missing_newline_fails(self):
        path = self.root / "advance/receipts.csv"
        path.write_bytes(path.read_bytes().rstrip(b"\n"))
        self.reject("newline")

    def test_duplicate_receipt_fails(self):
        row = (self.root / "receipts.csv").read_text().splitlines()[1]
        self.append("receipts.csv", row)
        self.reject("duplicate forecast")

    def test_status_progression_line_allowed(self):
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,pending")
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,resolved")
        check_integrity(self.root, "HEAD")

    def test_status_line_cannot_change_commitment(self):
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,pending")
        self.append("receipts.csv", f"{self.FUTURE}," + "b" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,resolved")
        self.reject("changes its commitment")

    def test_status_line_cannot_change_counted(self):
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,pending")
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,no,2099-01-04,resolved")
        self.reject("changes its commitment")

    def test_status_line_cannot_regress(self):
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,resolved")
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,pending")
        self.reject("without a status progression")

    def test_revealed_status_requires_reveal(self):
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,pending")
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,resolved; revealed")
        self.reject("no reveal is published")

    def test_scores_require_resolved_status(self):
        payload = {"forecast_id": self.FUTURE, "issued_for_map_date": "2099-01-04", "resolves_on_map_date": "2099-01-11",
                   "cells": {"c1": {"G": 0.1, "M": 0.2}}}
        digest = forecast_hash(payload)
        (self.root / f"reveals/{self.FUTURE}.json").write_text(json.dumps(payload))
        self.append("receipts.csv", f"{self.FUTURE},{digest},2099-01-04,2099-01-11,yes,2099-01-04,pending")
        self.append("scores.csv", f"{self.FUTURE},yes,1,0,G,0.01,0.02,,0,0.02")
        self.reject("unresolved forecast")
        self.append("receipts.csv", f"{self.FUTURE},{digest},2099-01-04,2099-01-11,yes,2099-01-04,resolved; revealed")
        check_integrity(self.root, "HEAD")

    def test_duplicate_score_fails(self):
        row = (self.root / "scores.csv").read_text().splitlines()[1]
        self.append("scores.csv", row)
        self.reject("duplicate score")

    def test_hash_mismatch_fails(self):
        self.replace("receipts.csv", b"d4ddcd56", b"a4ddcd56")
        self.reject("reveal hash differs")

    def test_rule_edit_fails(self):
        with (self.root / "SCORING-RULE-v1.md").open("ab") as stream:
            stream.write(b"\n")
        self.reject("approved scoring rule hash changed")

    def test_reveal_reformatting_fails_history(self):
        # Semantically equal JSON and identical commitment; original public bytes still immutable.
        path = self.reveal()
        path.write_text(json.dumps(json.loads(path.read_text()), indent=2) + "\n")
        self.reject("published bytes are immutable")

    def test_reveal_deleted_fails_history(self):
        self.reveal().unlink()
        with self.assertRaisesRegex(ValueError, "deleted or replaced"):
            check_history(self.root, "HEAD")

    def test_duplicate_json_key_fails(self):
        self.replace("reveals/mdo-front-2026-10-02.json", b'{\n "cells":', b'{\n "cells": {},\n "cells":')
        self.reject("duplicate key")

    def test_nan_reveal_fails(self):
        self.replace("reveals/mdo-front-2026-10-02.json", b"0.003231", b"NaN")
        self.reject("non-finite")

    def test_out_of_range_probability_fails(self):
        self.replace("reveals/mdo-front-2026-10-02.json", b"0.003231", b"1.003231")
        self.reject("out-of-range")

    def test_nonfinite_score_fails(self):
        self.replace("scores.csv", b"0.021439", b"nan")
        self.reject("non-finite")

    def test_counted_status_mismatch_fails(self):
        self.replace("scores.csv", b"2026-10-02,no", b"2026-10-02,yes")
        self.reject("inconsistent counted")

    def test_score_cell_count_mismatch_fails(self):
        self.replace("scores.csv", b",176,", b",175,")
        self.reject("cell count differs")

    def test_wrong_forecast_horizon_fails(self):
        self.replace("receipts.csv", b",2026-10-18,yes", b",2026-10-19,yes")
        self.reject("seven days")

    def test_advance_counting_before_approved_start_fails(self):
        self.append("advance/receipts.csv", "mdo-front-advance-2026-10-18," + "a" * 64 + ",2026-10-18,2026-10-25,yes,2026-10-18,pending")
        self.reject("advance counting begins")

    def test_scores_cannot_precede_reveal(self):
        self.append("receipts.csv", f"{self.FUTURE}," + "a" * 64 + ",2099-01-04,2099-01-11,yes,2099-01-04,pending")
        self.append("scores.csv", f"{self.FUTURE},yes,176,1,G,0.01,0.02,0.5,1,0.02")
        self.reject("verified reveal before scores")

    def append_advance(self, mutate=None):
        cell = {"AB": {"q": [0.1] * 19}, "A": {"p_gain": 0.5, "mean_km2": 0.1, "q": [0.1] * 19},
                "CLIM": {"q": [0.2] * 19}, "PERS": {"value": 0.2}}
        if mutate:
            mutate(cell)
        fid = "mdo-front-adv-2099-01-04"
        payload = {"forecast_id": fid, "issued_for_map_date": "2099-01-04", "resolves_on_map_date": "2099-01-11", "cells": {"synthetic_cell": cell}}
        self.append("advance/receipts.csv", f"{fid},{forecast_hash(payload)},2099-01-04,2099-01-11,yes,2099-01-04,pending")
        (self.root / f"advance/reveals/{fid}.json").write_text(json.dumps(payload))
        self.append("advance/scores.csv", f"{fid},yes,1,AB,0.1,0.2")

    def test_advance_publication_and_zero_baseline_allowed(self):
        self.append_advance()
        self.append("advance/scores.csv", "mdo-front-adv-2099-01-04,yes,1,ZERO,0.1,0.2")
        check_integrity(self.root, "HEAD")

    def test_advance_wrong_quantile_count_fails(self):
        self.append_advance(lambda cell: cell["AB"]["q"].pop())
        self.reject("19 quantiles")

    def test_advance_quantile_order_fails(self):
        self.append_advance(lambda cell: cell["AB"]["q"].__setitem__(0, 1))
        self.reject("nondecreasing")

    def test_advance_negative_quantile_fails(self):
        self.append_advance(lambda cell: cell["AB"]["q"].__setitem__(0, -1))
        self.reject("out-of-range")

    def test_advance_probability_fails(self):
        self.append_advance(lambda cell: cell["A"].__setitem__("p_gain", 2))
        self.reject("out-of-range")

    def test_advance_extra_unpublished_fields_fail(self):
        self.append_advance(lambda cell: cell.__setitem__("input_polygons", []))
        self.reject("sealed AB/A/CLIM/PERS")

    def test_reveal_and_parent_directory_symlinks_fail(self):
        # New symlinked JSON used to pass once, then fail the next history check.
        data = json.loads(self.reveal().read_text())
        data.update(forecast_id="mdo-front-2099-01-04", issued_for_map_date="2099-01-04", resolves_on_map_date="2099-01-11")
        target = self.root / "candidate.json"
        target.write_text(json.dumps(data))
        self.append("receipts.csv", f"mdo-front-2099-01-04,{forecast_hash(data)},2099-01-04,2099-01-11,yes,2099-01-04,pending")
        link = self.root / "reveals/mdo-front-2099-01-04.json"
        link.symlink_to(target)
        with self.subTest("new reveal file"):
            self.reject("symlink")
        link.unlink()
        target.unlink()
        # Parent symlinks hid Git-level deletions behind identical target bytes.
        copied = self.root / "copied-advance"
        (self.root / "advance").rename(copied)
        (self.root / "advance").symlink_to(copied, target_is_directory=True)
        with self.subTest("protected parent directory"):
            self.reject("symlink")

    def test_nested_reveal_json_fails(self):
        nested = self.root / "reveals/nested"
        nested.mkdir()
        (nested / "unchecked.json").write_text('{"inputs": "not a four-key forecast"}')
        self.reject("flat reveal directory")

    def test_invalid_base_fails_closed(self):
        with self.assertRaises(subprocess.CalledProcessError):
            check_history(self.root, "--not-a-commit")



    def test_scorecard_held_stream_with_numbers_fails(self):
        self.replace("scorecard/scorecard.csv", b"(MASK_V1),,,,,,,,,,MDO-FRONT-FC1", b"(MASK_V1),,,3,,,,,,,MDO-FRONT-FC1")
        with self.assertRaisesRegex(ValueError, "held stream"):
            check_integrity(self.root)

    def test_scorecard_row_without_labels_fails(self):
        self.replace("scorecard/weeks.csv", b",RESEARCH_MODE;NOT_QUOTABLE\n", b",RESEARCH_MODE\n")
        with self.assertRaisesRegex(ValueError, "lacks"):
            check_integrity(self.root)

    def test_scorecard_g_brier_must_match_scores(self):
        self.replace("scorecard/weeks.csv", b"mdo-front-2026-10-11,2026-10-11,2026-10-18,resolved,yes,,climatology,0.023253",
                     b"mdo-front-2026-10-11,2026-10-11,2026-10-18,resolved,yes,,climatology,0.013253")
        with self.assertRaisesRegex(ValueError, "differs from scores.csv"):
            check_integrity(self.root)

    def test_scorecard_summary_brier_must_match_scores(self):
        self.replace("scorecard/scorecard.csv", b",climatology,5,5,mdo-front-2026-11-08,0.016611,",
                     b",climatology,5,5,mdo-front-2026-11-08,0.999999,")
        with self.assertRaisesRegex(ValueError, "latest G or climatology Brier differs"):
            check_integrity(self.root)

    def test_scorecard_auc_fails(self):
        self.replace("scorecard/scorecard.csv", b"pending: 5 of 8", b"auc 0.9; pending: 5 of 8")
        with self.assertRaisesRegex(ValueError, "AUC"):
            check_integrity(self.root)

    def test_published_scorecard_passes(self):
        # The live files, whatever cycle they come from, must pass the same checks as the fixture.
        shutil.rmtree(self.root / "scorecard")
        shutil.copytree(SOURCE / "scorecard", self.root / "scorecard")
        check_integrity(self.root, "HEAD")

    def test_league_fixture_passes_and_is_optional(self):
        check_integrity(self.root, "HEAD")
        (self.root / "scorecard/league.csv").unlink()
        check_integrity(self.root, "HEAD")

    def test_league_held_stream_with_numbers_fails(self):
        self.replace("scorecard/league.csv", b"FC1,brier,PENDING,,,,,,,,", b"FC1,brier,PENDING,,,,,3,,,")
        self.reject("held stream front-fc1")

    def test_league_shadow_stream_fails(self):
        self.replace("scorecard/league.csv", b",front-fc1,challenger,", b",shadow-front-fc4,challenger,")
        self.reject("shadow stream")

    def test_league_proven_needs_public_leader_with_pass(self):
        data = (self.root / "scorecard/league.csv").read_text()
        data = data.replace("front-contact,\"Front line, contact cells: any Russian gain next week\",pending,,",
                            "front-contact,\"Front line, contact cells: any Russian gain next week\",proven,front-g-contact,")
        (self.root / "scorecard/league.csv").write_text(data)
        self.reject("proven only with a public leader")

    def test_league_duplicate_row_fails(self):
        path = self.root / "scorecard/league.csv"
        lines = path.read_text().splitlines(keepends=True)
        row = next(l for l in lines[1:] if ",front-g-contact," in l)
        proven = row.replace(",pending,,front-g-contact,", ",proven,front-g-contact,front-g-contact,", 1)
        self.assertNotEqual(proven, row)
        path.write_text("".join(lines[:1] + [proven] + [l for l in lines[1:] if l != row] + [row]))
        self.reject("lists front-g-contact twice")

    def test_league_retired_with_numbers_fails(self):
        path = self.root / "scorecard/league.csv"
        lines = path.read_text().splitlines(keepends=True)
        i = next(n for n, line in enumerate(lines) if ",front-adv,incumbent," in line)
        cells = next(csv.reader([lines[i]]))
        cells[9], cells[11] = "RETIRED", "CLIM:FAIL;PERS:PASS"   # status, floor_results
        buf = io.StringIO()
        csv.writer(buf, lineterminator="\n").writerow(cells)
        lines[i] = buf.getvalue()
        path.write_text("".join(lines))
        self.reject("retired stream front-adv")

    def test_league_auc_fails(self):
        self.replace("scorecard/league.csv", b"Front advance size, all registered cells", b"Front advance size AUC")
        self.reject("AUC")

    def test_mdo_week_fixture_passes_and_is_optional(self):
        check_integrity(self.root, "HEAD")
        (self.root / "scorecard/mdo-week.csv").unlink()
        check_integrity(self.root, "HEAD")

    def test_mdo_week_missing_part_with_hash_fails(self):
        self.replace("scorecard/mdo-week.csv", b"RT-WEEK,,,,,missing", b"RT-WEEK,,x," + b"a" * 64 + b",,missing")
        self.reject("missing part RT-WEEK carries a hash")

    def test_mdo_week_short_hash_fails(self):
        self.replace("scorecard/mdo-week.csv", b",34e62a06", b",34e6x")
        self.reject("mdo-week")

    def test_mdo_week_impossible_lock_time_fails(self):
        self.replace("scorecard/mdo-week.csv", b"2026-12-13T17:06:36+00:00", b"2026-99-99T99:99:99+00:00")
        self.reject("mdo-week")

    def test_mdo_week_impossible_seal_time_fails(self):
        data = (self.root / "scorecard/mdo-week.csv").read_bytes()
        (self.root / "scorecard/mdo-week.csv").write_bytes(data.replace(b"2026-12-13T18:15:14+00:00", b"2026-12-13T25:15:14+00:00"))
        self.reject("mdo-week")

    def test_mdo_week_labels_required(self):
        self.replace("scorecard/mdo-week.csv", b"sealed,,RESEARCH_MODE;NOT_QUOTABLE", b"sealed,,RESEARCH_MODE")
        self.reject("lacks RESEARCH_MODE;NOT_QUOTABLE")

    def test_mdo_week_not_a_sunday_fails(self):
        data = (self.root / "scorecard/mdo-week.csv").read_text().replace("2026-12-13,2026-12-13", "2026-12-14,2026-12-14")
        (self.root / "scorecard/mdo-week.csv").write_text(data.replace("mdo-week-2026-12-13", "mdo-week-2026-12-14"))
        self.reject("is not mdo-week-<Sunday>")

    def test_mdo_week_unknown_part_fails(self):
        self.replace("scorecard/mdo-week.csv", b",G,ground,", b",Z,ground,")
        self.reject("unknown part Z")

    def test_mdo_week_markup_fails(self):
        self.replace("scorecard/mdo-week.csv", b"not issued", b"<script>")
        self.reject("text")

    def test_mdo_week_auc_fails(self):
        self.replace("scorecard/mdo-week.csv", b"not issued", b"auc 0.9")
        self.reject("AUC is never published")

    def verdict(self, sign=1, **over):
        """verdict.csv over 8 counted weeks: the record's own first 8, or enough of them re-marked (test only)."""
        rows = list(csv.DictReader(io.StringIO((self.root / "scores.csv").read_text())))
        g = [r for r in rows if r["model"] == "G"]
        chosen = {r["forecast_id"] for r in ([r for r in g if r["counted_under_rule_v1"] == "yes"]
                                             + [r for r in g if r["counted_under_rule_v1"] != "yes"])[:8]}
        lines = (self.root / "receipts.csv").read_text().splitlines()
        out = [lines[0]]
        for rec in csv.reader(lines[1:]):
            rec[4] = "yes (test)" if rec[0] in chosen else "no (test)"
            out.append(",".join(rec))
        (self.root / "receipts.csv").write_text("\n".join(out) + "\n")
        diffs = []
        body = [",".join(rows[0])]
        for r in rows:
            r["counted_under_rule_v1"] = "yes" if r["forecast_id"] in chosen else "no"
            if sign < 0:
                r["brier"], r["climatology_brier"] = r["climatology_brier"], r["brier"]
            if r["forecast_id"] in chosen and r["model"] == "G":
                diffs.append(float(r["climatology_brier"]) - float(r["brier"]))
            body.append(",".join(r.values()))
        (self.root / "scores.csv").write_text("\n".join(body) + "\n")
        shutil.rmtree(self.root / "scorecard")
        mean = sum(diffs) / 8
        row = {"rule_version": "v1", "counted_weeks": "8", "mean_diff": repr(mean), "ci_low": repr(mean - 0.001),
               "ci_high": repr(mean + 0.001), "method_ref": "SCORING-RULE-v1-ADDENDUM-1.md", "published_utc": "2027-01-03T18:00:00Z",
               "verdict": "skill over climatology demonstrated (rule v1)" if sign > 0 else "no demonstrated skill over climatology (rule v1)"}
        row.update(over)
        (self.root / "verdict.csv").write_text(
            "rule_version,counted_weeks,mean_diff,ci_low,ci_high,verdict,method_ref,published_utc\n"
            + ",".join(row[k] for k in "rule_version,counted_weeks,mean_diff,ci_low,ci_high,verdict,method_ref,published_utc".split(",")) + "\n")

    def reject_verdict(self, message):
        with self.assertRaisesRegex(ValueError, message):
            check_integrity(self.root)

    def test_verdict_passes_either_way(self):
        self.verdict()
        check_integrity(self.root)

    def test_verdict_no_skill_passes(self):
        self.verdict(sign=-1)
        check_integrity(self.root)

    def test_verdict_wording_must_follow_numbers(self):
        self.verdict(sign=-1, verdict="skill over climatology demonstrated (rule v1)")
        self.reject_verdict("wording")

    def test_verdict_interval_touching_zero_is_not_skill(self):
        self.verdict(ci_low="-0.0001")
        self.reject_verdict("wording")

    def test_verdict_mean_must_match_scores(self):
        self.verdict(mean_diff="0.02", ci_low="0.01", ci_high="0.03")
        self.reject_verdict("mean_diff differs")

    def test_verdict_needs_eight_counted_weeks(self):
        self.verdict()
        scores = (self.root / "scores.csv").read_text()
        receipts = (self.root / "receipts.csv").read_text()
        fid = next(r["forecast_id"] for r in csv.DictReader(io.StringIO(scores)) if r["counted_under_rule_v1"] == "yes")
        (self.root / "scores.csv").write_text(scores.replace(f"{fid},yes", f"{fid},no"))
        (self.root / "receipts.csv").write_text("\n".join(
            line.replace("yes (test)", "no (test)") if line.startswith(fid + ",") else line for line in receipts.splitlines()) + "\n")
        self.reject_verdict("fewer than 8")

    def test_published_verdict_is_append_only(self):
        self.verdict()
        self.git("add", ".")
        self.git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", "commit", "-qm", "verdict")
        self.replace("verdict.csv", b"2027-01-03", b"2027-01-04")
        with self.assertRaisesRegex(ValueError, "append only"):
            check_integrity(self.root, "HEAD")

    def test_scorecard_is_optional(self):
        shutil.rmtree(self.root / "scorecard")
        check_integrity(self.root)

if __name__ == "__main__":
    unittest.main()
