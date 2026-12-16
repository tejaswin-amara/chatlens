# ChatLens & SPARK PA — 2026–2027 Even Semester (T05) Architecture Specification

Version: 2.5.0  
Status: Authoritative Production  
Scope: SPARK PA Daemon (`src/`), ChatLens Web Platform (`chatlens-v2/`), and SQLite Integration Bridge (`spark.db`)

---

## 1. Executive Summary & Term Overview

The 2026–2027 Even Semester (Trimester-5 / T05) architecture represents a full-duplex, decoupled academic intelligence system serving second-year engineering undergraduates under the Project-Based Learning (PBL) model.

The system bridges raw university Telegram announcements and ERP portal crawls into structured Google Calendar/Tasks mutations, an interactive multi-scope Telegram PA bot, and a full-stack Next.js/FastAPI web platform.

```mermaid
flowchart TD
    subgraph TG["Telegram Network"]
        direction TB
        TG_In["University Course Channels & Groups<br/>(Read-Only MTProto)"]
        TG_User["Student Private Chat<br/>(Natural Language & Commands)"]
    end

    subgraph DAEMON["SPARK PA Daemon (src/)"]
        direction TB
        Telethon["Telethon MTProto Client"]
        Guard["Security Guard & Prompt Injection Detector"]
        Dedupe["SHA-256 Deduplication & Storage<br/>(spark.db: chat_messages)"]
        Parser["Tier-1 Regex & Tier-2 Gemini Extractor"]
        TT_Engine["T05 Timetable Engine<br/>(48 Slots, Period 6 Lunch Invariant)"]
        Decision["Decision State Machine<br/>(dry / confirm / live)"]
        RAG["Knowledge Retriever<br/>(Strict QUOTA-CONSERVE Mode)"]
        RateLimit["Leaky-Bucket Limiter (R-BAN-1 to R-BAN-5)"]
        Bot["Telegram Bot Client<br/>(Multi-Scope setMyCommands)"]
    end

    subgraph ERP["Academic ERP Bridge (src/erp/)"]
        direction TB
        Crawler["Headless ERP Scraper<br/>(Session Recovery & Backoff)"]
        LTPS["Grouped LTPS Calculator<br/>(B85, B75, Hard Detention Lockout)"]
        Marks["Internal Assessment Delta Detector"]
        Outbox["Decoupled Outbox Queue<br/>(spark.db: chatlens_outbox)"]
    end

    subgraph PLATFORM["ChatLens Platform (chatlens-v2/)"]
        direction TB
        API["FastAPI Backend<br/>(Academic Ribbon, Stats, Bunk Sim)"]
        Hybrid["Hybrid RAG Retrieval<br/>(PostgreSQL tsvector + pgvector)"]
        RRF["Reciprocal Rank Fusion (k=60)<br/>& Context Expansion [M-2, M+2]"]
        Celery["Celery Ingestion Worker<br/>(Batch gemini-embedding-001)"]
        WebUI["Next.js 16 Web Dashboard<br/>(Turbopack, Tailwind, Virtualized UI)"]
    end

    TG_In -->|MTProto Read-Only| Telethon
    Telethon --> Guard
    Guard --> Dedupe
    Dedupe --> Parser
    Parser --> TT_Engine
    TT_Engine --> Decision
    Decision --> Outbox

    TG_User <-->|Slash Commands & Open Questions| Bot
    Bot --> RAG
    RAG <--> Dedupe

    Crawler --> LTPS
    Crawler --> Marks
    LTPS --> Outbox
    Marks --> Outbox

    Outbox -->|Decoupled Sync| API
    API --> Hybrid
    Hybrid --> RRF
    RRF --> API
    Celery --> Hybrid
    API <--> WebUI
    Bot --> RateLimit
    RateLimit --> TG_User
```

---

## 2. Timetable T05 Engineering Specifications

The T05 timetable is codified in `data/timetable_T05.toml` and enforced via `src/timetable/__init__.py`.

### 2.1 Term Parameters & Boundaries
- **Term Identifier**: `T05` (Trimester-5, Academic Year 2026–2027).
- **Term Dates**: `02-Nov-2026` to `07-Feb-2027` (`classwork_start`: `04-Nov-2026`).
- **Last Instruction Day**: `28-Jan-2027` (authoritative institutional cutoff for attendance).
- **Detention List Publication**: `29-Jan-2027`.
- **Total Weekly Contact Hours**: 48 periods across Monday through Saturday.

