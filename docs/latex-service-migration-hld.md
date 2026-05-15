# LaTeX Content Generation Service - Migration HLD

> This document will describe the service as a migration story.
> It will capture:
> - **Current state** from `trash/HLD.md`, `trash/system_flow.md`, `trash/repo_overview.md`, and related docs
> - **Problems** from `trash/production_issues.md`
> - **Migration plan** from `trash/kafka_migration_plan.md`
> - **Future state** from `docs/latex-service-hld.md`

---

## 1. Executive Summary

The LaTeX Content Generation Service will convert concept briefs into compiled
PDF slide decks. In the current state, it will operate as a Pub/Sub-backed
background worker with in-memory retry handling and direct GCS uploads. In the
future state, it will operate as a Kafka-backed worker with Redis-backed
idempotency, Redis-backed retry tracking, `latexmk` compilation, and a unified
storage facade.

The migration will keep the same business goal while fixing the scale issues
that were documented in the production issues analysis.

---

## 2. Current State

The current-state implementation will look like this:

- The upstream orchestrator will publish concept JSON to Pub/Sub.
- `ConceptConsumerService` will receive messages via streaming pull.
- Duplicate checks will live in an in-memory Python set.
- Retry counts and DLQ flags will live in memory.
- `LatexGeneratorService` will call OpenAI-compatible APIs and return a raw
  LaTeX string.
- `PDFCompilerService` will run `pdflatex` twice.
- Generated files will be uploaded to GCS.
- Success notifications will be published to a processed Pub/Sub topic.
- Failed messages will be pushed to a DLQ Pub/Sub topic.

### 2.1 Current Architecture

```text
Orchestrator
  -> Pub/Sub concept-generation-queue
  -> ConceptConsumerService
  -> LatexGeneratorService
  -> PDFCompilerService (pdflatex x2)
  -> GCS
  -> Pub/Sub processed topic / DLQ topic
```

### 2.2 Current Topics

The current state will rely on Pub/Sub topic names documented in
`trash/topics_name.md`, including:

- `concept-generation-queue`
- `concept-latex-generation-queue`
- `concept-latex-generation-processed-queue`
- `concept-validation-queue`
- `concept-final-compile-queue`
- `concept-tts-queue`
- `course-aggregation-queue`

### 2.3 Current Limitations

The current design will have several production issues:

- in-memory idempotency will not survive scaling
- in-memory retry counters will reset on restart
- a fixed concurrency cap of 4 will limit throughput
- `pdflatex` will consume too much CPU and memory
- double-pass compilation will waste compute
- GCS upload failures will throw away expensive work
- Pub/Sub backpressure will be awkward under sustained load

---

## 3. Problem Statement

The production issues analysis will identify the reasons the system will need
to change:

- duplicate processing will happen across pods
- poison messages will loop indefinitely after restarts
- LLM rate limits will create retry storms
- `pdflatex` will cause OOM pressure
- DLQ growth will be hard to observe
- Pub/Sub ACK deadlines will fight with long compilation times
- prompt size will not be budgeted safely

These problems will make the current design fragile under higher load and less
predictable in production.

---

## 4. Migration Goals

The migration will aim to achieve the following:

1. Replace Pub/Sub with Kafka for worker ingestion and result publishing.
2. Move retry and idempotency state into Redis.
3. Replace `pdflatex` double-pass with `latexmk`.
4. Use manual Kafka offset commits instead of ACK/NACK.
5. Add an environment-aware storage facade for MinIO and GCS.
6. Add health, readiness, and metrics endpoints for operational visibility.
7. Ensure MongoDB collections and indexes will be created at startup.
8. Preserve the existing business payload shape so upstream systems will not
   need a large contract rewrite.

---

## 5. Future State

The future-state architecture, as captured in `docs/latex-service-hld.md`, will
look like this:

- Kafka will receive concept requests on `latex.requested`.
- `KafkaConsumerService` will poll messages in batches.
- Redis will hold idempotency keys and retry counters.
- `LatexGeneratorService` will still build prompts and call the LLM.
- `PDFCompilerService` will use `latexmk -pdf`.
- `StorageClient` will choose MinIO in development and GCS in production.
- MongoDB will track concept lifecycle state.
- Kafka will publish success, retry, and DLQ events.

### 5.1 Future Topics

The target topic set will be:

- `latex.requested`
- `latex.completed`
- `latex.retry`
- `latex.dlq`

### 5.2 Future Storage

The target storage layout will remain concept-based:

```text
{actor_id}/{course_id}/concepts/{concept_id}/{concept_id}.tex
{actor_id}/{course_id}/concepts/{concept_id}/{concept_id}.pdf
```

The backend will be selected by environment:

- development -> MinIO
- production -> GCS

---

## 6. System Context

```text
Current state:
Pub/Sub -> callback worker -> pdflatex -> GCS

Future state:
Kafka -> polling worker -> latexmk -> StorageClient

Shared services:
- OpenAI-compatible model endpoint
- MongoDB for state
- Redis for idempotency and retry counters
```

---

## 7. Comparison Table

| Area | Current State | Future State |
|---|---|---|
| Broker | Pub/Sub | Kafka |
| Consumption | Streaming pull callback | Polling with `getmany()` |
| Duplicate handling | In-memory set | Redis NX key |
| Retry handling | In-memory dict / set | Redis retry counter with TTL |
| DLQ handling | Pub/Sub DLQ | Kafka DLQ with terminal commit |
| Compilation | `pdflatex` x2 | `latexmk -pdf` |
| Storage | GCS only | MinIO in dev, GCS in prod |
| Metrics | Minimal | Health, readiness, consumer metrics |
| Scalability | Single worker fragile | Horizontal consumer group scaling |

---

## 8. Migration Plan

The migration will proceed in these broad steps:

1. Introduce Kafka clients and topic config.
2. Rewrite the consumer loop from callbacks to polling.
3. Move duplicate and retry state to Redis.
4. Replace `pdflatex` double-pass with `latexmk`.
5. Replace direct GCS access with the unified storage client.
6. Add MongoDB startup bootstrapping.
7. Preserve message contracts and output schemas.
8. Add operational visibility and clean failure semantics.

---

## 9. Operational Model

The future system will be operated with these principles:

- Kafka lag will be the main scale indicator.
- Redis TTLs will protect against stale retries.
- DLQ events will be durable and inspectable.
- Storage uploads will be isolated from compilation logic.
- Consumer concurrency will be bounded by a semaphore and partitions.

---

## 10. Summary

The migration will keep the same educational content generation goal while
changing almost every operational property of the worker. The current state
will describe where the service started, the problems will explain why it will
change, and the future state will describe the production-ready system it will
become.
