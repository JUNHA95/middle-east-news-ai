# System Architecture

## 1. 설계 목적

중동 뉴스의 수집부터 사건 분석, 데이터 저장, 검색 및 답변 생성까지 자동화하는 로컬 AI 시스템입니다.

다음 원칙을 기반으로 설계했습니다.

- 데이터 수집 및 분석과 사용자 질의 처리를 분리합니다.
- AI 모델을 기능별로 구분하여 사용합니다.
- 기사 원문과 AI가 생성한 분석 결과를 구분하여 관리합니다.
- 검증된 사건 분석 결과를 브리핑 및 벡터 검색에 활용합니다.
- MCP를 통해 데이터 시스템과 AI 클라이언트를 분리합니다.
- 특정 기사, 사건, 국가, 날짜 및 처리 결과를 하드코딩하지 않습니다.
- 단계별 실행 상태를 관리하고 실패 시 재처리할 수 있도록 구성합니다.

## 2. 전체 아키텍처

```mermaid
flowchart TD
    subgraph INPUT["데이터 수집"]
        A["Al Jazeera Arabic RSS"]
        B["Al Jazeera English RSS"]
        A --> C["Python RSS Collector"]
        B --> C
    end

    subgraph PROCESS["데이터 처리"]
        D["중동 관련 기사 판별"]
        E["개별 사건 추출"]
        F["사건 경계 검증"]
        G["사건 후보 검색"]
        H["동일 사건 판단 및 그룹화"]
        I["중요도 평가"]
        J["한국어 요약"]
        K["요약 검증 및 재생성"]
        D --> E --> F --> G --> H --> I --> J --> K
    end

    subgraph MODEL["AI 모델 실행 환경"]
        Q["Qwen3 14B"]
        GE["Gemma3 12B"]
        BG["BGE-M3"]
        OL["Ollama"]
        LC["LangChain"]
        LC --> OL
        OL --> Q
        OL --> GE
        OL --> BG
    end

    subgraph STORAGE["데이터 저장"]
        DB[("SQLite")]
    end

    subgraph SEARCH["조회 및 검색"]
        T1["날짜별 기사 조회"]
        T2["일일 브리핑"]
        T3["과거 뉴스 벡터 검색"]
        T4["사건 상세 조회"]
    end

    subgraph CLIENT["사용자 질의"]
        MCP["MCP Server"]
        AG["Local AI Agent"]
        CL["Claude Desktop"]
        U["사용자"]
        U --> AG
        U --> CL
        AG <--> MCP
        CL <--> MCP
    end

    C --> DB
    C --> D
    D --> LC
    E --> LC
    F --> LC
    H --> LC
    I --> LC
    J --> LC
    K --> LC
    G --> BG
    H --> DB
    K --> DB

    DB --> T1
    DB --> T2
    DB --> T3
    DB --> T4

    T1 --> MCP
    T2 --> MCP
    T3 --> MCP
    T4 --> MCP
    T3 --> BG
```

전체 시스템은 크게 두 가지 실행 흐름으로 구분됩니다.

1. 데이터 생산: RSS 수집부터 사건 분석 및 벡터 저장까지 수행합니다.
2. 데이터 활용: 저장된 데이터를 검색하고 사용자 질문에 답변합니다.

사용자 질문이 들어올 때마다 전체 뉴스 분석을 다시 수행하지 않습니다.

## 3. 데이터 처리 파이프라인

실행 진입점은 `run_pipeline.py`입니다.

최초 설치 시 `python -m core.init_db`로 DB를 초기화해야 합니다. DB 상위 디렉터리가 없는 경우 실행 잠금 획득 전에 초기화 안내와 함께 종료합니다. 상위 디렉터리가 존재하는 경우 실행 잠금을 획득한 후 DB 파일의 존재 여부를 검사합니다.

파이프라인 실행 과정에서 초기화되지 않은 운영 DB를 자동으로 생성하지 않습니다.

