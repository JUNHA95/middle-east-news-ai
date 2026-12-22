"""SQLite의 국가·분야 정보를 기존 Markdown에 반영한다."""

import hashlib
import json
import re
import sqlite3
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.config import DB_PATH, PROJECT_ROOT

OUTPUT_DIR = PROJECT_ROOT / "knowledge" / "articles"


def replace_metadata(text, key, value):
    pattern = rf"(?m)^{re.escape(key)}:.*$"
    replacement = f"{key}: {json.dumps(value, ensure_ascii=False)}"

    if not re.search(pattern, text):
        raise ValueError(f"메타데이터 없음: {key}")

    return re.sub(
        pattern,
        lambda match: replacement,
        text,
        count=1,
    )


def main():
    with database.session(DB_PATH, read_only=True) as connection:

        rows = connection.execute("""
            SELECT a.url, b.countries, b.category
            FROM articles AS a
            JOIN article_analysis AS b
                ON a.id = b.article_id
        """).fetchall()

        updated = 0
        unchanged = 0
        missing = 0

        for url, countries_json, category in rows:
            article_id = "aj-" + hashlib.sha256(
                url.encode("utf-8")
            ).hexdigest()[:16]

            path = OUTPUT_DIR / f"{article_id}.md"

            if not path.exists():
                missing += 1
                continue

            original = path.read_text(encoding="utf-8")
            text = original

            countries = json.loads(countries_json)

            # 1. YAML 메타데이터 수정
            text = replace_metadata(text, "countries", countries)
            text = replace_metadata(text, "topics", [category])

            # 2. 본문 분야·국가 수정
            text, category_count = re.subn(
                r"(?m)(^## 3\. 주요 분야\s*\n+).*?(?=\n## 4\.)",
                lambda match: match.group(1) + category + "\n",
                text,
                count=1,
                flags=re.DOTALL,
            )

            text, country_count = re.subn(
                r"(?m)(^## 4\. 관련 국가\s*\n+).*?(?=\n## 5\.)",
                lambda match: (
                    match.group(1)
                    + (", ".join(countries) or "확인되지 않음")
                    + "\n"
                ),
                text,
                count=1,
                flags=re.DOTALL,
            )

            if category_count != 1 or country_count != 1:
                raise ValueError(f"본문 형식 확인 필요: {path}")

            if text != original:
                path.write_text(text, encoding="utf-8")
                updated += 1
            else:
                unchanged += 1


    print("[Markdown 동기화 결과]")
    print("전체 분석:", len(rows))
    print("수정된 문서:", updated)
    print("변경 없는 문서:", unchanged)
    print("파일 없음:", missing)


if __name__ == "__main__":
    main()
