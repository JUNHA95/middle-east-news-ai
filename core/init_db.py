"""Create a new pipeline database with python -m core.init_db."""
import os
import sqlite3
from pathlib import Path
from tempfile import TemporaryDirectory

from core import analysis_state, database
from core.config import DB_PATH
from collectors import rss_collect, english_rss_collect
from processing import classify_arabic, classify_english, rank_events
from processing import summarize_events, validate_events
from grouping import group_articles
from search import index_events


def initialize(path):
    target = Path(path)
    if os.path.lexists(target):
        raise FileExistsError(f"DB already exists: {target}")
    target.parent.mkdir(parents=True, exist_ok=True)
    # Publish only a complete database. A competing creator cannot be overwritten.
    with TemporaryDirectory(dir=target.parent) as folder:
        staged = Path(folder) / target.name
        staged.touch(exist_ok=False)
        with database.session(staged) as db:
            with database.atomic(db):
                for module in (rss_collect, english_rss_collect, classify_arabic,
                               classify_english, group_articles, rank_events,
                               summarize_events, validate_events, index_events):
                    module.prepare_db(db)
                analysis_state.migrate(db)
        if os.name == "nt":
            os.rename(staged, target)  # Windows refuses an existing destination.
        else:
            os.link(staged, target)


if __name__ == "__main__":
    try:
        initialize(DB_PATH)
    except (OSError, sqlite3.Error) as error:
        raise SystemExit(f"Initialization failed: {error}") from error
    print(f"Created {DB_PATH}")
