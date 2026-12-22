"""알자지라 영어 RSS를 수집하고 SQLite에 저장한다."""

import html
import sqlite3
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.execution_lock import writer
from core.config import DB_PATH
from core.pipeline_result import (
    RunStatus,
    WorkCounts,
    create_result,
    publish_result,
)

RSS_URL = "https://www.aljazeera.com/xml/rss/all.xml"


# 1. 영어 기사 저장 테이블 준비
def prepare_db(connection):
    connection.execute("""
        CREATE TABLE IF NOT EXISTS english_articles (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            description TEXT,
            url TEXT NOT NULL UNIQUE,
            published_at TEXT,
            collected_at TEXT NOT NULL
        )
    """)


# 2. RSS에서 기사 가져오기
def fetch_articles(metrics=None):
    request = urllib.request.Request(
        RSS_URL,
        headers={"User-Agent": "Mozilla/5.0"}
    )

    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read()

    root = ET.fromstring(data)
    articles = []

    if root.tag != "rss" or root.find("channel") is None:
        raise ValueError("RSS channel이 없습니다.")
    items = root.findall("./channel/item")
    if len(items) != len(root.findall(".//item")):
        raise ValueError("잘못된 RSS item 위치")

    if metrics is not None:
        metrics["received"] = len(items)
        metrics["invalid"] = 0

    for item in items:
        title = html.unescape(item.findtext("title", default="")).strip()
        description = html.unescape(
            item.findtext("description", default="")
        ).strip()
        url = item.findtext("link", default="").strip()
        published_at = item.findtext("pubDate", default="").strip()

        if not title or not url:
            if metrics is not None:
                metrics["invalid"] += 1
            continue

        articles.append({
            "title": title,
            "description": description,
            "url": url,
            "published_at": published_at,
        })

    return articles


# 3. SQLite에 저장하고 중복 기사 제외
def save_articles(connection, articles):
    saved = 0

    for article in articles:
        cursor = connection.execute("""
            INSERT OR IGNORE INTO english_articles
            (title, description, url, published_at, collected_at)
            VALUES (?, ?, ?, ?, ?)
        """, (
            article["title"],
            article["description"],
            article["url"],
            article["published_at"],
            datetime.now(timezone.utc).isoformat(),
        ))

        saved += cursor.rowcount

    return saved


# 4. 수집 결과 확인
def main():
    result = create_result("collect_english")
    with writer(DB_PATH, result) as acquired:
        if acquired:
            _collect(result)
    return publish_result(result)


def _collect(result):
    metrics = {}
    connection = None
    stage = "database_preflight"
    result.committed = False

    try:
        database.require_file(DB_PATH)
        stage = "rss_fetch_parse"
        articles = fetch_articles(metrics)

        result.business_results.update(metrics)
        result.business_results["valid"] = len(articles)

        result.counts["article"] = WorkCounts(
            total=len(articles),
            succeeded=0,
            failed=0,
            unprocessed=len(articles),
            skipped=0,
        )

        if not articles:
            if metrics["received"] == 0:
                # 최초 빈 피드에서도 후속 분류기가 조회할 빈 테이블을 준비한다.
                stage = "database"
                connection = database.open_db(DB_PATH)
                prepare_db(connection)
                result.status = RunStatus.NO_WORK
            else:
                result.status = RunStatus.FAILED
                result.errors.append({
                    "type": "InvalidFeed",
                    "scope": "rss_input",
                    "message": "유효한 기사가 없습니다.",
                })
        else:
            stage = "database"
            result.committed = None

            connection = database.open_db(DB_PATH)
            prepare_db(connection)
            connection.execute("BEGIN IMMEDIATE")
            saved = save_articles(connection, articles)
            connection.commit()
            skipped = len(articles) - saved

            result.committed = True

            result.counts["article"] = WorkCounts(
                total=len(articles),
                succeeded=saved,
                failed=0,
                unprocessed=0,
                skipped=skipped,
            )

            result.business_results["inserted"] = saved
            result.business_results["insert_ignored"] = skipped

            stage = "database_statistics"

            total = connection.execute(
                "SELECT COUNT(*) FROM english_articles"
            ).fetchone()[0]

            result.business_results["database_total"] = total
            if metrics["invalid"]:
                result.status = RunStatus.PARTIAL
                result.errors.append({"scope": "rss_input", "type": "InvalidItem",
                                      "message": "필수 필드 누락"})
            else:
                result.status = RunStatus.SUCCESS

            stage = "output"

            print(f"SQLite 전체: {total}건")

        stage = "output"

        print(f"RSS 전체: {metrics['received']}건")
        print(f"유효 기사: {len(articles)}건")
        print(f"무효 기사: {metrics['invalid']}건")

    except Exception as error:
        result.business_results.update(metrics)

        result.errors.append({
            "type": type(error).__name__,
            "scope": stage,
            "message": str(error),
        })

        if stage == "database" and connection is not None:
            try:
                database.rollback(connection, error)
            except sqlite3.Error as rollback_error:
                result.errors.append({
                    "type": type(rollback_error).__name__,
                    "scope": "database_rollback",
                    "message": str(rollback_error),
                })

        if stage == "database":
            result.counts["article"] = WorkCounts(total=len(articles))
            result.status = RunStatus.FAILED
        elif result.committed is True:
            result.status = RunStatus.PARTIAL
        else:
            result.status = RunStatus.FAILED

    finally:
        if connection is not None:
            try:
                connection.close()
            except sqlite3.Error as error:
                result.errors.append({
                    "type": type(error).__name__,
                    "scope": "database_close",
                    "message": str(error),
                })
                result.status = RunStatus.FAILED


if __name__ == "__main__":
    raise SystemExit(main())
