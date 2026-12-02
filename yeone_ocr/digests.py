"""The canonical JSON digest shared by the comparison project, AI review and PDF punctuation records.

Stored hashes depend on these exact bytes (sorted keys, no spaces, UTF-8, no NaN). Modules with a
different stored form keep their own helper: local_first._digest (resume keys, default separators),
recheck_review._digest (NaN allowed) and the frozen comparison_fidelity_v1 contract.
"""
import hashlib
import json


def canonical(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def digest(value) -> str:
    return hashlib.sha256(canonical(value)).hexdigest()


def text_sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
