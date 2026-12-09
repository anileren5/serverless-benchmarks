import argparse
import hashlib
import json
from pathlib import Path

if __package__:
    from .python import ruleset
else:
    from python import ruleset

MIB = 1024 * 1024
PROFILES = {"test": [16 * 1024] * 16,
            **{name: [unit] * 8 + [2 * unit] * 4 + [4 * unit] * 4
               for name, unit in (("small", MIB // 4), ("medium", 2 * MIB), ("large", 8 * MIB))}}
TRANSLATE = bytes.maketrans(b"Qq", b"Rr")
POSITIVE_RULES = {0: (0, 24), 1: (48, 64, 72)}


def configuration(size="test", *, seed=1, near_records_per_mib=128, file_sizes=None):
    sizes = list(PROFILES[size] if file_sizes is None else file_sizes)
    if not sizes or any(type(n) is not int or n < 4096 for n in sizes):
        raise ValueError("file sizes must be integers of at least 4096 bytes")
    if type(seed) is not int or type(near_records_per_mib) is not int or not 0 <= near_records_per_mib <= 8192:
        raise ValueError("seed must be integer; near_records_per_mib must be in [0, 8192]")
    return {"generator_version": 3, "seed": seed, "file_sizes": sizes,
            "near_records_per_mib": near_records_per_mib}


def dataset_id(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def encoded(pattern, encoding=None):
    encoding = encoding or pattern.encodings[0]
    return pattern.value if encoding == "ascii" else b"".join(bytes((v, 0)) for v in pattern.value)


def record(value):
    if len(value) > 48:
        raise ValueError("fixture value exceeds record capacity")
    return b"\xff" * 8 + value + b"\xff" * (56 - len(value))


def write_file(path, config, number):
    size = config["file_sizes"][number]
    with Path(path).open("wb") as target:
        for offset in range(0, size, 65536):
            seed = f"sebs-yara-v1/{config['seed']}/{number}/{offset}".encode()
            target.write(hashlib.shake_256(seed).digest(min(65536, size - offset)).translate(TRANSLATE))
        target.seek(0)
        target.write(ruleset.HEADER)
        definitions = ruleset.definitions(1)
        cursor = 64
        for rule_index in POSITIVE_RULES.get(number, ()):
            for pattern in definitions[rule_index].patterns:
                target.seek(cursor)
                target.write(record(encoded(pattern)))
                cursor += 64
        count = size * config["near_records_per_mib"] // MIB
        if config["near_records_per_mib"]:
            count += 1
        if 1024 + count * 64 > size:
            raise ValueError("near-match records exceed file capacity")
        for index in range(count):
            serial = number * 997 + index
            pattern = definitions[(serial // 5) % 80].patterns[serial % 5]
            encoding = pattern.encodings[serial % len(pattern.encodings)]
            value = bytearray(encoded(pattern, encoding))
            position = 1 + (serial // 400) % (len(pattern.value) - 1)
            if pattern.kind == "hex" and position == 8:
                position = 9
            value[position * (2 if encoding == "wide" else 1)] = 0xff
            offset = 1024 + (2 * index + 1) * (size - 1024) // (2 * count) - 32
            target.seek(offset)
            target.write(record(value))


def file_digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for data in iter(lambda: stream.read(MIB), b""):
            h.update(data)
    return h.hexdigest()


def generate(directory, config=None):
    config = configuration() if config is None else config
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    entries = []
    for index, size in enumerate(config["file_sizes"]):
        name = f"file-{index:04d}"
        path = directory / (name + ".bin")
        write_file(path, config, index)
        entries.append({"id": name, "key": path.name, "bytes": size, "sha256": file_digest(path)})
    manifest = {"schema_version": 1, "dataset_id": dataset_id(config), "config": config, "files": entries}
    (directory / "manifest.json").write_text(json.dumps(manifest, sort_keys=True, separators=(",", ":")) + "\n")
    return manifest


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("size", choices=PROFILES)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--near-records-per-mib", type=int, default=128)
    args = parser.parse_args()
    print(json.dumps(generate(args.directory, configuration(args.size, near_records_per_mib=args.near_records_per_mib))))
