"""한국 시간 기준으로 중동 관련 뉴스를 날짜·기간별 조회한다."""

import argparse
import json
import sqlite3
from datetime import date, datetime, timezone, timedelta
from email.utils import parsedate_to_datetime
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH


# 1. 설정

KST = timezone(timedelta(hours=9))

MIDDLE_EAST_COUNTRIES = {
    "이란", "이라크", "이스라엘", "팔레스타인", "레바논",
    "시리아", "요르단", "사우디아라비아", "예멘",
    "아랍에미리트", "카타르", "쿠웨이트", "바레인",
    "오만", "튀르키예", "터키", "이집트",
}


# 2. 날짜 형식 검증

def validate_date(value):
    try:
        return date.fromisoformat(value).isoformat()
    except ValueError:
        raise argparse.ArgumentTypeError(
            "날짜는 YYYY-MM-DD 형식으로 입력해야 합니다."
        )


# 3. 발행일을 한국 시간으로 변환

def to_kst(value):
    published = parsedate_to_datetime(value)

    if published.tzinfo is None:
        published = published.replace(tzinfo=timezone.utc)

    return published.astimezone(KST)


# 4. 아랍어 기사 중동 관련성 판단

def is_middle_east_article(countries_json):
    try:
        countries = json.loads(countries_json or "[]")
    except (json.JSONDecodeError, TypeError):
        return False

    if not isinstance(countries, list):
        return False

    return any(
        country in MIDDLE_EAST_COUNTRIES
        for country in countries
    )


# 5. 기사 조회

def search_news(start_date, end_date, *, progress=None):
    if start_date > end_date:
        raise ValueError("시작 날짜가 종료 날짜보다 늦을 수 없습니다.")

    query = """
        SELECT
            'ar' AS language,
            a.title,
            a.description,
            a.published_at,
            a.url,
            NULL AS countries
        FROM articles AS a
        INNER JOIN arabic_relevance AS r
            ON a.id = r.article_id
        WHERE r.is_related = 1

        UNION ALL

        SELECT
            'en' AS language,
            a.title,
            a.description,
            a.published_at,
            a.url,
            NULL AS countries
        FROM english_articles AS a
        INNER JOIN english_relevance AS r
            ON a.id = r.article_id
        WHERE r.is_related = 1
    """

    with database.session(DB_PATH, read_only=True) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(query).fetchall()

    results = []

    for row in rows:
        article = dict(row)

        try:
            published = to_kst(article["published_at"])
        except (TypeError, ValueError, IndexError):
            if progress is not None:
                progress.count("invalid_publication_date")
            continue

        published_date = published.date().isoformat()

        if start_date <= published_date <= end_date:
            article["published_date"] = published_date
            article["published_at_kst"] = published.isoformat()
            results.append(article)

    results.sort(
        key=lambda article: article["published_at_kst"],
        reverse=True,
    )

    return results


# 6. 결과 출력

def print_results(articles):
    print(f"\n중동 관련 뉴스: {len(articles)}건\n")

    for index, article in enumerate(articles, start=1):
        print(f"[{index}] {article['title']}")
        print(f"    언어: {article['language']}")
        print(f"    한국 발행일: {article['published_at_kst']}")
        print(f"    URL: {article['url']}\n")


# 7. 실행

def main():
    parser = argparse.ArgumentParser(
        description="한국 시간 기준 중동 뉴스 날짜·기간별 조회"
    )

    parser.add_argument("--date", type=validate_date)
    parser.add_argument("--start", type=validate_date)
    parser.add_argument("--end", type=validate_date)

    args = parser.parse_args()

    if args.date:
        if args.start or args.end:
            parser.error("--date와 --start/--end는 함께 사용할 수 없습니다.")

        start_date = end_date = args.date

    elif args.start and args.end:
        start_date = args.start
        end_date = args.end

    else:
        parser.error("--date 또는 --start와 --end를 입력해야 합니다.")

    try:
        articles = search_news(start_date, end_date)
    except ValueError as error:
        parser.error(str(error))

    print_results(articles)


if __name__ == "__main__":
    main()
