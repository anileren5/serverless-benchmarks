from dataclasses import replace
import csv
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from python import generator as retail
from validation import _latest_events, _valid_event, reference_result


def read_events(directory):
    rows = []
    for path in (directory / "transactions").glob("*.csv"):
        with path.open(encoding="utf-8", newline="") as source:
            rows.extend(csv.DictReader(source))
    return sorted(rows, key=lambda row: row["event_id"])


class RetailGeneratorTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name)

    def tearDown(self):
        self.temporary.cleanup()

    def test_deterministic_generation(self):
        a, b = self.root / "a", self.root / "b"
        retail.generate_dataset(a)
        retail.generate_dataset(b)
        self.assertEqual({p.relative_to(a): p.read_bytes() for p in a.rglob("*") if p.is_file()},
                         {p.relative_to(b): p.read_bytes() for p in b.rglob("*") if p.is_file()})

    def test_event_override_and_dataset_identity(self):
        spec = importlib.util.spec_from_file_location(
            "retail_input", Path(__file__).resolve().parents[1] / "input.py")
        inputs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inputs)
        (self.root / "retail-config.json").write_text(json.dumps({
            "large": {"events": 1234, "file_count": 7}}))
        configured = inputs._profiles(self.root)["large"]
        self.assertNotEqual(inputs._dataset_prefix(configured),
                            inputs._dataset_prefix(replace(configured, events=2468)))
        dataset = self.root / "override"
        manifest = inputs.generator.generate_dataset(dataset, configured)
        self.assertEqual(manifest["config"]["events"], 1234)
        self.assertEqual(len(read_events(dataset)), 1234)
        self.assertEqual(manifest["inputs"]["products.csv"]["rows"], 10000)
        self.assertEqual(manifest["inputs"]["stores.csv"]["rows"], 4)

    def test_invalid_event_counts(self):
        spec = importlib.util.spec_from_file_location(
            "retail_input", Path(__file__).resolve().parents[1] / "input.py")
        inputs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inputs)
        for value in (0, True, 1.5, None):
            with self.subTest(events=value):
                (self.root / "retail-config.json").write_text(json.dumps({"test": {"events": value}}))
                with self.assertRaises(ValueError):
                    inputs._profiles(self.root)

    def test_product_override_preserves_histories(self):
        original = replace(retail.PROFILES["test"], events=203)
        baseline_dir = self.root / "baseline"
        retail.generate_dataset(baseline_dir, original)
        baseline = read_events(baseline_dir)
        expected_audit = reference_result(baseline_dir)[1]
        for products in (1, 20):
            with self.subTest(products=products):
                configured = replace(original, products=products)
                dataset = self.root / str(products)
                retail.generate_dataset(dataset, configured)
                references = set()
                for before, after in zip(baseline, read_events(dataset), strict=True):
                    if before["quantity"] == "0":
                        self.assertEqual(before, after)
                    else:
                        references.add(after["product_id"])
                        self.assertEqual({k: v for k, v in before.items() if k != "product_id"},
                                         {k: v for k, v in after.items() if k != "product_id"})
                with (dataset / "products.csv").open(encoding="utf-8", newline="") as source:
                    product_ids = {row["product_id"] for row in csv.DictReader(source)}
                self.assertEqual(product_ids, {f"P{i:08d}" for i in range(products)})
                self.assertEqual(references, product_ids)
                self.assertEqual(reference_result(dataset)[1], expected_audit)

    def test_selectivity_changes_only_latest_status_and_preserves_bytes(self):
        original = replace(retail.PROFILES["test"], events=103)
        baseline_dir = self.root / "baseline"
        retail.generate_dataset(baseline_dir, original)
        baseline = read_events(baseline_dir)
        def file_event_ids(directory):
            result = {}
            for path in (directory / "transactions").glob("*.csv"):
                with path.open(encoding="utf-8", newline="") as source:
                    result[path.name] = [row["event_id"] for row in csv.DictReader(source)]
            return result
        baseline_layout = file_event_ids(baseline_dir)
        latest = list(_latest_events(filter(None, map(_valid_event, baseline))))
        latest_ids = {row["event_id"] for row in latest}
        previous_completed, byte_counts = set(), None
        for bps in (0, 3333, 6667, 10000):
            with self.subTest(completed_bps=bps):
                config = replace(original, completed_bps=bps)
                dataset = self.root / str(bps)
                manifest = retail.generate_dataset(dataset, config)
                rows = read_events(dataset)
                completed = set()
                for before, after in zip(baseline, rows, strict=True):
                    if before["event_id"] in latest_ids:
                        self.assertEqual({k: v for k, v in before.items() if k != "status"},
                                         {k: v for k, v in after.items() if k != "status"})
                        self.assertIn(after["status"], ("COMPLETED", "CANCELLED"))
                        if after["status"] == "COMPLETED":
                            completed.add(after["transaction_id"])
                    else:
                        self.assertEqual(before, after)
                self.assertEqual(len(completed), len(latest) * bps // 10000)
                self.assertLessEqual(previous_completed, completed)
                previous_completed = completed
                self.assertEqual(file_event_ids(dataset), baseline_layout)
                sizes = {name: info["bytes"] for name, info in manifest["inputs"].items()}
                if byte_counts is None:
                    byte_counts = sizes
                self.assertEqual(sizes, byte_counts)
                if bps == 3333:
                    self.assertEqual(rows, list(retail.transaction_events(config)))
                    self.assertNotEqual(completed, set(sorted(row["transaction_id"] for row in latest)[:len(completed)]))

    def test_optional_control_validation(self):
        for name, values in (("products", (0, -1, True, 1.5, 100_000_001)),
                             ("completed_bps", (-1, 10001, True, 1.5))):
            for value in values:
                with self.subTest(parameter=name, value=value), self.assertRaises(ValueError):
                    replace(retail.PROFILES["test"], **{name: value})
        self.assertEqual(replace(retail.PROFILES["test"], products=100_000_000).products, 100_000_000)

    def test_optional_controls_reach_metadata_and_identity(self):
        spec = importlib.util.spec_from_file_location(
            "retail_input", Path(__file__).resolve().parents[1] / "input.py")
        inputs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inputs)
        default = inputs.generator.PROFILES["test"]
        legacy = {"size": "test", "file_count": 4, "events": 1000, "products": 8,
                  "referenced_products": 8, "duplicate_bps": 2000}
        self.assertEqual(inputs.generator.config_dict(default), legacy)
        encoded = json.dumps(legacy, sort_keys=True, separators=(",", ":")).encode()
        self.assertEqual(inputs._dataset_prefix(default), "test/" + hashlib.sha256(encoded).hexdigest())
        self.assertEqual(inputs._dataset_prefix(default),
                         inputs._dataset_prefix(replace(default, products=default.products)))
        prefixes = {inputs._dataset_prefix(default)}
        for controls in ({"products": 100}, {"completed_bps": 0}, {"products": 100, "completed_bps": 2500}):
            (self.root / "retail-config.json").write_text(json.dumps({"test": controls}))
            config = inputs._profiles(self.root)["test"]
            prefix = inputs._dataset_prefix(config)
            self.assertNotIn(prefix, prefixes)
            prefixes.add(prefix)
            for name, value in controls.items():
                self.assertEqual(inputs.generator.config_dict(config)[name], value)
        uploads = {}
        def upload(index, key, path):
            if key.endswith("manifest.json"):
                uploads[key] = json.loads(Path(path).read_text())
        payload = inputs.generate_input(self.root, "test", "bucket", ["input"], ["output"], upload, None)
        self.assertEqual(payload["object"]["prefix"], "input/" + prefix)
        self.assertEqual(payload["config"], inputs.generator.config_dict(config))
        self.assertEqual(payload["config"], uploads[prefix + "/manifest.json"]["config"])
        for name in ("products", "completed_bps"):
            (self.root / "retail-config.json").write_text(json.dumps({"test": {name: None}}))
            with self.assertRaises(ValueError):
                inputs._profiles(self.root)

    def test_optional_controls_cli(self):
        dataset = self.root / "cli"
        result = subprocess.run(
            [sys.executable, "-B", "-m", "python.generator", "test", str(dataset),
             "--events", "103", "--file-count", "3", "--products", "100", "--completed-bps", "2500"],
            cwd=Path(__file__).resolve().parents[1], check=True, capture_output=True, text=True)
        manifest = json.loads(result.stdout)
        self.assertEqual(manifest["config"], retail.config_dict(
            replace(retail.PROFILES["test"], events=103, file_count=3, products=100, completed_bps=2500)))
        self.assertEqual(manifest, json.loads((dataset / "manifest.json").read_text()))

    def test_file_count_changes_only_layout(self):
        for size, config in retail.PROFILES.items():
            with self.subTest(size=size):
                a, b = self.root / (size + "-one"), self.root / (size + "-many")
                retail.generate_dataset(a, replace(config, file_count=1))
                retail.generate_dataset(b, replace(config, file_count=17))
                self.assertEqual(read_events(a), read_events(b))
                for filename in ("products.csv", "stores.csv"):
                    self.assertEqual((a / filename).read_bytes(), (b / filename).read_bytes())

    def test_runtime_settings_reach_payload_without_changing_dataset_identity(self):
        spec = importlib.util.spec_from_file_location(
            "retail_input", Path(__file__).resolve().parents[1] / "input.py")
        inputs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(inputs)

        def prepare():
            uploads = {}

            def upload(index, key, path):
                uploads[key] = Path(path).read_bytes()

            event = inputs.generate_input(
                str(self.root), "test", "bucket", ["input"], ["output"], upload, None)
            return event, uploads

        original, original_uploads = prepare()
        settings = {"resources": {"threads": 2, "memory_limit": "128MB"}, "profile": True}
        (self.root / "retail-runtime.json").write_text(json.dumps(settings), encoding="utf-8")
        configured, configured_uploads = prepare()

        self.assertEqual(original.pop("resources"), {})
        self.assertFalse(original.pop("profile"))
        self.assertEqual(configured.pop("resources"), settings["resources"])
        self.assertTrue(configured.pop("profile"))
        self.assertEqual(original, configured)
        self.assertEqual(original_uploads, configured_uploads)


if __name__ == "__main__":
    unittest.main()
