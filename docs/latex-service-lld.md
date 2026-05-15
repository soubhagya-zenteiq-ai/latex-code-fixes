# LaTeX Content Generation Service - Low Level Design (LLD)

> This document will show the system in two layers:
> - **Current state**: the legacy Pub/Sub implementation from `trash/LLD.md`
> - **Future state**: the upgraded Kafka/Redis/`latexmk` implementation described in `docs/`
>
> The intent will be to explain how the code will evolve, not just what the end state will look like.

---

## 1. Module View

### 1.1 Current State Modules

The legacy implementation will be organized around these concepts:

- `ConceptConsumerService` for Pub/Sub callback consumption
- `LatexGeneratorService` for prompt building and OpenAI calls
- `PDFCompilerService` for `pdflatex` compilation
- `DLQPublisher` for dead-letter publishing
- `PubSubClient` and `GCSClient` for infrastructure access

### 1.2 Future State Modules

The upgraded implementation will use:

- `KafkaClient` for producer and consumer lifecycle
- `KafkaConsumerService` for polling-based message processing
- `LatexGeneratorService` for prompt building and model calls
- `PDFCompilerService` for `latexmk` compilation
- `StorageClient` for MinIO / GCS abstraction
- `MongoDBClient` and `RedisClient` for durable state management

```text
app/
├── main.py
├── api/v1/routes/latex.py
├── core/config.py
├── infra/clients/{kafka_client,mongodb,openai_client,redis,storage_client}.py
├── schemas/latex.py
└── services/{kafka_consumer_service,latex_generator,pdf_compiler}.py
```

---

## 2. Boot and Shutdown Flow

### 2.1 Current State

The legacy worker will:

1. initialize Pub/Sub, OpenAI, and GCS clients
2. start a callback-driven consumer
3. keep the loop alive with a heartbeat coroutine
4. stop by unsubscribing and draining tasks

### 2.2 Future State

The upgraded worker will:

1. create Kafka, storage, OpenAI, MongoDB, and Redis clients
2. connect each client in FastAPI lifespan
3. ensure MongoDB collections and indexes
4. start a Kafka polling task
5. stop by draining tasks and closing clients

This boot sequence will make startup and shutdown deterministic.

---

## 3. API Layer

### 3.1 Current State API

The legacy API surface will expose:

- `GET /health`
- `GET /ready`
- `GET /consumer/metrics`
- `POST /api/v1/latex/generate`

### 3.2 Future State API

The upgraded API surface will keep the same endpoints, but the backing implementation will change to match the Kafka worker and the unified storage client.

The synchronous `POST /api/v1/latex/generate` route will remain a test and smoke path, not the primary production flow.

---

## 4. Data Contracts

### 4.1 Concept Input

The request schema will continue to carry:

- `course_id`
- `concept_id`
- `actor_id`
- `concept_data`
- optional `regeneration`
- optional `feedback`

### 4.2 `ConceptData` Fields

The concept payload will continue to include:

- title
- description
- estimated duration
- learning objectives
- content points
- prerequisites
- next concepts
- tags
- bloom level
- difficulty
- domain

### 4.3 Current State Message Shape

The legacy Pub/Sub message will flow into the consumer, which will parse JSON, validate concept data, and then process it immediately.

### 4.4 Future State Message Shape

The Kafka message will keep the same business payload shape, but it will be processed through:

- Redis idempotency checks
- Redis retry counters
- MongoDB state updates
- Kafka success / retry / DLQ publishing

---

## 5. Consumer Logic

### 5.1 Current State Consumer

The legacy `ConceptConsumerService` will:

- subscribe to Pub/Sub
- receive messages on a callback thread
- bridge into the asyncio loop
- keep an in-memory set of processed message IDs
- keep an in-memory retry map and DLQ set
- ACK on success
- NACK on retryable failure
- publish to the DLQ on threshold breach

### 5.2 Future State Consumer

The upgraded `KafkaConsumerService` will:

- poll `latex.requested` with `consumer.getmany()`
- spawn bounded tasks behind a semaphore
- use Redis NX keys for idempotency
- use Redis TTL keys for retry counting
- publish to `latex.completed`, `latex.retry`, or `latex.dlq`
- always commit offsets in terminal branches

### 5.3 Retry Semantics

The current-state retry mechanism will depend on in-memory counters and Pub/Sub redelivery.

The future-state retry mechanism will depend on Redis counters and Kafka offset commits.

