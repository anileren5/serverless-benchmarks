import hashlib
import json
from pathlib import Path
import platform
from tempfile import TemporaryDirectory
from time import perf_counter_ns

from . import ruleset, storage

_RULES = None
_MODE = None
_ENGINE = None
_ARTIFACT = None


def _initialize(mode):
    global _RULES, _MODE, _ENGINE, _ARTIFACT
    if mode not in ("load", "compile"):
        raise ValueError("initialization mode must be load or compile")
    if _RULES is not None:
        if mode != _MODE:
            raise ValueError("initialization mode changed in a reused environment")
        return True, 0.0, 0.0
    start = perf_counter_ns()
    import yara
    imported = perf_counter_ns()
    if mode == "load":
        root = Path(__file__).parent
        metadata = json.loads((root / "compiled_rules.json").read_text())
        if (metadata["ruleset_sha256"] != ruleset.digest() or metadata["engine"] != yara.__version__
                or metadata["architecture"] != platform.machine()):
            raise ValueError("compiled-rule metadata differs from runtime/source")
        if hashlib.sha256((root / "compiled_rules.bin").read_bytes()).hexdigest() != metadata["artifact_sha256"]:
            raise ValueError("compiled-rule artifact digest mismatch")
        loaded = yara.load(str(root / "compiled_rules.bin"))
        artifact_digest = metadata["artifact_sha256"]
    else:
        loaded = yara.compile(sources={"sebs": ruleset.source()}, error_on_warning=True)
        artifact_digest = None
    end = perf_counter_ns()
    _RULES, _MODE, _ENGINE = loaded, mode, yara.__version__
    _ARTIFACT = artifact_digest
    return False, (imported - start) / 1000, (end - imported) / 1000


def handler(event):
    start = perf_counter_ns()
    if event["ruleset_sha256"] != ruleset.digest():
        raise ValueError("invocation ruleset differs from packaged rules")
    mode = event.get("initialization", "load")
    hit, import_time, init_time = _initialize(mode)
    measurement = {"dependency_import_time": import_time, "rule_initialization_time": init_time,
                   "manifest_download_time": 0.0, "download_time": 0.0, "hash_time": 0.0,
                   "scan_time": 0.0, "report_time": 0.0, "upload_time": 0.0,
                   "initialization": mode, "rules_cache_hit": hit, "engine": _ENGINE,
                   "compiled_artifact_sha256": _ARTIFACT,
                   "input_bytes": 0, "output_bytes": 0, "file_count": 0}
    client = storage.storage.get_instance()
    bucket = event["bucket"]["bucket"]
    prefix = event["object"]["prefix"].rstrip("/")
    with TemporaryDirectory(prefix="sebs-yara-", dir="/tmp") as temporary:
        root = Path(temporary)
        manifest_path = root / "manifest.json"
        before = perf_counter_ns()
        client.download(bucket, prefix + "/manifest.json", str(manifest_path))
        measurement["manifest_download_time"] = (perf_counter_ns() - before) / 1000
        manifest = json.loads(manifest_path.read_bytes())
        if manifest["dataset_id"] != event["dataset_id"]:
            raise ValueError("downloaded manifest differs from invocation dataset")
        entries = {entry["id"]: entry for entry in manifest["files"]}
        selected = event.get("file_ids", list(entries))
        if not selected or len(entries) != len(manifest["files"]) or len(set(selected)) != len(selected) or not set(selected) <= entries.keys():
            raise ValueError("duplicate or unknown input file")
        results = []
        for name in sorted(selected):
            entry = entries[name]
            key = entry["key"]
            if Path(key).name != key or key in (".", "..") or "\\" in key:
                raise ValueError("input key must be a filename")
            path = root / "input.bin"
            try:
                before = perf_counter_ns()
                client.download(bucket, prefix + "/" + key, str(path))
                measurement["download_time"] += (perf_counter_ns() - before) / 1000
                before = perf_counter_ns()
                h = hashlib.sha256()
                with path.open("rb") as stream:
                    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                        h.update(chunk)
                digest = h.hexdigest()
                size = path.stat().st_size
                if digest != entry["sha256"] or size != entry["bytes"]:
                    raise ValueError("downloaded file differs from manifest")
                measurement["hash_time"] += (perf_counter_ns() - before) / 1000
                before = perf_counter_ns()
                matches = _RULES.match(filepath=str(path), timeout=event.get("scan_timeout", 30))
                measurement["scan_time"] += (perf_counter_ns() - before) / 1000
                before = perf_counter_ns()
                results.append({"id": name, "bytes": size, "sha256": digest,
                                "matched_rules": sorted({m.namespace + ":" + m.rule for m in matches})})
                del matches
                measurement["report_time"] += (perf_counter_ns() - before) / 1000
                measurement["input_bytes"] += size
                measurement["file_count"] += 1
            finally:
                path.unlink(missing_ok=True)
        before = perf_counter_ns()
        selection = hashlib.sha256(json.dumps(sorted(selected), separators=(",", ":")).encode()).hexdigest()
        report = {"schema_version": 1, "dataset_id": manifest["dataset_id"], "selection_id": selection,
                  "ruleset_sha256": event["ruleset_sha256"], "files": results}
        encoded = (json.dumps(report, sort_keys=True, separators=(",", ":")) + "\n").encode()
        report_path = root / "report.json"
        report_path.write_bytes(encoded)
        measurement["output_bytes"] = len(encoded)
        measurement["report_time"] += (perf_counter_ns() - before) / 1000
        before = perf_counter_ns()
        key = client.upload(bucket, event["bucket"]["output"].rstrip("/") + "/report.json", str(report_path))
        measurement["upload_time"] = (perf_counter_ns() - before) / 1000
    measurement["total_time"] = (perf_counter_ns() - start) / 1000
    return {"result": {"bucket": bucket, "key": key, "sha256": hashlib.sha256(encoded).hexdigest()},
            "measurement": measurement}
