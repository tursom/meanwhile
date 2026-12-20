"""Run finite MW checks, then each declared fault in an isolated native process."""

import argparse
import json
import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "docs/v2/examples/verification/verify.yaml"


class StrictLoader(yaml.SafeLoader):
    def construct_mapping(self, node, deep=False):
        seen = set()
        for key, _ in node.value:
            if key.tag != "tag:yaml.org,2002:str" or key.value in seen:
                raise ValueError(f"duplicate or non-string key {key.value!r} at {key.start_mark}")
            seen.add(key.value)
        return super().construct_mapping(node, deep=deep)

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise ValueError("YAML aliases are unsupported")
        return super().compose_node(parent, index)


def check_keys(obj, required, optional=()):
    if not isinstance(obj, dict):
        raise ValueError("expected mapping")
    if missing := set(required) - obj.keys():
        raise ValueError(f"missing keys: {sorted(missing)}")
    if extra := obj.keys() - set(required) - set(optional):
        raise ValueError(f"unknown keys: {sorted(extra)}")


def ids(items, kind):
    if not isinstance(items, list):
        raise ValueError(f"expected list: {kind}")
    seen = set()
    for item in items:
        name = item.get("id") if isinstance(item, dict) else None
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name) or name in seen:
            raise ValueError(f"invalid or duplicate {kind} id: {name!r}")
        seen.add(name)
    return seen


def load(path):
    config = yaml.load(path.read_text(encoding="utf-8"), Loader=StrictLoader)
    check_keys(config, ("model", "max_states", "rules", "reachability"), ("mutations",))
    if config.pop("model") != "withdrawal":
        raise ValueError("unknown model")
    budget = config["max_states"]
    if type(budget) is not int or budget <= 0:
        raise ValueError("max_states must be a positive integer")
    # Validate names and shapes before building. Parameter types, domains and
    # enum membership require the native compiled plan.
    rules = ids(config["rules"], "rule")
    for rule in config["rules"]:
        check_keys(rule, ("id", "view", "bind", "expect", "severity"))
    if not isinstance(config["reachability"], list):
        raise ValueError("expected list: reachability")
    for goal in config["reachability"]:
        check_keys(goal, ("component", "field", "values"))
    mutations = config.pop("mutations", [])
    ids(mutations, "mutation")
    files = set()
    for mutation in mutations:
        check_keys(mutation, ("id", "file", "expected_rules"), ("max_states",))
        name = mutation["file"]
        if not isinstance(name, str) or not re.fullmatch(r"mutations/[A-Za-z0-9_.-]+\.mw", name) or name in files:
            raise ValueError(f"invalid or duplicate mutation path: {name!r}")
        files.add(name)
        expected = mutation["expected_rules"]
        if (not isinstance(expected, list) or not expected
                or not all(isinstance(key, str) and key in rules for key in expected)
                or len(set(expected)) != len(expected)):
            raise ValueError(f"invalid expected_rules: {expected!r}")
        limit = mutation.get("max_states", budget)
        if type(limit) is not int or not 0 < limit <= budget:
            raise ValueError(f"invalid mutation budget: {limit!r}")
    return config, mutations


def build():
    # Ask Cargo for the executable; respect custom target directories and triples.
    result = subprocess.run([
        "cargo", "build", "--quiet", "--locked", "--manifest-path", "native/v2/Cargo.toml",
        "-p", "meanwhile-py", "--example", "mw_verify", "--message-format=json-render-diagnostics",
    ], cwd=ROOT, check=True, stdout=subprocess.PIPE, text=True)
    for line in result.stdout.splitlines():
        artifact = json.loads(line)
        if artifact.get("executable") and artifact["target"]["name"] == "mw_verify":
            return artifact["executable"]
    raise ValueError("Cargo did not produce mw_verify")


def native(binary, spec, fault=None):
    request = json.dumps({"spec": spec, "fault": fault}, allow_nan=False)
    try:
        result = subprocess.run([binary], input=request, text=True, stdout=subprocess.PIPE, check=True)
        return json.loads(result.stdout)
    except (OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        return {"status": "INCONCLUSIVE", "reason": str(exc)}


def mutate(binary, spec, folder, mutation):
    try:
        source = (folder / mutation["file"]).resolve(strict=True)
        if source.parent != folder.resolve() / "mutations" or not source.is_file():
            raise ValueError("expected regular file in mutations/")
        fault = source.read_text(encoding="utf-8")
    except (OSError, ValueError) as exc:
        report = {"status": "INCONCLUSIVE", "invalid": True, "reason": str(exc)}
    else:
        limit = mutation.get("max_states", spec["max_states"])
        report = native(binary, dict(spec, max_states=limit), fault)
    actual = sorted({row["rule_id"] for row in report.get("findings", [])})
    if report.get("invalid"):
        outcome = "invalid"
    elif report["status"] == "FAIL" and report.get("replayed") and actual:
        outcome = "killed"
    elif report["status"] == "PASS":
        outcome = "survived"
    else:
        outcome = "inconclusive"
    hit = outcome == "killed" and actual == sorted(mutation["expected_rules"])
    return dict(mutation, outcome=outcome, actual_rules=actual, expected_hit=hit, report=report)


def verify(path, *, baseline_only=False):
    spec, mutations = load(path)
    binary = build()
    baseline = native(binary, spec)
    status = baseline["status"]
    results = []
    score = None
    if status == "PASS" and not baseline_only:
        results = [mutate(binary, spec, path.parent, item) for item in mutations]
        decided = [m for m in results if m["outcome"] in ("killed", "survived")]
        if decided:
            score = sum(m["expected_hit"] for m in decided) / len(decided)
        if any(not m["expected_hit"] for m in decided):
            status = "FAIL"
        elif len(decided) != len(results):
            status = "INCONCLUSIVE"
    return dict(status=status, baseline=baseline, mutations=results, score=score)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, nargs="?", default=DEFAULT)
    parser.add_argument("--baseline-only", action="store_true")
    args = parser.parse_args()
    try:
        report = verify(args.config, baseline_only=args.baseline_only)
    except (OSError, ValueError, TypeError, yaml.YAMLError, subprocess.CalledProcessError) as exc:
        report = dict(status="INCONCLUSIVE", reason=str(exc), baseline=None, mutations=[], score=None)
    print(json.dumps(report, indent=2, ensure_ascii=False))
    return {"PASS": 0, "FAIL": 1, "INCONCLUSIVE": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
