"""중동 뉴스 수집부터 브리핑 생성까지 순서대로 실행한다."""

import argparse
import sqlite3
import subprocess
import sys
from datetime import datetime, timedelta, timezone

import os
import tempfile
from pathlib import Path
from uuid import uuid4

from core import database
from core.execution_log import ExecutionLog
from core.config import LOG_DIR
from core.execution_lock import writer, child_options
from search.pending_dates import discover_dates
from core.config import (DB_PATH, PROJECT_ROOT, MIN_IMPORTANCE,
                    STEP_TIMEOUTS)
from core.pipeline_result import (RunStatus, StepResult, WorkCounts, read_result,
                             publish_result, create_result)


KST = timezone(timedelta(hours=9))


# 1. 실행할 날짜 결정

def get_target_date(value):
    if value:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()

    return datetime.now(KST).date().isoformat()


# 2. 기존 사건 그룹 존재 여부 확인

def has_groups(target_date):
    with database.session(DB_PATH, read_only=True) as connection:
        exists = connection.execute("""
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
              AND name = 'news_event_groups'
        """).fetchone()

        if not exists:
            return False

        count = connection.execute("""
            SELECT COUNT(*)
            FROM news_event_groups
            WHERE target_date = ?
        """, (target_date,)).fetchone()[0]

        return count > 0


# 3. 실행 계획과 단계별 결과 계약
def plan(target_date, minimum):
    day = ["--date", target_date]
    filtered = [*day, "--min-importance", str(minimum)]
    yield "collect_arabic", ["-m", "collectors.rss_collect"], {"article"}
    yield "collect_english", ["-m", "collectors.english_rss_collect"], {"article"}
    for language in ("arabic", "english"):
        step = f"classify_{language}"
        yield step, ["-m", f"processing.{step}"], {"article"}
    yield "group_articles", ["-m", "grouping.group_articles", *day], {"article", "pair"}
    yield "update_event_groups", ["-m", "grouping.update_event_groups", *day], {"article"}
    for step in ("rank_events", "summarize_events", "validate_events", "retry_events"):
        options = filtered if step in ("rank_events", "summarize_events") else day
        yield step, ["-m", f"processing.{step}", *options], {"event"}
    yield "news_briefing", ["-m", "search.news_briefing", *filtered], {"briefing"}
    yield "index_events", ["-m", "search.index_events"], {"vector"}


def automatic_plan(target_date, minimum, summary):
    """수집·분류 완료 후 처리 대상 날짜를 선정한다."""
    initial = list(plan(target_date, minimum))

    # 수집 및 관련성 판별은 한 번만 실행
    yield from initial[:4]

    # 선행 단계에서 심각한 오류가 발생하면 날짜 조회도 중단
    if summary.business_results.get("blocked_by"):
        yield from initial[4:]
        return

    selection = discover_dates(target_date, minimum)
    summary.business_results["date_selection"] = selection

    print("처리 대상 날짜:", ", ".join(selection["dates"]), flush=True)

    invalid = selection["invalid_publication_dates"]
    if invalid:
        print(f"발행일 확인 불가 기사: {invalid}건", flush=True)

    # 선정된 날짜별 그룹화·분석·브리핑
    for day in selection["dates"]:
        daily = list(plan(day, minimum))
        yield from daily[4:-1]

    # 벡터 저장은 마지막에 한 번만 실행
    yield initial[-1]


