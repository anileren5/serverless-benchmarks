import hashlib
import importlib
import importlib.util
import json
from pathlib import Path
import shutil
import sys
import tempfile
from types import ModuleType, SimpleNamespace
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import generator
import validation
from python import ruleset, build_rules
import yara


class MemoryStorage:
    def __init__(self):
        self.objects = {}
        self.download_paths = []

    def upload(self, bucket, key, path):
        key = key.replace(".json", ".unique.json")
        self.objects[key] = Path(path).read_bytes()
        return key

    def download(self, bucket, key, path):
        if key.endswith(".bin"):
            assert not Path(path).exists(), "previous input must be deleted before next download"
            self.download_paths.append(Path(path))
        Path(path).write_bytes(self.objects[key])


def fixture(rule, indices=None, encoding=None):
    data = ruleset.HEADER + b"\xff" * 56
    for index in range(5) if indices is None else indices:
        pattern = rule.patterns[index]
        chosen = encoding if encoding in pattern.encodings else pattern.encodings[0]
        data += generator.record(generator.encoded(pattern, chosen))
    return data


class TemplateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.engine = yara.compile(sources={"sebs": ruleset.source()}, error_on_warning=True)

    def check(self, data, expected):
        actual = sorted("sebs:" + match.rule for match in self.engine.match(data=data))
        self.assertEqual(actual, validation.matched_rules(data))
        self.assertEqual(actual, expected)

    def test_every_rule_and_encoding(self):
        for rule in ruleset.definitions():
            for encoding in ("ascii", "wide"):
                with self.subTest(rule=rule.name, encoding=encoding):
                    data = fixture(rule, encoding=encoding)
                    self.check(data, ["sebs:" + rule.name])

    def test_case_modifiers(self):
        rule = ruleset.definitions()[0]
        for index in (0, 1):
            for encoding in rule.patterns[index].encodings:
                data = fixture(rule, [index], encoding)
                expected = ["sebs:" + rule.name] if rule.patterns[index].nocase else []
                self.check(data.lower(), expected)
                self.check(data.upper(), expected)

    def test_template_boundaries(self):
        for number, negative, positive in [(0, [], [0]), (24, [0, 1], [0, 1, 2]),
                                           (48, [0, 1, 2, 3], list(range(5))),
                                           (64, [0, 2], [0, 2, 3]), (72, [0, 4], [0, 1, 4])]:
            rule = ruleset.definitions()[number]
            self.check(fixture(rule, negative), [])
            self.check(fixture(rule, positive), ["sebs:" + rule.name])
            if number == 72:
                self.check(fixture(rule, positive).replace(b"SEBS", b"NONE"), [])

    def test_word_boundaries(self):
        rule = ruleset.definitions()[0]
        pattern = rule.patterns[0]
        for encoding in pattern.encodings:
            value = generator.encoded(pattern, encoding)
            for boundary in (b"A", b"_", b"\x00"):
                edge = boundary if encoding == "ascii" else boundary + b"\x00"
                expected = [] if boundary == b"A" else ["sebs:" + rule.name]
                self.check(edge + value, expected)
                self.check(value + edge, expected)

    def test_hex_wildcard_and_truncation(self):
        rule = ruleset.definitions()[72]
        data = fixture(rule)
        p = rule.patterns[4]
        offset = data.index(p.value)
        for byte in (0, 81, 113):
            altered = bytearray(data)
            altered[offset + 8] = byte
            self.check(bytes(altered), ["sebs:" + rule.name])
        self.check(data[:offset + len(p.value) - 1], [])
        self.check(b"", [])


