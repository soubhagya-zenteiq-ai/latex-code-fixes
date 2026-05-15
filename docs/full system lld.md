# Content Creator Studio — Low Level Design (LLD)

> Per-file, per-collection, per-topic reference. Companion to [hld.md](hld.md).

---

## 1. Module Map

```
app/
├── main.py                            FastAPI app, lifespan, consumer wiring
├── api/
│   ├── api.py                         Top-level router registration
│   └── v1/routes/
│       ├── blueprint.py               POST /generate, /approve, GET /status
│       ├── course.py                  CRUD over courses collection
│       ├── workflow.py                Per-concept HITL approval engine
│       ├── voice_reference.py         Voice reference upload/list/delete
│       └── content.py                 (entirely commented out — dead route)
├── core/
│   ├── config.py                      Pydantic Settings (AppConfig)
│   └── deps.py                        FastAPI dependency providers
├── infra/clients/
│   ├── mongodb.py                     Motor wrapper + collection accessors
│   ├── pubsub.py                      Pub/Sub publisher + subscriber wrapper
│   ├── gcs_client.py                  GCS upload/download/signed-URL wrapper
│   ├── openai_client.py               OpenAI multi-client wrapper
│   └── redis.py                       Redis async wrapper (UNUSED by this svc)
├── models/                            Pydantic data models (NOT used as
│   │                                  Mongo schemas — Mongo is schemaless
│   │                                  and the CRUD layer writes raw dicts)
│   ├── course.py, chapter.py, module.py, concept.py, voice_reference.py
│   ├── chat.py                        Chat models (unused)
│   ├── enums.py                       Status / Budget / GCS-path constants
│   └── pubsub.py                      Pub/Sub topic & subscription names
├── schemas/                           HTTP request/response Pydantic models
│   ├── agent.py                       AgentRequest, AgentResponse, ApprovalRequest
│   └── voice_reference.py             Voice reference request/response
├── crud/
│   ├── course_crud.py                 courses + chapters + modules + concepts
│   ├── concept_crud.py                concepts (BSON _id based — note)
│   └── voice_reference_crud.py        voice_references
├── services/
│   ├── blueprint_generation_service.py  OpenAI call + course tree creation
│   ├── workflow_service.py              Stage triggers + approvals
│   ├── voice_reference_service.py       Voice ref signed-URL flow
│   ├── content_generation/
│   │   └── concept_processed_consumer_service.py    (LaTeX results)
│   ├── narration_script_generation/
│   │   └── narration_script_process_consumer.py     (Narration results)
│   ├── tts_generation/
│   │   └── tts_generation_processed_consumer.py     (TTS results)
│   ├── video_generation/
│   │   └── video_generation_processed_consumer.py   (Video results)
│   ├── gcs_concept_url/
│   │   └── gcs_concept_files_service.py             (dead — not wired)
│   └── dlq/
│       └── dlq_publisher.py                         DLQ envelope publisher
├── prompts/blueprint_generation/
│   └── blueprint_prompt.md                          System prompt for gpt-4o
└── graph/                                            EMPTY — only .pyc cache
    ├── state/        (orphan __pycache__: course_state.pyc)
    ├── checkpointer/ (orphan __pycache__: mongodb_checkpointer.pyc)
    ├── nodes/        (orphan __pycache__: 6 LangGraph node files)
    └── edges/        (orphan __pycache__: routing.pyc)
```

The `app/graph/` directory has no `.py` source files but does contain stale
`.pyc` files from a previous LangGraph implementation that was removed.
`README.md` still describes the LangGraph design as if it exists. Treat any
LangGraph references in docs/comments as out-of-date.

---

## 2. HTTP API Surface

All routes are mounted under `/api/v1`. The full list:

### 2.1 Blueprint — `/api/v1/blueprint`

