# Middle East News AI System

영어·아랍어 중동 뉴스를 자동으로 수집하고, 원문 근거에 기반한 한국어 브리핑과 과거 뉴스 검색을 제공하는 로컬 AI 시스템입니다.

여러 로컬 AI 모델의 역할을 분리하고, MCP를 통해 외부 AI 애플리케이션에서도 저장된 뉴스 데이터를 활용할 수 있도록 설계했습니다.

## 1. 개발 배경 및 목적

아랍어 전공 지식과 AI 기술을 결합하여 중동 뉴스를 지속적으로 수집하고 활용할 수 있는 시스템을 개발했습니다.

중동 관련 전공 학생들이 영어·아랍어 뉴스를 매일 직접 찾아 읽어야 하는 부담을 줄이고, 과거에 발생한 사건도 쉽게 검색할 수 있도록 하는 것이 목적입니다.

주요 개발 목표는 다음과 같습니다.

- 중동 뉴스 수집 및 분석 자동화
- 기사 원문 근거를 활용하는 Evidence-first RAG 구현
- 로컬 AI 모델의 기능별 역할 분담
- 외부 유료 API에 의존하지 않는 데이터 처리
- MCP 기반 데이터 시스템과 AI 애플리케이션의 분리

## 2. 주요 기능

- 영어·아랍어 알자지라 RSS 자동 수집
- 중동 관련 기사 판별
- 기사 내 개별 사건 추출 및 경계 검증
- 동일 사건 그룹화 및 기존 사건 갱신
- 사건 중요도 평가
- 한국어 요약 생성·검증·재생성
- 날짜별 주요 뉴스 브리핑
- 벡터 기반 과거 뉴스 검색
- 사건별 원문 근거 및 출처 조회
- 로컬 AI Agent 기반 자연어 질의
- Claude Desktop 등 MCP 지원 클라이언트 연동
- 단계별 실행 상태 관리 및 실패 대응

## 3. 시스템 구조

### 데이터 수집 및 처리

```mermaid
flowchart TD
    A["영어·아랍어 RSS"] --> B["뉴스 수집"]
    B --> C["중동 관련 기사 판별"]
    C --> D["개별 사건 추출"]
    D --> E["사건 경계 검증"]
    E --> F["사건 후보 검색 및 그룹화"]
    F --> G["중요도 평가"]
    G --> H{"중요도 기준 충족"}
    H -->|충족| I["한국어 요약"]
    H -->|미충족| DB[(SQLite)]
    I --> J["요약 검증"]
    J -->|실패| K["재생성 및 재검증"]
    J -->|통과| L["검증된 사건 정보"]
    K -->|통과| L
    K -->|실패| M["공개 제외"]
    L --> N["브리핑 생성"]
    L --> O["벡터 인덱싱"]
    B --> DB
    C --> DB
    F --> DB
    L --> DB
    DB --> N
    O --> DB
```

### 사용자 질문 및 답변 생성

```mermaid
flowchart TD
    U["사용자 질문"] --> A["로컬 AI Agent"]
    U --> B["Claude Desktop"]
    A <--> M["MCP Server"]
    B <--> M
    M --> T1["날짜별 기사 조회"]
    M --> T2["일일 브리핑"]
    M --> T3["과거 뉴스 의미 기반 검색"]
    M --> T4["사건 상세 조회"]
    T1 --> DB[(SQLite)]
    T2 --> DB
    T3 --> DB
    T4 --> DB
    A --> V["로컬 출처 검증"]
    V --> R["한국어 답변"]
    B --> R
```

데이터 처리와 저장은 로컬에서 수행합니다.

답변 생성은 로컬 Qwen3 모델을 이용하거나 MCP를 통해 Claude Desktop과 같은 외부 AI 애플리케이션에 맡길 수 있습니다.

외부 AI 애플리케이션 사용 시 조회된 뉴스 자료는 해당 서비스에 전달될 수 있으며, 로컬 Agent의 답변 검증 절차가 외부 클라이언트에도 동일하게 적용되는 것은 아닙니다.

## 4. 기술 스택

| 기술 | 역할 |
|---|---|
| Python 3.11 | 데이터 처리 및 자동화 |
| SQLite | 기사, 사건, 분석 결과 및 벡터 저장 |
| Ollama | 로컬 AI 모델 실행 |
| Qwen3 14B | 기사 판별, 사건 추출, 경계 검증, 그룹화 판단, 로컬 Agent |
| Gemma3 12B | 중요도 평가, 한국어 요약, 검증 및 재생성 |
| BGE-M3 | 사건 후보 검색 및 의미 기반 뉴스 검색 |
| LangChain | 데이터 처리 단계의 공통 LLM 호출 인터페이스 |
| MCP | 외부 AI 애플리케이션과 뉴스 시스템 연결 |
| Pydantic 2.14.4 | MCP 입출력 데이터 검증 |
| python-dotenv | 환경 변수 및 모델 설정 관리 |
| unittest | 자동화 테스트 |
| Claude Desktop | 외부 AI 클라이언트 |
| Windows Task Scheduler | 정기 실행을 위한 운영체제 스케줄러 |