| 실행 단계 | 입력 | 처리 도구 및 모델 | 출력 |
|---|---|---|---|
| collect_arabic | 아랍어 RSS | Python, urllib.request, ElementTree | 아랍어 기사 |
| collect_english | 영어 RSS | Python, urllib.request, ElementTree | 영어 기사 |
| classify_arabic | 아랍어 기사 | Qwen3:14b, Ollama | 중동 관련 여부 |
| classify_english | 영어 기사 | Qwen3:14b, Ollama | 중동 관련 여부 |
| process_event_units | 중동 관련 기사 | Qwen3:14b, BGE-M3 | 추출 사건 및 사건 그룹 |
| rank_events | 사건 그룹 | Gemma3:12b | 중요도 점수 및 판단 이유 |
| summarize_events | 중요도 기준 충족 사건 | Gemma3:12b | 한국어 요약 |
| validate_events | 요약 및 사건 근거 | Gemma3:12b | 검증 결과 |
| retry_events | 검증 실패 사건 | Gemma3:12b | 재생성 및 재검증 결과 |
| news_briefing | 검증된 사건 | Python, SQLite | 날짜별 브리핑 |
| index_events | 검증된 사건 제목 및 요약 | BGE-M3, SQLite | 검색용 벡터 |

기사, 사건, 분석 결과 및 검색 벡터는 SQLite에 저장되며 필요한 후속 단계에서 조회합니다. 브리핑 단계는 저장된 검증 완료 사건을 조회하여 출력하고, 벡터 인덱싱 단계는 사건 제목과 요약을 이용하여 검색 벡터를 생성합니다.

기본 파이프라인은 11개 처리 단계로 구성됩니다. 자동 실행에서는 수집 및 관련성 판별을 공통으로 실행하고, 처리 대상 날짜가 여러 개인 경우 사건 추출부터 브리핑까지 날짜별로 반복합니다. 벡터 인덱싱은 마지막에 공통으로 실행합니다.

### 3.1 뉴스 수집

관련 파일:

- `collectors/rss_collect.py`
- `collectors/english_rss_collect.py`

입력:

- Al Jazeera Arabic RSS
- Al Jazeera English RSS

처리:

- RSS 데이터 요청 및 파싱
- 기사 제목, 설명, 발행 시각 및 원문 URL 추출
- 기존 기사와 중복 여부 확인

출력:

- 아랍어 RSS 기사 데이터
- 영어 RSS 기사 데이터

기사 전문을 크롤링하지 않으며 RSS에서 제공하는 정보를 저장합니다.

### 3.2 중동 관련 기사 판별

관련 파일:

- `processing/classify_arabic.py`
- `processing/classify_english.py`

모델: Qwen3:14b

입력:

- 아직 관련 여부가 판정되지 않은 기사

처리:

- 기사 제목과 설명을 기반으로 중동 관련 여부 판단
- 판단 결과를 원본 기사와 연결하여 저장

출력:

- 중동 관련 기사 판정 결과

고정된 국가명이나 키워드 목록만으로 기사를 필터링하지 않고 LLM의 문맥 판단을 활용합니다.

### 3.3 사건 추출 및 경계 검증

관련 파일:

- `processing/process_event_units.py`
- `processing/extract_events.py`
- `processing/source_evidence.py`
- `processing/validate_event_boundaries.py`
- `processing/verify_event_boundaries.py`
- `processing/store_event_boundaries.py`
- `processing/run_event_boundary_pipeline.py`

모델: Qwen3:14b

하나의 기사에 여러 사건이 포함될 수 있으므로 기사 전체를 하나의 사건으로 간주하지 않습니다.

```mermaid
flowchart TD
    A["중동 관련 기사"] --> C["개별 사건 추출"]
    C --> D["사건별 원문 근거 연결"]
    D --> E["사건 간 경계 판단"]
    E --> F["경계 판단 검토"]
    F --> H["추출 사건 저장"]
```

추출 사건에는 사건 제목, 관련 사실 및 RSS 원문 근거가 연결됩니다.

