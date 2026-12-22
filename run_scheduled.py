"""예약 실행 전 환경을 확인하고 파이프라인을 실행한다."""
import json
import os
import subprocess
import sys
import urllib.request
from datetime import datetime
from pathlib import Path

from core.config import PROJECT_ROOT, LOG_DIR


def main():
    # 1. 예약 실행 기록 파일 준비
    now = datetime.now().astimezone()
    log_dir = LOG_DIR / "scheduled" / now.date().isoformat()
    log_dir.mkdir(parents=True, exist_ok=True)

    log_path = log_dir / f"{now:%H%M%S_%f}.log"

    with log_path.open("x", encoding="utf-8") as log:
        def record(message):
            print(message, file=log, flush=True)

        record(f"실행 시작: {now.isoformat()}")

        # 2. Ollama 연결 확인
        try:
            with urllib.request.urlopen(
                "http://127.0.0.1:11434/api/tags",
                timeout=10
            ) as response:
                json.load(response)

            record("Ollama 연결: PASS")

        except Exception as error:
            record(f"Ollama 연결 실패: {error}")
            record("파이프라인 실행 중단")
            return 1

        # 3. 기존 파이프라인 실행
        try:
            result = subprocess.run(
                [
                    sys.executable,
                    "-X", "utf8",
                    "-B",
                    str(PROJECT_ROOT / "run_pipeline.py")
                ],
                cwd=PROJECT_ROOT,
                env={**os.environ, "PYTHONIOENCODING": "utf-8"},
                stdout=log,
                stderr=subprocess.STDOUT
            )

            record(f"종료 코드: {result.returncode}")
            return result.returncode

        except Exception as error:
            record(f"실행 오류: {error}")
            return 1

        finally:
            record(
                f"실행 종료: "
                f"{datetime.now().astimezone().isoformat()}"
            )


if __name__ == "__main__":
    sys.exit(main())
