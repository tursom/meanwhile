"""Field-wise calibration of already validated blind extractions (DESIGN 6.2)."""

_MIN_POSITIVE = _MIN_NEGATIVE = 10
_MIN_ACCURACY = 90
_MAX_FPR = _MAX_UNCERTAIN = 5

# JSON-compatible policy for the caller's digest. No per-run threshold overrides.
POLICY: dict = {
    "version": 1,
    "min_positive": _MIN_POSITIVE,
    "min_negative": _MIN_NEGATIVE,
    "min_accuracy_percent": _MIN_ACCURACY,
    "max_fpr_percent": _MAX_FPR,
    "max_uncertain_percent": _MAX_UNCERTAIN,
    "baseline": "accuracy_non_decreasing,fpr_non_increasing",
}


def _name(value) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _result_error(result, fields: set[str]) -> str | None:
    if not isinstance(result, dict) or type(result.get("uncertain")) is not bool:
        return "missing or non-boolean uncertain"
    facts = result.get("facts")
    if result["uncertain"] and (facts is None or facts == {}):
        return None
    if not isinstance(facts, dict) or facts.keys() != fields:
        return "missing or unexpected facts fields"
    for field, value in facts.items():
        if type(value) is not bool:
            return f"non-boolean facts.{field}"
    return None


def _score(field: str, counts: dict, reasons: list[str]) -> None:
    total, negative = counts["total"], counts["negative"]
    correct = counts["tp"] + counts["tn"]
    fp, uncertain = counts["fp"], counts["uncertain"]
    if counts["positive"] < _MIN_POSITIVE:
        reasons.append(f"{field}: positive < {_MIN_POSITIVE}")
    if negative < _MIN_NEGATIVE:
        reasons.append(f"{field}: negative < {_MIN_NEGATIVE}")
    if correct * 100 < total * _MIN_ACCURACY:
        reasons.append(f"{field}: accuracy < {_MIN_ACCURACY}%")
    if fp * 100 > negative * _MAX_FPR:
        reasons.append(f"{field}: fpr > {_MAX_FPR}%")
    if uncertain * 100 > total * _MAX_UNCERTAIN:
        reasons.append(f"{field}: uncertain_rate > {_MAX_UNCERTAIN}%")

    # Ratios are for display only, including in reports used as baselines.
    counts["accuracy"] = correct / total if total else None
    counts["fpr"] = fp / negative if negative else None
    counts["uncertain_rate"] = uncertain / total if total else None


def _comparable(old, current: dict) -> bool:
    if not isinstance(old, dict):
        return False
    for key in ("tp", "fp", "tn", "fn", "uncertain", "positive", "negative", "total"):
        if type(old.get(key)) is not int or old[key] < 0:
            return False
    if any(old[k] != current[k] for k in ("positive", "negative", "total")):
        return False
    positive = old["tp"] + old["fn"]
    negative = old["tn"] + old["fp"]
    return (positive <= old["positive"] and negative <= old["negative"]
            and old["positive"] + old["negative"] == old["total"]
            and positive + negative + old["uncertain"] == old["total"])


def _compare(baseline: dict, metrics: dict, sample_ids: list[str], reasons: list[str]) -> None:
    if not isinstance(baseline, dict) or baseline.get("passed") is not True:
        reasons.append("baseline: expected a passing report")
        return
    previous = baseline.get("fields")
    if not isinstance(previous, dict) or previous.keys() != metrics.keys():
        reasons.append("baseline: field set mismatch")
        return
    if "sample_ids" in baseline and baseline["sample_ids"] != sample_ids:
        reasons.append("baseline: sample IDs mismatch")
        return
    for field, current in metrics.items():
        old = previous[field]
        if not _comparable(old, current):
            reasons.append(f"{field}: invalid baseline counts or mismatched denominators")
            continue
        correct = current["tp"] + current["tn"]
        old_correct = old["tp"] + old["tn"]
        if correct * old["total"] < old_correct * current["total"]:
            reasons.append(f"{field}: accuracy below baseline")
        if current["fp"] * old["negative"] > old["fp"] * current["negative"]:
            reasons.append(f"{field}: fpr above baseline")


def calibrate(golden: list[dict], results: dict[str, dict], *, fields: list[str],
              baseline: dict | None = None) -> dict:
    """Score all required fields. The caller verifies set identity and approval.

    failed_ids includes errors and abstentions even when within tolerance.
    Missing or malformed results block independently and are not abstentions.
    """
    reasons: list[str] = []
    metrics = {}
    report = {"policy_version": POLICY["version"], "passed": False,
              "reasons": reasons, "fields": metrics,
              "sample_ids": [], "failed_ids": [], "failures": {}}
    if (not isinstance(fields, list) or not fields or not all(map(_name, fields))
            or len(set(fields)) != len(fields)):
        reasons.append("fields must be nonempty and unique")
        return report
    if not isinstance(golden, list) or not isinstance(results, dict):
        reasons.append("expected a golden list and a results mapping")
        return report

    required = set(fields)
    seen, failed = set(), set()
    for field in fields:
        metrics[field] = dict(tp=0, fp=0, tn=0, fn=0, uncertain=0,
                              positive=0, negative=0, total=len(golden))
        report["failures"][field] = {"fp": [], "fn": [], "uncertain": []}

    for index, row in enumerate(golden):
        if not isinstance(row, dict) or not _name(row.get("id")):
            reasons.append(f"golden[{index}]: invalid sample ID")
            continue
        sid = row["id"]
        if sid in seen:
            reasons.append(f"{sid}: duplicate sample ID")
            failed.add(sid)
            continue
        seen.add(sid)
        expected = row.get("expected")
        if not isinstance(expected, dict) or expected.keys() != required:
            reasons.append(f"{sid}: missing or unexpected expected fields")
            failed.add(sid)
            continue
        result = results.get(sid)
        error = _result_error(result, required) if sid in results else "missing result"
        if error:
            reasons.append(f"{sid}: {error}")
            failed.add(sid)

        for field, counts in metrics.items():
            label = expected[field]
            if type(label) is not bool:
                reasons.append(f"{sid}: non-boolean expected.{field}")
                failed.add(sid)
                continue
            counts["positive" if label else "negative"] += 1
            if error:
                continue
            if result["uncertain"]:
                outcome = "uncertain"
            elif result["facts"][field]:
                outcome = "tp" if label else "fp"
            else:
                outcome = "fn" if label else "tn"
            counts[outcome] += 1
            if outcome in report["failures"][field]:
                report["failures"][field][outcome].append(sid)
                failed.add(sid)

    for sid in results:
        if sid not in seen:
            reasons.append(f"unexpected result ID: {sid!r}")
            if _name(sid):
                failed.add(sid)
    report["sample_ids"] = sorted(seen)
    report["failed_ids"] = sorted(failed)
    for field, counts in metrics.items():
        _score(field, counts, reasons)
    if baseline is not None:
        _compare(baseline, metrics, report["sample_ids"], reasons)
    report["passed"] = not reasons
    return report
