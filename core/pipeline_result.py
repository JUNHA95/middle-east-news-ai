"""파이프라인 단계별 실행 결과를 공통 형식으로 관리한다."""

import json
import os
import tempfile

from dataclasses import asdict, dataclass, field
from enum import Enum
from pathlib import Path


# 1. 실행 상태와 종료 코드 정의

class RunStatus(str, Enum):
    SUCCESS = "SUCCESS"
    NO_WORK = "NO_WORK"
    PARTIAL = "PARTIAL"
    FAILED = "FAILED"
    SKIPPED = "SKIPPED"
    BLOCKED = "BLOCKED"


EXIT_CODES = {
    RunStatus.SUCCESS: 0,
    RunStatus.NO_WORK: 0,
    RunStatus.PARTIAL: 3,
    RunStatus.FAILED: 1,
    RunStatus.SKIPPED: 0,
    RunStatus.BLOCKED: 1,
}


# 2. 처리 단위별 작업 건수 관리

@dataclass
class WorkCounts:
    # None은 확인할 수 없는 건수를 의미한다.
    total: int | None = None
    succeeded: int | None = None
    failed: int | None = None
    unprocessed: int | None = None
    skipped: int | None = None

    def validate(self):
        values = asdict(self)

        for name, value in values.items():
            if value is not None:
                if type(value) is not int or value < 0:
                    raise ValueError(f"잘못된 작업 건수: {name}")

        parts = [
            self.succeeded,
            self.failed,
            self.unprocessed,
            self.skipped,
        ]

        known_sum = sum(
            value for value in parts
            if value is not None
        )

        if self.total is not None:
            if known_sum > self.total:
                raise ValueError("부분 건수가 전체 건수를 초과합니다.")

            if all(value is not None for value in parts):
                if known_sum != self.total:
                    raise ValueError("전체 건수와 부분 건수 합계가 다릅니다.")


# 3. 개별 단계의 실행 결과 구성

@dataclass
class StepResult:
    run_id: str
    step: str
    status: RunStatus

    # 기사, 사건, 기사 쌍 등 서로 다른 단위를 별도로 관리한다.
    counts: dict[str, WorkCounts] = field(default_factory=dict)

    # 관련/무관, 검증 통과/불통과 등의 업무상 결과
    business_results: dict = field(default_factory=dict)

    # 기술적 오류 정보
    errors: list[dict] = field(default_factory=list)

    # True: 커밋 확인 / False: 커밋 없음 / None: 미상
    committed: bool | None = None

    @property
    def exit_code(self):
        return EXIT_CODES[self.status]

    def to_dict(self):
        validate_result(self)

        data = asdict(self)
        data["status"] = self.status.value
        data["exit_code"] = self.exit_code

        return data


# 4. 실행 결과 검증