## 5. 프로젝트 구조

```text
news_collect/
├── collectors/     # 영어·아랍어 RSS 수집
├── core/           # 설정, DB, LLM 호출, 실행 상태 관리
├── processing/     # 기사 판별, 사건 추출, 요약 및 검증
├── grouping/       # 사건 후보 검색, 그룹화, 캐싱
├── search/         # 브리핑, 벡터 인덱싱 및 검색
├── mcp_server/     # MCP 서버, Agent, 출처 검증
├── scripts/        # Claude Desktop 자동 연결 및 MCP 연결 확인
├── skills/         # 실험적 업무별 지침
├── tests/          # 자동화 테스트
├── docs/           # 설계 및 개발 기록
├── legacy/         # 이전 구현
├── archive/        # 실험용 DB 접근 관리 모듈 (기타 실험 자료 제외)
├── .env.example
├── requirements.txt
├── run_pipeline.py
├── run_scheduled.py
├── run_scheduled.bat
└── README.md
```

운영 데이터베이스, 실제 환경 설정 파일, 로그, 백업 및 개인 자료는 공개 대상에서 제외합니다.

## 6. 설치 및 실행

### 6.1 사전 준비

- Git
- Python 3.11
- Ollama
- 로컬 모델을 실행할 수 있는 충분한 메모리

현재 전체 파이프라인은 Windows 환경에서 검증했습니다.
현재 DB 쓰기 작업의 실행 잠금은 Windows 전용으로 구현되어 있습니다. macOS에서 전체 파이프라인을 실행하려면 실행 잠금의 호환성 개선 및 실제 환경 검증이 필요합니다.

### 6.2 프로젝트 다운로드

```bash
git clone https://github.com/JUNHA95/middle-east-news-ai.git
cd middle-east-news-ai
```

### 6.3 가상환경 및 라이브러리 설치

Windows Git Bash:

```bash
python -m venv .venv-minicheck
source .venv-minicheck/Scripts/activate
python -m pip install -r requirements.txt
```

macOS 설치 명령 예시(실제 호환성 검증 예정):

```bash
python3.11 -m venv .venv-minicheck
source .venv-minicheck/bin/activate
python -m pip install -r requirements.txt
```

### 6.4 로컬 모델 다운로드

Ollama가 설치되어 실행 중인 상태에서 다음 명령을 실행합니다.

```bash
ollama pull qwen3:14b
ollama pull gemma3:12b
ollama pull bge-m3
```

### 6.5 환경 설정

최초 설치 시 `.env` 파일이 없는 경우 실행합니다.

```bash
cp .env.example .env
```

모델 설정은 `.env`와 `core/config.py`를 통해 관리합니다. 적용 우선순위는 환경 변수, `.env`, 코드 기본값 순서입니다.

Ollama 접속 주소와 한국 시간(KST)은 `core/config.py`에서 공통으로 관리합니다.

기본 운영 DB 경로는 `data/aljazeera_news.db`입니다. 별도의 DB를 사용하려면 `NEWS_DB_PATH` 환경 변수로 지정할 수 있으며, 실행 위치에 따른 경로 혼동을 방지하기 위해 절대 경로 사용을 권장합니다.

임베딩 모델을 변경할 경우 기존 검색 벡터와 호환되지 않을 수 있으므로 벡터 재구축이 필요합니다.

### 6.6 데이터베이스 초기화

최초 설치 시 파이프라인 실행 전에 데이터베이스를 초기화합니다.

파이프라인은 초기화되지 않은 운영 DB를 자동으로 생성하지 않습니다. 기존 운영 DB가 있는 경우에는 초기화 명령을 반복 실행할 필요가 없습니다.

```bash
python -m core.init_db
```

### 6.7 뉴스 수집 및 처리

```bash
python -X utf8 -B run_pipeline.py
```

자동 실행용 프로그램:

```bash
python -X utf8 -B run_scheduled.py
```

Windows에서는 `run_scheduled.bat`와 작업 스케줄러를 이용해 정기 실행을 구성할 수 있습니다.

Windows 예약 실행용 배치 파일은 `.venv-minicheck` 가상환경을 기준으로 작성되어 있습니다. 다른 가상환경을 사용하는 경우 배치 파일의 Python 경로를 조정해야 합니다.

실행 시간과 스케줄러 설정은 사용자의 환경에 따라 달라집니다.

## 7. 뉴스 조회 방법

### 7.1 로컬 AI Agent

```bash
python -X utf8 -B -m mcp_server.agent "오늘 중동 주요 뉴스를 알려줘."
```

로컬 Agent는 Qwen3를 이용해 필요한 MCP 도구를 선택하고, 조회한 자료를 기반으로 답변을 생성합니다.

출처 식별번호를 검증하고 실제 기사 URL로 변환합니다.

Skill은 비교 평가를 거쳐 기본 실행에서 비활성화했습니다.

Skill을 선택적으로 적용하려면 다음 명령어를 사용합니다.

