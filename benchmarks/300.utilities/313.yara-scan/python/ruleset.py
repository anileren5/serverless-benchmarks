import hashlib
from functools import lru_cache
from typing import NamedTuple

RULE_BLOCKS = 1
HEADER = b"SEBSYARA"
TEXT_FORMS = (
    (b"Log: ready ", b"Status: idle ", b"Log: cache hit ", b"Status:cache ready "),
    (b"mode=", b"cfg:mode=", b"cfg:cache.size=", b"cfg:store.enabled="),
    (b"io.", b"mod.Cache.", b"mod.Render.io.", b"mod.Render.cache."),
    (b"/tmp/", b"/var/log/", b"/opt/demo/", b"/opt/demo/cache/"),
)
IDENTITY_ALPHABET = b"abcdefghijklmnoprstuvwxyz"


class Pattern(NamedTuple):
    value: bytes
    kind: str
    encodings: tuple
    fullword: bool
    nocase: bool


class Rule(NamedTuple):
    name: str
    template: str
    patterns: tuple


@lru_cache(maxsize=16)
def definitions(blocks=RULE_BLOCKS):
    if type(blocks) is not int or not 1 <= blocks <= 16:
        raise ValueError("rule blocks must be in [1, 16]")
    result = []
    for number in range(80 * blocks):
        position = number % 80
        template = ("any" if position < 24 else "threshold" if position < 48 else
                    "all" if position < 64 else "grouped" if position < 72 else "header")
        patterns = []
        for index in range(5):
            serial = number * 5 + index
            digest = hashlib.sha256(f"sebs-yara-v3/{number}/{index}".encode()).digest()
            if template == "header" and index == 4:
                length = (12, 16, 20, 24)[number % 4]
                value = b"Q" + digest[:length - 1].replace(b"Q", b"R").replace(b"q", b"r")
                pattern = Pattern(value, "hex", ("ascii",), False, False)
            else:
                slot = (serial + serial // 10) % 10
                if slot == 9:
                    length = (8, 12, 16, 20, 24)[digest[0] % 5]
                    value = b"Q" + digest.hex()[:length - 1].encode()
                else:
                    family = 0 if slot < 4 else 1 if slot < 6 else 2 if slot < 8 else 3
                    stem = TEXT_FORMS[family][(serial // 10) % 4]
                    suffix = bytes(IDENTITY_ALPHABET[(serial // 25**power) % 25]
                                   for power in (3, 2, 1, 0))
                    value = b"Q" + stem + suffix
                encoding = ("ascii", "wide") if serial % 6 < 4 else (("wide",) if serial % 6 == 4 else ("ascii",))
                pattern = Pattern(value, "literal", encoding, serial % 3 == 0, serial % 20 == 0)
            patterns.append(pattern)
        result.append(Rule(f"rule_{number:04d}", template, tuple(patterns)))
    return tuple(result)


@lru_cache(maxsize=16)
def source(blocks=RULE_BLOCKS):
    lines = [f"private rule header {{ condition: uint32(0) == {int.from_bytes(HEADER[:4], 'little')} }}"]
    conditions = {
        "any": "any of them", "threshold": "3 of them", "all": "all of them",
        "grouped": "any of ($s0, $s1) and 2 of ($s2, $s3, $s4)",
        "header": "header and $s4 and 2 of ($s0, $s1, $s2, $s3)",
    }
    for rule in definitions(blocks):
        lines.append(f"rule {rule.name} {{ strings:")
        for index, pattern in enumerate(rule.patterns):
            if pattern.kind == "hex":
                text = "{ " + " ".join("??" if offset == 8 else f"{byte:02x}"
                                         for offset, byte in enumerate(pattern.value)) + " }"
            else:
                text = '"' + "".join(f"\\x{byte:02x}" for byte in pattern.value) + '"'
                text += " " + " ".join(pattern.encodings)
                if pattern.fullword:
                    text += " fullword"
                if pattern.nocase:
                    text += " nocase"
            lines.append(f"$s{index} = {text}")
        lines.append("condition: " + conditions[rule.template] + " }")
    return "\n".join(lines) + "\n"


@lru_cache(maxsize=16)
def digest(blocks=RULE_BLOCKS):
    return hashlib.sha256(source(blocks).encode()).hexdigest()
