"""Image-OCR-only rechecks, separate from proposals and human decisions.

The evidence is the immutable image OCR readings. No native PDF text, reference
document, evaluation label or new AI response is consulted by this module.
"""
from __future__ import annotations

import copy

from . import comparison as core

CONTRACT = "image-only-proposal-check-v1"


def _items(page):
    items = {}
    for review in page.get("refinement_reviews", []):
        for item in review["proposals"]:
            items[("refinement", review["id"], item["id"])] = (review, item)
    for review in page.get("ai_reviews", []):
        if review["status"] == "completed":
            for item in review["proposals"]:
                items[("ai", review["id"], item["id"])] = (review, item)
    return items


def _key(target):
    return target["kind"], target["review_id"], target["proposal_id"]


def _context(page, kind, review):
    from .comparison_refinement import _parent_map
    runs = {run["id"]: run for run in page["runs"]}
    if kind == "refinement":
        baseline, parents = _parent_map(review, runs)
        # A review captured active runs. Later replacement of an engine's run
        # does not change the meaning of that historical check.
        parents = {engine: {**run, "active": True} for engine, run in parents.items()}
        return review["snapshot_text"], parents[baseline["engine"]], parents, review["stage"]
    request = review["request"]
    baseline = runs.get(request["baseline_run_id"])
    if baseline is None:
        raise core.ComparisonError("이미지 재검사의 기준 판독이 없습니다.")
    parents = {}
    for parent in request["runs"]:
        run = runs.get(parent["run_id"])
        if (run is None or run["raw_sha256"] != parent["raw_sha256"]
                or run["engine"] != parent["engine"] or run["engine"] in parents):
            raise core.ComparisonError("이미지 재검사의 원시 판독 연결이 다릅니다.")
        parents[run["engine"]] = {**run, "active": True}
    return request["snapshot_text"], parents[baseline["engine"]], parents, "ai"


def _verdicts(page, targets):
    from .comparison_image_safety import assess
    items = _items(page)
    verdicts = []
    for target in targets:
        review, item = items[_key(target)]
        snapshot, baseline, parents, stage = _context(page, target["kind"], review)
        explicit_traditional = (target["kind"] == "ai"
            and review["request"].get("phase") == "editorial"
            and review["policy"].get("traditional") is True and item.get("kind") == "traditional")
        verdicts.append({**assess(snapshot, baseline, parents, item, stage=stage,
                                 allow_explicit_traditional=explicit_traditional), **target})
    return verdicts


def record_checks(project, number):
    """Append a reproducible check of pending proposals; never accept an edit."""
    from .comparison_refinement import _fresh, _pending
    with project._lock:
        project.validate_source()
        page = project._page(number)
        targets = []
        for (kind, review_id, proposal_id), (review, item) in _items(page).items():
            if kind == "refinement":
                if not _pending(page, review_id, proposal_id):
                    continue
                try:
                    _fresh(project, page, review, item)
                except core.ComparisonError:
                    continue
            else:
                if (project._ai_decision(page, review_id, proposal_id) != "pending"
                        or project._ai_evidence_stale(page, review)):
                    continue
                try:
                    a, b = project._mapped_span(review["request"]["snapshot_text"],
                                                project.text(number), item["start"], item["end"])
                    if project.text(number)[a:b] != item["before"]:
                        continue
                except core.ComparisonError:
                    continue
            targets.append({"kind": kind, "review_id": review_id, "proposal_id": proposal_id})
        if not targets:
            return None
        record = {"contract": CONTRACT, "source_sha256": project.source_sha256,
                  "page_number": number, "targets": targets,
                  "verdicts": _verdicts(page, targets), "native_pdf_text_used": False,
                  "new_AI_or_OCR_calls": 0}
        record["id"] = core._digest(record)
        record["created_at"] = core._now()
        previous = next((old for old in page.get("image_only_checks", []) if old["id"] == record["id"]), None)
        if previous is not None:
            return copy.deepcopy(previous)
        page.setdefault("image_only_checks", []).append(record)
        project._revision += 1
        return copy.deepcopy(record)