### 2.2 Course Portfolio & LTPS Composition
| Course Code | Name / Acronym | Credits | LTPS Structure | Faculty In-Charge | Rooms (Timetable T05) |
| :--- | :--- | :---: | :---: | :--- | :--- |
| `25CS2207E` | **GENAI** (Generative AI and AI Platform Engineering) | 4 | 2-0-0-8 | LakshmiPrasanna Yeluri | H-005 / HC-15C |
| `25CS2208E` | **CNNP** (Computer Networks and Network Programming) | 3 | 2-0-0-4 | Dasari Alekhya | H006 / H107B / HC-15D |
| `25CS3112E` | **DLAC** (Deep Learning with Accelerated Computing) | 4 | 2-0-0-8 | Anitha Chekuri | H-005 / H107A / H005C / HC-15C |
| `25CS2206E` | **CIS** (Cloud Infrastructure and Services) | 4 | 2-0-2-4 | Divya Priya Degala | H006 / HC-15D / H-107 / H-005 |
| `25UC0037` | **GLBC** (Global Logic Building Contest Practicum) | 0 | 0-0-0-10 | Anitha Chekuri | HC-15C / HC-15D / H-005 |
| `25UC0032E` | **SDG** (Insights to Sustainable Development Goals) | 0 | 1-0-0-0 | Sama Mineesha | H-005 |
| `25SP2108E` | **KABADDI** (Kabaddi) | 0 | 0-0-0-2 | Ediga Raja Gopal | HC-15C |

### 2.3 Extended Period Schedule & Period 6 Invariant
SPARK maps 12 instructional periods (`P1`–`P5`, `P7`–`P13`) with `P6` reserved for lunch:
- **P1**: `08:10 – 09:00`
- **P2**: `09:00 – 09:50`
- **P3**: `10:00 – 10:50`
- **P4**: `10:50 – 11:40`
- **P5**: `11:50 – 12:40`
- **P6**: `12:40 – 13:20` ➔ **STRICT CAMPUS LUNCH BREAK INVARIANT**
- **P7**: `13:20 – 14:10`
- **P8**: `14:20 – 15:10`
- **P9**: `15:10 – 16:00`
- **P10**: `16:10 – 17:00`
- **P11**: `17:00 – 17:50`
- **P12**: `18:00 – 18:50`
- **P13**: `18:50 – 19:40`

> [!IMPORTANT]
> **Period 6 Non-Assignable Invariant**: Period 6 (`12:40–13:20`) is strictly reserved for the university lunch interval. No timetable slots, makeup lectures, or room overrides can ever be assigned to Period 6. The timetable parser rejects any announcement claiming a Period 6 classwork slot.

---

## 3. Hierarchical LTPS Attendance Engine

Attendance in university PBL curricula is multi-modal. A single course code encompasses distinct instructional delivery types:
- **Lecture (L)**: Theory instruction in lecture halls.
- **Tutorial (T)**: Problem-solving and recitation in classrooms.
- **Practical (P)**: Hands-on laboratory experiments and simulation.
- **Skilling (S)**: Industrial application and project mentorship.

### 3.1 Mathematical Formulations
For each course $C$ with components $i \in \{L, T, P, S\}$:
1. **Component Percentage**:
   $$P_i = \frac{A_i}{C_i} \times 100$$
2. **Composite Attendance Percentage**:
   $$P_{\text{composite}} = \frac{\sum_i A_i}{\sum_i C_i} \times 100$$
3. **Safe Bunk Allowance ($B_T$)** for target threshold $T \in \{85\%, 75\%\}$:
   $$B_T = \left\lfloor \frac{\sum_i A_i - \frac{T}{100} \sum_i C_i}{\frac{T}{100}} \right\rfloor$$
4. **Classes Needed to Recover ($m_T$)** when $P_{\text{composite}} < T$:
   $$m_T = \left\lceil \frac{\frac{T}{100} \sum_i C_i - \sum_i A_i}{1 - \frac{T}{100}} \right\rceil$$
5. **Hard Detention Lockout Flag**:
   Let $R_C$ be the maximum remaining classes for course $C$ between the current date and `last_instruction_day` (2027-01-28).
   $$\text{Hard Detention} = \text{True} \iff m_{75} > R_C$$

---

## 4. Decoupled SQLite Outbox Event Contracts

The SPARK PA daemon and ChatLens web platform communicate asynchronously via the `chatlens_outbox` table in `spark.db`. This eliminates direct inter-process coupling and network dependencies.

