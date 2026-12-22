"""알자지라 RSS 기사를 Skill + Ollama로 분석하고 저장한다."""

import hashlib
import json
import sqlite3
import urllib.request
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core import database
from core.execution_lock import standalone_writer
from core.config import DB_PATH, PROJECT_ROOT

# 1. 기본 설정
SKILL_PATH = PROJECT_ROOT / "skills" / "article_processor" / "SKILL.md"
OUTPUT_DIR = PROJECT_ROOT / "knowledge" / "articles"

OLLAMA_URL = "http://localhost:11434/api/chat"
MODEL = "qwen3:14b"

CATEGORIES = {
    "정치", "외교", "군사·안보", "경제",
    "에너지", "사회", "보건·의료", "환경·기후",
    "과학·기술", "문화·예술", "스포츠", "기타",
}


# 2. SQLite 분석 결과 테이블 준비
def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS article_analysis (
            article_id INTEGER PRIMARY KEY,
            countries TEXT NOT NULL,
            category TEXT NOT NULL,
            summary_ko TEXT NOT NULL,
            FOREIGN KEY (article_id) REFERENCES articles(id)
        )
    """)


# 3. 분석하지 않은 기사 조회
def load_pending_articles(connection):
    return connection.execute("""
        SELECT a.id, a.title, a.description,
               a.url, a.published_at, a.collected_at
        FROM articles AS a
        LEFT JOIN article_analysis AS b
            ON a.id = b.article_id
        WHERE b.article_id IS NULL
        ORDER BY a.id
    """).fetchall()


# 4. Skill + Ollama 분석
def analyze_article(skill, title, description):
    payload = {
        "model": MODEL,
        "stream": False,
        "think": False,
        "format": "json",
        "messages": [
            {"role": "system", "content": skill},
            {
                "role": "user",
                "content": (
                    f"기사 제목:\n{title}\n\n"
                    f"RSS 설명:\n{description}\n\n"
                    "지정된 JSON 형식으로 분석하세요."
                ),
            },
        ],
    }

    request = urllib.request.Request(
        OLLAMA_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    with urllib.request.urlopen(request, timeout=120) as response:
        result = json.load(response)

    return json.loads(result["message"]["content"])


# 5. 분석 결과 검증
def validate_result(result):
    countries = result.get("countries")
    category = result.get("category")
    summary = result.get("summary_ko")

    if not isinstance(countries, list):
        raise ValueError("countries는 리스트여야 합니다.")

    if not all(isinstance(country, str) for country in countries):
        raise ValueError("국가 이름은 문자열이어야 합니다.")

    if category not in CATEGORIES:
        raise ValueError(f"잘못된 분야: {category}")

    if not isinstance(summary, str) or not summary.strip():
        raise ValueError("한국어 요약이 비어 있습니다.")

    return {
        "countries": countries,
        "category": category,
        "summary_ko": summary.strip(),
    }


# 6. Markdown 문서 생성
def save_markdown(article, analysis):
    article_id = "aj-" + hashlib.sha256(
        article["url"].encode("utf-8")
    ).hexdigest()[:16]

    output_path = OUTPUT_DIR / f"{article_id}.md"

    # 기존 Markdown 문서가 있다면 수정 내용을 보호한다.
    if output_path.exists():
        return False

    metadata = [
        "---",
        f"id: {json.dumps(article_id, ensure_ascii=False)}",
        "type: article",
        f"title: {json.dumps(article['title'], ensure_ascii=False)}",
        'source: "Al Jazeera Arabic"',
        f"url: {json.dumps(article['url'], ensure_ascii=False)}",
        f"published_at: {json.dumps(article['published_at'], ensure_ascii=False)}",
        f"collected_at: {json.dumps(article['collected_at'], ensure_ascii=False)}",
        'language: "ar"',
        f"countries: {json.dumps(analysis['countries'], ensure_ascii=False)}",
        f"topics: {json.dumps([analysis['category']], ensure_ascii=False)}",
        "persons: []",
        "organizations: []",
        'classification: "related"',
        "issues: []",
        "---",
        "",
    ]

    body = [
        f"# {article['title']}",
        "",
        "## 1. 아랍어 원문",
        "",
        "### 제목",
        article["title"],
        "",
        "### RSS 설명",
        article["description"] or "설명 없음",
        "",
        "※ 기사 전문이 아닌 RSS에서 제공한 정보입니다.",
        "",
        "## 2. 한국어 요약",
        "",
        analysis["summary_ko"],
        "",
        "## 3. 주요 분야",
        "",
        analysis["category"],
        "",
        "## 4. 관련 국가",
        "",
        ", ".join(analysis["countries"]) or "확인되지 않음",
        "",
        "## 5. 관련 현안",
        "",
        "아직 연결된 현안이 없습니다.",
        "",
        "## 6. 출처",
        "",
        article["url"],
        "",
    ]

    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

    output_path.write_text(
        "\n".join(metadata + body),
        encoding="utf-8",
    )

    return True


# 7. 전체 실행
@standalone_writer
def main():
    skill = SKILL_PATH.read_text(encoding="utf-8")

    with database.session(DB_PATH) as connection:
        connection.row_factory = sqlite3.Row

        prepare_db(connection)
        articles = load_pending_articles(connection)

        print(f"분석 대상: {len(articles)}건", flush=True)

        success = 0
        failed = 0

        for index, article in enumerate(articles, start=1):
            print(f"\n[{index}/{len(articles)}]")
            print("제목:", article["title"], flush=True)

            try:
                result = analyze_article(
                    skill,
                    article["title"],
                    article["description"],
                )

                analysis = validate_result(result)

            except Exception as error:
                failed += 1
                print("처리 실패:", error)
                continue

            with database.atomic(connection):
                database.check_article(connection, "ar", article["id"], article["title"], article["description"])
                database.require_one(connection.execute("""
                    INSERT INTO article_analysis (
                        article_id, countries, category, summary_ko
                    )
                    VALUES (?, ?, ?, ?)
                """, (
                    article["id"],
                    json.dumps(analysis["countries"], ensure_ascii=False),
                    analysis["category"],
                    analysis["summary_ko"],
                )))

            try:
                created = save_markdown(article, analysis)
            except Exception as error:
                failed += 1
                print("DB 저장 후 Markdown 생성 실패:", error)
                continue

            success += 1

            print("분야:", analysis["category"])
            print("국가:", analysis["countries"])
            print("요약:", analysis["summary_ko"])
            print("Markdown 생성:", "완료" if created else "기존 파일 유지")


    print("\n[최종 결과]")
    print("성공:", success)
    print("실패:", failed)


if __name__ == "__main__":
    raise SystemExit(main())
