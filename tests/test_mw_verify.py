"""End-to-end checks of the YAML scheduler and the actual in-memory Rust BFS."""

import json
import shutil
import subprocess
import sys

import pytest
import yaml

from tools import mw_verify as verify


@pytest.fixture(scope="module")
def binary():
    return verify.build()


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "verify.yaml"
    shutil.copytree(verify.DEFAULT.parent / "mutations", tmp_path / "mutations")
    return path, yaml.safe_load(verify.DEFAULT.read_text(encoding="utf-8"))


def dump(config):
    path, data = config
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


def test_example_cli():
    proc = subprocess.run([sys.executable, verify.__file__], capture_output=True, text=True)
    assert proc.returncode == 0, proc.stderr + proc.stdout
    result = json.loads(proc.stdout)
    baseline = result["baseline"]
    assert result["status"] == baseline["status"] == "PASS"
    assert (baseline["states"], baseline["committed"], baseline["rejected"]) == (19, 21, 111)
    assert baseline["complete"] and not baseline["empty_bindings"] and not baseline["uncovered"]
    assert len(baseline["reached"]) == 5 and baseline["bindings"]["WalletTotal"] == 19
    assert result["score"] == 1
    fee, attempt = result["mutations"]
    assert fee["actual_rules"] == ["WalletTotal", "WrongHold"]
    assert attempt["actual_rules"] == ["InvalidProof"]
    assert len({r["pack_digest"] for r in (baseline, fee["report"], attempt["report"])}) == 3
    for item, length in [(fee, 2), (attempt, 3)]:
        report = item["report"]
        assert item["expected_hit"] and item["outcome"] == "killed"
        assert report["status"] == "FAIL" and report["replayed"] and len(report["path"]) == length
        assert report["path"][0][1]["args"]["amountCents"]["v"] == 10000
        assert all(row["subject"] and row["reason"] for row in report["findings"])
    row, = attempt["report"]["findings"]
    assert (row["expected"]["v"], row["actual"]["v"]) == (9900, 9899)


@pytest.mark.parametrize("change", [
    lambda d: d.update(model="unknown"),
    lambda d: d.update(max_steps=20),
    lambda d: d.update(max_states=True),
    lambda d: d["rules"][1].update(id="MissingHold"),
    lambda d: d["rules"][0].update(skip=True),
    lambda d: d["reachability"][0].update(optional=True),
    lambda d: d.update(reachability=[["demo.withdrawal.Withdrawal", "status", ["paid"]]]),
    lambda d: d["mutations"][1].update(id="residual_fee"),
    lambda d: d["mutations"][0].update(expected_rules=["Nonexistent"]),
    lambda d: d["mutations"][0].update(expected_rules=[]),
    lambda d: d["mutations"][0].update(file="mutations/../verify.yaml"),
    lambda d: d["mutations"][0].update(equivalent=True),
])
def test_bad_manifest(config, change):
    change(config[1])
    with pytest.raises(ValueError):
        verify.load(dump(config))


def test_duplicate_yaml_key(tmp_path):
    path = tmp_path / "verify.yaml"
    path.write_text("bind: {order: Alpha, order: Beta}", encoding="utf-8")
    with pytest.raises(ValueError, match="duplicate"):
        verify.load(path)


@pytest.mark.parametrize("change", [
    lambda d: d["rules"][0].update(view="demo.withdrawal_checks.Unknown"),
    lambda d: d["rules"][0].update(view="demo.withdrawal_checks.InvalidProof"),
    lambda d: d["rules"][0].update(bind={"account": "demo.withdrawal.Withdrawal"}),
    lambda d: d["rules"][0].update(bind={"order": "demo.withdrawal.Unknown"}),
    lambda d: d["rules"][0].update(bind={"order": "demo.withdrawal.Wallet"}),
    lambda d: d["rules"][0].update(bind={}),
    lambda d: d["rules"][0].update(expect="nonempty"),
    lambda d: d["rules"][0].update(severity="ignore"),
    lambda d: d["rules"][0].update(skip=True),
    lambda d: d["reachability"][0].update(field="amountCents"),
    lambda d: d["reachability"][0].update(field="unknown"),
    lambda d: d["reachability"][0].update(values=["invalid_status"]),
    lambda d: d["reachability"][0].update(values=[]),
    lambda d: d["reachability"][0].update(values=["paid", "paid"]),
    lambda d: d["reachability"][0].update(optional=True),
    lambda d: d.update(reachability=[]),
])
def test_invalid_spec_never_explored(binary, change):
    spec, _ = verify.load(verify.DEFAULT)
    change(spec)
    report = verify.native(binary, spec)
    assert report["invalid"] and report["status"] == "INCONCLUSIVE" and report["reason"]
    assert "states" not in report


