"""Shared project and SQLite paths."""

from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DB_PATH = PROJECT_ROOT / "data" / "aljazeera_news.db"

# 파이프라인 실행 기본값. 시간 제한은 운영자가 단계별로 지정할 수 있다.
STEP_TIMEOUTS = {}
MIN_IMPORTANCE = 4
GROUP_THRESHOLD = 0.6
MAX_RETRIES = 2

# 다른 언어의 임계값 미달 후보를 보완할 최근접 기사 수
GROUP_CROSS_LANGUAGE_K = 1
GROUP_MODEL = "qwen3:14b"
GROUP_MODEL_TIMEOUT = 120


def execution_lock_path(db_path):
    path = Path(db_path).resolve()
    return path.with_name(path.name + ".run.lock")

LOG_DIR = PROJECT_ROOT / "logs"


# MCP Tool 입력 및 반환량 제한
MCP_ARTICLE_DEFAULT_LIMIT = 30
MCP_ARTICLE_MAX_LIMIT = 100

MCP_BRIEFING_DEFAULT_LIMIT = 10
MCP_BRIEFING_MAX_LIMIT = 30

MCP_HISTORY_DEFAULT_TOP_K = 5
MCP_HISTORY_MAX_TOP_K = 20

MCP_QUERY_MAX_LENGTH = 1000


# MCP AI 클라이언트 실행 설정
MCP_AGENT_MODEL = "qwen3:14b"
MCP_AGENT_OLLAMA_URL = "http://localhost:11434/api/chat"
MCP_AGENT_TIMEOUT = 180
MCP_AGENT_MAX_MODEL_CALLS = 5
MCP_AGENT_MAX_TOOL_CALLS = 5
MCP_AGENT_TEMPERATURE = 0
MCP_AGENT_MAX_OUTPUT_TOKENS = 2048