사건 간 경계 판단은 동일 사건, 다른 사건 또는 판단 불확실 상태를 구분합니다.

원문 근거는 실제 RSS 제목과 설명에서 가져오며, 근거 식별자를 통해 추출 결과와 연결합니다.

동일한 원본과 처리 정책으로 이미 추출된 사건은 저장된 결과를 재사용할 수 있습니다.

원본 내용이 변경되어 기존 추출 결과와 충돌할 가능성이 있는 경우에는 검토 대상으로 관리합니다.

### 3.4 사건 후보 검색 및 그룹화

관련 파일:

- `grouping/common.py`
- `grouping/embedding_cache.py`
- `grouping/batch_judge.py`
- `grouping/decision_cache.py`
- `grouping/plan_extracted_events.py`
- `grouping/save_event_assignments.py`
- `grouping/event_membership.py`

사용 모델:

- BGE-M3: 의미적으로 유사한 사건 후보 검색
- Qwen3:14b: 실제 동일 사건 여부 판단

```mermaid
flowchart TD
    A["새로 추출된 사건"] --> B["사건 임베딩"]
    B --> C["기존 사건과 코사인 유사도 비교"]
    C --> D["후보 사건 그룹 선택"]
    D --> E["Qwen3 일괄 동일 사건 판단"]
    E --> F{"확실한 단일 그룹 존재"}
    F -->|예| G["기존 그룹에 추가"]
    F -->|아니오| H["독립 그룹 생성"]
    G --> I["그룹 저장 및 분석 상태 갱신"]
    H --> I
```

벡터 유사도는 비교할 후보를 줄이는 데 사용합니다.

유사도가 높다는 이유만으로 동일 사건으로 확정하지 않고 Qwen3가 사건의 구체적인 내용을 비교하여 판단합니다.

영어와 아랍어 기사에서 추출한 사건도 비교 대상에 포함합니다.

복수의 그룹과 일치하거나 판단이 불확실한 경우에는 독립 그룹을 생성합니다.

이는 서로 다른 사건을 잘못 병합하여 정보가 혼입되는 위험을 줄이기 위한 정책입니다. 대신 동일 사건이 여러 그룹으로 분리될 가능성이 있습니다.

임베딩과 사건 비교 결과를 캐싱하여 반복적인 모델 호출을 줄입니다.

### 3.5 중요도 평가

관련 파일:

- `processing/rank_events.py`

모델: Gemma3:12b

입력:

- 사건 그룹 및 해당 사건의 관련 사실

처리:

- 사건의 중요도를 1~5점으로 평가
- 평가 이유 생성
- 중요도 기준 충족 여부 확인

출력:

- 사건별 중요도 점수 및 판단 이유

기본 중요도 기준은 5점 만점에 4점 이상이며, `--min-importance` 실행 옵션을 통해 변경할 수 있습니다.

기준에 미달하는 사건도 원본 및 사건 데이터는 유지하지만 주요 뉴스 요약 및 검색 인덱싱 대상에서는 제외합니다.

### 3.6 한국어 요약 및 검증

관련 파일:

- `processing/summarize_events.py`
- `processing/validate_events.py`
- `processing/retry_events.py`
- `core/event_repository.py`
- `core/analysis_state.py`

모델: Gemma3:12b

```mermaid
flowchart TD
    A["중요도 기준 충족 사건"] --> B["사건별 관련 사실 조회"]
    B --> C["한국어 요약 생성"]
    C --> D["요약 검증"]
    D --> E{"검증 통과"}
    E -->|예| F["검증된 분석 결과 저장"]
    E -->|아니오| G["오류 내용 기반 재생성"]
    G --> H["재검증"]
    H -->|통과| F
    H -->|실패| I["브리핑 및 검색 대상 제외"]
```

요약과 검증은 전체 기사가 아닌 대상 사건의 범위에 맞춰 수행합니다.

다른 사건의 내용이 섞이지 않도록 사건별 관련 사실을 구성하여 모델에 전달합니다.

검증에 실패한 요약은 오류 내용을 반영하여 재생성하고 다시 검증합니다.