class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build_temp = tempfile.TemporaryDirectory()
        cls.artifact = Path(cls.build_temp.name)
        build_rules.build(cls.artifact)

    @classmethod
    def tearDownClass(cls):
        cls.build_temp.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.client = MemoryStorage()
        spec = importlib.util.spec_from_file_location("yara_input_tests", ROOT / "input.py")
        self.inputs = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.inputs)
        self.event = self.inputs.generate_input(None, "test", "bucket", ["input"], ["output"], self.upload, None)
        module = ModuleType("python.storage")
        module.storage = SimpleNamespace(get_instance=lambda: self.client)
        self.storage_patch = patch.dict(sys.modules, {"python.storage": module})
        self.storage_patch.start()
        self.addCleanup(self.storage_patch.stop)
        self.handler = importlib.import_module("python.function")
        self.handler.storage = module
        self.handler._RULES = self.handler._MODE = self.handler._ENGINE = self.handler._ARTIFACT = None
        self.file_patch = patch.object(self.handler, "__file__", str(self.artifact / "function.py"))
        self.file_patch.start()
        self.addCleanup(self.file_patch.stop)

    def upload(self, index, key, path):
        self.client.objects["input/" + key] = Path(path).read_bytes()

    def test_modes_cache_and_exact_validation(self):
        reports = []
        for mode in ("load", "compile"):
            self.handler._RULES = None
            event = dict(self.event, initialization=mode)
            output = self.handler.handler(event)
            first = self.handler._RULES
            self.assertFalse(output["measurement"]["rules_cache_hit"])
            self.assertEqual(output["measurement"]["input_bytes"], 16 * 16 * 1024)
            self.assertIsNone(self.inputs.validate_output(None, event, output, "python", self.client))
            reports.append(self.client.objects[output["result"]["key"]])
            self.assertEqual(output["measurement"]["output_bytes"], len(reports[-1]))
            again = self.handler.handler(event)
            self.assertIs(self.handler._RULES, first)
            self.assertTrue(again["measurement"]["rules_cache_hit"])
            self.assertEqual(again["measurement"]["rule_initialization_time"], 0)
            self.assertEqual(again["measurement"]["dependency_import_time"], 0)
        self.assertEqual(reports[0], reports[1])
        self.assertEqual(hashlib.sha256(reports[0]).hexdigest(), "d1b9ac953a7a273ad43d919401d5c06f64eec77e59f8bcb582ad6b194da76f61")
        self.assertTrue(all(not p.parent.exists() for p in self.client.download_paths))

    def test_invalid_reports(self):
        output = self.handler.handler(self.event)
        original = self.client.objects[output["result"]["key"]]
        for change, diagnostic in (("missing", "file-0015"), ("digest", "file-0000: sha256"),
                                   ("rule", "sebs:rule_0000"), ("encoding", "canonical")):
            report = json.loads(original)
            if change == "missing":
                report["files"].pop()
            elif change == "digest":
                report["files"][0]["sha256"] = "bad"
            elif change == "rule":
                report["files"][0]["matched_rules"] = []
            if change == "encoding":
                encoded = json.dumps(report).encode()
            else:
                encoded = (json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n").encode()
            self.client.objects[output["result"]["key"]] = encoded
            output["result"]["sha256"] = hashlib.sha256(encoded).hexdigest()
            self.assertIn(diagnostic, self.inputs.validate_output(None, self.event, output, "python", self.client))

    def test_scan_failure_and_cleanup(self):
        self.handler._initialize("load")
        with patch.object(self.handler, "_RULES", SimpleNamespace(match=Mock(side_effect=yara.TimeoutError("scan timeout")))):
            with self.assertRaises(yara.TimeoutError):
                self.handler.handler(self.event)
        self.assertFalse(any(k.startswith("output/") for k in self.client.objects))
        self.assertTrue(all(not p.parent.exists() for p in self.client.download_paths))

    def test_determinism_density_and_profile_sizes(self):
        self.assertEqual(ruleset.digest(), "026883e142689d19df6b01e66160d37b831f17cede2bb20f86b50c0c6ace0e82")
        identities = {
            "test": "852e3e61071625dd23e734b759bff73d2a7cfd8058b69038351b94e3a4359b57",
            "small": "07dc7bfbc31d4fbad718f121946f8e673ec66965b6fdbe94745edd1a10a44733",
            "medium": "1ab5b564a5e6ae2cd5b13b3f5c7f2643c68479bd3d2e930c3ef8e2f832e8ebe9",
            "large": "0a1390d2b1281387bca226ec790f7f1953a862ac4f6ef7fded97b664a7504838",
        }
        self.assertEqual({name: generator.dataset_id(generator.configuration(name)) for name in generator.PROFILES}, identities)
        manifest_bytes = self.client.objects["input/" + self.event["dataset_id"] + "/manifest.json"]
        self.assertEqual(hashlib.sha256(manifest_bytes).hexdigest(), "885555092e3878e1b0a38423e88608746e0dd07a631dda6d7f3753e77426c5b9")
        engine = yara.compile(sources={"sebs": ruleset.source()})
        for density in (0, 128, 4096, 8192):
            config = generator.configuration(file_sizes=[16384] * 2, near_records_per_mib=density)
            a, b = self.root / f"a{density}", self.root / f"b{density}"
            ma, mb = generator.generate(a, config), generator.generate(b, config)
            self.assertEqual(ma, mb)
            for entry in ma["files"]:
                data = (a / entry["key"]).read_bytes()
                self.assertEqual(data, (b / entry["key"]).read_bytes())
                expected = ["sebs:rule_0000", "sebs:rule_0024"] if entry["id"] == "file-0000" else ["sebs:rule_0048", "sebs:rule_0064", "sebs:rule_0072"]
                self.assertEqual(validation.matched_rules(data), expected)
                self.assertEqual(sorted("sebs:" + m.rule for m in engine.match(filepath=str(a / entry["key"]))), expected)

    def test_scaled_rules_match_positive_fixture(self):
        data = fixture(ruleset.definitions()[0])
        larger = yara.compile(sources={"sebs": ruleset.source(2)}, error_on_warning=True)
        self.assertEqual([m.rule for m in larger.match(data=data)], ["rule_0000"])
        self.assertEqual(validation.matched_rules(data, 2), ["sebs:rule_0000"])

    def test_stale_or_corrupt_artifact_is_not_source_fallback(self):
        shutil.copy2(self.artifact / "compiled_rules.bin", self.root)
        metadata = json.loads((self.artifact / "compiled_rules.json").read_text())
        metadata["engine"] = "wrong"
        (self.root / "compiled_rules.json").write_text(json.dumps(metadata))
        with patch.object(self.handler, "__file__", str(self.root / "function.py")):
            with self.assertRaisesRegex(ValueError, "metadata differs"):
                self.handler.handler(self.event)
            metadata["engine"] = yara.__version__
            (self.root / "compiled_rules.json").write_text(json.dumps(metadata))
            (self.root / "compiled_rules.bin").write_bytes(b"corrupt")
            with self.assertRaisesRegex(ValueError, "artifact digest"):
                self.handler.handler(self.event)
        self.assertIsNone(self.handler._RULES)

    def test_preparation_controls(self):
        settings = {"profiles": {"test": {"file_sizes": [8192] * 8, "near_records_per_mib": 0}},
                    "initialization": "compile", "file_ids": ["file-0001", "file-0000"]}
        (self.root / "yara-config.json").write_text(json.dumps(settings))
        payload = self.inputs.generate_input(self.root, "test", "bucket", ["input"], ["output"], self.upload, None)
        self.assertEqual(sum(payload["config"]["file_sizes"]), 65536)
        self.assertEqual(len(payload["config"]["file_sizes"]), 8)
        self.assertEqual(payload["file_ids"], ["file-0001", "file-0000"])
        output = self.handler.handler(payload)
        self.assertEqual(output["measurement"]["file_count"], 2)
        self.assertIsNone(self.inputs.validate_output(None, payload, output, "python", self.client))


if __name__ == "__main__":
    unittest.main()
