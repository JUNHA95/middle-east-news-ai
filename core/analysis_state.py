"""Versioned reanalysis. Only the short snapshot and save operations hold locks."""
import json
import sqlite3
from contextlib import contextmanager

from core import database
from core.pipeline_result import complete


def installed(db):
    return db.execute("""
        SELECT 1 FROM sqlite_master
        WHERE type='table' AND name='news_event_refresh'
    """).fetchone() is not None


def migrate(db):
    """Additive, idempotent migration. Caller owns the transaction."""
    if not db.in_transaction:
        raise ValueError("마이그레이션에는 명시적인 트랜잭션이 필요합니다.")
    new = not installed(db)
    db.execute("""
        CREATE TABLE IF NOT EXISTS news_event_refresh (
            group_id INTEGER PRIMARY KEY REFERENCES news_event_groups(id),
            revision INTEGER NOT NULL DEFAULT 0,
            attempt INTEGER NOT NULL DEFAULT 0,
            state TEXT NOT NULL DEFAULT 'base' CHECK(state IN (
                'base','current','pending','running','failed','rejected','below_threshold','verified'
            )),
            importance INTEGER CHECK(importance BETWEEN 1 AND 5),
            reason TEXT,
            summary_ko TEXT,
            errors TEXT
        )
    """)
    if new:
        db.execute("INSERT INTO news_event_refresh(group_id) SELECT id FROM news_event_groups")
        if db.execute("""
            SELECT 1 FROM sqlite_master WHERE type='table' AND name='news_event_validation'
        """).fetchone():
            db.execute("""
                UPDATE news_event_refresh SET state='current' WHERE group_id IN
                (SELECT group_id FROM news_event_validation WHERE is_valid=1)
            """)
    # Member append and invalidation are always part of the same transaction.
    db.execute("""
        CREATE TRIGGER IF NOT EXISTS news_event_refresh_on_member
        AFTER INSERT ON news_event_members
        BEGIN
            UPDATE news_event_refresh
            SET revision=revision+1, state='pending',
                importance=NULL, reason=NULL, summary_ko=NULL, errors=NULL
            WHERE group_id=NEW.group_id;
        END
    """)


def mark_current(db, gid):
    database.require_one(db.execute("UPDATE news_event_refresh SET state='current' WHERE group_id=?", (gid,)))


def track(db, group_id):
    db.execute("INSERT OR IGNORE INTO news_event_refresh(group_id) VALUES (?)", (group_id,))


@contextmanager
def read_snapshot(db):
    """Use one snapshot for the legacy-schema check and subsequent result query."""
    own = not db.in_transaction
    if own:
        db.execute("BEGIN")
    try:
        yield
    finally:
        if own:
            database.rollback(db)


def visible(db):
    """For read paths, including legacy read-only databases. Alias g is the group."""
    if not installed(db):
        return ""
    return """ AND NOT EXISTS (
        SELECT 1 FROM news_event_refresh r
        WHERE r.group_id=g.id AND r.state NOT IN ('base','current','verified')
    ) """


# Only the analysis workers can read unfinished data. Each SELECT uses either
# all three original rows or all three draft fields for a given group.
_FIELDS = {
    "importance": ("importance, reason", "importance IS NOT NULL"),
    "summaries": ("summary_ko", "summary_ko IS NOT NULL"),
    "validation": ("0 AS is_valid, errors", "errors IS NOT NULL"),
}


def inputs(db, *tables):
    ready = installed(db)
    parts = []
    for name in tables:
        if name not in _FIELDS:
            raise ValueError(name)
        if not ready:
            parts.append(f"active_{name} AS (SELECT * FROM news_event_{name})")
            continue
        fields, present = _FIELDS[name]
        parts.append(f"""active_{name} AS (
            SELECT b.* FROM news_event_{name} b
            LEFT JOIN news_event_refresh r ON r.group_id=b.group_id
            WHERE r.state IS NULL OR r.state IN ('base','current','verified')
            UNION ALL
            SELECT group_id, {fields} FROM news_event_refresh
            WHERE state NOT IN ('base','current','verified') AND {present}
        )""")
    return "WITH " + ", ".join(parts)


def batch(db, loader, day, *args):
    """Read membership and its generation before releasing the DB for inference."""
    with database.atomic(db):
        migrate(db)
        events = loader(db, day, *args)
        tokens = {}
        for gid in events:
            track(db, gid)
            tokens[gid] = _token(db, gid)
    return events, tokens


def _token(db, gid):
    # revision/attempt는 멤버 추가와 재시도를 구분한다. 원문 직접 수정도 확인한다.
    row = db.execute("""
        SELECT revision, attempt, state, importance, reason, summary_ko, errors
        FROM news_event_refresh WHERE group_id=?
    """, (gid,)).fetchone()
    if row is None:
        raise sqlite3.IntegrityError("분석 세대 누락")
    inputs = db.execute("""
        SELECT m.language, m.article_url, a.title, a.description, e.title, e.description
        FROM news_event_members m
        LEFT JOIN articles a ON m.language='ar' AND a.url=m.article_url
        LEFT JOIN english_articles e ON m.language='en' AND e.url=m.article_url
        WHERE m.group_id=? ORDER BY m.article_url
    """, (gid,))
    return (*row, tuple(map(tuple, inputs)))


