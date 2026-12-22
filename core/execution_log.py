"""파이프라인 실행 이력을 JSON 파일로 저장한다."""

import json
import os
import tempfile

from datetime import datetime, timedelta, timezone
from pathlib import Path
from time import perf_counter
from uuid import uuid4

from core.config import LOG_DIR

KST = timezone(timedelta(hours=9))


# 1. 안전한 JSON 파일 저장

def write_log(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = None

    try:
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

        os.replace(temporary_path, path)

    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


# 2. 실행 로그 초기화

class ExecutionLog:

    def __init__(
        self, run_id, target_date, minimum,
        automatic, log_dir=None
    ):
        started = datetime.now(KST)

        # 실행 ID와 별도로 로그 파일의 고유 ID를 생성한다.
        log_id = uuid4().hex

        directory = Path(
            LOG_DIR if log_dir is None else log_dir
        )

        self.path = (
            directory
            / started.date().isoformat()
            / f"{log_id}.json"
        )

        self.started_counter = perf_counter()

        self.data = {
            "schema_version": 1,
            "run_id": run_id,
            "log_id": log_id,
            "target_date": target_date,
            "automatic": automatic,
            "min_importance": minimum,
            "state": "RUNNING",
            "started_at": started.isoformat(),
            "finished_at": None,
            "elapsed_seconds": None,
            "active_step": None,
            "steps": {},
            "result": None,
        }

        if self.path.exists():
            raise FileExistsError(self.path)

        self.save()

    def save(self):
        write_log(self.path, self.data)

    # 3. 개별 단계 시작 기록

    def start_step(self, step_key):
        if self.data["state"] != "RUNNING":
            raise RuntimeError("종료된 실행입니다.")

        if self.data["active_step"] is not None:
            raise RuntimeError("진행 중인 단계가 있습니다.")

        if step_key in self.data["steps"]:
            raise ValueError("이미 기록된 단계입니다.")

        self.data["active_step"] = {
            "step": step_key,
            "started_at": datetime.now(KST).isoformat(),
        }

        self.save()
        return perf_counter()

    # 4. 개별 단계 종료 기록

    def finish_step(self, step_key, result, started_counter):
        active = self.data["active_step"]

        if active is None or active["step"] != step_key:
            raise RuntimeError("실행 단계가 일치하지 않습니다.")

        if result.run_id != self.data["run_id"]:
            raise ValueError("실행 ID가 일치하지 않습니다.")

        if result.step != step_key.split(":", 1)[0]:
            raise ValueError("단계명이 일치하지 않습니다.")

        self.data["steps"][step_key] = {
            "started_at": active["started_at"],
            "finished_at": datetime.now(KST).isoformat(),
            "elapsed_seconds": round(
                perf_counter() - started_counter, 3
            ),
            "result": result.to_dict(),
        }

        self.data["active_step"] = None
        self.save()

    # 5. 전체 실행 종료 기록

    def finish(self, result):
        if self.data["state"] != "RUNNING":
            raise RuntimeError("이미 종료된 실행입니다.")

        if result.run_id != self.data["run_id"]:
            raise ValueError("실행 ID가 일치하지 않습니다.")

        self.data["result"] = result.to_dict()
        self.data["state"] = "FINISHED"
        self.data["finished_at"] = datetime.now(KST).isoformat()
        self.data["elapsed_seconds"] = round(
            perf_counter() - self.started_counter, 3
        )

        self.save()