def test_budget_and_coverage_block_mutations(config, binary, monkeypatch):
    monkeypatch.setattr(verify, "build", lambda: binary)
    monkeypatch.setattr(verify, "mutate", lambda *_: pytest.fail("baseline must block mutations"))
    data = config[1]
    data["max_states"] = 1
    result = verify.verify(dump(config))
    assert result["score"] is None and result["mutations"] == []
    report = result["baseline"]
    assert report["status"] == "INCONCLUSIVE" and not report["complete"]
    assert "budget" in report["reason"] and "WrongHold" in report["empty_bindings"]
    assert report["bindings"]["WalletTotal"] == 1
    data["max_states"] = 128
    data["reachability"].append(dict(component="demo.withdrawal.VerifiedIdentity", field="name", values=["Bob"]))
    result = verify.verify(dump(config))
    assert result["score"] is None and result["mutations"] == []
    report = result["baseline"]
    assert report["status"] == "INCONCLUSIVE" and report["complete"]
    assert report["empty_bindings"] == [] and report["uncovered"] == ["demo.withdrawal.VerifiedIdentity.name=Bob"]


def test_replayed_baseline_failure_blocks_mutations(binary, monkeypatch):
    # Route a real failing native run through the baseline gate.
    fault = (verify.DEFAULT.parent / "mutations/residual_fee.mw").read_text(encoding="utf-8")
    native = verify.native
    monkeypatch.setattr(verify, "build", lambda: binary)
    monkeypatch.setattr(verify, "native", lambda exe, spec: native(exe, spec, fault))
    result = verify.verify(verify.DEFAULT)
    assert result["status"] == "FAIL" and result["baseline"]["replayed"]
    assert result["score"] is None and result["mutations"] == []


def test_expected_ids_are_not_view_names(config, binary, monkeypatch):
    monkeypatch.setattr(verify, "build", lambda: binary)
    data = config[1]
    data["rules"][-1].update(id="WalletConsistency", severity="warning")
    fee = data["mutations"][0]
    fee.update(expected_rules=["WrongHold"])
    data["mutations"] = [fee]
    result = verify.verify(dump(config))
    item, = result["mutations"]
    assert item["actual_rules"] == ["WalletConsistency", "WrongHold"]
    assert item["outcome"] == "killed" and not item["expected_hit"]
    assert item["report"]["findings"][1]["severity"] == "warning"
    assert result["status"] == "FAIL" and result["score"] == 0


def test_mutant_classification_and_exact_expected_set(config, binary, monkeypatch):
    monkeypatch.setattr(verify, "build", lambda: binary)
    path, data = config
    files = path.parent / "mutations"
    (files / "invalid.mw").write_text("pack demo.bad @1\nuse demo.missing @1", encoding="utf-8")
    original = (files / "residual_fee.mw").read_text(encoding="utf-8")
    (files / "noop.mw").write_text(original.replace("= 100", "= 0"), encoding="utf-8")
    fee, attempt = data["mutations"]
    fee.update(expected_rules=["InvalidProof"])
    attempt.update(max_states=1)
    data["mutations"] = [
        dict(id="broken", file="mutations/invalid.mw", expected_rules=["WrongHold"]),
        fee, attempt, dict(id="noop", file="mutations/noop.mw", expected_rules=["WrongHold"]),
    ]
    result = verify.verify(dump(config))
    assert result["status"] == "FAIL" and result["score"] == 0
    assert [m["outcome"] for m in result["mutations"]] == ["invalid", "killed", "inconclusive", "survived"]
    assert not any(m["expected_hit"] for m in result["mutations"])
    assert result["mutations"][1]["actual_rules"] == ["WalletTotal", "WrongHold"]
    assert result["mutations"][3]["report"]["states"] == 19
    data["mutations"] = [attempt]
    result = verify.verify(dump(config))
    assert result["status"] == "INCONCLUSIVE" and result["score"] is None