```bash
python -X utf8 -B -m mcp_server.agent --skills "오늘 중동 주요 뉴스를 알려줘."
```

### 7.2 Claude Desktop 연결

1. Claude Desktop을 설치하고 실행합니다.
2. 프로젝트의 가상환경을 활성화합니다.
3. 다음 명령을 실행합니다.

```bash
python scripts/setup_claude_mcp.py
```

4. Claude Desktop을 완전히 종료한 후 재실행합니다.
5. 일반 채팅창에서 뉴스 관련 질문을 입력합니다.

자동 설정 스크립트는 프로젝트 경로와 Python 실행 경로를 자동으로 인식합니다. 기존 설정 파일을 백업하고 다른 MCP 서버 및 기타 설정을 유지합니다. `middle-east-news` 서버 설정은 현재 프로젝트와 Python 실행 환경에 맞게 등록하거나 갱신합니다.

Windows에서 설정 생성, 다른 MCP 서버 및 기타 설정 보존, 백업, 중복 실행 및 손상된 설정 파일 보호를 검증했습니다.

macOS 설정 경로도 지원하도록 구현했으나 실제 실행 검증은 예정되어 있습니다.

Claude 이용 가능 여부 및 사용량은 해당 서비스의 정책에 따릅니다.

### 7.3 MCP 서버

MCP 서버를 직접 실행하는 경우:

```bash
python -m mcp_server.server
```

서버는 표준 입출력(stdio) 방식으로 MCP 클라이언트와 통신합니다.

| MCP Tool | 기능 |
|---|---|
| search_news_by_date | 날짜별 중동 관련 기사 조회 |
| get_daily_briefing | 검증된 한국어 뉴스 브리핑 조회 |
| search_news_history | 과거 뉴스 의미 기반 검색 |
| get_event_details | 사건 상세 정보 및 원문 근거 조회 |

뉴스 조회 도구는 읽기 전용으로 동작합니다.

파이프라인을 실행하여 검색 가능한 사건이 저장된 이후 다음 명령으로 실제 MCP 연결 및 네 가지 조회 도구를 검증할 수 있습니다.

```bash
python -X utf8 -B -m scripts.check_mcp_connection
```

검증 스크립트는 저장된 사건 정보를 이용하여 조회 조건을 구성하고, 반환 구조와 출처 및 DB 파일의 변경 여부를 확인합니다.

| MCP Resource | 제공 정보 |
|---|---|
| news://schema | 데이터 구조 및 출처 처리 방식 |
| news://importance | 중요도 평가 기준 |
| news://limitations | 데이터 및 분석의 한계 |

## 8. 검증 결과

Windows 운영 환경 기준:

- 최종 전체 회귀 테스트 213개 통과
- 기존 검증 범위를 보완한 테스트 45개 추가
- 실제 자동 수집 파이프라인 정상 종료
- 별도 신규 설치 환경에서 빈 DB부터 전체 파이프라인 실행 성공
- 신규 설치 환경의 파이프라인 11단계 중 10단계 성공, 1단계 처리 대상 없음
- 실제 MCP stdio 연결 및 Tool 4개 호출 검증 통과
- MCP 조회 전후 테스트 DB 파일 변경 없음 확인
- 운영 DB 무결성 및 외래 키 검사 통과
- 라이브러리 의존성 검사 통과
- Claude Desktop에서 네 가지 MCP 기능에 대응하는 응답 확인
- MCP 자동 연결 스크립트 검증 통과

신규 설치 검증은 동일한 Windows PC에서 공개 대상 파일과 새로운 Python 가상환경 및 DB를 사용하여 수행했습니다. 기존 Ollama 설치 및 모델은 재사용했으며 다른 PC에서의 설치 검증은 수행하지 않았습니다.

Claude Desktop 검증은 실제 응답을 확인한 결과이며, 모든 호출 기록과 DB 원본을 대조한 것은 아닙니다.

자동화 테스트 실행:

```bash
python -X utf8 -B -m unittest discover -s tests
```

## 9. 현재 한계

- 뉴스 수집 대상은 알자지라 영어·아랍어 RSS입니다.
- 기사 전문이 아닌 RSS 제목과 설명을 분석 근거로 사용합니다.
- 서로 다른 사건의 정보 혼입이나 동일 사건의 중복 그룹화 가능성이 있습니다.
- 로컬 모델의 번역 오류, 정보 누락 및 잘못된 판단 가능성이 있습니다.
- 내부 요약 검증은 독립적인 사실 확인을 의미하지 않습니다.
- 출처 식별번호 검증은 답변의 모든 사실관계를 보증하지 않습니다.
- 외부 AI 클라이언트의 답변 품질은 해당 모델에 따라 달라집니다.
- macOS 호환성 및 장기 자동 운영 안정성은 추가 검증이 필요합니다.

## 10. 상세 개발 문서

- [시스템 아키텍처](docs/ARCHITECTURE.md)
- [주요 기술적 난관 및 설계 결정](docs/ENGINEERING_DECISIONS.md)
- [테스트 및 평가 결과](docs/VALIDATION.md)
