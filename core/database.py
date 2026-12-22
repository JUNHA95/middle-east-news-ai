"""SQLite 연결 수명과 한 업무 단위의 종료 경계를 관리한다."""
from contextlib import contextmanager
from pathlib import Path
import sqlite3


class RollbackError(sqlite3.DatabaseError):
    """원래 오류와 롤백 실패를 함께 전달한다."""


def rollback(db, cause=None):
    try:
        db.rollback()
    except Exception as error:
        raise RollbackError(f"원인: {cause!r}, 롤백 실패: {error!r}") from error


def require_file(path):
    target = Path(path).resolve()
    if not target.is_file():
        raise sqlite3.OperationalError(f"DB 파일이 없습니다: {target}")
    return target


def open_db(path, *, read_only=False):
    if str(path) == ":memory:":
        db = sqlite3.connect(path)
    else:
        target = require_file(path)
        mode = "ro" if read_only else "rw"
        db = sqlite3.connect(target.as_uri() + "?mode=" + mode, uri=True)
    try:
        db.execute("PRAGMA foreign_keys = ON")
        if db.execute("PRAGMA foreign_keys").fetchone() != (1,):
            raise sqlite3.OperationalError("외래 키 검사 활성화 실패")
        if read_only:
            db.execute("PRAGMA query_only = ON")
        return db
    except BaseException:
        db.close()
        raise


@contextmanager
def session(path, *, read_only=False):
    """연결이 소유하지 않는 미완료 작업을 종료 시 자동 커밋하지 않는다."""
    db = open_db(path, read_only=read_only)
    try:
        yield db
        if db.in_transaction and not read_only:
            raise sqlite3.ProgrammingError("미완료 트랜잭션")
    except BaseException as error:
        if db.in_transaction and not isinstance(error, RollbackError):
            rollback(db, error)
        raise
    finally:
        db.close()


@contextmanager
def atomic(db, progress=None):
    """호출부가 소유하는 짧은 쓰기 단위. 중첩 시 바깥 작업을 건드리지 않는다."""
    if db.in_transaction:
        raise sqlite3.ProgrammingError("중첩 트랜잭션 금지")
    if progress is not None:
        progress.scope = "database"
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        if not db.in_transaction:
            raise sqlite3.ProgrammingError("내부에서 트랜잭션이 종료되었습니다.")
        if progress is None:
            db.commit()
        else:
            progress.commit(db)
    except BaseException as error:
        if db.in_transaction:
            rollback(db, error)
        raise


def require_one(cursor):
    if cursor.rowcount != 1:
        raise sqlite3.IntegrityError("저장 대상 행 수 불일치")


_SOURCES = {
    "ar": ("articles", "arabic_relevance"),
    "en": ("english_articles", "english_relevance"),
}


def check_article(db, language, article_id, title, description, *, pending=False):
    """LLM 작업 전 읽은 기사의 내용과 미분류 상태를 쓰기 잠금 안에서 대조한다."""
    table, relevance = _SOURCES[language]
    row = db.execute(f"SELECT title, description FROM {table} WHERE id=?", (article_id,)).fetchone()
    if row is None or tuple(row) != (title, description):
        raise sqlite3.IntegrityError("분석 중 원본 기사 변경")
    if pending and db.execute(
        f"SELECT 1 FROM {relevance} WHERE article_id=?", (article_id,)
    ).fetchone():
        raise sqlite3.IntegrityError("다른 작업에서 이미 판정한 기사")


def check_group_articles(db, articles):
    """그룹화에 실제 사용한 기사만 확인한다. 새로 도착한 별도 기사는 다음 실행 대상이다."""
    for article in articles:
        table, relevance = _SOURCES[article["language"]]
        row = db.execute(f"""
            SELECT a.title, a.description, a.published_at
            FROM {table} a JOIN {relevance} r ON r.article_id=a.id
            WHERE a.url=? AND r.is_related=1
        """, (article["url"],)).fetchone()
        if row is None or tuple(row) != (article["title"], article["description"], article["published_at"]):
            raise sqlite3.IntegrityError("그룹화 입력 변경")

