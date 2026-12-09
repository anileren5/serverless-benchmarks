import hashlib
import json
from pathlib import Path

if __package__:
    from .python import ruleset
else:
    from python import ruleset


def _word(byte):
    return 48 <= byte <= 57 or 65 <= byte <= 90 or 97 <= byte <= 122


def matched_rules(data, blocks=ruleset.RULE_BLOCKS):
    starts = []
    for marker in (b"Q", b"q"):
        at = data.find(marker)
        while at >= 0:
            starts.append(at)
            at = data.find(marker, at + 1)
    variants = {}
    for rule_index, rule in enumerate(ruleset.definitions(blocks)):
        for pattern_index, pattern in enumerate(rule.patterns):
            for encoding in pattern.encodings:
                width = 2 if encoding == "wide" else 1
                value = pattern.value if width == 1 else b"".join(bytes((v, 0)) for v in pattern.value)
                prefix = value[:8]
                if pattern.nocase:
                    prefix = prefix.lower()
                variants.setdefault((prefix, pattern.nocase), []).append(
                    (rule_index, pattern_index, pattern, width, value))
    found = set()
    for at in starts:
        candidates = (variants.get((data[at:at + 8], False), []) +
                      variants.get((data[at:at + 8].lower(), True), []))
        for ri, pi, pattern, width, value in candidates:
            chunk = data[at:at + len(value)]
            if len(chunk) != len(value):
                continue
            if pattern.kind == "hex":
                ok = chunk[:8] == value[:8] and chunk[9:] == value[9:]
            else:
                ok = chunk.lower() == value.lower() if pattern.nocase else chunk == value
            if ok and pattern.fullword:
                before = (at >= width and _word(data[at - width]) and
                          (width == 1 or data[at - 1] == 0))
                end = at + len(value)
                after = (end + width <= len(data) and _word(data[end]) and
                         (width == 1 or data[end + 1] == 0))
                ok = not (before or after)
            if ok:
                found.add((ri, pi))
    matches = []
    header = int.from_bytes(data[:4], "little") == 0x53424553 and len(data) >= 4
    for ri, rule in enumerate(ruleset.definitions(blocks)):
        flags = [((ri, pi) in found) for pi in range(5)]
        if rule.template == "any":
            ok = any(flags)
        elif rule.template == "threshold":
            ok = sum(flags) >= 3
        elif rule.template == "all":
            ok = all(flags)
        elif rule.template == "grouped":
            ok = any(flags[:2]) and sum(flags[2:]) >= 2
        else:
            ok = header and flags[4] and sum(flags[:4]) >= 2
        if ok:
            matches.append("sebs:" + rule.name)
    return matches


def expected_report(directory, manifest, selected, rules_sha256):
    if rules_sha256 != ruleset.digest():
        raise ValueError("unexpected ruleset digest")
    entries = {entry["id"]: entry for entry in manifest["files"]}
    if not selected or len(set(selected)) != len(selected) or not set(selected) <= entries.keys():
        raise ValueError("duplicate or unknown selected file")
    result = []
    for name in sorted(selected):
        entry = entries[name]
        data = (Path(directory) / entry["key"]).read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if len(data) != entry["bytes"] or digest != entry["sha256"]:
            raise ValueError(f"{name}: input size or digest differs from manifest")
        result.append({"id": name, "bytes": len(data), "sha256": digest,
                       "matched_rules": matched_rules(data)})
    selection = hashlib.sha256(json.dumps(sorted(selected), separators=(",", ":")).encode()).hexdigest()
    return {"schema_version": 1, "dataset_id": manifest["dataset_id"], "selection_id": selection,
            "ruleset_sha256": rules_sha256, "files": result}


def validate_report(report_bytes, expected):
    canonical = (json.dumps(expected, sort_keys=True, separators=(",", ":")) + "\n").encode()
    if report_bytes == canonical:
        return
    actual = json.loads(report_bytes)
    for field in ("schema_version", "dataset_id", "selection_id", "ruleset_sha256"):
        if actual.get(field) != expected[field]:
            raise ValueError(f"report {field}: expected {expected[field]!r}, got {actual.get(field)!r}")
    files = actual.get("files", [])
    wanted = {entry["id"]: entry for entry in expected["files"]}
    received = {}
    for entry in files:
        name = entry["id"]
        if name in received:
            raise ValueError(f"duplicate report file: {name}")
        received[name] = entry
    missing, extra = sorted(wanted.keys() - received.keys()), sorted(received.keys() - wanted.keys())
    if missing or extra:
        raise ValueError(f"report files: missing={missing}, extra={extra}")
    for name, entry in wanted.items():
        other = received[name]
        for field in ("bytes", "sha256"):
            if other.get(field) != entry[field]:
                raise ValueError(f"{name}: {field}: expected {entry[field]!r}, got {other.get(field)!r}")
        rules, actual_rules = entry["matched_rules"], other.get("matched_rules", [])
        if actual_rules != rules:
            missing = sorted(set(rules) - set(actual_rules))
            extra = sorted(set(actual_rules) - set(rules))
            raise ValueError(f"{name}: rule identities: missing={missing}, extra={extra}; "
                             f"expected ordered unique list {rules!r}, got {actual_rules!r}")
    raise ValueError("report differs from canonical output (field/file order, extra fields, or JSON encoding)")
