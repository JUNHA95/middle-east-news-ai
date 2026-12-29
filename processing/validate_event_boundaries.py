"""RSS에서 추출한 사건들이 동일 사건인지 검증한다."""

import json

from processing.source_evidence import (
    build_evidence_units,
    resolve_evidence,
)

from processing.extract_events import OLLAMA_URL, normalize_source
from core.config import BOUNDARY_MODEL as MODEL
from core.llm_client import invoke_chat


SYSTEM_PROMPT = """
You verify whether two extracted news events describe the same
real-world occurrence.

Use only the supplied RSS title, description, and evidence.

Return JSON with:
{
  "decision": "same | different | uncertain",
  "reason": "brief explanation",
  "supporting_evidence_ids": [1]
}

Rules:
- SAME: The evidence clearly identifies one underlying occurrence.
  Different casualties, reactions, investigations, or descriptions
  of that occurrence do not create separate events.
- DIFFERENT: The RSS identifies distinct actions or occurrences,
  even if they share a topic, location, or broader conflict.
  Do not require proof that the occurrences are unrelated.
- UNCERTAIN: The RSS does not establish whether two descriptions
  refer to one occurrence or two distinct occurrences.
  Missing causal information alone does not mean UNCERTAIN.
- Shared countries, people, or topics alone do not prove SAME.
- Do not invent locations, dates, perpetrators, or causal links.
- Select supporting_evidence_ids from source_units.
- Never generate evidence quotations.
- Select only units directly supporting the boundary decision.
- Return an empty list if supporting evidence is unavailable.
- If the evidence is insufficient, return UNCERTAIN.
"""


def validate_boundary(article, event_a, event_b):
    """두 사건의 관계를 검증한다.

    event_a/event_b:
        extract(article)가 반환한 (사건명, 관련 정보, 원문 근거)
    """

    title = normalize_source(article["title"])
    description = normalize_source(article["description"] or "")
    units = build_evidence_units(article)

    payload = {
        "model": MODEL,
        "stream": False,
        "think": False,
        "format": "json",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": json.dumps(
                    {
                        "rss_title": title,
                        "rss_description": description,
                        "source_units": units,
                        "event_a": {
                            "title": event_a[0],
                            "related_facts": event_a[1],
                            "evidence": event_a[2],
                        },
                        "event_b": {
                            "title": event_b[0],
                            "related_facts": event_b[1],
                            "evidence": event_b[2],
                        },
                    },
                    ensure_ascii=False,
                ),
            },
        ],
    }

    result = invoke_chat(payload, url=OLLAMA_URL, timeout=240)

    content = result["message"]["content"]
    data = json.loads(content)

    decision = data.get("decision")
    reason = data.get("reason")
    evidence_ids = data.get("supporting_evidence_ids")

    if decision not in {"same", "different", "uncertain"}:
        raise ValueError("유효하지 않은 사건 경계 판단입니다.")

    if not isinstance(reason, str) or not reason.strip():
        raise ValueError("사건 경계 판단 이유가 없습니다.")

    evidence = resolve_evidence(
        units,
        evidence_ids,
        allow_empty=True,
    )

    # 근거 없이 동일 사건이나 별개 사건으로 확정하지 않는다.
    if decision != "uncertain" and not evidence:
        return {
            "decision": "uncertain",
            "reason": "원문 근거가 없어 판단을 보류합니다.",
            "supporting_evidence": [],
        }

    return {
        "decision": decision,
        "reason": reason.strip(),
        "supporting_evidence": evidence,
    }
