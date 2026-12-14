"""Apply locally checked TOC titles only to the PDF for which they were checked."""
from __future__ import annotations

import json
import re
import unicodedata
from collections import Counter
from pathlib import Path

_MAX_BYTES = 2 * 1024 * 1024
_SHA = re.compile(r"[a-fA-F0-9]{64}")
_ID = re.compile(r"[1-9][0-9]{0,4}")
_ROW = re.compile(r"([1-9][0-9]{0,4})([.．。])( *)([^\t\r\n]*)(\t[^\r\n]*)?")
_ROLES = {"차례 항목", "오른쪽 차례 항목"}


def _unique(pairs):
    data = dict(pairs)
    if len(data) != len(pairs):
        raise ValueError("duplicate key")
    return data


def _title(value):
    return (isinstance(value, str) and 1 <= len(value) <= 55 and value == value.strip()
            and any(c.isalpha() for c in value)
            and not any(unicodedata.category(c).startswith("C") or c in "\u2028\u2029" for c in value))


def load_proof(path: Path | None, source_sha256: str, log) -> dict[str, dict[str, str]]:
    """Read an optional, bounded sidecar. Reject the entire file on ambiguity."""
    if path is None:
        return {}
    try:
        with path.open("rb") as stream:
            raw = stream.read(_MAX_BYTES + 1)
        if len(raw) > _MAX_BYTES:
            raise ValueError("size")
        data = json.loads(raw.decode("utf-8-sig"), object_pairs_hook=_unique)
        if not isinstance(data, dict) or set(data) != {"source_sha256", "pages"}:
            raise ValueError("schema")
        source = data["source_sha256"]
        if not isinstance(source, str) or not _SHA.fullmatch(source):
            raise ValueError("digest")
        if not isinstance(source_sha256, str) or source.lower() != source_sha256.lower():
            log("목차 대조표의 원본 PDF가 달라 적용하지 않았습니다.")
            return {}
        pages = data["pages"]
        if not isinstance(pages, dict) or not pages:
            raise ValueError("pages")
        for page, entries in pages.items():
            if not _ID.fullmatch(page) or not isinstance(entries, dict) or not entries:
                raise ValueError("page")
            if any(not _ID.fullmatch(n) or not _title(t) for n, t in entries.items()):
                raise ValueError("entry")
        return pages
    except FileNotFoundError:
        return {}
    except (OSError, ValueError, RecursionError):
        log("목차 대조표(toc_proof.json)를 읽거나 검증하지 못해 적용하지 않았습니다.")
        return {}


def apply_proof(decision, proof_for_page):
    """Only replace the title field of an unambiguous, numbered contents item."""
    if not proof_for_page or decision.get("kind") != "contents" or decision.get("legacy"):
        return
    groups = decision.get("groups") or []
    matches = [(i, match) for i, (role, text) in enumerate(groups)
               if role in _ROLES and (match := _ROW.fullmatch(text))]
    counts = Counter(m[1] for _, m in matches)
    changed = []
    for i, match in matches:
        number, marker, gap, label, reference = match.groups()
        title = proof_for_page.get(number)
        if counts[number] != 1 or not _title(title) or label == title:
            continue
        text = number + marker + (gap or " ") + title + (reference or "")
        groups[i] = (groups[i][0], text)
        changed.append(int(number))
    if changed:
        decision["proofed"] = changed
        resolved = {f"{n}번 목차 항목명 대조 필요" for n in changed}
        if "warnings" in decision:
            decision["warnings"] = [w for w in decision["warnings"] if w not in resolved]
