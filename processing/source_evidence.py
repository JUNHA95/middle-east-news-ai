"""RSS 원문 근거 분리 및 번호 기반 복원."""

import html
import re


def split_source(text):
    """문장부호와 줄바꿈을 기준으로 원문을 분리한다."""
    text = html.unescape(text or "")
    parts = []
    start = 0

    for match in re.finditer(
        r"[.!?؟。！？…]+(?=\s|$)|[\r\n]+",
        text,
    ):
        end = match.end()
        fragment = text[start:end].strip()

        # 영어 약어와 이니셜은 문장 끝으로 처리하지 않는다.
        if match.group() == "." and re.search(
            r"(?:\b[A-Za-z]\.|\b(?:Mr|Mrs|Ms|Dr|Prof|St|vs|etc|No|Inc|Ltd)\.)$",
            fragment,
            re.IGNORECASE,
        ):
            continue

        if fragment:
            parts.append(fragment)

        start = end

    remainder = text[start:].strip()

    if remainder:
        parts.append(remainder)

    return parts


def build_evidence_units(article):
    """제목은 유지하고 요약문만 문장 단위로 분리한다."""
    units = []

    title = html.unescape(article["title"] or "").strip()

    if title:
        units.append({
            "id": len(units) + 1,
            "source": "title",
            "text": title,
        })

    for text in split_source(article["description"]):
        units.append({
            "id": len(units) + 1,
            "source": "description",
            "text": text,
        })

    return units


def resolve_evidence(units, ids, allow_empty=False):
    """AI가 선택한 번호를 실제 원문으로 복원한다."""
    if not isinstance(ids, list):
        raise ValueError("근거 번호가 배열이 아닙니다.")

    if not ids and not allow_empty:
        raise ValueError("선택된 근거가 없습니다.")

    mapping = {
        unit["id"]: unit["text"]
        for unit in units
    }

    evidence = []

    for item in ids:
        if type(item) is not int or item not in mapping:
            raise ValueError("유효하지 않은 근거 번호입니다.")

        text = mapping[item]

        if text not in evidence:
            evidence.append(text)

    return evidence
