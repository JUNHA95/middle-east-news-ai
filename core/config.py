"""환경 변수와 프로젝트 기본값으로 DB 경로, 모델, Ollama 주소, 한국 시간 및 실행 한도를 정한다."""

from datetime import timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
import os
from dotenv import load_dotenv

load_dotenv(
    PROJECT_ROOT / ".env",
    override=False,
)

OLLAMA_PORT = 11434
OLLAMA_BASE_URL = f"http://localhost:{OLLAMA_PORT}"
OLLAMA_CHAT_URL = f"{OLLAMA_BASE_URL}/api/chat"
OLLAMA_EMBED_URL = f"{OLLAMA_BASE_URL}/api/embed"
OLLAMA_TAGS_URL = f"http://127.0.0.1:{OLLAMA_PORT}/api/tags"

KST = timezone(timedelta(hours=9))

DB_PATH = Path(
    os.environ.get("NEWS_DB_PATH")
    or PROJECT_ROOT / "data" / "aljazeera_news.db"
).resolve()

# 파이프라인 실행 기본값. 시간 제한은 운영자가 단계별로 지정할 수 있다.
STEP_TIMEOUTS = {}
MIN_IMPORTANCE = 4
GROUP_THRESHOLD = 0.6
MAX_RETRIES = 2

# 언어 차이로 유사도가 낮아진 사건도 비교하도록 다른 언어의 가까운 후보를 추가한다.
GROUP_CROSS_LANGUAGE_K = 1
GROUP_MODEL_TIMEOUT = 120

# 일괄 처리 크기: 성능 측정 후 조정 가능한 운영 설정
EMBED_BATCH_SIZE = 16
GROUP_JUDGE_BATCH_SIZE = 4
GROUP_JUDGE_POLICY_VERSION = "batch-judge-v2"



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
MCP_AGENT_OLLAMA_URL = OLLAMA_CHAT_URL
MCP_AGENT_TIMEOUT = 180
MCP_AGENT_MAX_MODEL_CALLS = 5
MCP_AGENT_MAX_TOOL_CALLS = 5
MCP_AGENT_TEMPERATURE = 0
MCP_AGENT_MAX_OUTPUT_TOKENS = 2048

GROUP_CANDIDATE_TOP_K = 3

# 기능별 AI 모델 설정
# 환경변수 > .env > 기본값 순서로 적용

# 뉴스 판별 및 사건 처리
RELEVANCE_MODEL = os.getenv("RELEVANCE_MODEL", 'qwen3:14b')
EXTRACTION_MODEL = os.getenv("EXTRACTION_MODEL", 'qwen3:14b')
BOUNDARY_MODEL = os.getenv("BOUNDARY_MODEL", 'qwen3:14b')
GROUP_MODEL = os.getenv("GROUP_MODEL", 'qwen3:14b')

# 뉴스 분석
IMPORTANCE_MODEL = os.getenv("IMPORTANCE_MODEL", 'gemma3:12b')
SUMMARY_MODEL = os.getenv("SUMMARY_MODEL", 'gemma3:12b')
VALIDATION_MODEL = os.getenv("VALIDATION_MODEL", 'gemma3:12b')
RETRY_MODEL = os.getenv("RETRY_MODEL", 'gemma3:12b')

# 검색 및 AI Agent
EMBEDDING_MODEL = os.getenv("EMBEDDING_MODEL", 'bge-m3')
MCP_AGENT_MODEL = os.getenv("MCP_AGENT_MODEL", 'qwen3:14b')