### Schema: `chatlens_outbox`
```sql
CREATE TABLE IF NOT EXISTS chatlens_outbox (
    event_id TEXT PRIMARY KEY,
    event_type TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at REAL NOT NULL,
    processed_at REAL
);
CREATE INDEX IF NOT EXISTS idx_outbox_unprocessed 
ON chatlens_outbox(created_at) WHERE processed_at IS NULL;
```

### Event Contract Payloads

#### 1. `erp.attendance_update`
Emitted by `src.erp.sync` when attendance changes are detected:
```json
{
  "timestamp": "2026-11-14T20:15:00.000000+05:30",
  "term": "T05",
  "academic_year": "2026-2027",
  "semester_id": "SEM2",
  "deltas_count": 1,
  "deltas": [
    {
      "course_code": "25CS2207E",
      "course_name": "GENAI",
      "component": "Practical",
      "conducted_hours": 18,
      "attended_hours": 16,
      "percentage": 88.89,
      "safe_bunk_85": 0,
      "safe_bunk_75": 2
    }
  ]
}
```

#### 2. `erp.marks_update`
Emitted when new internal assessment grades or scores are published:
```json
{
  "timestamp": "2026-11-14T20:15:00.000000+05:30",
  "term": "T05",
  "course_code": "25CS2208E",
  "course_name": "CNNP",
  "deltas_count": 1,
  "deltas": [
    {
      "assessment_name": "Sem-In Exam 1",
      "max_marks": 25.0,
      "scored_marks": 23.5,
      "status": "PUBLISHED"
    }
  ]
}
```

#### 3. `academic.room_override`
Emitted when an authorized Telegram notice changes a lecture room:
```json
{
  "timestamp": "2026-11-14T08:15:00.000000+05:30",
  "target_date": "2026-11-14",
  "course_code": "25CS3112E",
  "course_name": "DLAC",
  "period": 3,
  "original_room": "H-005",
  "override_room": "HC-15C",
  "source": "[Chat: ECE_Dept, 14 Nov 08:10]"
}
```

---

## 5. Hybrid RAG Semantic Retrieval Engine

ChatLens v2 implements a hybrid dense-sparse search architecture combining lexical precision with vector semantics.

### 5.1 Reciprocal Rank Fusion ($RRF$)
Candidate messages are retrieved concurrently from PostgreSQL:
1. **Dense Retrieval**: `pgvector` Cosine Distance over 768-dimensional `gemini-embedding-001` embeddings (`output_dimensionality=768`).
2. **Sparse Retrieval**: PostgreSQL `tsvector` / `plainto_tsquery` English full-text search with `ts_rank_cd`.

Candidates are merged using the RRF algorithm ($k=60$):
$$RRF(m) = \sum_{S \in \{\text{dense}, \text{sparse}\}} \frac{1}{60 + \text{rank}_S(m)}$$

### 5.2 Context Window Expansion ($[M - 2, M + 2]$)
For the top $K$ fused message candidates, the retrieval engine fetches surrounding messages:
$$\text{Context}(m_i) = \{m_{i-2}, m_{i-1}, m_i, m_{i+1}, m_{i+2}\}$$
Overlapping boundaries are merged and messages are sorted chronologically, preserving conversation flow and eliminating hallucination risk.

---

## 6. Supervisor Stop Protocol & Process Isolation

SPARK PA daemon execution on Windows and Linux enforces deterministic lifecycle control:

1. **Win32 CIM Process Identification**: `Get-CimInstance Win32_Process` filters processes by exact command line (`python.exe -m src.main`), avoiding fragile single-PID or console-window assumptions.
2. **Graceful Stop File Watcher**: `scripts/run_daemon.ps1 -Stop` touches `logs/spark_daemon.stop`. The daemon's async loop polls this file and initiates clean network disconnection, state commits, and rate limiter flushing.
3. **8-Second Drain Window**: The supervisor waits up to 8.0s for clean exit. If any PID remains alive after the deadline, it escalates to `Stop-Process -Force`.
4. **Startup Debounce**: Startup notifications enforce a mandatory 900-second (15-minute) cooldown stored in SQLite `meta` (`daemon_startup_debounce`), preventing alert storms across restarts.
5. **Multi-Scope Telegram Bot Commands**: `DEFAULT_BOT_COMMANDS` are explicitly pushed to Telegram across three scopes:
   - `BotCommandScopeDefault`
   - `BotCommandScopeAllPrivateChats`
   - `BotCommandScopeChat` (direct owner ID)
