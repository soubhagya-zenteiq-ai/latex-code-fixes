# LaTeX Content Generation Service - Migration LLD

> This document will show how the implementation will move from the legacy
> Pub/Sub worker to the future Kafka/Redis/`latexmk` worker.
>
> It will combine the current code shape, the production issues, the migration
> plan, and the target architecture into one implementation-oriented reference.

---

## 1. Codebase Map

### 1.1 Current State Files

The current-state codebase will be described by:

- `app/services/pubsub_consumer_service.py`
- `app/services/latex_generator.py`
- `app/services/pdf_compiler.py`
- `app/services/dlq/dlq_publisher.py`
- `app/infra/clients/pubsub.py`
- `app/infra/clients/gcs_client.py`
- `app/models/pubsub.py`
- `app/prompts/base_latex_prompt.md`
- `app/prompts/sample.tex`

### 1.2 Future State Files

The future-state codebase will be described by:

- `app/services/kafka_consumer_service.py`
- `app/infra/clients/kafka_client.py`
- `app/infra/clients/storage_client.py`
- `app/infra/clients/redis.py`
- `app/infra/clients/mongodb.py`
- `app/infra/clients/openai_client.py`
- `app/services/latex_generator.py`
- `app/services/pdf_compiler.py`
- `app/schemas/latex.py`
- `app/main.py`

---

## 2. Current State Design

### 2.1 Consumer Model

The current consumer will:

- subscribe to Pub/Sub
- receive callback-based delivery
- bridge into asyncio with `run_coroutine_threadsafe`
- keep `_processed_message_ids` in memory
- keep `_failed_concepts` in memory
- keep `_dlq_concepts` in memory
- ACK success messages
- NACK retryable failures
- publish DLQ envelopes on threshold breach

### 2.2 Current Retry Logic

The retry path will work like this:

1. message arrives
2. payload will be decoded and validated
3. if generation fails, retry counter will increment
4. if retry counter will be below 3, the message will be NACKed
5. if retry counter will hit 3, the message will be sent to DLQ and ACKed

This design will be simple, but it will lose state on restart and will not
scale horizontally.

### 2.3 Current Compilation Logic

The current compiler will:

- create a temporary directory
- copy theme assets into it
- write a `.tex` file
- run `pdflatex` twice
- read the produced PDF bytes
- upload `.tex` and `.pdf` to GCS

The double-pass compilation will be the main CPU cost and will be a scaling
pain point.

### 2.4 Current Storage Logic

The current storage path will be GCS only. The compiler will push generated
artifacts directly into GCS paths based on actor, course, and concept IDs.

---

## 3. Problems to Fix

The production issues document will imply the following engineering changes:

- in-memory dedupe will be replaced by Redis NX keys
- in-memory retry counters will be replaced by Redis TTL counters
- `MAX_CONCURRENT_TASKS` will be made configurable
- `pdflatex` will be replaced by `latexmk`
- GCS upload failures will need to be isolated from the expensive compile step
- DLQ growth will need metrics
- OpenAI failures will need rate-limit-aware retry handling
- prompt length will need token-budget checks

---

## 4. Future State Implementation

### 4.1 Boot Flow

`app/main.py` will:

1. create Kafka, storage, OpenAI, MongoDB, and Redis clients
2. connect all clients
3. ensure MongoDB indexes
4. create the Kafka consumer service
5. start the polling loop as a background task
6. expose health, readiness, and metrics endpoints

### 4.2 Kafka Consumer

`KafkaConsumerService` will:

- call `connect_consumer(topic=settings.KAFKA_CONCEPT_TOPIC, group_id=...)`
- poll via `consumer.getmany(timeout_ms=..., max_records=...)`
- create tasks behind a semaphore
- protect against task saturation
- use Redis NX keys for duplicate suppression
- use Redis counters for retry tracking
- update MongoDB status before and after processing
- publish to `latex.completed`, `latex.retry`, or `latex.dlq`
- commit offsets in all terminal branches

### 4.3 Retry and DLQ Semantics

The future retry flow will be explicit and durable:

- first failure -> increment Redis retry key and publish to `latex.retry`
- second failure -> repeat the same flow
- third failure -> publish to `latex.dlq`, clear retry state, commit offset

This will ensure poison messages will not pin a partition.

### 4.4 Message Identity

The future idempotency key will be derived from:

- `concept_id`
- topic
- partition
- offset

This will make a retry-resistant unique delivery identity across replicas.

### 4.5 LLM Generation

`LatexGeneratorService` will continue to:

