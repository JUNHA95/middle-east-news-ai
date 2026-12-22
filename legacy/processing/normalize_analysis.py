"""기존 기사 분석 결과의 국가명과 분야 이름을 표준화한다."""

import json
import sqlite3
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.execution_lock import standalone_writer
from core.config import DB_PATH


# 1. 국가명 표준화 사전
COUNTRY_MAP = {
    "فلسطين": "팔레스타인",
    "إسرائيل": "이스라엘",
    "تون스": "튀니지",
    "تونس": "튀니지",
    "리뷰": "리비아",
    "마리타니아": "모리타니",
}

# 2. 분야 이름 표준화 사전
CATEGORY_MAP = {
    "안보": "군사·안보",
    "문화": "문화·예술",
}


@standalone_writer
def main():
    with database.session(DB_PATH) as connection:

        rows = connection.execute("""
            SELECT article_id, countries, category
            FROM article_analysis
        """).fetchall()

        changed = 0

        # 3. 기존 분석 결과 확인 및 수정
        for article_id, countries_json, category in rows:
            countries = json.loads(countries_json)

            normalized_countries = []

            for country in countries:
                normalized = COUNTRY_MAP.get(country, country)

                if normalized not in normalized_countries:
                    normalized_countries.append(normalized)

            normalized_category = CATEGORY_MAP.get(category, category)

            if (
                normalized_countries != countries
                or normalized_category != category
            ):
                with database.atomic(connection):
                    database.require_one(connection.execute("""
                        UPDATE article_analysis
                        SET countries = ?, category = ?
                        WHERE article_id = ? AND countries = ? AND category = ?
                    """, (
                        json.dumps(normalized_countries, ensure_ascii=False),
                        normalized_category,
                        article_id, countries_json, category,
                    )))

                changed += 1



    print("[표준화 결과]")
    print("전체 분석:", len(rows))
    print("수정된 기사:", changed)


if __name__ == "__main__":
    raise SystemExit(main())