최종 검증을 통과하지 못한 사건은 주요 뉴스 브리핑과 벡터 검색 대상에서 제외합니다.

생성과 검증에 동일한 모델 계열을 사용하므로 공통된 판단 오류가 발생할 수 있습니다.

이 과정은 내부 근거 기반 검증이며 외부 자료를 이용한 독립적인 사실 확인은 아닙니다.

### 3.7 날짜별 브리핑

관련 파일:

- `search/news_briefing.py`

사용 도구: Python, SQLite

입력:

- 날짜 조건
- 중요도 조건
- 검증된 사건 분석 결과

처리:

- 조건에 맞는 사건 조회
- 한국어 요약 및 출처 구성

출력:

- 날짜별 주요 뉴스 브리핑

이미 생성된 분석 결과를 사용하므로 브리핑 조회를 위해 새로운 요약 모델 호출을 수행하지 않습니다.

### 3.8 벡터 인덱싱

관련 파일:

- `search/index_events.py`
- `search/embedding.py`

모델: BGE-M3

입력:

- 검증된 사건의 대표 제목 및 한국어 요약

처리:

- 제목과 요약을 결합
- 임베딩 생성
- 벡터와 임베딩 모델 정보 저장

출력:

- 사건별 검색 벡터

사건의 분석 결과가 변경되면 기존 검색 벡터를 무효화하고 새로운 분석 결과에 맞춰 인덱싱합니다.

현재 임베딩 모델과 저장된 벡터의 모델 정보가 일치하는지 확인하여 서로 다른 모델의 벡터가 혼용되는 것을 방지합니다.

## 4. 데이터베이스 설계

사용 기술: SQLite

데이터베이스는 원본 기사, 관련 여부, 추출 사건, 사건 그룹, 분석 결과 및 검색 벡터를 구분하여 관리합니다.

### 4.1 주요 테이블

| 테이블 | 역할 |
|---|---|
| articles | 아랍어 RSS 기사 데이터 |
| english_articles | 영어 RSS 기사 데이터 |
| arabic_relevance | 아랍어 기사 관련 여부 |
| english_relevance | 영어 기사 관련 여부 |
| extracted_news_events | 기사에서 추출한 개별 사건 |
| event_boundary_decisions | 사건 간 경계 판단 |
| event_extraction_reviews | 추출 결과 검토 상태 |
| news_event_groups | 동일 사건 그룹 |
| news_extracted_event_members | 추출 사건과 그룹의 연결 |
| news_event_importance | 사건 중요도 |
| news_event_summaries | 한국어 요약 |
| news_event_validation | 요약 검증 결과 |
| news_event_refresh | 사건 분석 갱신 상태 |
| news_event_embeddings | 과거 뉴스 검색용 벡터 |
| extracted_event_embeddings | 사건 후보 검색용 임베딩 캐시 |
| event_pair_cache | 사건 비교 결과 캐시 |
| deferred_event_assignments | 그룹 배정 보류 상태 및 재처리 조건 관리 |

위 표는 주요 테이블을 정리한 것이며 전체 테이블 목록은 아닙니다.

현재 기본 그룹화 정책에서는 판단이 불확실한 사건을 독립 그룹으로 생성합니다.

### 4.2 데이터 연결 구조

```mermaid
flowchart TD
    A["원본 기사"] --> B["중동 관련 여부"]
    A --> C["추출 사건"]
    C --> D["사건 그룹 소속 관계"]
    D --> E["사건 그룹"]
    E --> F["중요도"]
    E --> G["한국어 요약"]
    E --> H["검증 결과"]
    E --> I["분석 갱신 상태"]
    E --> J["검색 벡터"]
    C --> K["RSS 원문 근거"]
```

원본 기사 한 건에서 여러 사건이 추출될 수 있습니다.

하나의 사건 그룹에는 여러 기사에서 추출한 사건이 연결될 수 있습니다.

추출 사건은 하나의 사건 그룹에만 소속되도록 관리합니다.