def validate_result(
    result,
    expected_run_id=None,
    expected_step=None,
    expected_exit_code=None,
):
    if not isinstance(result, StepResult):
        raise TypeError("StepResult 형식이 아닙니다.")

    for name in ("run_id", "step"):
        value = getattr(result, name)

        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"필수 정보 누락: {name}")

    if not isinstance(result.status, RunStatus):
        raise ValueError("잘못된 실행 상태입니다.")

    if expected_run_id is not None:
        if result.run_id != expected_run_id:
            raise ValueError("실행 ID가 일치하지 않습니다.")

    if expected_step is not None:
        if result.step != expected_step:
            raise ValueError("단계명이 일치하지 않습니다.")

    if expected_exit_code is not None:
        if type(expected_exit_code) is not int:
            raise ValueError("종료 코드 형식이 잘못되었습니다.")

        if result.exit_code != expected_exit_code:
            raise ValueError("실행 상태와 종료 코드가 일치하지 않습니다.")

    if not isinstance(result.counts, dict):
        raise ValueError("작업 건수 형식이 잘못되었습니다.")

    for unit, counts in result.counts.items():
        if not isinstance(unit, str) or not unit.strip():
            raise ValueError("잘못된 처리 단위입니다.")

        if not isinstance(counts, WorkCounts):
            raise ValueError("잘못된 작업 건수 형식입니다.")

        counts.validate()

        if result.status in (
            RunStatus.SUCCESS,
            RunStatus.NO_WORK,
        ):
            if counts.failed not in (None, 0):
                raise ValueError("정상 상태에 실패 건수가 존재합니다.")

            if counts.unprocessed not in (None, 0):
                raise ValueError("정상 상태에 미처리 건수가 존재합니다.")

        if result.status == RunStatus.NO_WORK:
            if counts.total not in (None, 0):
                raise ValueError("처리 대상 없음 상태에 작업이 존재합니다.")

            if counts.succeeded not in (None, 0):
                raise ValueError("처리 대상 없음 상태에 성공 건수가 존재합니다.")

    if not isinstance(result.business_results, dict):
        raise ValueError("업무 결과 형식이 잘못되었습니다.")

    if not isinstance(result.errors, list):
        raise ValueError("오류 목록 형식이 잘못되었습니다.")

    if not all(isinstance(error, dict) for error in result.errors):
        raise ValueError("개별 오류 정보 형식이 잘못되었습니다.")

    if result.status in (
        RunStatus.SUCCESS,
        RunStatus.NO_WORK,
    ) and result.errors:
        raise ValueError("정상 상태에 기술적 오류가 존재합니다.")

    if result.committed is not None:
        if type(result.committed) is not bool:
            raise ValueError("커밋 여부 형식이 잘못되었습니다.")

    if result.status in (RunStatus.NO_WORK, RunStatus.SUCCESS):
        if not result.counts or any(
            None in asdict(c).values() for c in result.counts.values()
        ):
            raise ValueError("정상 결과에 확인된 건수가 필요합니다.")
        if result.status == RunStatus.SUCCESS and not any(c.total for c in result.counts.values()):
            raise ValueError("대상이 없으면 NO_WORK를 사용하세요.")
        if result.status == RunStatus.NO_WORK and result.committed is True:
            raise ValueError("대상 없는 업무 커밋")
    if result.status == RunStatus.SKIPPED and (
        result.errors or result.committed or any(
            None in asdict(c).values() or c.failed or c.unprocessed or c.succeeded or c.total != c.skipped
            for c in result.counts.values()
        )
    ):
        raise ValueError("생략 상태와 처리 내역 불일치")
    if result.status == RunStatus.PARTIAL and (
        not result.errors or not (result.committed or any(
            c.succeeded for c in result.counts.values()
        ))
    ):
        raise ValueError("부분 실패에는 완료 증거와 오류가 필요합니다.")
    if result.status == RunStatus.BLOCKED and (result.committed or any(
        c.succeeded or c.failed for c in result.counts.values()
    )):
        raise ValueError("차단된 단계에 처리 내역이 존재합니다.")
    return result


# 5. JSON 결과 파일 저장

def write_result(path, result):
    path = Path(path)
    data = result.to_dict()

    path.parent.mkdir(parents=True, exist_ok=True)

    temporary_path = None

    try:
        # 같은 폴더에 임시 파일을 작성한 뒤 교체한다.
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            suffix=".tmp",
            delete=False,
        ) as file:
            temporary_path = Path(file.name)

            json.dump(
                data,
                file,
                ensure_ascii=False,
                indent=2,
                allow_nan=False,
            )

            file.flush()
            os.fsync(file.fileno())

        # 작성이 완료된 파일만 최종 결과로 교체한다.
        os.replace(temporary_path, path)

    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


# 6. JSON 결과 파일 조회 및 검증

