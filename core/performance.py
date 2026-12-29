"""단계별 실행 시간과 호출 횟수를 기록한다."""

import logging
from contextlib import contextmanager
from datetime import datetime
from time import perf_counter
from uuid import uuid4

from core.config import DB_PATH


class Performance:

    def __init__(self):
        folder = DB_PATH.parent / "performance_logs"
        folder.mkdir(parents=True, exist_ok=True)

        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        self.path = folder / f"event_units_{stamp}_{uuid4().hex[:8]}.log"

        self.logger = logging.getLogger(str(self.path))
        self.logger.setLevel(logging.INFO)
        self.logger.propagate = False

        handler = logging.FileHandler(self.path, encoding="utf-8")
        handler.setFormatter(logging.Formatter(
            "%(asctime)s | %(message)s"
        ))

        self.logger.addHandler(handler)
        self.stats = {}

    def note(self, message, console=False):
        self.logger.info(message)
        if console:
            print(message, flush=True)

    @contextmanager
    def measure(self, name):
        start = perf_counter()
        stat = self.stats.setdefault(name, {
            "calls": 0,
            "seconds": 0.0,
            "errors": 0,
        })

        stat["calls"] += 1
        number = stat["calls"]
        self.note(f"START | {name} | call={number}")

        try:
            yield
        except BaseException as error:
            stat["errors"] += 1
            self.note(
                f"ERROR | {name} | {type(error).__name__}: {error}"
            )
            raise
        finally:
            elapsed = perf_counter() - start
            stat["seconds"] += elapsed

            self.note(
                f"END | {name} | call={number} | "
                f"{elapsed:.3f}s"
            )

    def report(self):
        self.note("\\n=== 실행 시간 측정 결과 ===", console=True)

        for name, stat in self.stats.items():
            average = stat["seconds"] / stat["calls"]

            self.note(
                f"{name} | 호출 {stat['calls']}회 | "
                f"누적 {stat['seconds']:.2f}초 | "
                f"평균 {average:.2f}초 | "
                f"오류 {stat['errors']}회",
                console=True,
            )

        self.note(f"상세 로그: {self.path}", console=True)

        for handler in list(self.logger.handlers):
            handler.close()
            self.logger.removeHandler(handler)
