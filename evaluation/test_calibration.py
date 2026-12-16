import unittest

from evaluation.calibration import POLICY, calibrate


def cases(positive=10, negative=10):
    golden, results = [], {}
    for label, prefix, size in ((True, "p", positive), (False, "n", negative)):
        for i in range(size):
            sid = f"{prefix}{i}"
            golden.append(dict(id=sid, group=prefix, player="", text=sid,
                               expected={"a": label}))
            results[sid] = dict(facts={"a": label}, evidence=[], uncertain=False, reason=None)
    return golden, results


class CalibrationTests(unittest.TestCase):
    def assertBlocked(self, report, reason):
        self.assertIs(report["passed"], False)
        self.assertIn(reason, "\n".join(report["reasons"]))

    def test_all_thresholds_inclusive(self):
        golden, results = cases(20, 20)
        results["p0"]["facts"]["a"] = False
        results["n0"]["facts"]["a"] = True
        results["p1"].update(uncertain=True, facts={})
        results["n1"]["uncertain"] = True  # Ignore even a correct prediction.
        report = calibrate(golden, results, fields=["a"])
        self.assertIs(report["passed"], True)
        self.assertEqual(report["policy_version"], POLICY["version"])
        self.assertEqual(report["reasons"], [])
        self.assertEqual(report["fields"]["a"], dict(
            tp=18, tn=18, fp=1, fn=1, positive=20, negative=20, uncertain=2,
            total=40, accuracy=0.90, fpr=0.05, uncertain_rate=0.05))
        self.assertEqual(report["failed_ids"], ["n0", "n1", "p0", "p1"])
        self.assertEqual(report["failures"]["a"]["fp"], ["n0"])

    def test_one_fp_in_fifteen_blocks_only_offending_field(self):
        golden, results = cases(15, 15)
        for row in golden:
            row["expected"]["b"] = not row["expected"]["a"]
            results[row["id"]]["facts"]["b"] = row["expected"]["b"]
        results["p0"]["facts"]["b"] = True
        report = calibrate(golden, results, fields=["a", "b"])
        self.assertBlocked(report, "b: fpr")
        self.assertEqual(report["fields"]["a"]["accuracy"], 1)
        self.assertEqual(report["fields"]["b"]["fpr"], 1 / 15)

    def test_no_rounding_near_thresholds(self):
        # 89/99, 1/19 and 5/99 would all pass rounded to whole percentages.
        for metric in ("accuracy", "fpr", "uncertain_rate"):
            with self.subTest(metric=metric):
                golden, results = cases(80, 19)
                if metric == "accuracy":
                    for i in range(10):
                        results[f"p{i}"]["facts"]["a"] = False
                elif metric == "fpr":
                    results["n0"]["facts"]["a"] = True
                else:
                    for i in range(5):
                        results[f"p{i}"].update(uncertain=True, facts=None)
                report = calibrate(golden, results, fields=["a"])
                self.assertBlocked(report, metric)
                self.assertEqual(len(report["reasons"]), 1)

    def test_minimum_support_and_empty_inputs(self):
        self.assertTrue(calibrate(*cases(), fields=["a"])["passed"])
        for p, n, reason in ((9, 20, "positive"), (20, 9, "negative"), (0, 0, "positive")):
            with self.subTest(p=p, n=n):
                self.assertBlocked(calibrate(*cases(p, n), fields=["a"]), reason)
        for fields in ([], [""], ["a", "a"]):
            self.assertBlocked(calibrate(*cases(), fields=fields), "fields")

    def test_single_missing_result_blocks_even_with_passing_rates(self):
        golden, results = cases()
        del results["n0"]
        report = calibrate(golden, results, fields=["a"])
        self.assertBlocked(report, "n0: missing result")
        self.assertEqual(report["fields"]["a"]["accuracy"], 0.95)
        self.assertEqual(report["fields"]["a"]["negative"], 10)
        self.assertEqual(report["fields"]["a"]["tn"], 9)
        self.assertEqual(report["failed_ids"], ["n0"])

    def test_missing_extra_duplicate_and_invalid_ids(self):
        golden, results = cases()
        results["other"] = results.pop("p0")
        report = calibrate(golden, results, fields=["a"])
        self.assertBlocked(report, "missing result")
        self.assertBlocked(report, "unexpected result ID")
        self.assertEqual(report["failed_ids"], ["other", "p0"])
        self.assertEqual(report["fields"]["a"]["total"], 20)
        self.assertEqual(report["fields"]["a"]["uncertain"], 0)
        results["p0"] = results["other"]
        self.assertBlocked(calibrate(golden, results, fields=["a"]), "unexpected result ID")
        del results["other"]
        golden.append(golden[0].copy())
        self.assertBlocked(calibrate(golden, results, fields=["a"]), "duplicate")
        for sid in (None, 1, " "):
            golden[-1]["id"] = sid
            self.assertBlocked(calibrate(golden, results, fields=["a"]), "invalid sample ID")

    def test_strict_booleans_and_field_sets(self):
        for values in ({}, {"a": 1}, {"a": "true"}, {"a": None}, {"a": True, "b": False}):
            with self.subTest(values=values):
                golden, results = cases(11, 11)
                golden[0]["expected"] = values
                self.assertBlocked(calibrate(golden, results, fields=["a"]), "expected")
                golden[0]["expected"] = {"a": True}
                results["p0"]["facts"] = values
                self.assertBlocked(calibrate(golden, results, fields=["a"]), "facts")
        for result in ({"facts": {"a": True}}, {"uncertain": 0, "facts": {"a": True}},
                       {"uncertain": True, "facts": {"a": 0}}, {"uncertain": False}):
            golden, results = cases()
            results["p0"] = result
            self.assertBlocked(calibrate(golden, results, fields=["a"]), "p0")

    def test_baseline_compares_counts_not_display_rates(self):
        golden, results = cases(10, 20)
        results["p0"]["facts"]["a"] = False
        baseline = calibrate(golden, results, fields=["a"])
        self.assertTrue(baseline["passed"])
        golden.reverse()
        baseline["fields"]["a"].update(accuracy=0.9, fpr=0.05)

        def compare():
            return calibrate(golden, results, fields=["a"], baseline=baseline)

        self.assertTrue(compare()["passed"])
        results["p1"]["facts"]["a"] = False
        self.assertBlocked(compare(), "accuracy below baseline")
        results["p0"]["facts"]["a"] = results["p1"]["facts"]["a"] = True
        self.assertTrue(compare()["passed"])
        results["n0"]["facts"]["a"] = True
        report = compare()
        self.assertBlocked(report, "fpr above baseline")
        self.assertEqual(len(report["reasons"]), 1)

    def test_invalid_baseline_is_not_first_admission(self):
        golden, results = cases()
        for change in ({"passed": False}, {"fields": {}}, {"sample_ids": ["wrong"]}):
            baseline = calibrate(golden, results, fields=["a"])
            baseline.update(change)
            self.assertBlocked(calibrate(golden, results, fields=["a"], baseline=baseline),
                               "baseline")
        for change in ({"tp": True}, {"tn": 9}, {"negative": 11}, {"fp": -1}):
            baseline = calibrate(golden, results, fields=["a"])
            baseline["fields"]["a"].update(change)
            self.assertBlocked(calibrate(golden, results, fields=["a"], baseline=baseline),
                               "baseline")