원본 기사와 추출 사건을 분리하여 동일 기사에 포함된 서로 다른 사건의 정보를 구분합니다.

### 4.3 데이터 안전성

관련 파일:

- `core/database.py`
- `core/execution_lock.py`
- `core/analysis_state.py`
- `core/event_workset.py`

주요 보호 방식:

- SQLite 외래 키 검사 활성화
- 트랜잭션 기반 데이터 저장
- 중복 실행 방지를 위한 실행 잠금
- 읽기 전용 조회와 쓰기 작업 분리
- 모델 호출 이후 저장 대상 데이터의 변경 여부 확인
- 사건 그룹 갱신 시 기존 분석 결과의 유효성 관리

새로운 사건이 기존 그룹에 추가되면 해당 그룹의 분석 갱신 상태를 변경합니다.

갱신 대상 사건의 분석이 완료되기 전에는 이전 분석 결과가 최신 결과로 노출되지 않도록 관리합니다.

## 5. LLM 호출 구조

관련 파일:

- `core/config.py`
- `core/llm_client.py`
- `.env.example`
- `mcp_server/ollama_client.py`

### 5.1 모델별 역할

| 모델 | 역할 |
|---|---|
| Qwen3:14b | 관련 기사 판별, 사건 추출, 경계 판단, 그룹화 판단, 로컬 Agent |
| Gemma3:12b | 중요도 평가, 요약, 검증 및 재생성 |
| BGE-M3 | 사건 후보 검색 및 과거 뉴스 의미 기반 검색 |

모델별 설정은 환경 변수와 공통 설정 모듈에서 관리합니다.

`core/config.py`는 다음 공통 설정도 관리합니다.

| 설정 | 역할 |
|---|---|
| OLLAMA_BASE_URL | 로컬 Ollama 기본 접속 주소 |
| OLLAMA_CHAT_URL | LLM 호출 주소 |
| OLLAMA_EMBED_URL | 임베딩 호출 주소 |
| OLLAMA_TAGS_URL | 자동 실행 전 Ollama 연결 확인 주소 |
| KST | 한국 시간 기준 날짜 처리 |
| DB_PATH | 운영 데이터베이스 경로 |

기본 Ollama 포트는 11434이며, 기본 DB 경로는 `data/aljazeera_news.db`입니다. DB 경로는 `NEWS_DB_PATH`로 변경할 수 있습니다.

### 5.2 LangChain 적용 범위

```mermaid
flowchart LR
    A["데이터 처리 모듈"] --> B["core/llm_client.py"]
    B --> C["LangChain ChatOllama"]
    C --> D["Ollama"]
    D --> E["로컬 LLM"]
    E --> D --> C --> B --> A
```

LangChain의 ChatOllama 인터페이스를 공통 LLM 호출 모듈에 적용했습니다.

기존 처리 단계의 프롬프트와 JSON 결과 처리 구조는 유지하면서 모델 호출 방식을 공통화했습니다.

현재 LangChain 적용 범위는 데이터 처리 단계의 LLM 호출입니다.

로컬 MCP Agent의 모델 호출과 BGE-M3 임베딩 호출에는 기존 전용 클라이언트 구조를 유지합니다.

전체 파이프라인 실행을 LangChain이나 LangGraph가 제어하는 구조는 아닙니다.

## 6. 실행 상태 관리 및 실패 복구

관련 파일:

- `run_pipeline.py`
- `core/pipeline_result.py`
- `core/execution_log.py`
- `core/execution_lock.py`
- `search/pending_dates.py`

### 6.1 단계별 실행 상태

| 상태 | 의미 |
|---|---|
| SUCCESS | 처리 대상 작업 정상 완료 |
| NO_WORK | 처리 대상 없음 |
| PARTIAL | 일부 작업 성공 및 일부 미완료 |
| FAILED | 작업 실패 |
| SKIPPED | 실행 생략 |
| BLOCKED | 선행 단계 문제로 실행 제한 |