| Method | Path | Auth | What it does | Source |
|---|---|---|---|---|
| POST | `/generate` | `X-Actor-UUID` header | Inserts `course_execution_state` row, spawns `asyncio.create_task` to call gpt-4o, returns 200 with `course_id`. | [blueprint.py:21-97](../app/api/v1/routes/blueprint.py#L21) |
| POST | `/approve/{course_id}` | none | Flips `courses.status` + `course_execution_state.status` to `BLUEPRINT_APPROVED`. **No publish.** | [blueprint.py:100-142](../app/api/v1/routes/blueprint.py#L100) |
| GET | `/status/{course_id}` | none | Read-only join of `course_execution_state` + `courses`. | [blueprint.py:145-197](../app/api/v1/routes/blueprint.py#L145) |

`POST /generate` request: `{prompt: string}`. Response:
`{course_id, thread_id, status, message}`. `thread_id` is `f"course-{course_id}"`
and is **never persisted** beyond the initial `course_execution_state` row.
It's a legacy LangGraph field.

When `settings.ENVIRONMENT_LOCAL=True` the route uses a fixed course_id
`632f6bc5-ce3d-492c-9480-490e075b40a6` instead of a fresh UUID
([blueprint.py:25-28](../app/api/v1/routes/blueprint.py#L25)). This makes
local re-runs collide with each other unless the row is deleted between
runs — which is why the route 409s on existing course_id.

### 2.2 Workflow — `/api/v1/workflow`

| Method | Path | What it does |
|---|---|---|
| GET | `/concept/{course_id}/{concept_id}/status` | Returns the concept's current status, stage, progress %, and signed URLs for all known assets (latex, pdf, transcripts ×2, audio, video variants). |
| POST | `/concept/{course_id}/{concept_id}/approve` | The dispatcher: based on the current concept status, calls `WorkflowService.{trigger_latex_generation,approve_latex_content,approve_narration,approve_tts,approve_video}` or `reject_stage`. |
| GET | `/course/{course_id}/concepts` | Per-course summary of every concept's status + progress %. |

Approval payload: `{approved: bool, feedback?: string}`. The dispatcher
logic lives in
[workflow.py:253-389](../app/api/v1/routes/workflow.py#L253) and is the
single most important file for the state machine.

A subtle nuance: when status is `CONCEPT_STARTED`, "approve" actually means
"start LaTeX generation" — not "approve a result". The frontend has to
understand this overloading.

### 2.3 Courses — `/api/v1/courses`

Plain CRUD over the `courses` collection. Notable: `PATCH /{course_id}`
accepts an arbitrary `dict` and `$set`s it onto the doc — there is no
validation. Same for `POST /`. See
[course.py:15-75](../app/api/v1/routes/course.py#L15).

### 2.4 Voice references — `/api/v1/actors/voice/references`

| Method | Path | What it does |
|---|---|---|
| POST | `/batch` | For each of up to 5 requested files: generates `reference_id`, creates voice_references doc with `status=uploaded`, returns signed PUT URL (15 min expiry) for the client to upload directly to GCS. |
| POST | `/batch/complete` | For each reference_id: downloads the WAV, parses with stdlib `wave`, validates mono + duration ∈ [10, 30] s, computes SHA-256, updates doc to `processed` or `rejected`. |
| GET | `/` | Lists voice references owned by the calling actor (most-recent first). |
| DELETE | `/{reference_id}` | Verifies actor ownership, deletes GCS object, deletes Mongo doc. |

The complete-batch endpoint **downloads the file synchronously to the API
pod's memory** to validate it ([voice_reference_service.py:188-193](../app/services/voice_reference_service.py#L188)).
A 30-second WAV at 44.1 kHz mono is ~2.6 MB, so 5 files × 2.6 MB is fine,
but a malicious client could request URLs for larger files and trigger
heavy downloads.

### 2.5 Health — top-level

- `GET /health` and `GET /api/v1/health` — both delegated to `_health_payload`.
- `GET /ready` and `GET /api/v1/ready` — readiness gate on Mongo + Pub/Sub
  + GCS only.

---

## 3. Service Layer

### 3.1 `BluePrintGenerationService` ([blueprint_generation_service.py](../app/services/blueprint_generation_service.py))

Constructor takes the four lifecycle-managed clients (mongodb, pubsub,
openai, gcs). Public methods:

- `generate_blueprint(course_id, actor_id, prompt, grade_level?, subject?)`:
  - Sets execution state → `BLUEPRINT_GENERATING`.
  - In production: calls `gpt-4o` with `temperature=0.3`,
    `response_format={"type":"json_object"}`, parses JSON.
  - In local mode (`ENVIRONMENT_LOCAL=True`): loads from
    `blueprint_from_openai.json` at repo root.
  - Checks `tokens_used > BudgetLimits.MAX_LLM_TOKENS` (50,000); if so,
    flips course to FAILED and bails. **Note:** the local-mode branch sets
    tokens_used=6000 statically.
  - Calls `_extract_concepts_from_blueprint()` to flatten the chapter-
    module-concept tree.
  - Calls `course_crud.create_course_with_structure()` to **insert four
    documents per concept** across courses/chapters/modules/concepts
    (denormalisation).
  - Sets execution state → `BLUEPRINT_GENERATED`.
  - Calls `_save_blueprint_to_gcs()`: writes a `blueprint.md` and one
    `placeholder.txt` per concept.
  - Returns `{success, course_id, total_concepts, status}`.
- `approve_blueprint(course_id)`: only flips state to `BLUEPRINT_APPROVED`.
  No publish, no per-concept fan-out.
- `reject_stage(course_id, concept_id, feedback)`: same logic as
  `WorkflowService.reject_stage` — currently duplicated across both
  classes. The `BluePrintGenerationService` copy is never called.

### 3.2 `WorkflowService` ([workflow_service.py](../app/services/workflow_service.py))

The single producer of the four "generation" Pub/Sub messages.

Public methods (each one writes status, publishes, returns
`{success, concept_id, status}`):

| Method | Pre-state | Post-state | Topic | Message fields |
|---|---|---|---|---|
| `trigger_latex_generation` | any (typically CONCEPT_STARTED) | LATEX_CONTENT_GENERATING | `concept-generation-queue` | course_id, actor_id, concept_id, concept_data{title, description, learning_objectives, estimated_duration}, next_concepts, prerequisites; +regeneration/feedback if hitl_feedback set |
| `approve_latex_content` | LATEX_CONTENT_GENERATED → APPROVED then auto-fwd | NARRATION_GENERATING | (forwards) | (none directly) |
| `trigger_narration_generation` | LATEX_CONTENT_APPROVED | NARRATION_GENERATING | `narration-script-generation-queue` | course_id, actor_id, concept_id, gcs_latex_path, gcs_pdf_path |
| `approve_narration` | NARRATION_GENERATED → APPROVED then auto-fwd | TTS_GENERATING | (forwards) | (none) |
| `trigger_tts_generation` | NARRATION_APPROVED | TTS_GENERATING | `tts-generation-queue` | course_id, actor_id, concept_id, gcs_transcript_path (sourced from `gcs_transcript_path_with_timestamp`) |
| `approve_tts(video_quality)` | TTS_GENERATED → APPROVED then auto-fwd | VIDEO_GENERATING | (forwards) | (none) |
| `trigger_video_generation(video_quality)` | TTS_APPROVED | VIDEO_GENERATING | `video-generation-queue` | course_id, actor_id, concept_id, gcs_pdf_path, gcs_audio_path, gcs_timing_path, gcs_alignment_path, video_quality |
| `approve_video` | VIDEO_GENERATED | VIDEO_APPROVED→COMPLETED | (no publish) | — |
| `reject_stage(feedback)` | LATEX_GENERATED / NARRATION_GENERATED / TTS_GENERATED / VIDEO_GENERATED | (re-trigger of same stage) | same as trigger | — |

The "auto-forward" approvals (`approve_latex_content`, `approve_narration`,
`approve_tts`) are functionally `set status=*_APPROVED` followed by
`trigger_*` of the next stage. The `*_APPROVED` state is therefore very
short-lived. The frontend should treat `*_APPROVED` and `*_GENERATING` of
the next stage as the same event.

### 3.3 Four Consumer Services

All four follow an identical pattern. The differences are only:

| Consumer | Subscribes to | DLQ topic | Success status string | Mongo fields written on success |
|---|---|---|---|---|
| `LatexProcessedConsumerService` | `concept-latex-generation-processed-queue-sub` | `concept-latex-generation-processed-dlq` | `latex_generation_pdf_compiled_completed` | status=LATEX_CONTENT_GENERATED, pdf_generation_status=GENERATED, validation_status=VALIDATED, assets_status.{latex,pdf}=done, gcs_latex_path, gcs_pdf_path |
| `NarrationProcessedConsumerService` | `narration-script-processed-sub` | `narration-script-generation-dlq` | `narration_generation_completed` | status=NARRATION_GENERATED, narration_status=GENERATED, assets_status.transcript=done, gcs_transcript_path_with_timestamp, gcs_transcript_path_without_timestamp |
| `TTSProcessedConsumerService` | `tts-processed-sub` | `tts-processed-dlq` | `tts_generation_completed` | status=TTS_GENERATED, tts_status=GENERATED, assets_status.audio=done, audio, gcs_audio_path, gcs_timing_path, gcs_alignment_path |
| `VideoProcessedConsumerService` | `video-processed-sub` | `video-generation-dlq` | `video_generation_completed` | status=VIDEO_GENERATED, video_status=GENERATED, assets_status.video=done, video, gcs_video_path |

Common skeleton:

1. `start()`: stores running event loop, registers callback, calls
   `pubsub_client.subscriber.subscribe(...)` and sleeps in a 1 s
   `while self._running` loop.
2. Callback fires on Pub/Sub thread → `asyncio.run_coroutine_threadsafe`
   to push back onto event loop.
3. `_process_message()` runs under `Semaphore(4)`. Logic:
   - Skip if `message.message_id` already in `_processed_message_ids` set.
   - Parse JSON; if it fails, publish raw bytes to DLQ + ACK.
   - Skip if `concept_id` already in `_dlq_concepts` set.
   - If `status == "failed"` or `delivery_attempt > 1`, increment retry
     counter; if ≥ `MAX_RETRY_COUNT(3)` or `delivery_attempt > 3`, publish
     to DLQ + ACK.
   - On success status: `$set` the relevant Mongo fields via
     `ConceptCRUD.update_concept(concept_id, ...)`.
   - If Mongo `update_concept` returns None (concept not found), publish
     to DLQ + ACK.
   - Otherwise ACK.
   - On any other exception: NACK (Pub/Sub redelivers).
4. `stop()`: sets flag, awaits in-flight tasks, unsubscribes, clears
   internal sets.

Race conditions and quirks:

- `_processed_message_ids` and `_dlq_concepts` are **unbounded sets in
  memory**. Over time they leak memory for every message id seen. There's
  no LRU eviction.
- With 2 replicas, both pods race to ACK the same message. Pub/Sub guarantees
  at-least-once and exclusive delivery to one streaming-pull lessee at a
  time, but on flow-control rebalances the same message can hit pod B
  after pod A. Pod B's `_processed_message_ids` set has no record, so it
  reprocesses. The Mongo `$set` is idempotent, so this is mostly harmless
  except (a) the status field can be moved backwards if the user already
  approved between deliveries, and (b) DLQ publishes can be duplicated.
- The "concept not found in DB → DLQ" branch hides what is almost always
  a real bug (the worker referenced a deleted concept). It should be a
  loud alert, not a quiet DLQ.

### 3.4 `DLQPublisher` ([dlq/dlq_publisher.py](../app/services/dlq/dlq_publisher.py))

Wraps the original payload in:

```json
{
  "original_message": { ... whatever the worker sent ... },
  "error_details": {
    "error_message": "Max retries exceeded",
    "retry_count": 3,
    "failed_at": "2026-05-13T12:34:56.789",
    "source_subscription": "tts-processed-sub",
    "original_message_id": "1234567890"
  },
  "metadata": {
    "concept_id": "MA-FS-IN-TH-000001",
    "course_id": "uuid...",
    "status": "failed"
  }
}
```

…and publishes it to the DLQ topic with attributes
`concept_id`, `error_type="max_retries_exceeded"`, `source_subscription`.

**Nothing subscribes to any DLQ topic.** Recovery is manual.

### 3.5 `VoiceReferenceService` ([voice_reference_service.py](../app/services/voice_reference_service.py))

Stateless service over `VoiceReferenceCRUD` + `GCSClient`. Used only by
`/api/v1/actors/voice/references` routes. Constants:

- `_UPLOAD_URL_EXPIRY_SECONDS = 900` (15 min PUT URL).
- `_MIN_DURATION_SECONDS = 10.0`, `_MAX_DURATION_SECONDS = 30.0`.

The `complete_batch_upload` step is synchronous and CPU-bound (WAV parse +
SHA-256). For 5 files of 30 s each it's <100 ms total but it's not in a
threadpool — it blocks the event loop.

---

## 4. Pub/Sub Topic & Subscription Catalogue

Source of truth: [app/models/pubsub.py](../app/models/pubsub.py).

Topic names are interpolated with an environment suffix:
- `ENVIRONMENT="dev"` → `-dev`
- `ENVIRONMENT="staging"` → `-stage`
- `ENVIRONMENT="production"` → `""` (no suffix)

The bug in the conditional ([pubsub.py:14-21](../app/models/pubsub.py#L14)) is
that it checks `settings.ENVIRONMENT == "dev"` but the literal type allows
`"development"`, so `ENVIRONMENT=development` yields no suffix (production
topics). The `.env` file in the repo sets `ENVIRONMENT=development`, which
means **local dev will read/write production topics** unless overridden.

### 4.1 Main flow topics (10)

| # | Topic | Subscription | Producer | Consumer |
|---|---|---|---|---|
| 1 | `concept-generation-queue` | `concept-generation-queue-sub` | this svc (`WorkflowService.trigger_latex_generation`) | external LaTeX worker |
| 2 | `concept-latex-generation-processed-queue` | `concept-latex-generation-processed-queue-sub` | external LaTeX worker | this svc (`LatexProcessedConsumerService`) |
| 3 | `narration-script-generation-queue` | `narration-script-generation-queue-sub` | this svc (`WorkflowService.trigger_narration_generation`) | external Narration worker |
| 4 | `narration-script-processed` | `narration-script-processed-sub` | external Narration worker | this svc (`NarrationProcessedConsumerService`) |
| 5 | `tts-generation-queue` | `tts-generation-queue-sub` | this svc (`WorkflowService.trigger_tts_generation`) | external TTS worker |
| 6 | `tts-processed` | `tts-processed-sub` | external TTS worker | this svc (`TTSProcessedConsumerService`) |
| 7 | `video-generation-queue` | `video-generation-queue-sub` | this svc (`WorkflowService.trigger_video_generation`) | external Video worker |
| 8 | `video-processed` | `video-processed-sub` | external Video worker | this svc (`VideoProcessedConsumerService`) |
| 9 | `user-session-data-video-topic` | — | (declared, not used in this svc) | (likely consumed by user-progress svc) |
| 10 | `dlt-zip-topic` | — | (declared, not used in this svc) | (legacy) |

### 4.2 DLQ topics (10)

For every main topic above:

| # | DLQ topic | DLQ subscription | Publisher (this svc) |
|---|---|---|---|
| 1 | `concept-generation-queue-dlq` | `concept-generation-queue-dlq-sub` | (none — outbound) |
| 2 | `concept-latex-generation-processed-dlq` | `concept-latex-generation-processed-dlq-sub` | `LatexProcessedConsumerService` |
| 3 | `narration-script-generation-queue-dlq` | `narration-script-generation-queue-dlq-sub` | (none — outbound) |
| 4 | `narration-script-generation-dlq` | `narration-script-generation-dlq-sub` | `NarrationProcessedConsumerService` |
| 5 | `tts-generation-queue-dlq` | `tts-generation-queue-dlq-sub` | (none — outbound) |
| 6 | `tts-processed-dlq` | `tts-processed-dlq-sub` | `TTSProcessedConsumerService` |
| 7 | `video-generation-dlq` | `video-generation-dlq-sub` | (none — outbound) |
| 8 | `video-processed-dlq` | `video-processed-dlq-sub` | `VideoProcessedConsumerService` |
| 9 | `video-progress-postgres-dlq` | `video-progress-postgres-dlq-subscription` | (declared, unused) |
| 10 | `video-progress-redis-dlq` | `video-progress-redis-subscription-deadletter` | (declared, unused) |

### 4.3 Pub/Sub config

From [app/infra/clients/pubsub.py:20-42](../app/infra/clients/pubsub.py#L20):

| Setting | Value | Notes |
|---|---|---|
| Publisher batch max_messages | 1000 | |
| Publisher batch max_bytes | 10 MB | |
| Publisher batch max_latency | 0.01 s (10 ms) | |
| Publisher timeout | 30 s | per `future.result(timeout=...)` |
| Subscriber max_messages | 100 | overridden per-consumer to 4 |
| Subscriber max_bytes | 10 MB | |
| Subscriber ack_deadline | 60 s | publisher-side default, not the actual subscription ack-deadline which is set in GCP |
| Retry max_retries | 3 | publisher only |
| Backoff base | 1 s, doubles | max 60 s |

And from [app/models/pubsub.py:99-106](../app/models/pubsub.py#L99):

| Setting | Value |
|---|---|
| MAX_DELIVERY_ATTEMPTS | 5 (intended for GCP-side DLQ config) |
| ACK_DEADLINE_SECONDS | 10 |
| MESSAGE_RETENTION_DURATION | 7 days |

### 4.4 Message schemas (canonical)

#### Outbound to workers

`concept-generation-queue` (LaTeX):
```json
{
  "course_id": "<uuid>",
  "actor_id": "<uuid>",
  "concept_id": "MA-FS-IN-TH-000001",
  "concept_data": {
    "title": "Fourier Series Introduction",
    "description": "...",
    "learning_objectives": ["...", "..."],
    "estimated_duration": "15 minutes"
  },
  "next_concepts": ["MA-FS-IN-TH-000002"],
  "prerequisites": [],
  "regeneration": true,             // only present on retry
  "feedback": "Too advanced..."     // only present on retry
}
```
Attributes (Pub/Sub headers): `course_id`, `concept_id`.

`narration-script-generation-queue`:
```json
{
  "course_id": "<uuid>",
  "actor_id": "<uuid>",
  "concept_id": "MA-FS-IN-TH-000001",
  "gcs_latex_path": "gs://.../content.tex",
  "gcs_pdf_path":   "gs://.../preview.pdf"
}
```

`tts-generation-queue`:
```json
{
  "course_id": "<uuid>",
  "actor_id": "<uuid>",
  "concept_id": "MA-FS-IN-TH-000001",
  "gcs_transcript_path": "gs://.../transcript_with_timestamps.json"
}
```

`video-generation-queue`:
```json
{
  "course_id": "<uuid>",
  "actor_id": "<uuid>",
  "concept_id": "MA-FS-IN-TH-000001",
  "gcs_pdf_path":       "gs://.../final.pdf",
  "gcs_audio_path":     "gs://.../audio.mp3",
  "gcs_timing_path":    "gs://.../timing.json",
  "gcs_alignment_path": "gs://.../alignment.json",
  "video_quality":      ["480p"]
}
```

#### Inbound from workers

`concept-latex-generation-processed-queue` — success:
```json
{
  "course_id": "<uuid>",
  "concept_id": "MA-FS-IN-TH-000001",
  "status":     "latex_generation_pdf_compiled_completed",
  "tex_gcs_path": "gs://.../content.tex",
  "pdf_gcs_path": "gs://.../preview.pdf"
}
```
…or failure: `{course_id, concept_id, status:"failed", error_message:"..."}`.

`narration-script-processed` — success:
```json
{
  "course_id": "<uuid>",
  "concept_id": "MA-FS-IN-TH-000001",
  "status":     "narration_generation_completed",
  "gcs_transcript_path_without_timestamp": "gs://.../transcript.txt",
  "gcs_transcript_path_with_timestamp":    "gs://.../transcript_ts.json"
}
```

`tts-processed` — success:
```json
{
  "course_id": "<uuid>",
  "concept_id": "MA-FS-IN-TH-000001",
  "status":     "tts_generation_completed",
  "gcs_audio_path":     "gs://.../audio.mp3",
  "gcs_timing_path":    "gs://.../timing.json",
  "gcs_alignment_path": "gs://.../alignment.json"
}
```

`video-processed` — success:
```json
{
  "course_id": "<uuid>",
  "concept_id": "MA-FS-IN-TH-000001",
  "status":     "video_generation_completed",
  "gcs_video_path": "gs://.../video_480p.mp4"
}
```
or `gcs_video_path` as a dict `{ "480p": "gs://...", "720p": "gs://...", ... }`
(the `build_video_variant_urls` GCS helper accepts both forms).

#### DLQ envelope — see §3.4.

---

## 5. MongoDB Collections & Documents

Database name: `settings.MONGODB_DATABASE` (`MONGO_DB_NAME=skolarx` in `.env`).
All docs include `created_at` and `updated_at` timestamps stamped by the
CRUD layer.

### 5.1 `courses`

Logical PK: `course_id` (UUIDv4 string, generated server-side).

Inserted by `CourseCRUD.create_course_with_structure()` after blueprint
generation. Fields actually written by this service:

```jsonc
{
  "_id":              ObjectId,
  "course_id":        "uuid",
  "course_name":      "Generative AI: …",
  "description":      "…",
  "actor_id":         "uuid",
  "status":           "BLUEPRINT_GENERATED",   // CourseStatus
  "chapter_ids":      ["<chapters._id stringified>", ...],
  "total_chapters":   2,
  "total_modules":    4,
  "total_concepts":   4,
  "llm_tokens_used":  6234,
  "completed_at":     ISODate("..."),          // only on COMPLETED
  "created_at":       ISODate("..."),
  "updated_at":       ISODate("...")
}
```

Indexes declared (but not guaranteed applied — see HLD §6.1):
- `{course_id: 1}` unique
- `{actor_id: 1}`
- `{status: 1}`
- `{updated_at: -1}`
- `{concepts.concept_id: 1}`  ← refers to an embedded array that doesn't
  exist in this collection (the concepts are in their own collection); index
  will be created but useless.
- `{concepts.status: 1}` — same problem.
- `{completed_at: 1}` with `expireAfterSeconds=7776000` (90 days) — DANGER.

### 5.2 `chapters`

Logical PK: `chapter_id` (LLM-generated string, e.g. `CHAP-001`).

```jsonc
{
  "_id":               ObjectId,
  "chapter_id":        "CHAP-001",
  "chapter_number":    1,
  "chapter_name":      "GenAI Organizational Context",
  "version":           "v1.0",
  "status":            "complete",
  "duration_hours":    3.0,
  "chapter_overview":  "...",
  "chapter_level_competency": "...",
  "primary_skills_developed": [
    { "skill_name": "...", "proficiency_target": "..." }
  ],
  "genai_connections": ["...", "..."],
  "total_modules":     1,
  "total_concepts":    6,
  "prerequisite_chapter_ids": [],
  "next_chapter_id":   "CHAP-002",
  "course_id":         "uuid",
  "module_ids":        ["<modules._id stringified>", ...],
  "created_at":        ISODate("..."),
  "updated_at":        ISODate("...")
}
```

No indexes declared in `ensure_collections_and_indexes` for this collection.

### 5.3 `modules`

Logical PK: `module_id` (LLM-generated, e.g. `MOD-1.1`).

```jsonc
{
  "_id":              ObjectId,
  "module_id":        "MOD-1.1",
  "module_number":    "1.1",
  "module_name":      "GenAI Organizational Context",
  "version":          "v1.0",
  "status":           "complete",
  "duration_minutes": 180,
  "module_description": "...",
  "module_skills":    ["...", "..."],
  "total_concepts":   6,
  "prerequisite_module_ids": [],
  "next_module_id":   "MOD-1.2",
  "course_id":        "uuid",
  "chapter_id":       "CHAP-001",
  "concept_ids":      ["<concepts._id stringified>", ...],
  "created_at":       ISODate("..."),
  "updated_at":       ISODate("...")
}
```

No indexes declared.

### 5.4 `concepts`

Logical PK: `concept_id` (LLM-generated, e.g. `MA-FS-IN-TH-000001`).
**Note:** there are TWO CRUD classes that operate on this collection with
contradictory PK assumptions:

- `app/crud/course_crud.py` (`CourseCRUD.update_concept`) keys off
  `{concept_id: <string>}`.
- `app/crud/concept_crud.py` (`ConceptCRUD.update_concept`) keys off
  `{_id: ObjectId(concept_id)}` — i.e. it treats the caller's
  `concept_id` argument as the Mongo `_id`.

The consumer services use `ConceptCRUD.update_concept`, so the
`concept_id` field arriving in worker messages must actually be the
ObjectId of the document. Looking at the producer
([workflow_service.py:67-92](../app/services/workflow_service.py#L67))
it sends the **string concept_id** (e.g. `MA-FS-IN-TH-000001`) so this
is a real bug: `ObjectId("MA-FS-IN-TH-000001")` raises `InvalidId` and
`ConceptCRUD.update_concept` will catch it and return `None`, which the
consumers interpret as "concept not found" and DLQ.

The workaround in production today must be that the workers are echoing
back the string ObjectId from some earlier handoff — or that this code
path has been silently failing into the DLQ. **This is the single highest
priority bug to verify.**

Concept doc shape:
```jsonc
{
  "_id":                ObjectId,
  "concept_id":         "MA-FS-IN-TH-000001",
  "concept_number":     "1.1.1",
  "concept_name":       "What is Generative AI...",
  "title":              "What is Generative AI...",
  "description":        "...",
  "domain":             "TH",
  "version":            "v1.0",
  "status":             "LATEX_CONTENT_GENERATED",  // ConceptStatus
  "id_components":      { "major":"AI", "subject":"GN", "level":"FN",
                          "domain":"TH", "sequence":"000001" },
  "duration_minutes":   30,
  "blooms_taxonomy":    "B1 (Remember)",
  "difficulty_level":   "L1 (Beginner)",
  "learning_objectives": ["..."],
  "content_description": ["..."],
  "genai_connection":   ["..."],
  "skills_ontology_mapping": [
    { "role":"...", "micro_skills_developed":"...",
      "skill_contribution":"...", "weight": 0.4 }
  ],
  "foundation_model_application": "...",
  "proficiency_level":  "Novice",

  // Asset paths (written by consumers as worker results arrive):
  "gcs_latex_path":     "gs://.../content.tex",
  "gcs_pdf_path":       "gs://.../preview.pdf",
  "gcs_audio_path":     "gs://.../audio.mp3",
  "gcs_transcript_path_with_timestamp": "gs://.../ts.json",
  "gcs_transcript_path_without_timestamp": "gs://.../transcript.txt",
  "gcs_timing_path":    "gs://.../timing.json",
  "gcs_alignment_path": "gs://.../alignment.json",
  "gcs_video_path":     "gs://.../video.mp4",   // or dict of variants

  "assets_status": {
    "latex":      "done|pending|failed",
    "pdf":        "done|pending|failed",
    "audio":      "done|pending|failed",
    "transcript": "done|pending|failed",
    "video":      "done|pending|failed"
  },

  // Sub-status fields written by individual consumers:
  "pdf_generation_status":  "GENERATED|FAILED",
  "validation_status":      "VALIDATED|FAILED",
  "narration_status":       "GENERATED|FAILED",
  "tts_status":             "GENERATED|FAILED",
  "video_status":           "GENERATED|FAILED",

  // HITL fields:
  "hitl_feedback":      "Make it simpler",       // only set on reject
  "error_message":      "Worker said this:...",  // only on failure

  // Course tree links:
  "course_id":          "uuid",
  "chapter_id":         "CHAP-001",
  "module_id":          "MOD-1.1",
  "order":              0,
  "prerequisite_concept_ids": ["..."],
  "next_concept_id":    "...",

  "completed_at":       ISODate("..."),    // set by approve_video
  "created_at":         ISODate("..."),
  "updated_at":         ISODate("...")
}
```

Indexes declared: `concept_id` unique, `course_id`, `status`, `updated_at`.

### 5.5 `course_execution_state`

Logical PK: `course_id`. One row per course; a side-by-side workflow status
tracker that duplicates `courses.status`.

```jsonc
{
  "_id":           ObjectId,
  "course_id":     "uuid",
  "thread_id":     "course-<uuid>",       // legacy LangGraph field
  "actor_id":      "uuid",
  "user_prompt":   "...",
  "status":        "BLUEPRINT_GENERATED",  // CourseStatus
  "current_node":  "blueprint_completed",  // free-form string
  "error":         "...",                  // optional
  "created_at":    ISODate("..."),
  "updated_at":    ISODate("...")
}
```

Not declared in `ensure_collections_and_indexes` at all. No indexes.

### 5.6 `voice_references`

```jsonc
{
  "_id":            ObjectId,
  "reference_id":   "ref_a1b2c3d4e5f6",
  "actor_id":       "uuid",
  "user_id":        "uuid|null",
  "gcs_uri":        "gs://bucket/<actor_id>/voice/references/<reference_id>.wav",
  "reference_text": "...",
  "language":       "en",
  "status":         "uploaded|processed|rejected",
  // Set during /batch/complete:
  "duration_seconds": 22.5,
  "sample_rate":      44100,
  "channels":         1,
  "file_size_bytes":  1985432,
  "audio_hash":       "<sha256 hex>",
  "quality_score":    null,
  "snr_score":        null,
  "created_at":       ISODate("..."),
  "updated_at":       ISODate("...")
}
```

Indexes declared:
- `{reference_id: 1}` unique
- `{actor_id: 1}`
- `{actor_id: 1, status: 1}` compound
- `{actor_id: 1, created_at: -1}` compound

---

## 6. GCS Object Layout

Bucket name from `settings.GCP_BUCKET_NAME`. The service writes:

| Path template | Written by | Content-Type |
|---|---|---|
| `{actor_id}/{course_id}/blueprint.md` | `BluePrintGenerationService._save_blueprint_to_gcs` | text/markdown |
| `{actor_id}/{course_id}/concepts/{concept_id}/placeholder.txt` | same | text/plain |
| `{actor_id}/voice/references/{reference_id}.wav` | client (via signed PUT URL) | wav |

Everything else (`.tex`, `.pdf`, `.txt` narration, `.mp3`, `.mp4`, timing/
alignment JSON) is written by the **external workers** to whatever path
they choose. The path is communicated back through the `*_gcs_path` field
in the processed messages and stored on the concept doc verbatim.

The declared path-template constants in
[models/enums.py:120-136](../app/models/enums.py#L120) — `courses/{course_id}/concepts/{concept_id}/content.tex` etc. —
are **not used by this service's code**. They are aspirational and live as
a coordination contract that may or may not be honoured by the workers.

For reading: `GCSClient` exposes `get_signed_url_for_path()` and a
multi-variant resolver `build_video_variant_urls()` that lists blobs with
the `_480p.mp4` / `_720p.mp4` / `_1080p.mp4` suffix convention. This is the
only place where any path naming is parsed by this service.

---

## 7. Configuration (`AppConfig` in `app/core/config.py`)

| Setting | Source | Default | Used for |
|---|---|---|---|
| `API_V1_STR` | const | `/api/v1` | Router prefix |
| `MONGODB_URI` | env | (required) | Mongo connection |
| `MONGODB_DATABASE` | (env, referenced but not declared) | required | Mongo DB name |
| `GCP_PROJECT_ID` | const/env | `ziq-skolarx-476008` | Pub/Sub + GCS |
| `GCP_BUCKET_NAME` | env | required | GCS |
| `GCP_CONFIGURATION` | env | (path) | Path to service-account JSON |
| `OPENAI_API_KEY` | env | required | OpenAI |
| `HEADER_ACTOR_ID` | const | `X-Actor-UUID` | Tenancy header |
| `ENVIRONMENT` | env | `production` | Pub/Sub suffix (see §4 bug) |
| `ENVIRONMENT_LOCAL` | env | False | Skip OpenAI in `/generate` |
| `IS_DEVELOPMENT` | env | False | (read but not branched on) |
| `BACKEND_CORS_ORIGINS` | env | (set, but CORS uses `*`) | Logged-only |
| `ENABLE_REDIS` / `ENABLE_PUBSUB` / `ENABLE_POSTGRES` | env | True | Declared, not branched on |
| `REDIS_URL`, `POSTGRES_URL_SYNC` | env | (local default) | Not used by this service today |

The `AppConfig` class extends `lib.core.config.Settings` (external common
lib) so additional fields may be inherited.

`configuration.json` at repo root holds the GCP service account JSON
(`type: service_account, project_id, private_key, …`). It is loaded
synchronously by `load_pubsub_config()` and also used as the credentials
file for `GCSClient` and for service-account-based authentication when
making Pub/Sub publisher/subscriber clients.

---

## 8. Lifecycle (FastAPI `lifespan`)

```python
# app/main.py:32-96
async def lifespan(app_: FastAPI):
    # 1. Construct clients (no I/O):
    app_.state.redis    = RedisClient()         # unused by handlers
    app_.state.mongodb  = MongoDBClient()
    app_.state.pubsub   = PubSubClient()
    app_.state.gcs      = GCSClient()
    app_.state.openai   = OpenAIClient()

    # 2. Connect (parallel? NO — sequential awaits):
    await app_.state.mongodb.connect()
    await app_.state.pubsub.connect()
    await app_.state.gcs.connect()
    await app_.state.openai.connect()

    # 3. Build consumers, start each as a long-lived asyncio task:
    app_.state.concept_processed_consumer  = LatexProcessedConsumerService(...)
    app_.state.narration_processed_consumer = NarrationProcessedConsumerService(...)
    app_.state.tts_processed_consumer       = TTSProcessedConsumerService(...)
    app_.state.video_processed_consumer     = VideoProcessedConsumerService(...)

    app_.state.consumer_tasks = [
        asyncio.create_task(<each consumer>.start()),
    ]

    yield   # serve traffic

    # 4. Graceful shutdown:
    await asyncio.gather(<each consumer>.stop(), return_exceptions=True)
    for t in consumer_tasks: t.cancel() if not t.done()
    await asyncio.gather(*consumer_tasks, return_exceptions=True)
    await openai.close(); await gcs.close(); await pubsub.close(); await mongodb.close()
```

Notes:
- `MongoDBClient.connect()` does **not** call `ensure_collections_and_indexes()`.
  Indexes are not guaranteed.
- `app_.state.redis` is never `.connect()`'ed nor `.close()`'d. It's dead
  state.
- Failures during `connect()` propagate and abort startup; the pod will
  CrashLoopBackOff until the dependency recovers.

---

## 9. Tests

[tests/unit/test_approve_endpoint.py](../tests/unit/test_approve_endpoint.py)
exists (not read here); the only fixture file
[tests/unit/conftest.py](../tests/unit/conftest.py) is also present.
There are no integration tests. CI ([`.github/workflows/ci.yaml`](../.github/workflows/ci.yaml))
runs pytest + ruff + mypy.

---

## 10. Cross-References

- HLD: [hld.md](hld.md)
- Production-readiness gaps: [production-readiness.md](production-readiness.md)
- Kafka migration: [kafka-migration-plan.md](kafka-migration-plan.md)
- Legacy/aspirational design: [implementation.md](implementation.md),
  [flow_prompt.md](flow_prompt.md), [topics_name.md](topics_name.md),
  [blueprint_prompt.md](blueprint_prompt.md)

