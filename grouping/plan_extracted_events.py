"""새 사건마다 비교할 그룹을 고르고 판단 결과를 저장 단계에 넘긴다. 여기서는 DB를 변경하지 않는다."""

import json

from grouping.common import candidates


def load_events(connection):
    """저장된 사건을 기사 URL과 구별되는 사건 ID로 읽는다."""
    rows = connection.execute("""
        SELECT
            id, language, article_url,
            event_title, related_facts_json, evidence_json
        FROM extracted_news_events AS e
        WHERE NOT EXISTS (
            SELECT 1
            FROM event_extraction_reviews AS r
            WHERE r.language = e.language
              AND r.article_url = e.article_url
              AND r.source_hash = e.source_hash
              AND r.review_status = 'review_required'
        )
        ORDER BY id
    """).fetchall()

    events = []

    for row in rows:
        event_id, language, url, title, facts_json, evidence_json = row
        facts = json.loads(facts_json or "[]")
        evidence = json.loads(evidence_json or "[]")

        if not evidence:
            continue

        events.append({
            "event_id": event_id,
            "language": language,
            "url": url,
            "title": title,
            "description": " ".join(facts + evidence),
        })

    return events


def plan_event_assignments(
    events, existing, threshold, judge, embed,
    conn=None, policy_version=None, deferred_updates=None, perf=None,
    batch_embed=None, batch_judge=None,
):
    """사건 ID별로 그룹 배정을 계획하며 DB에는 저장하지 않는다."""
    if conn is not None and not policy_version:
        raise ValueError("policy_version is required")

    prepared = []

    if batch_embed is not None:
        texts = [
            event["title"] + "\\n" + event["description"]
            for event in events
        ]

        if perf:
            perf.note(
                f"임베딩 일괄 생성: {len(texts)}건",
                console=True,
            )

        vectors = batch_embed(texts)

        if len(vectors) != len(events):
            raise ValueError("임베딩 개수 불일치")

        prepared = [
            {**event, "vector": vector}
            for event, vector in zip(events, vectors)
        ]
    else:
        for event in events:
            vector = embed(
                event["title"] + "\\n" + event["description"]
            )
            prepared.append({**event, "vector": vector})

    groups = [(gid, list(items)) for gid, items in sorted(existing.items())]
    assignments = []
    deferred = []

    for number, event in enumerate(prepared, 1):
        options = candidates(
            event, groups, threshold,
            top_k=GROUP_CANDIDATE_TOP_K,
        )

        if perf:
            perf.note(
                f"사건 배정: {number}/{len(prepared)} | "
                f"후보 그룹: {len(options)}개 | "
                f"최대 비교 대상: "
                f"{sum(len(items) for _, items in options)}건",
                console=True,
            )
        matches = []
        uncertain = False

        if batch_judge is not None:
            candidates_to_judge = [
                item
                for _, items in options
                for item in items
            ]

            answers = batch_judge(
                event, candidates_to_judge
            )

            if len(answers) != len(candidates_to_judge):
                raise ValueError("판단 결과 개수 불일치")

            decisions = {
                item["event_id"]: answer
                for item, answer in zip(
                    candidates_to_judge, answers
                )
            }

            for index, items in options:
                group_answers = [
                    decisions[item["event_id"]]
                    for item in items
                ]

                if False in group_answers:
                    continue

                if None in group_answers:
                    uncertain = True
                    continue

                matches.append(index)

        else:
            for index, items in options:
                unknown = False

                for item in items:
                    answer = judge(event, item)

                    if answer is False:
                        break

                    if answer is None:
                        unknown = True
                else:
                    if unknown:
                        uncertain = True
                    else:
                        matches.append(index)

        # 동일 사건으로 확정된 그룹이 하나뿐이고
        # 다른 후보에 불확실성이 없을 때만 기존 그룹에 배정한다.
        if len(matches) == 1 and not uncertain:
            index = matches[0]
        else:
            # 불확실하거나 복수 그룹과 일치하는 사건도
            # 누락하지 않고 독립 그룹으로 생성한다.
            index = len(groups)
            groups.append((None, []))

            if perf and (uncertain or len(matches) > 1):
                perf.note(
                    f"독립 그룹 생성: event={event['event_id']} "
                    f"matches={len(matches)} uncertain={uncertain}"
                )

        groups[index][1].append(event)
        assignments.append({
            "event_id": event["event_id"],
            "group_id": groups[index][0],
            "new_group": groups[index][0] is None,
            "group_index": index,
        })

    return assignments, deferred

from core.config import GROUP_CANDIDATE_TOP_K