def evidence_for(page, kind, review_id, proposal_id):
    results = [{**copy.deepcopy(verdict), "image_check_id": record["id"]}
               for record in page.get("image_only_checks", []) for verdict in record["verdicts"]
               if _key(verdict) == (kind, review_id, proposal_id)]
    return next((value for value in reversed(results) if value["blocked"]), results[-1] if results else None)


def current_verdict(page, kind, review_id, proposal_id):
    """Read-only current protection for older files not explicitly rechecked."""
    proof = evidence_for(page, kind, review_id, proposal_id)
    if proof is not None:
        return proof
    target = {"kind": kind, "review_id": review_id, "proposal_id": proposal_id}
    if _key(target) not in _items(page):
        raise core.ComparisonError("이미지 OCR 재검사의 원래 제안이 없습니다.")
    return _verdicts(page, [target])[0]


def hold_reason(page, kind, review_id, proposal_id):
    proof = current_verdict(page, kind, review_id, proposal_id)
    if not proof or not proof["blocked"]:
        return ""
    from .comparison_image_safety import reason_text
    return "이미지 OCR 근거 보류: " + reason_text(proof["reason_codes"])


def captured_proof(page, kind, review_id, proposal_id, proof):
    record = next((r for r in page.get("image_only_checks", [])
                   if isinstance(proof, dict) and r["id"] == proof.get("image_check_id")), None)
    verdict = next((v for v in record["verdicts"] if _key(v) == (kind, review_id, proposal_id)), None) if record else None
    expected = {**copy.deepcopy(verdict), "image_check_id": record["id"]} if verdict else None
    if expected is None or proof != expected or expected["blocked"]:
        raise core.ComparisonError("당시 이미지 OCR 재검사 근거가 없거나 보류 상태입니다.")
    return expected


def validate_acceptance(page, kind, review_id, proposal_id, decision, edit):
    proof = decision.get("image_only_check")
    fingerprint = edit.get("image_only_check_sha256")
    if proof is None and fingerprint is None:
        return  # Historical user decisions retain their original meaning.
    if proof is None or fingerprint != core._digest(proof):
        raise core.ComparisonError("이미지 OCR 재검사와 사용자 확정 이력의 연결이 다릅니다.")
    captured_proof(page, kind, review_id, proposal_id, proof)


def validate_records(project, page):
    records = page.get("image_only_checks", [])
    if not isinstance(records, list):
        raise core.ComparisonError("이미지 OCR 재검사 이력은 목록이어야 합니다.")
    items, seen = _items(page), set()
    for record in records:
        if (not isinstance(record, dict) or record.get("contract") != CONTRACT
                or record.get("source_sha256") != project.source_sha256
                or record.get("page_number") != page["number"]
                or record.get("native_pdf_text_used") is not False
                or record.get("new_AI_or_OCR_calls") != 0
                or not isinstance(record.get("created_at"), str)
                or record.get("id") in seen
                or record.get("id") != core._digest({k: v for k, v in record.items() if k not in ("id", "created_at")})):
            raise core.ComparisonError("이미지 OCR 재검사 이력의 형식·지문이 다릅니다.")
        core._reject_ai_secrets(record)
        targets = record.get("targets")
        if not isinstance(targets, list) or not targets:
            raise core.ComparisonError("이미지 OCR 재검사 대상이 없습니다.")
        keys = set()
        for target in targets:
            if not isinstance(target, dict) or set(target) != {"kind", "review_id", "proposal_id"}:
                raise core.ComparisonError("이미지 OCR 재검사 대상 연결이 다릅니다.")
            key = _key(target)
            if key in keys or key not in items:
                raise core.ComparisonError("이미지 OCR 재검사 대상이 없거나 중복되었습니다.")
            keys.add(key)
        if record.get("verdicts") != _verdicts(page, targets):
            raise core.ComparisonError("원시 판독에서 이미지 OCR 재검사 근거를 재현할 수 없습니다.")
        seen.add(record["id"])


