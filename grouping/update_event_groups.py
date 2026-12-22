"""기존 사건 그룹을 보존하면서 신규 기사를 반영한다."""

import argparse
import sqlite3
import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core import database
from core.config import DB_PATH, GROUP_THRESHOLD
from core import analysis_state as refresh
from core.pipeline_result import reported, Progress

from search.embedding import embed_text
from search.news_by_date import search_news
from grouping.group_articles import (
    prepare_articles, is_same_event, plan_groups, unique_articles, checked_vector,
)


# 1. 기존 사건 그룹과 기사 조회

def load_existing(connection, target_date):
    rows = connection.execute("""
        SELECT
            g.id,
            m.article_url,
            m.language,
            CASE
                WHEN m.language = 'ar' THEN a.title
                ELSE e.title
            END,
            CASE
                WHEN m.language = 'ar' THEN a.description
                ELSE e.description
            END
        FROM news_event_groups AS g
        JOIN news_event_members AS m
            ON g.id = m.group_id
        LEFT JOIN articles AS a
            ON m.language = 'ar'
            AND m.article_url = a.url
        LEFT JOIN english_articles AS e
            ON m.language = 'en'
            AND m.article_url = e.url
        WHERE g.target_date = ?
    """, (target_date,)).fetchall()

    existing_urls = set()
    groups = {}

    for group_id, url, language, title, description in rows:
        existing_urls.add(url)

        if not title:
            raise sqlite3.IntegrityError("기존 그룹의 기사 원문 누락")
        groups.setdefault(group_id, []).append({
            "url": url,
            "language": language,
            "title": title,
            "description": description or "",
        })

    return existing_urls, groups


# 2. 신규 기사 반영 및 분석 세대 갱신

def membership(groups):
    return {(gid, a["language"], a["url"], a["title"], a["description"])
            for gid, items in groups.items() for a in items}


def update_groups(target_date, progress=None):
    progress = progress or Progress("update_event_groups")
    articles = search_news(target_date, target_date, progress=progress)

    with database.session(DB_PATH) as connection:

        existing_urls, existing_groups = load_existing(
            connection, target_date
        )

        previous = membership(existing_groups)
        new_articles = [
            article for article in unique_articles(articles)
            if article["url"] not in existing_urls
        ]

        print(f"신규 기사: {len(new_articles)}건", flush=True)

        members = progress.start("article", len(new_articles))
        if not new_articles:
            return

        progress.scope = "grouping"
        prepared = prepare_articles(new_articles)

        # 기존 기사 벡터를 한 번만 생성하고 진행 상황을 표시한다.
        total = sum(
            len(items)
            for items in existing_groups.values()
        )
        completed = 0

        print(f"[기존 기사 벡터 변환] 총 {total}건", flush=True)

        for group_id, items in existing_groups.items():
            for article in items:
                text = (
                    article["title"] + "\\n"
                    + article["description"]
                )
                article["vector"] = checked_vector(embed_text, text)

                completed += 1
                print(
                    f"[기존 기사 벡터] {completed}/{total}",
                    flush=True,
                )

        print("[기존 기사 벡터 변환 완료]", flush=True)

        # 모든 외부 판정을 먼저 완료하고 변경된 입력은 저장 직전에 거부한다.
        assignments = plan_groups(prepared, existing_groups, GROUP_THRESHOLD,
                                  is_same_event, progress)
        if assignments is None:
            return
        members.skipped = progress.result.business_results["deferred"]
        members.unprocessed -= members.skipped
        if not assignments:
            progress.count("groups_created", 0)
            progress.count("existing_assignments", 0)
            return
        progress.scope = "database"
        connection.execute("BEGIN IMMEDIATE")
        urls, latest = load_existing(connection, target_date)
        if urls != existing_urls or membership(latest) != previous:
            raise sqlite3.IntegrityError("판정 중 기존 사건 변경")
        database.check_group_articles(connection, new_articles)

        added_groups = 0
        updated_groups = 0

        tracking_ready = False
        for group, group_id in assignments:

            if group_id is None:
                cursor = connection.execute("""
                    INSERT INTO news_event_groups (
                        target_date, representative_title
                    )
                    VALUES (?, ?)
                """, (target_date, group[0]["title"]))

                database.require_one(cursor)
                group_id = cursor.lastrowid
                added_groups += 1

            else:
                if not tracking_ready:
                    refresh.migrate(connection)
                    tracking_ready = True
                refresh.track(connection, group_id)
                updated_groups += 1

            for article in group:
                inserted = connection.execute("""
                    INSERT OR IGNORE INTO news_event_members (
                        group_id, language, article_url
                    )
                    VALUES (?, ?, ?)
                """, (
                    group_id,
                    article["language"],
                    article["url"],
                ))

                if inserted.rowcount != 1:
                    raise sqlite3.IntegrityError("기사 연결이 저장되지 않았습니다.")

        progress.commit(connection)
        members.succeeded = members.total - members.skipped
        members.unprocessed = 0
        progress.count("groups_created", added_groups)
        progress.count("group_updates", updated_groups)
        progress.count("existing_assignments", sum(len(items) for items, gid in assignments
                                                    if gid is not None))
        progress.scope = "output"

        print(f"새로운 사건 그룹: {added_groups}개")
        print(f"기존 사건 그룹 갱신: {updated_groups}개")


@reported("update_event_groups")
def main(progress):
    parser = argparse.ArgumentParser()
    parser.add_argument("--date", required=True)
    args = parser.parse_args()

    update_groups(args.date, progress)


if __name__ == "__main__":
    raise SystemExit(main())