각 처리 단계는 단순 종료 코드뿐 아니라 처리 건수와 실패 여부를 포함한 구조화된 실행 결과를 반환합니다.

하위 Python 프로세스를 실행할 때 `PYTHONUTF8=1`과 `PYTHONIOENCODING=utf-8`을 전달합니다. Windows의 기본 문자 인코딩 환경에서도 영어·아랍어·한국어 처리 결과를 안정적으로 출력하기 위한 설정입니다.

실행 결과에는 성공, 실패, 미처리 및 생략 건수가 포함됩니다.

### 6.2 자동 실행 흐름

```mermaid
flowchart TD
    A["run_pipeline.py"] --> B["영어 및 아랍어 기사 수집"]
    B --> C["중동 관련 여부 판별"]
    C --> D["처리 대상 날짜 탐색"]
    D --> E["날짜별 사건 추출 및 그룹화"]
    E --> F["날짜별 중요도 및 요약 처리"]
    F --> G["검증 및 재생성"]
    G --> H["날짜별 브리핑"]
    H --> I["검색 벡터 인덱싱"]
    I --> J["전체 실행 결과 반환"]
```

자동 실행 시 현재 날짜뿐 아니라 이전에 처리하지 못한 기사와 분석 대상 날짜도 탐색합니다.

실패 유형과 단계 간 의존 관계에 따라 후속 단계의 실행 가능 여부를 판단합니다.

이미 완료된 작업은 가능한 범위에서 재사용하고 미완료 작업을 다시 처리합니다.

검증에서 최종 탈락한 사건은 자동 실행 때마다 동일한 분석을 무한 반복하지 않도록 관리합니다.

### 6.3 정기 실행

관련 파일:

- `run_scheduled.py`
- `run_scheduled.bat`

Windows 작업 스케줄러와 연결할 수 있는 실행 프로그램을 제공합니다.

자동 실행 프로그램은 Ollama 연결 가능 여부를 확인한 후 전체 파이프라인을 실행하고 결과를 로그에 기록합니다.

Windows 작업 스케줄러의 등록과 실행 시간은 사용자 환경에 맞게 설정해야 합니다.

DB 쓰기 작업의 실행 잠금은 현재 Windows 전용입니다. macOS에서 전체 파이프라인과 정기 실행을 지원하려면 실행 잠금의 호환성 개선 및 실제 환경 검증이 필요합니다.

## 7. 뉴스 검색 구조

### 7.1 날짜별 기사 조회

관련 파일: `search/news_by_date.py`

기사 발행 시각을 한국 시간 기준으로 처리하고 요청 날짜에 해당하는 중동 관련 RSS 기사 목록을 조회합니다.

중요도 평가 및 요약 여부와 관계없이 관련 기사 조회가 가능합니다.

### 7.2 주요 뉴스 브리핑 조회

관련 파일: `search/news_briefing.py`

요청 날짜와 중요도 조건에 맞는 검증된 사건 요약 및 출처를 조회합니다.

### 7.3 과거 뉴스 의미 기반 검색

관련 파일:

- `search/search_history.py`
- `search/embedding.py`
- `search/similarity.py`

```mermaid
flowchart LR
    A["사용자 검색 질문"] --> B["BGE-M3 질문 임베딩"]
    C["SQLite 사건 검색 벡터"] --> D["코사인 유사도 비교"]
    B --> D
    D --> E["관련성 상위 사건 선택"]
    E --> F["요약 및 출처 조회"]
    F --> G["검색 결과"]
```

검색 과정:

1. 질문과 검색 조건을 입력받습니다.
2. 검색 가능한 사건과 저장된 벡터를 조회합니다.
3. BGE-M3를 이용해 질문을 벡터로 변환합니다.
4. 질문 벡터와 사건 벡터의 코사인 유사도를 비교합니다.
5. 관련성이 높은 상위 사건을 선택합니다.
6. 해당 사건의 분석 결과 및 출처를 반환합니다.

현재 SQLite에 저장한 벡터를 직접 비교하는 구조이며 별도의 벡터 데이터베이스나 HNSW 인덱스를 사용하지 않습니다.

