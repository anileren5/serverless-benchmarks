import hashlib
import json
from pathlib import Path
import platform
import sys

try:
    from . import ruleset
except ImportError:
    import ruleset


def build(directory):
    import yara
    directory = Path(directory)
    rules = yara.compile(sources={"sebs": ruleset.source()}, error_on_warning=True)
    artifact = directory / "compiled_rules.bin"
    rules.save(str(artifact))
    assert yara.load(str(artifact)).match(data=b"SEBS") == []
    metadata = {"engine": yara.__version__, "architecture": platform.machine(),
                "ruleset_sha256": ruleset.digest(), "rule_blocks": ruleset.RULE_BLOCKS,
                "artifact_sha256": hashlib.sha256(artifact.read_bytes()).hexdigest()}
    (directory / "compiled_rules.json").write_text(json.dumps(metadata, sort_keys=True) + "\n")
    return metadata


if __name__ == "__main__":
    print(json.dumps(build(sys.argv[1] if len(sys.argv) > 1 else Path(__file__).parent)))