def run_step(step, command, units, run_id, folder):
    path = Path(folder) / f"{uuid4().hex}.json"
    env = dict(os.environ, PIPELINE_RUN_ID=run_id, PIPELINE_RESULT_PATH=str(path))
    with child_options(env, step, run_id) as options:
        child = subprocess.run(
            [sys.executable, *command], cwd=PROJECT_ROOT, env=env,
            timeout=STEP_TIMEOUTS.get(step), check=False, **options,
        )
    result = read_result(path, run_id, step, child.returncode)
    if result.status == RunStatus.BLOCKED or (
        result.status == RunStatus.SKIPPED and step != "group_articles"
    ):
        raise ValueError("하위 단계가 반환할 수 없는 상태")
    if result.status == RunStatus.SKIPPED and not has_groups(command[command.index("--date") + 1]):
        raise ValueError("기존 사건이 없는 그룹화 생략")
    if result.status in (RunStatus.SUCCESS, RunStatus.NO_WORK):
        if result.committed is None:
            raise ValueError("커밋 상태 미확인")
        if set(result.counts) != units:
            raise ValueError("필수 처리 단위 불일치")
        if step == "retry_events" and result.business_results.get("corrected") and not result.committed:
            raise ValueError("수정 결과 커밋 미확인")
        if result.status == RunStatus.SUCCESS:
            if step not in ("news_briefing", "retry_events"):
                articles = result.counts.get("article")
                deferred_only = (
                    step == "update_event_groups" and articles and articles.total
                    and articles.total == articles.skipped == result.business_results.get("deferred")
                    and result.business_results.get("existing_assignments") == 0
                    and result.business_results.get("groups_created") == 0
                    and result.committed is False
                )
                if result.committed is not True and not deferred_only:
                    raise ValueError("저장 완료를 확인할 수 없음")
    return result


def must_stop(result):
    if not result.exit_code:
        return False
    # 안전하게 분리할 수 있는 오류만 허용한다. 미확인 오류는 중단한다.
    if not result.errors or result.committed is None:
        return True
    scopes = {error.get("scope") for error in result.errors}
    if result.step.startswith("collect_"):
        return not scopes <= {"rss_fetch_parse", "rss_input", "output", "database_statistics"}
    if result.step in ("group_articles", "update_event_groups"):
        return True
    if result.step == "news_briefing":
        return scopes != {"output"}
    if result.step == "index_events":
        return not scopes <= {"output", "embedding"}
    return not scopes <= {"model", "output"}


def record_log_error(summary, error):
    summary.status = RunStatus.FAILED
    summary.errors.append({
        "scope": "execution_log",
        "type": type(error).__name__,
        "message": str(error),
    })


def execute_plan(target_date, minimum, automatic=False):
    summary = create_result("pipeline")

    # 실행 로그를 생성하지 못하면 업무 처리를 시작하지 않는다.
    try:
        log = ExecutionLog(
            summary.run_id, target_date, minimum,
            automatic, log_dir=LOG_DIR
        )
    except Exception as error:
        record_log_error(summary, error)
        return summary

    with writer(DB_PATH, summary, parent=True) as acquired:
        if acquired:
            try:
                _execute_plan(
                    summary, target_date, minimum,
                    automatic, log
                )
            except LogWriteError as error:
                record_log_error(summary, error.__cause__ or error)
            except Exception as error:
                summary.status = RunStatus.FAILED
                summary.errors.append({
                    "scope": "execution",
                    "type": type(error).__name__,
                    "message": str(error),
                })

    # 잠금 해제 결과까지 반영한 최종 실행 상태를 저장한다.
    try:
        log.finish(summary)
    except Exception as error:
        record_log_error(summary, error)

    return summary


class LogWriteError(RuntimeError):
    pass


def log_call(function, *args):
    try:
        return function(*args)
    except Exception as error:
        raise LogWriteError(str(error)) from error