별도의 Reranker 모델도 사용하지 않습니다.

### 7.4 사건 상세 조회

관련 파일: `search/event_details.py`

사건 그룹 ID를 기준으로 중요도, 요약, 검증 상태 및 연결된 원문 근거를 조회합니다.

RSS 원문 근거와 기사 URL을 함께 제공하여 AI가 생성한 요약의 근거를 확인할 수 있도록 합니다.

## 8. MCP 아키텍처

관련 파일:

- `mcp_server/server.py`
- `mcp_server/input_validation.py`
- `mcp_server/output_models.py`
- `mcp_server/error_handling.py`
- `mcp_server/resources.py`

MCP 서버는 저장된 뉴스 데이터에 접근할 수 있는 공통 인터페이스를 제공합니다.

통신 방식은 표준 입출력(stdio)입니다.

### 8.1 MCP Tool

| Tool | 입력 | 출력 |
|---|---|---|
| search_news_by_date | 날짜 범위, 조회량 | 중동 관련 RSS 기사 목록 |
| get_daily_briefing | 날짜 범위, 중요도, 조회량 | 검증된 주요 사건 요약 |
| search_news_history | 검색 질문, 날짜 및 중요도 조건, Top-K | 의미적으로 관련된 사건 |
| get_event_details | 사건 그룹 ID | 상세 분석 및 원문 근거 |

MCP Tool별 필수 입력과 선택 입력은 다음과 같습니다.

| MCP Tool | 필수 입력 | 선택 입력 |
|---|---|---|
| `search_news_by_date` | `target_date` | `end_date`, `limit` |
| `get_daily_briefing` | `target_date` | `min_importance`, `end_date`, `limit` |
| `search_news_history` | `query` | `top_k`, `start_date`, `end_date`, `min_importance` |
| `get_event_details` | `group_id` | 없음 |

도구별 역할을 구분하여 AI가 질문의 목적에 맞는 기능을 선택할 수 있도록 설계했습니다.

입력값을 검증하고 반환 데이터의 구조를 Pydantic 모델로 관리합니다.

조회 도구는 읽기 전용이며 새로운 뉴스 수집이나 사건 분석을 실행하지 않습니다.

단, 과거 뉴스 의미 기반 검색에서는 질문 임베딩 생성을 위한 Ollama 호출이 필요합니다.

### 8.2 MCP Resource

| Resource | 역할 |
|---|---|
| news://schema | 데이터 구조 및 출처 처리 안내 |
| news://importance | 중요도 평가 기준 안내 |
| news://limitations | 데이터 및 분석의 한계 안내 |

Resource는 AI 클라이언트가 시스템의 특성과 한계를 이해하는 데 필요한 참고 정보를 제공합니다.

## 9. 로컬 AI Agent

관련 파일:

- `mcp_server/agent.py`
- `mcp_server/client.py`
- `mcp_server/routing_guard.py`
- `mcp_server/ollama_client.py`
- `mcp_server/answer_validation.py`

모델: Qwen3:14b

```mermaid
flowchart TD
    A["사용자 자연어 질문"] --> B["Qwen3 도구 선택"]
    B --> C["라우팅 및 입력 조건 검토"]
    C --> D["MCP Tool 실행"]
    D --> E["조회 결과 및 출처 식별번호 구성"]
    E --> F["Qwen3 답변 생성"]
    F --> G{"답변 및 출처 검증"}
    G -->|통과| H["실제 URL 연결 및 답변 반환"]
    G -->|수정 가능한 오류| I["제한된 답변 재생성"]
    I --> G
    G -->|최종 실패| J["오류 또는 제한된 결과 반환"]
```

주요 제어 기능:

- 도구 선택 및 검색 조건 검토
- 확인되지 않은 사건 ID 사용 제한
- 중복 도구 호출 방지
- 모델 및 도구 호출 횟수 제한
- 조회 출처의 식별번호 관리
- 빈 답변 발생 시 제한된 재생성
- 출처 누락 시 제한된 수정 시도
- 실제 조회된 출처와 답변 출처의 일치 여부 검증

