"""이전 영어 기사 분석에서 검증을 통과한 결과를 기사별 Markdown 문서로 내보낸다."""
import hashlib
import json
import sqlite3
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.config import DB_PATH, PROJECT_ROOT

# 1. 기본 설정
OUTPUT_DIR = PROJECT_ROOT / "knowledge" / "articles"


# 2. Markdown에 사용할 문자열 처리
def yaml_string(value):
    return json.dumps(value or "", ensure_ascii=False)


# 3. 검증을 통과한 영어 기사 조회
def load_articles(connection):
    return connection.execute("""
        SELECT
            a.id,
            a.title,
            a.description,
            a.url,
            a.published_at,
            a.collected_at,
            s.summary_ko
        FROM english_articles AS a
        JOIN english_relevance AS r
            ON a.id = r.article_id
        JOIN english_analysis AS s
            ON a.id = s.article_id
        JOIN english_validation AS v
            ON a.id = v.article_id
        WHERE r.is_related = 1
          AND v.is_valid = 1
        ORDER BY a.id
    """).fetchall()


# 4. 기사 하나를 Markdown으로 변환
def build_markdown(article):
    return f"""---
id: {article['id']}
type: news_article
title: {yaml_string(article['title'])}
source: Al Jazeera English
url: {yaml_string(article['url'])}
published_at: {yaml_string(article['published_at'])}
collected_at: {yaml_string(article['collected_at'])}
language: en
region: MENA
classification: related
validation: passed
---

# {article['title']}

## 한국어 요약

{article['summary_ko']}

## 영어 원문 제목

{article['title']}

## 영어 RSS 설명

{article['description'] or ''}

## 출처

{article['url']}
"""


# 5. Markdown 파일 저장
def main():
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    with database.session(DB_PATH, read_only=True) as connection:
        connection.row_factory = sqlite3.Row

        articles = load_articles(connection)

        created = 0
        skipped = 0

        for article in articles:
            # URL을 기준으로 고유한 파일명 생성
            url_hash = hashlib.sha256(
                article["url"].encode("utf-8")
            ).hexdigest()[:16]

            filename = f"aje-{url_hash}.md"
            path = OUTPUT_DIR / filename

            # 기존 파일이 있다면 덮어쓰지 않음
            if path.exists():
                skipped += 1
                continue

            path.write_text(
                build_markdown(article),
                encoding="utf-8",
            )
            created += 1

            print(f"[생성] {path}")

        print("\n[Markdown 생성 결과]")
        print(f"대상 기사: {len(articles)}건")
        print(f"새로 생성: {created}건")
        print(f"기존 파일 유지: {skipped}건")



if __name__ == "__main__":
    main()
