# LaTeX Content Generation Service - High Level Design (HLD)

> This document will present the system as an evolution:
> - **Current State**: the legacy Pub/Sub / pdflatex / in-memory design captured in `trash/HLD.md`
> - **Future State**: the Kafka / Redis / `latexmk` design captured in `docs/`
>
> The goal will be to show what the system will be today, what it will become, and what changes will be required to move between the two.

---

## 1. Purpose

The LaTeX Content Generation Service will convert concept briefs into compiled PDF slide decks and will publish lifecycle updates back to the orchestrator.

The service will support two views:

- **Current state**: the existing legacy architecture that used Pub/Sub, in-memory retry state, and `pdflatex` double-pass compilation.
- **Future state**: the Kafka-based architecture that will use Redis-backed safety, `latexmk`, and a unified storage facade.

---

## 2. Current State

The current-state design, as captured in `trash/HLD.md`, will behave like this:

- The orchestrator will publish concept JSON to a Pub/Sub topic.
- The worker will consume via streaming pull and callback-based delivery.
- Duplicate detection will live in memory.
- Retry counters will live in memory.
- Compilation will use two `pdflatex` passes.
- Artifacts will be stored in GCS.
- Success and failure notifications will go back to Pub/Sub.

### 2.1 Current Architecture Summary

```text
Orchestrator -> Pub/Sub -> ConceptConsumerService
                         -> LatexGeneratorService
                         -> PDFCompilerService (pdflatex x2)
                         -> GCS
                         -> Pub/Sub success / DLQ topics
```

### 2.2 Current Limitations

The legacy design will have the following scale issues:

- in-memory idempotency will not scale horizontally
- in-memory retry state will be lost on pod restarts
- `pdflatex` double-pass compilation will waste CPU
- Pub/Sub callback delivery will complicate backpressure
- DLQ handling will be manual and loosely observable

---

## 3. Future State

The future-state design, as described in the upgraded docs and now reflected in the code direction, will behave like this:

- Kafka will replace Pub/Sub as the broker.
- Redis will hold idempotency and retry counters.
- `latexmk` will replace fixed `pdflatex` double-passes.
- Storage will be abstracted behind one client so development will use MinIO and production will use GCS.
- MongoDB indexes will be ensured at startup.
- health, readiness, and consumer metrics will expose runtime behavior.

### 3.1 Future Architecture Summary

```text
latex.requested -> Kafka consumer -> LatexGeneratorService
                                     -> PDFCompilerService (latexmk)
                                     -> StorageClient
                                     -> Kafka latex.completed / latex.retry / latex.dlq
                                     -> MongoDB status updates
                                     -> Redis idempotency + retry counters
```

### 3.2 Why the Change Will Matter

The future design will solve the current-state bottlenecks by:

- moving message state out of process memory
- allowing horizontal scaling across worker pods
- making failure handling durable and explicit
- reducing wasted compilation work
- making storage behavior environment-aware

---

## 4. What Will Already Be Implemented

The current codebase will already include the key upgrades from the migration plan and production issues work:

- Kafka consumer polling with `consumer.getmany()`
- manual Kafka offset commits
- Redis NX idempotency keys
- Redis retry counters with TTL
- `latexmk` compilation
- MinIO/GCS storage abstraction
- startup index bootstrapping in MongoDB
- `/health`, `/ready`, and `/consumer/metrics`

These upgrades will shift the service from a fragile legacy queue worker into a production-oriented Kafka worker.

---

## 5. System Context

```text
┌────────────────────────────────────────────────────────────────────────────┐
│                           Content Creator Studio                           │
│                                                                            │
│  Current state:                                                            │
│  Pub/Sub -> callback worker -> GCS                                         │
│                                                                            │
│  Future state:                                                             │
│  Kafka -> polling worker -> Redis + MongoDB + StorageClient               │
│                                                                            │
│  Shared services:                                                           │
│  - OpenAI-compatible LLM endpoint                                          │
│  - MongoDB for lifecycle state                                             │
│  - Object storage for `.tex` and `.pdf`                                    │
└────────────────────────────────────────────────────────────────────────────┘
```

---

## 6. Architecture Comparison

| Concern | Current State | Future State |
|---|---|---|
| Broker | Pub/Sub | Kafka |
| Delivery model | Callback / streaming pull | Polling / `getmany()` |
| Idempotency | In-memory set | Redis NX key |
| Retry state | In-memory dict / set | Redis retry key with TTL |
| Commit model | ACK / NACK | Manual Kafka offset commit |
| Compilation | `pdflatex` twice | `latexmk -pdf` |
| Storage | GCS only | MinIO in dev, GCS in prod |
| Metrics | Minimal | `health`, `ready`, `consumer/metrics` |
| Scalability | Single-pod fragile | Horizontal consumer group scaling |

---

## 7. Load, Retry, and DLQ Strategy

### 7.1 Current State Behavior

In the legacy design:

- max concurrency would be fixed at 4
- duplicate messages would be checked in memory
- retry attempts would be counted in memory
- a hard retry threshold of 3 would route to a DLQ topic
- Pub/Sub would redeliver on NACK or timeout

### 7.2 Future State Behavior

In the upgraded design:

- max concurrency will remain bounded by a semaphore and will be configurable
- Kafka will be polled in batches
- Redis will track concept retries across pods
- terminal failures will publish to `latex.dlq`
- retryable failures will publish to `latex.retry`
- offsets will always be committed in terminal branches so poison messages will not block a partition

### 7.3 Partition Planning

The future state will treat partition counts as deployment sizing, not code behavior. Recommended sizing will be:

- `latex.requested`: 12 partitions
- `latex.retry`: 12 partitions
- `latex.completed`: 6 partitions
- `latex.dlq`: 3 partitions

This will give the worker room to scale without making the design too fragile.

---

## 8. Storage and Environment Strategy

### 8.1 Current State

The legacy worker will store files directly in GCS.

### 8.2 Future State

The upgraded storage layer will select the backend by environment:

- development -> MinIO
- production -> GCS

This will let local development run without cloud credentials and will keep production storage consistent.

---

## 9. Migration View

The following changes will connect the two states:

1. Pub/Sub consumer logic will be replaced by Kafka polling.
2. In-memory retry and idempotency state will be moved into Redis.
3. `pdflatex` double-pass compilation will be replaced by `latexmk`.
4. GCS-only storage access will be wrapped by a unified storage client.
5. The service will expose health and metrics endpoints for operational visibility.
6. MongoDB indexes will be created on startup so the worker will be safe to restart.

---

## 10. Summary

The current-state architecture will explain where the service started, and the future-state architecture will explain where the system will go next. The upgraded design will preserve the same business goal while making the worker durable, horizontally scalable, and easier to operate in production.

