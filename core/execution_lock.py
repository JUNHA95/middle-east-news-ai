"""DB별 Windows 공유 금지 핸들. 파일 존재나 PID는 잠금 근거가 아니다."""
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
import json
import os
import stat
import subprocess
from uuid import uuid4
from threading import local

from core.config import execution_lock_path
from core.pipeline_result import RunStatus

if os.name == "nt":
    import ctypes
    import _winapi
    import msvcrt


_ACTIVE = local()
_PARENT = ContextVar("pipeline_lock", default=None)
_HANDOFF = "NEWS_COLLECT_LOCK"
_OPEN_ALWAYS = 4
_OPEN_REPARSE_POINT = 0x00200000
_SHARE_ALL = 7
_SHARING_VIOLATION = 32


class Busy(Exception):
    pass


def _stream(handle, mode):
    try:
        fd = msvcrt.open_osfhandle(handle, os.O_BINARY | os.O_NOINHERIT |
                                   (os.O_RDWR if "+" in mode else os.O_RDONLY))
    except BaseException:
        _winapi.CloseHandle(handle)
        raise
    return os.fdopen(fd, mode, buffering=0)


def _exclusive(path):
    try:
        handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ | _winapi.GENERIC_WRITE,
                                    0, 0, _OPEN_ALWAYS, _OPEN_REPARSE_POINT, 0)
    except OSError as error:
        if error.winerror == _SHARING_VIOLATION:
            raise Busy from error
        raise
    stream = _stream(handle, "r+b")
    try:
        file_info = os.fstat(stream.fileno())
        if file_info.st_nlink != 1 or file_info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError("잠금 파일 링크는 사용할 수 없습니다.")
        return stream
    except BaseException:
        stream.close()
        raise


def _inherit(path, result, handoff):
    handle, ticket = json.loads(handoff)
    if (type(handle) is not int or not 0 < handle < 1 << (8 * ctypes.sizeof(ctypes.c_void_p))
            or not isinstance(ticket, str) or not ticket):
        raise ValueError("잘못된 잠금 전달 정보")
    # 유효하지 않은 핸들에 대한 Windows 구조적 예외도 Python 오류로 전달한다.
    flags = ctypes.c_ulong()
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    if not kernel.GetHandleInformation(ctypes.c_void_p(handle), ctypes.byref(flags)):
        raise ctypes.WinError(ctypes.get_last_error())
    if not flags.value & 1:
        raise ValueError("상속된 잠금 핸들이 없습니다.")
    # 독점 파일도 데이터 접근 권한 없이 파일 식별자만 열어 대조할 수 있다.
    probe = _winapi.CreateFile(str(path), 0, _SHARE_ALL, 0, _winapi.OPEN_EXISTING, 0, 0)
    with _stream(probe, "rb") as reference:
        identity = os.fstat(reference.fileno())
    if _winapi.GetFileType(handle) != _winapi.FILE_TYPE_DISK:
        raise ValueError("잘못된 잠금 핸들 종류")
    os.set_handle_inheritable(handle, False)
    stream = _stream(handle, "r+b")
    try:
        if not os.path.samestat(identity, os.fstat(stream.fileno())):
            raise ValueError("DB 잠금 파일 불일치")
        stream.seek(0)
        if json.load(stream) != [result.run_id, result.step, ticket]:
            raise ValueError("부모 실행 정보 불일치")
        # 공유 허용 상태로 외부에서 연 일반 파일 핸들은 승인하지 않는다.
        try:
            other = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, _SHARE_ALL,
                                       0, _winapi.OPEN_EXISTING, 0, 0)
        except OSError as error:
            if error.winerror != _SHARING_VIOLATION:
                raise
        else:
            _winapi.CloseHandle(other)
            raise ValueError("독점 잠금이 확인되지 않았습니다.")
        return stream
    except BaseException:
        stream.close()
        raise


@contextmanager
def child_options(env, step, run_id):
    """단계 전용 실행 정보와 실제 독점 핸들을 함께 넘긴다."""
    stream = _PARENT.get()
    if stream is None:
        yield {}
        return
    ticket = uuid4().hex
    stream.seek(0)
    stream.truncate()
    message = json.dumps([run_id, step, ticket]).encode()
    if stream.write(message) != len(message):
        raise OSError("자식 단계 잠금 정보 기록 실패")
    handle = msvcrt.get_osfhandle(stream.fileno())
    env[_HANDOFF] = json.dumps([handle, ticket])
    startup = subprocess.STARTUPINFO(lpAttributeList={"handle_list": [handle]})
    os.set_handle_inheritable(handle, True)
    try:
        yield {"startupinfo": startup, "close_fds": True}
    finally:
        os.set_handle_inheritable(handle, False)


def _failure(result, scope, error):
    result.status = RunStatus.FAILED
    result.errors.append({"scope": scope, "type": type(error).__name__, "message": str(error)})


@contextmanager
def writer(db_path, result, *, parent=False, standalone=False):
    info = result.business_results["execution_lock"] = {
        "pid": os.getpid(), "started": datetime.now(timezone.utc).isoformat(),
        "acquired": False, "handle_closed": None, "duplicate": False,
    }
    try:
        if os.name != "nt":
            raise OSError("Windows 실행 잠금이 필요합니다.")
        path = execution_lock_path(db_path)
        info["path"] = str(path)
        handoff = None if parent or standalone else os.environ.get(_HANDOFF)
        info["inherited"] = False
        previous = getattr(_ACTIVE, "owner", None)
        key = (path, result.run_id)
        nested = not parent and previous == key
        if not nested:
            stream = _exclusive(path) if handoff is None else _inherit(path, result, handoff)
    except Busy:
        info["duplicate"] = True
        result.status = RunStatus.SKIPPED
        result.committed = False
        yield False
        return
    except Exception as error:
        _failure(result, "lock_acquire", error)
        result.committed = False
        yield False
        return

    info["acquired"] = True
    info["inherited"] = handoff is not None and not nested
    # 동일 실행의 동기식 중첩 호출에는 바깥 소유자가 닫을 핸들을 빌려준다.
    if nested:
        info["nested"] = True
        yield True
        return
    _ACTIVE.owner = key
    token = _PARENT.set(stream) if parent else None
    try:
        yield True
    finally:
        _ACTIVE.owner = previous
        if token is not None:
            _PARENT.reset(token)
        try:
            stream.close()
            info["handle_closed"] = True
        except Exception as error:
            info["handle_closed"] = False
            _failure(result, "lock_release", error)


def standalone_writer(function):
    """기존 보조 명령은 정상 반환값과 업무 예외를 그대로 유지한다."""
    from functools import wraps
    from pathlib import Path
    from core.pipeline_result import create_result, publish_result

    @wraps(function)
    def execute():
        result = create_result(Path(function.__globals__["__file__"]).stem)
        with writer(function.__globals__["DB_PATH"], result, standalone=True) as acquired:
            if acquired:
                value = function()
        if not acquired or result.errors:
            return publish_result(result)
        return value
    return execute