def _current(db, gid, token):
    return _token(db, gid) == token


def claim(db, gid, tokens, progress, counts):
    """Only mark the event being processed. Leave untouched batch items pending."""
    with database.atomic(db):
        if not _current(db, gid, tokens[gid]):
            _superseded(progress, counts, gid)
            return False
        database.require_one(db.execute("""
            UPDATE news_event_refresh SET attempt=attempt+1,
                state=CASE WHEN state IN ('base','current','verified') THEN state ELSE 'running' END
            WHERE group_id=?
        """, (gid,)))
        tokens[gid] = _token(db, gid)
    return True


def _superseded(progress, counts, gid):
    progress.scope = "model"
    progress.record(RuntimeError("분석 입력 변경으로 저장 보류"), group_id=gid)
    progress.count("superseded")
    complete(counts, failed=True)


def _failure(db, gid, token):
    # Save failure metadata separately, never undo a newer member addition.
    if token[2] == 'running':
        with database.atomic(db):
            db.execute("""
                UPDATE news_event_refresh SET state='failed'
                WHERE group_id=? AND revision=? AND attempt=? AND state='running'
            """, (gid, token[0], token[1]))


def model_failure(db, gid, token, progress, counts, error, **details):
    if isinstance(error, sqlite3.Error):
        raise error
    _failure(db, gid, token)
    progress.scope = "model"
    progress.record(error, group_id=gid, **details)
    complete(counts, failed=True)


@contextmanager
def save(db, gid, token, progress, counts):
    """Yield None for obsolete input, True for a draft, False for initial analysis."""
    progress.scope = "database"
    db.execute("BEGIN IMMEDIATE")
    if not _current(db, gid, token):
        database.rollback(db)
        _superseded(progress, counts, gid)
        yield None
        return
    try:
        yield token[2] == 'running'
        progress.commit(db)
    except Exception as error:
        in_transaction = db.in_transaction
        database.rollback(db, error)
        if in_transaction or progress.result.committed is not None:
            _failure(db, gid, token)
        if progress.result.committed is not None:
            complete(counts, failed=True)
        raise
    complete(counts)
    progress.scope = "output"


def _write_one(db, sql, args):
    if db.execute(sql, args).rowcount != 1:
        raise sqlite3.IntegrityError("분석 결과 저장 대상 불일치")


def rank(db, gid, importance, reason, minimum):
    state = 'below_threshold' if importance < minimum else 'running'
    _write_one(db, """
        UPDATE news_event_refresh SET importance=?, reason=?, state=? WHERE group_id=?
    """, (importance, reason, state, gid))


def summarize(db, gid, summary):
    _write_one(db, "UPDATE news_event_refresh SET summary_ko=? WHERE group_id=?", (summary, gid))


def reject(db, gid, errors):
    _write_one(db, """
        UPDATE news_event_refresh SET errors=?, state='rejected' WHERE group_id=?
    """, (json.dumps(errors, ensure_ascii=False), gid))


def publish(db, gid, summary, errors):
    """Replace the whole confirmed bundle and retire its vector under the save lock."""
    importance, reason = db.execute("""
        SELECT importance, reason FROM news_event_refresh WHERE group_id=?
    """, (gid,)).fetchone()
    _write_one(db, """
        INSERT INTO news_event_importance(group_id, importance, reason) VALUES (?,?,?)
        ON CONFLICT(group_id) DO UPDATE SET importance=excluded.importance, reason=excluded.reason
    """, (gid, importance, reason))
    _write_one(db, """
        INSERT INTO news_event_summaries(group_id, summary_ko) VALUES (?,?)
        ON CONFLICT(group_id) DO UPDATE SET summary_ko=excluded.summary_ko
    """, (gid, summary))
    _write_one(db, """
        INSERT INTO news_event_validation(group_id, is_valid, errors) VALUES (?,1,?)
        ON CONFLICT(group_id) DO UPDATE SET is_valid=excluded.is_valid, errors=excluded.errors
    """, (gid, json.dumps(errors, ensure_ascii=False)))
    if db.execute("""
        SELECT 1 FROM sqlite_master WHERE type='table' AND name='news_event_embeddings'
    """).fetchone():
        db.execute("DELETE FROM news_event_embeddings WHERE group_id=?", (gid,))
        if db.execute("SELECT 1 FROM news_event_embeddings WHERE group_id=?", (gid,)).fetchone():
            raise sqlite3.IntegrityError("이전 벡터가 남아 있습니다.")
    _write_one(db, """
        UPDATE news_event_refresh SET state='verified', importance=NULL,
            reason=NULL, summary_ko=NULL, errors=NULL WHERE group_id=?
    """, (gid,))

