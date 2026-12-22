"""Only dedicated, existing archive databases are eligible for experiments."""
from pathlib import Path

from core import config, database

DATA = Path(__file__).resolve().parent / "data"
ANALYSIS = "analysis.db"


def experiment_path(name=ANALYSIS):
    if name not in (ANALYSIS, "news.db", "gdelt_news.db"):
        raise PermissionError(f"Unapproved experiment database: {name}")
    target = DATA / name
    actual = database.require_file(target)
    if (actual != target or actual.stat().st_nlink != 1
            or actual == config.DB_PATH.resolve()
            or (config.DB_PATH.exists() and actual.samefile(config.DB_PATH))):
        raise PermissionError(f"Unsafe experiment database: {target}")
    return actual


def connect(name=ANALYSIS, *, read_only=True):
    return database.open_db(experiment_path(name), read_only=read_only)
