"""업무별 Skill 검색 및 로딩."""

import re
from functools import lru_cache

from core.config import PROJECT_ROOT


SKILLS_DIR = PROJECT_ROOT / "skills"


def parse_skill(path):
    """Skill의 이름, 설명, 업무 지침을 분리한다."""

    text = path.read_text(encoding="utf-8")

    parts = text.split("---", 2)

    if len(parts) != 3 or parts[0].strip():
        raise ValueError(f"Invalid Skill metadata: {path.name}")

    metadata = {}

    for line in parts[1].strip().splitlines():

        key, separator, value = line.partition(":")

        key = key.strip()
        value = value.strip()

        if not separator or not value or key in metadata:
            raise ValueError("Invalid Skill metadata")

        metadata[key] = value

    name = metadata.get("name", "")
    description = metadata.get("description", "")
    instructions = parts[2].strip()

    if not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", name):
        raise ValueError("Invalid Skill name")

    if not description or not instructions:
        raise ValueError("Incomplete Skill")

    if name != path.parent.name:
        raise ValueError("Skill name and folder mismatch")

    return {
        "name": name,
        "description": description,
        "instructions": instructions,
    }


def discover_skills():
    paths = tuple(
        path for path in sorted(SKILLS_DIR.glob("*/SKILL.md"))
        if path.parent.name != "article_processor"
    )
    signature = tuple(
        (str(path), path.stat().st_mtime_ns, path.stat().st_size)
        for path in paths
    )
    return _discover_cached(signature)


@lru_cache(maxsize=1)
def _discover_cached(signature):
    """사용 가능한 업무별 Skill을 검색한다."""

    skills = {}

    for path in sorted(SKILLS_DIR.glob("*/SKILL.md")):

        # 기존 프로토타입은 실행 대상에서 제외한다.
        if path.parent.name == "article_processor":
            continue

        skill = parse_skill(path)

        if skill["name"] in skills:
            raise ValueError("Duplicate Skill name")

        skills[skill["name"]] = skill

    return skills


def load_skill(name):
    """선택된 Skill과 공통 규칙을 결합한다."""

    skills = discover_skills()

    if name not in skills:
        raise ValueError("Unknown Skill")

    common = (
        SKILLS_DIR / "common" / "rules.md"
    ).read_text(encoding="utf-8").strip()

    if not common:
        raise ValueError("Empty common rules")

    return common + "\n\n" + skills[name]["instructions"]