def _unique_object(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("중복 JSON 키")
    return dict(pairs)


def read_result(
    path,
    expected_run_id=None,
    expected_step=None,
    expected_exit_code=None,
):
    path = Path(path)

    with path.open("r", encoding="utf-8") as file:
        data = json.load(file, object_pairs_hook=_unique_object)
        json.dumps(data, allow_nan=False)

    if not isinstance(data, dict):
        raise ValueError("잘못된 결과 파일 형식입니다.")

    if set(data) != set(StepResult.__dataclass_fields__) | {"exit_code"}:
        raise ValueError("결과 필드 불일치")

    saved_exit_code = data.pop("exit_code")

    if type(saved_exit_code) is not int:
        raise ValueError("저장된 종료 코드 형식이 잘못되었습니다.")

    data["status"] = RunStatus(data["status"])

    if not isinstance(data["counts"], dict):
        raise ValueError("잘못된 작업 건수 형식입니다.")

    for counts in data["counts"].values():
        if not isinstance(counts, dict) or set(counts) != set(WorkCounts.__dataclass_fields__):
            raise ValueError("건수 필드 불일치")
    data["counts"] = {
        unit: WorkCounts(**counts)
        for unit, counts in data["counts"].items()
    }

    result = StepResult(**data)

    validate_result(
        result,
        expected_exit_code=saved_exit_code,
    )

    return validate_result(
        result,
        expected_run_id=expected_run_id,
        expected_step=expected_step,
        expected_exit_code=expected_exit_code,
    )


# 7. 개별 처리 단계의 실행 결과 전달

def create_result(step):
    """부모가 전달한 실행 ID를 사용해 결과 객체를 생성한다."""
    from uuid import uuid4

    return StepResult(
        run_id=os.environ.get("PIPELINE_RUN_ID") or uuid4().hex,
        step=step,
        status=RunStatus.FAILED,
    )


def publish_result(result):
    """실행 결과를 전달하고 해당 상태의 종료 코드를 반환한다."""
    validate_result(result)

    result_path = os.environ.get("PIPELINE_RESULT_PATH")

    if result_path:
        write_result(result_path, result)

    try:
        lock = result.business_results.get("execution_lock")
        if lock:
            print(f"[실행 잠금] {result.run_id} {lock}", flush=True)
        for error in result.errors:
            print(f"[오류] {error.get('scope')}: {error.get('message')}", flush=True)
        print(
            f"[실행 결과] {result.step}: {result.status.value}",
            flush=True,
        )

        for unit, counts in result.counts.items():
            print(f"  {unit}: {asdict(counts)}", flush=True)

    except (OSError, UnicodeError, ValueError) as error:
        result.errors.append({"scope": "output", "type": type(error).__name__,
                              "message": str(error)})
        if result.status == RunStatus.SUCCESS:
            result.status = (RunStatus.PARTIAL if result.committed or any(
                c.succeeded for c in result.counts.values()
            ) else RunStatus.FAILED)
        elif result.exit_code == 0:
            result.status = RunStatus.FAILED
        if result_path:
            write_result(result_path, result)

    return result.exit_code


# 단계 실행 중의 집계와 오류 범위. committed는 업무 데이터 커밋 기준이다.
class Progress:
    def __init__(self, step):
        self.result = create_result(step)
        self.result.committed = False
        self.scope = "setup"

    def start(self, unit, total):
        counts = WorkCounts(total, 0, 0, total, 0)
        self.result.counts[unit] = counts
        return counts

    def record(self, error, **details):
        self.result.errors.append({
            "type": type(error).__name__, "scope": self.scope,
            "message": str(error), **details,
        })

    def count(self, name, amount=1):
        values = self.result.business_results
        values[name] = values.get(name, 0) + amount

    def commit(self, connection):
        self.scope = "database_commit"
        self.result.committed = None
        # 마지막 커밋의 실패 여부와 앞서 확인된 저장 건수는 분리한다.
        connection.commit()
        self.result.committed = True

    def finish(self):
        result = self.result
        if any(e.get("scope") in ("lock_acquire", "lock_release") for e in result.errors):
            return publish_result(result)
        if not result.errors:
            if result.status != RunStatus.SKIPPED:
                result.status = (RunStatus.SUCCESS if any(
                    c.total for c in result.counts.values()
                ) else RunStatus.NO_WORK)
        elif any(c.succeeded for c in result.counts.values()) and not (
            result.step == "group_articles" and result.committed is not True
        ):
            result.status = RunStatus.PARTIAL
        return publish_result(result)


def reported(step, *, read_only=False):
    """모델 항목 실패는 루프에서, 나머지 오류는 단계 경계에서 처리한다."""
    from core.database import RollbackError
    from core.execution_lock import writer
    from functools import wraps
    import sqlite3

    def decorate(function):
        @wraps(function)
        def execute():
            progress = Progress(step)
            if read_only:
                invoke(progress)
            else:
                with writer(function.__globals__["DB_PATH"], progress.result) as acquired:
                    if acquired:
                        invoke(progress)
            return progress.finish()

        def invoke(progress):
            try:
                function(progress)
            except Exception as error:
                if isinstance(error, RollbackError):
                    progress.scope = "database_rollback"
                elif isinstance(error, sqlite3.Error) and progress.scope != "database_commit":
                    progress.scope = "database"
                progress.record(error)
                if progress.result.committed is None:
                    for counts in progress.result.counts.values():
                        if counts.unprocessed:
                            counts.unprocessed = None
        return execute
    return decorate


def complete(counts, *, failed=False):
    if failed:
        counts.failed += 1
    else:
        counts.succeeded += 1
    counts.unprocessed -= 1
