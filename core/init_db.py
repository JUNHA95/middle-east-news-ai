"""python -m core.init_db로 새 DB를 준비한다. 기존 파일이 있으면 덮어쓰지 않는다."""
import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from core import database
from core.config import DB_PATH
from collectors import rss_collect, english_rss_collect
from processing import classify_arabic, classify_english, rank_events
from processing import summarize_events, validate_events
from grouping import common
from processing.process_event_units import prepare as prepare_event_units
from search import index_events


def initialize(path):
    target = Path(path)
    if os.path.lexists(target):
        raise FileExistsError(f"DB already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    # 초기화가 끝난 파일만 배치하며 다른 프로세스가 먼저 만든 DB는 덮어쓰지 않는다.
    with TemporaryDirectory(dir=target.parent) as folder:
        staged = Path(folder) / target.name
        staged.touch(exist_ok=False)
        with database.session(staged) as db:
            with database.atomic(db):
                for module in (rss_collect, english_rss_collect, classify_arabic,
                               classify_english, common, rank_events,
                               summarize_events, validate_events, index_events):
                    module.prepare_db(db)
                prepare_event_units(db)
        if os.name == "nt":
            os.rename(staged, target)  # Windows에서는 대상 파일이 있으면 실패한다.
        else:
            os.link(staged, target)


if __name__ == "__main__":
    try:
        initialize(DB_PATH)
    except (OSError, sqlite3.Error) as error:
        raise SystemExit(f"Initialization failed: {error}") from error
    print(f"Created {DB_PATH}")