This will ensure retries will survive pod restarts and will behave consistently across replicas.

### 5.4 DLQ Semantics

The current-state DLQ path will wrap the original payload in a DLQ envelope and publish it to a Pub/Sub DLQ topic.

The future-state DLQ path will publish to Kafka `latex.dlq` with these fields:

- original message
- error details
- retry count
- failed-at timestamp
- offset key

---

## 6. LLM Generation Flow

### 6.1 Current State

The generator will:

1. load `app/prompts/base_latex_prompt.md`
2. build a user prompt from concept data
3. call the model
4. strip markdown fences
5. hand the LaTeX string to the compiler

### 6.2 Future State

The generator will keep the same high-level flow, but the prompt will be aligned to the current production rules:

- no `\subtitle`
- course information frame instead of subtitle abuse
- explicit compilation safety rules
- `ahamx-bodhi` template usage
- optional regeneration feedback

The future-state generator will still be synchronous inside the OpenAI SDK wrapper unless it is later moved to a threaded or async wrapper.

---

## 7. Compilation Flow

### 7.1 Current State Compiler

The legacy compiler will:

- create a temp directory
- copy LaTeX assets
- write a `.tex` file
- run `pdflatex` twice
- upload `.tex` and `.pdf` to GCS
- use a 60-second timeout per pass

### 7.2 Future State Compiler

The upgraded compiler will:

- create a temp directory
- copy LaTeX assets
- validate obvious malformed LaTeX
- run `latexmk -pdf`
- upload `.tex` and `.pdf` through `StorageClient`
- use a 30-second timeout per compilation job

This will remove the double-pass waste and will better control CPU usage.

---

## 8. Storage Layer

### 8.1 Current State

The legacy storage path will be GCS only.

### 8.2 Future State

The upgraded storage layer will switch by environment:

- development -> MinIO
- production -> GCS

The returned path strings will follow the same concept directory structure:

```text
{actor_id}/{course_id}/concepts/{concept_id}/{concept_id}.tex
{actor_id}/{course_id}/concepts/{concept_id}/{concept_id}.pdf
```

---

## 9. MongoDB and Redis Responsibilities

### 9.1 Current State

The legacy design will not persist retry state in Redis and will not rely on MongoDB for durable worker idempotency.

### 9.2 Future State

The upgraded design will use:

- Redis for idempotency and retry counters
- MongoDB for course and concept lifecycle state
- startup index bootstrapping so collections and indexes will always exist

The Mongo update path will remain self-healing: if a concept record will be missing, the service will create or patch the record instead of failing forever.

---

## 10. Kafka Configuration

### 10.1 Future Topic Roles

- `latex.requested` -> inbound work queue
- `latex.completed` -> success notifications
- `latex.retry` -> transient failure handoff
- `latex.dlq` -> permanent failure sink

### 10.2 Recommended Partitioning

The future-state deployment will typically use:

- `latex.requested`: 12 partitions
- `latex.retry`: 12 partitions
- `latex.completed`: 6 partitions
- `latex.dlq`: 3 partitions

### 10.3 Consumer Group

All worker pods will share `latex-generator-workers` so Kafka will distribute load automatically.

---

## 11. Reliability Notes

The future design will explicitly fix the current-state issues:

- in-memory deduplication will become Redis NX idempotency
- in-memory retries will become Redis counters with TTL
- Pub/Sub callback delivery will become Kafka polling
- `pdflatex` double-pass will become `latexmk`
- direct GCS-only storage will become a storage facade
- DLQ visibility will improve through structured envelopes and metrics

---

## 12. Current vs Future Summary

| Area | Current State | Future State |
|---|---|---|
| Message broker | Pub/Sub | Kafka |
| Consume model | Callback / streaming pull | Polling / `getmany()` |
| Duplicate handling | In-memory set | Redis NX key |
| Retry handling | In-memory retry count | Redis retry key with TTL |
| DLQ handling | Pub/Sub DLQ | Kafka DLQ with terminal offset commit |
| Compilation | `pdflatex` twice | `latexmk -pdf` |
| Storage | GCS only | MinIO / GCS facade |
| State durability | Weak | Durable across pods |
| Horizontal scaling | Limited | Supported |

---

## 13. Summary

The current-state docs will explain where the system started, and the future-state docs will explain how the system will evolve. The upgraded architecture will keep the same business outcome while making the worker safer, more observable, and far more production-ready.

