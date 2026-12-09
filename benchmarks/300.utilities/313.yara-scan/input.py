import hashlib
from importlib import import_module
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from types import ModuleType

_root = Path(__file__).resolve().parent
_name = "_sebs_yara_" + hashlib.sha256(str(_root).encode()).hexdigest()
if _name not in sys.modules:
    package = ModuleType(_name)
    package.__path__ = [str(_root)]
    sys.modules[_name] = package
generator = import_module(_name + ".generator")
validation = import_module(_name + ".validation")
ruleset = import_module(_name + ".python.ruleset")


def buckets_count():
    return (1, 1)


def generate_input(data_dir, size, benchmarks_bucket, input_paths, output_paths, upload_func, nosql_func):
    settings = {}
    if data_dir and (Path(data_dir) / "yara-config.json").exists():
        settings = json.loads((Path(data_dir) / "yara-config.json").read_text())
    if set(settings) - {"profiles", "initialization", "file_ids"}:
        raise ValueError("unknown yara-config.json setting")
    overrides = settings.get("profiles", {}).get(size, {})
    config = generator.configuration(size, **overrides)
    selected = settings.get("file_ids", [f"file-{i:04d}" for i in range(len(config["file_sizes"]))])
    known = {f"file-{i:04d}" for i in range(len(config["file_sizes"]))}
    if not selected or len(set(selected)) != len(selected) or not set(selected) <= known:
        raise ValueError("duplicate or unknown selected file")
    mode = settings.get("initialization", "load")
    if mode not in ("load", "compile"):
        raise ValueError("initialization must be load or compile")
    with TemporaryDirectory(prefix="sebs-yara-input-") as temporary:
        manifest = generator.generate(temporary, config)
        prefix = manifest["dataset_id"]
        for key in ["manifest.json", *(entry["key"] for entry in manifest["files"])]:
            upload_func(0, prefix + "/" + key, str(Path(temporary) / key))
    return {"bucket": {"bucket": benchmarks_bucket, "input": input_paths[0], "output": output_paths[0]},
            "object": {"prefix": input_paths[0].rstrip("/") + "/" + manifest["dataset_id"]},
            "dataset_id": manifest["dataset_id"], "config": config,
            "file_ids": selected, "initialization": mode, "ruleset_sha256": ruleset.digest()}


def validate_output(data_dir, input_config, output, language, storage=None):
    if storage is None:
        return "YARA report validation requires storage"
    try:
        result = output["result"]
        if result["bucket"] != input_config["bucket"]["bucket"]:
            raise ValueError("unexpected output bucket")
        if not result["key"].startswith(input_config["bucket"]["output"].rstrip("/") + "/"):
            raise ValueError("unexpected output key")
        config = input_config["config"]
        if generator.dataset_id(config) != input_config["dataset_id"]:
            raise ValueError("dataset configuration identity mismatch")
        selected = input_config["file_ids"]
        with TemporaryDirectory(prefix="sebs-yara-validation-") as temporary:
            root = Path(temporary)
            entries = []
            for index, size in enumerate(config["file_sizes"]):
                name = f"file-{index:04d}"
                if name not in selected:
                    continue
                path = root / (name + ".bin")
                generator.write_file(path, config, index)
                entries.append({"id": name, "key": path.name, "bytes": size,
                                "sha256": generator.file_digest(path)})
            manifest = {"dataset_id": input_config["dataset_id"], "files": entries}
            expected = validation.expected_report(root, manifest, selected, input_config["ruleset_sha256"])
            path = root / "report.json"
            storage.download(result["bucket"], result["key"], str(path))
            report = path.read_bytes()
            if hashlib.sha256(report).hexdigest() != result["sha256"]:
                raise ValueError("report digest mismatch")
            validation.validate_report(report, expected)
        return None
    except Exception as error:
        return f"YARA validation failed: {error}"
