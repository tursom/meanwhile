import hashlib
import json
import tempfile
import unittest
from pathlib import Path

from evaluation.archive import load, save_assessment, seal


class ArchiveTest(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.manifest = {"run_id": "r_01-A", "seed": 7}
        self.events = [{"offset": 0}, {"offset": 1}]
        self.observations = [{"complete": True, "commits": []}]
        self.evidence = [{"answer": "第一行\n第二行"}]

    def seal(self):
        return seal(self.root, self.manifest, self.events, self.observations, self.evidence)

    def test_round_trip_and_raw_digests(self):
        run = self.seal()
        self.assertEqual(run, self.root / "r_01-A")
        manifest, *rows = load(run)
        self.assertEqual(rows, [self.events, self.observations, self.evidence])
        self.assertEqual(self.manifest, {"run_id": "r_01-A", "seed": 7})
        self.assertEqual(manifest["seed"], 7)
        self.assertEqual(manifest, json.loads((run / "manifest.json").read_bytes()))
        self.assertEqual((run / "evidence.jsonl").read_bytes(),
                         '{"answer":"第一行\\n第二行"}\n'.encode())
        combined = hashlib.sha256()
        digests = {}
        for name in ("events.jsonl", "evidence.jsonl", "observations.jsonl"):
            raw = (run / name).read_bytes()
            digest = hashlib.sha256(raw)
            digests[name] = digest.hexdigest()
            combined.update(name.encode() + b"\0" + digest.digest())
        self.assertEqual(manifest["sha256"], digests)
        self.assertEqual(manifest["sources_sha256"], combined.hexdigest())

    def test_assessments_are_independent_and_write_once(self):
        run = seal(self.root, self.manifest, [], [], [])
        self.assertEqual(load(run)[1:], ([], [], []))
        original = {p: p.read_bytes() for p in run.iterdir() if p.is_file()}
        first = save_assessment(run, "a1", [{"result": "unknown"}], {"version": 1})
        self.assertEqual(first, run / "assessments" / "a1")
        self.assertEqual({p.name for p in first.iterdir()}, {"assertions.jsonl", "summary.json"})
        second = save_assessment(run, "a2", [], {"version": 2})
        with self.assertRaises(FileExistsError):
            save_assessment(run, "a1", [], {})
        with self.assertRaises(FileExistsError):
            self.seal()
        self.assertEqual((first / "assertions.jsonl").read_bytes(), b'{"result":"unknown"}\n')
        self.assertEqual(json.loads((first / "summary.json").read_bytes()), {"version": 1})
        self.assertEqual((second / "assertions.jsonl").read_bytes(), b"")
        self.assertEqual({p: p.read_bytes() for p in original}, original)

    def test_no_partial_publication(self):
        with self.assertRaises(ValueError):
            seal(self.root, self.manifest, self.events, [], [{"bad": float("nan")}])
        self.assertEqual(list(self.root.iterdir()), [])
        run = self.seal()
        with self.assertRaises(TypeError):
            save_assessment(run, "a1", [{"offset": 0}], {"bad": object()})
        self.assertEqual(list((run / "assessments").iterdir()), [])

    def assert_rejected(self, run, error=ValueError):
        with self.assertRaises(error):
            load(run)
        with self.assertRaises(error):
            save_assessment(run, "a1", [], {})
        self.assertFalse((run / "assessments" / "a1").exists())

    def test_every_source_verified_before_replay(self):
        run = self.seal()
        for name in ("events.jsonl", "observations.jsonl", "evidence.jsonl"):
            with self.subTest(name=name):
                path = run / name
                raw = path.read_bytes()
                path.unlink()
                self.assert_rejected(run, FileNotFoundError)
                # Same JSON values, different bytes.
                path.write_bytes(b" " + raw)
                self.assert_rejected(run)
                path.write_bytes(raw)

    def test_manifest_cannot_skip_sources_or_redirect_reads(self):
        run = self.seal()
        path = run / "manifest.json"
        manifest = load(run)[0]
        path.unlink()
        for change in ({"sha256": {}}, {"sha256": {"../outside": ""}},
                       {"sources_sha256": "0" * 64}, {"run_id": "other"}):
            with self.subTest(change=change):
                path.write_text(json.dumps({**manifest, **change}), encoding="utf-8")
                self.assert_rejected(run)

    def test_reject_unsafe_identifiers_and_paths(self):
        run = self.seal()
        for bad in ("", ".", "..", "../x", "a/b", "a\\b", str(self.root / "x"), "x" * 65):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    seal(self.root, {"run_id": bad}, [], [], [])
                with self.assertRaises(ValueError):
                    save_assessment(run, bad, [], {})
        self.assert_rejected(run / ".." / run.name)

    def test_reject_symlinks_even_with_identical_bytes(self):
        run = self.seal()
        alias = self.root / "alias"
        alias.symlink_to(self.root, target_is_directory=True)
        self.assert_rejected(alias / run.name)
        assessments = run / "assessments"
        assessments.rmdir()
        assessments.symlink_to(self.root, target_is_directory=True)
        with self.assertRaises(ValueError):
            save_assessment(run, "a1", [], {})
        self.assertFalse((self.root / "a1").exists())
        path = run / "events.jsonl"
        path.symlink_to(path.rename(self.root / "outside"))
        self.assert_rejected(run)

    def test_existing_empty_directory_is_not_replaced(self):
        target = self.root / self.manifest["run_id"]
        target.mkdir()
        with self.assertRaises(FileExistsError):
            self.seal()
        self.assertEqual(list(target.iterdir()), [])