def _execute_plan(summary, target_date, minimum, automatic=False, log=None):
    try:
        database.require_file(DB_PATH)
    except (OSError, sqlite3.Error) as error:
        summary.status = RunStatus.FAILED
        summary.committed = False
        summary.errors.append({"scope": "database", "type": type(error).__name__,
                               "message": str(error)})
        return
    steps = summary.business_results["steps"] = {}
    summary.business_results["date"] = target_date
    blocked_by = None
    with tempfile.TemporaryDirectory() as folder:
        execution_plan = (
            automatic_plan(target_date, minimum, summary)
            if automatic else plan(target_date, minimum)
        )

        for step, command, units in execution_plan:
            step_date = (
                command[command.index("--date") + 1]
                if "--date" in command else None
            )

            step_key = (
                f"{step}:{step_date}"
                if automatic and step_date is not None
                and step_date != target_date else step
            )
            started_counter = (
                log_call(log.start_step, step_key)
                if log is not None else None
            )

            try:
                if blocked_by:
                    result = StepResult(summary.run_id, step, RunStatus.BLOCKED,
                                        business_results={"blocked_by": blocked_by})
                elif step == "group_articles" and has_groups(step_date):
                    result = StepResult(summary.run_id, step, RunStatus.SKIPPED)
                else:
                    if step == "news_briefing" and summary.errors:
                        print("[주의] 앞 단계 오류로 일부 사건이 누락될 수 있습니다.")
                    result = run_step(step, command, units, summary.run_id, folder)
                    if must_stop(result):
                        blocked_by = step_key
                        summary.business_results["blocked_by"] = blocked_by
            except Exception as error:
                blocked_by = step_key
                summary.business_results["blocked_by"] = blocked_by
                result = StepResult(summary.run_id, step, RunStatus.FAILED, errors=[{
                    "scope": "execution", "type": type(error).__name__,
                    "message": str(error),
                }])
            steps[step_key] = result.to_dict()
            print(f"[{step_key}] {result.status.value}", flush=True)
            for error in result.errors:
                summary.errors.append({**error, "step": step_key})
                print(f"[{step_key}] {error.get('scope')}: {error.get('message')}", file=sys.stderr)
            if result.exit_code and not result.errors and result.status != RunStatus.BLOCKED:
                summary.errors.append({"step": step_key, "scope": "unknown"})
            if log is not None:
                log_call(
                    log.finish_step, step_key,
                    result, started_counter
                )

            if result.business_results:
                print(f"[{step_key}] {result.business_results}", flush=True)

    totals = WorkCounts(len(steps), 0, 0, 0, 0)
    summary.counts["step"] = totals
    useful = False
    for data in steps.values():
        status = RunStatus(data["status"])
        if status == RunStatus.BLOCKED:
            totals.unprocessed += 1
        elif status in (RunStatus.SKIPPED, RunStatus.NO_WORK):
            totals.skipped += 1
        elif data["exit_code"]:
            totals.failed += 1
        else:
            totals.succeeded += 1
        useful |= any(
            (counts["succeeded"] or 0) > 0
            for unit, counts in data["counts"].items() if unit not in ("pair", "query")
        )
    if blocked_by or (totals.failed and not useful):
        summary.status = RunStatus.FAILED
    elif totals.failed:
        summary.status = RunStatus.PARTIAL
        if not totals.succeeded:
            # 부분 완료 단계만 있는 경우에도 실제 완료 단위를 별도로 보존한다.
            for name, data in steps.items():
                for unit, counts in data["counts"].items():
                    summary.counts[f"{name}.{unit}"] = WorkCounts(**counts)
    elif totals.skipped == totals.total:
        summary.status = RunStatus.NO_WORK
        summary.counts["step"] = WorkCounts(0, 0, 0, 0, 0)
    else:
        summary.status = RunStatus.SUCCESS


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--date")
    parser.add_argument("--min-importance", type=int, default=MIN_IMPORTANCE)
    args = parser.parse_args()
    if not 1 <= args.min_importance <= 5:
        parser.error("--min-importance는 1~5 사이여야 합니다.")
    try:
        target_date = get_target_date(args.date)
    except ValueError as error:
        parser.error(str(error))
    print(f"처리 날짜: {target_date}", flush=True)
    return publish_result(execute_plan(
        target_date,
        args.min_importance,
        automatic=args.date is None,
    ))


if __name__ == "__main__":
    raise SystemExit(main())