출처 검증은 답변이 실제 조회 자료의 출처를 사용하는지 확인합니다.

답변의 모든 문장이 해당 출처의 내용과 일치하는지까지 자동으로 보증하지는 않습니다.

### 9.1 Skill

관련 파일:

- `mcp_server/skill_selector.py`
- `mcp_server/skill_loader.py`
- `skills/`

Skill은 특정 뉴스 업무의 처리 절차와 출력 기준을 정의한 지침입니다.

BGE-M3를 이용한 질문과 Skill 설명의 유사도 비교 구조를 구현했습니다.

그러나 MCP 단독 방식과 Skill 적용 방식의 비교 평가를 거쳐 현재 기본 운영에서는 Skill을 비활성화했습니다.

기존 Skill 구현은 실험적 기능으로 유지합니다.

## 10. 외부 AI 클라이언트 연동

관련 파일:

- `scripts/setup_claude_mcp.py`
- `mcp_server/server.py`

```mermaid
flowchart LR
    A["사용자"] --> B["Claude Desktop"]
    B <--> C["로컬 MCP Server"]
    C <--> D["SQLite"]
    C <--> E["Ollama / BGE-M3"]
```

Claude Desktop은 로컬 MCP 서버를 실행하고 필요한 뉴스 조회 도구를 선택합니다.

MCP 서버는 기존 SQLite 데이터와 검색 기능을 그대로 제공합니다.

Claude는 조회 결과를 이용해 사용자에게 보여줄 최종 답변을 생성합니다.

이 방식에서는 기존 데이터 수집, 사건 분석, 검증 및 저장 파이프라인을 변경할 필요가 없습니다.

| 구분 | 로컬 AI Agent | Claude Desktop |
|---|---|---|
| 도구 선택 | Qwen3 | Claude |
| 뉴스 조회 | 로컬 MCP | 로컬 MCP |
| 데이터 저장 | SQLite | SQLite |
| 답변 생성 | 로컬 Qwen3 | 외부 Claude 모델 |
| 로컬 Agent 출처 검증 | 적용 | 자동 적용되지 않음 |
| 외부 서비스 사용 | 불필요 | 필요 |

Claude Desktop 연동 시 조회한 뉴스 자료가 외부 서비스로 전달될 수 있습니다.

자동 연결 스크립트는 프로젝트 경로, Python 실행 경로 및 운영체제별 설정 파일 위치를 자동으로 인식합니다.

기존 Claude 설정을 보존하고 변경 전 백업을 생성하며 동일한 설정의 중복 저장을 방지합니다.

Windows 동작을 검증했으며 macOS 실제 연동 검증은 예정되어 있습니다.

## 11. 설계 범위 및 한계

- RSS 제목과 설명을 분석 대상으로 사용하며 기사 전문을 수집하지 않습니다.
- 사건 추출, 그룹화 및 요약은 AI 모델의 판단 오류 가능성을 포함합니다.
- 잘못된 사건 병합을 줄이기 위해 불확실한 사건을 독립 그룹으로 처리하지만 중복 그룹이 발생할 수 있습니다.
- 요약 검증은 내부 근거 기반 판단이며 독립적인 사실 확인은 아닙니다.
- SQLite 벡터 직접 비교 방식의 대규모 데이터 처리 성능은 추가 검증이 필요합니다.
- 외부 MCP 클라이언트는 로컬 Agent의 제어 및 답변 검증 구조를 그대로 사용하지 않습니다.
- 현재 별도의 웹 UI는 구현하지 않았습니다.
- macOS 호환성 및 장기 운영 안정성은 추가 검증이 필요합니다.

## 12. 관련 문서

- [프로젝트 소개 및 설치 방법](../README.md)
- [주요 기술적 난관 및 설계 결정](ENGINEERING_DECISIONS.md)
- [테스트 및 평가 결과](VALIDATION.md)