- load `base_latex_prompt.md`
- build a user prompt from concept data
- optionally inject regeneration feedback
- call the LLM
- normalize markdown fences and escaped newlines

The future prompt will preserve the existing slide structure constraints and
will continue to avoid `\\subtitle`.

### 4.6 Compilation

`PDFCompilerService` will:

- validate obvious malformed LaTeX
- create a temp workspace
- copy assets into the workspace
- run `latexmk -pdf`
- enforce a 30-second timeout
- upload `.tex` and `.pdf` through `StorageClient`

### 4.7 Storage

`StorageClient` will:

- use MinIO in development
- use GCS in production
- return a `minio://...` or `gs://...` style path string
- keep the caller blind to backend-specific details

### 4.8 MongoDB

MongoDB will be updated with:

- concept status
- generated file paths
- timestamps
- failure reason when needed

If the course or concept will not exist, the implementation will create a
skeleton record so the worker will self-heal instead of failing permanently.

---

## 5. Configuration Migration

### 5.1 Current Config Model

The legacy config will rely on Pub/Sub naming and GCS-centric settings.

### 5.2 Future Config Model

The future config will add or keep these settings:

- `KAFKA_BOOTSTRAP_SERVERS`
- `KAFKA_CONSUMER_GROUP`
- `KAFKA_CONCEPT_TOPIC`
- `KAFKA_PROCESSED_TOPIC`
- `KAFKA_RETRY_TOPIC`
- `KAFKA_DLQ_TOPIC`
- `MONGODB_URI`
- `MONGODB_DATABASE`
- `REDIS_URL`
- `MINIO_ENDPOINT`
- `MINIO_BUCKET_NAME`
- `GCP_BUCKET_NAME`
- `ENVIRONMENT`
- `ENVIRONMENT_LOCAL`
- `MAX_CONCURRENT_TASKS`
- `MAX_RETRY_COUNT`
- `IDEMPOTENCY_TTL_SECONDS`
- `RETRY_TTL_SECONDS`
- `KAFKA_POLL_TIMEOUT_MS`

### 5.3 Environment Mapping

| Environment | Storage | LLM | Broker |
|---|---|---|---|
| Development | MinIO | NVIDIA NIM or `sample.tex` fallback | Kafka |
| Staging | GCS | NVIDIA NIM | Kafka |
| Production | GCS | NVIDIA NIM | Kafka |

---

## 6. Topic Migration

### 6.1 Current Topics

The legacy Pub/Sub topic set will include:

- `concept-generation-queue`
- `concept-latex-generation-queue`
- `concept-latex-generation-processed-queue`
- `concept-validation-queue`
- `concept-final-compile-queue`
- `concept-tts-queue`
- `course-aggregation-queue`

### 6.2 Future Topics

The future Kafka topic set will include:

- `latex.requested`
- `latex.completed`
- `latex.retry`
- `latex.dlq`

### 6.3 Topic Sizing

Recommended partition sizing will be:

| Topic | Partitions |
|---|---|
| `latex.requested` | 12 |
| `latex.retry` | 12 |
| `latex.completed` | 6 |
| `latex.dlq` | 3 |

---

## 7. Error Handling and Recovery

### 7.1 Current State

The current state will rely on Pub/Sub ACK/NACK and in-memory retry logic.

### 7.2 Future State

The future state will rely on:

- Redis-backed retry counters
- Kafka offset commits
- DLQ envelopes with failure metadata
- manual or replay-based reprocessing for retry-topic messages

### 7.3 Timeout and Backpressure

The future state will enforce:

- max concurrency via semaphore
- 30-second `latexmk` timeout
- bounded task creation
- consumer lag based scaling

---

## 8. Observability

The future implementation will expose:

- `/health` for all service clients
- `/ready` for critical dependencies
- `/consumer/metrics` for worker runtime state

Logs will include:

- concept ID
- course ID
- offset identity
- retry count
- error type

These details will make replay and incident analysis easier.

---

## 9. Migration Checklist

The implementation changes will include:

1. replace Pub/Sub client wiring with Kafka client wiring
2. replace callback consumer with polling consumer
3. persist retry state in Redis
4. persist idempotency state in Redis
5. replace `pdflatex` with `latexmk`
6. wrap storage behind one client
7. ensure MongoDB indexes on boot
8. add explicit DLQ envelopes
9. keep the message contract stable for upstream callers

---

## 10. Summary

The current-state design will explain the legacy worker, the problem sections
will explain why the migration will be necessary, and the future-state design
will explain the Kafka-based implementation the project will move toward. The
new implementation will keep the same payload contract while making retries,
scale, and observability much more production-friendly.
