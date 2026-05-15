"""
# app/services/kafka_consumer_service.py

Background polling worker that replaces pubsub_consumer_service.py.

KEY DESIGN CHOICES vs. the old Pub/Sub version:
- PULL model: we drive the message loop with `consumer.getmany()` instead of
  waiting for Google's SDK to push callbacks into a background thread.
- Manual offsets: we only commit after a message is fully processed, so a pod
  crash never silently loses work.
- Redis idempotency: processed message IDs are stored in Redis (not in-memory),
  so horizontal scaling (multiple pods) works correctly.
- Redis retry counts: retry counters survive pod restarts — no more infinite loops.
- Kafka DLQ pattern: on permanent failure we publish to `latex.dlq` and COMMIT
  the offset (critical — otherwise the bad message blocks the partition forever).
- latexmk: pdf_compiler uses latexmk instead of running pdflatex twice.

TOPIC FLOW:
    latex.requested  ──[consumer]──▶ generate PDF
                                    ├── success  ──▶ latex.completed
                                    ├── retryable ─▶ latex.retry  (re-enqueued)
                                    └── permanent ─▶ latex.dlq
"""

from __future__ import annotations

import asyncio
import json
import os

from lib.utils.logger import logger

from app.core.config import settings
from app.infra.clients.kafka_client import KafkaClient
from app.infra.clients.mongodb import MongoDBClient
from app.infra.clients.openai_client import OpenAIClient
from app.infra.clients.redis import RedisClient
from app.infra.clients.storage_client import StorageClient
from app.schemas.latex import ConceptData, LatexInput
from app.services.latex_generator import LatexGeneratorService

# ── Tunables (all overridable from environment) ──────────────────────────────
MAX_CONCURRENT_TASKS: int = int(os.getenv("MAX_CONCURRENT_TASKS", "4"))
MAX_RETRY_COUNT: int = int(os.getenv("MAX_RETRY_COUNT", "3"))
IDEMPOTENCY_TTL: int = int(os.getenv("IDEMPOTENCY_TTL_SECONDS", "600"))   # 10 min
RETRY_TTL: int = int(os.getenv("RETRY_TTL_SECONDS", "86400"))             # 24 h
POLL_TIMEOUT_MS: int = int(os.getenv("KAFKA_POLL_TIMEOUT_MS", "1000"))
# ─────────────────────────────────────────────────────────────────────────────


class KafkaConsumerService:
    """
    Async polling worker that reads from `latex.requested` and drives the
    end-to-end LaTeX → PDF → Storage pipeline.
    """

    def __init__(
        self,
        kafka_client: KafkaClient,
        openai_client: OpenAIClient,
        storage_client: StorageClient,
        redis_client: RedisClient,
        mongodb_client: MongoDBClient,
    ):
        self.kafka_client = kafka_client
        self.redis_client = redis_client
        self.mongodb_client = mongodb_client

        self.latex_generator = LatexGeneratorService(
            openai_client=openai_client,
            storage_client=storage_client,
        )

        self.semaphore = asyncio.Semaphore(MAX_CONCURRENT_TASKS)
        self._running = False
        self._active_tasks: set[asyncio.Task] = set()

    # ── Lifecycle ────────────────────────────────────────────────────────────

    async def start(self) -> None:
        """
        Entry point for the background task created in `app.main.lifespan`.
        Connects the consumer and begins the polling loop.
        """
        self._running = True
        await self.kafka_client.connect_consumer(
            topic=settings.KAFKA_CONCEPT_TOPIC,
            group_id=settings.KAFKA_CONSUMER_GROUP,
        )
        consumer = self.kafka_client.consumer
        logger.info(
            f"🟢 Kafka consumer started — topic={settings.KAFKA_CONCEPT_TOPIC}, "
            f"group={settings.KAFKA_CONSUMER_GROUP}, "
            f"concurrency={MAX_CONCURRENT_TASKS}"
        )

        while self._running:
            try:
                # Fetch up to MAX_CONCURRENT_TASKS messages in one round-trip
                result = await consumer.getmany(
                    timeout_ms=POLL_TIMEOUT_MS,
                    max_records=MAX_CONCURRENT_TASKS,
                )
                for _tp, messages in result.items():
                    for msg in messages:
                        # Guard: don't create more tasks than 2× the semaphore
                        if len(self._active_tasks) > MAX_CONCURRENT_TASKS * 2:
                            logger.warning(
                                "Task queue saturated — skipping poll round, "
                                "Kafka will re-deliver on next poll"
                            )
                            break
                        task = asyncio.create_task(
                            self._process_with_semaphore(msg, consumer)
                        )
                        self._active_tasks.add(task)
                        task.add_done_callback(self._active_tasks.discard)
            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"Unexpected error in polling loop: {e}", exc_info=True)
                await asyncio.sleep(2)  # brief back-off before retrying

    async def stop(self) -> None:
        """Gracefully drains in-flight tasks, then stops the consumer."""
        self._running = False
        if self._active_tasks:
            logger.info(f"Draining {len(self._active_tasks)} in-flight tasks…")
            await asyncio.gather(*self._active_tasks, return_exceptions=True)
        logger.info("Kafka consumer service stopped")

    # ── Core processing ──────────────────────────────────────────────────────

    async def _process_with_semaphore(self, message, consumer) -> None:
        """Wraps the real processor behind the concurrency semaphore."""
        async with self.semaphore:
            await self._process_message(message, consumer)

    async def _process_message(self, message, consumer) -> None:
        """
        Full pipeline for a single Kafka message.

        On success  : commit offset.
        On transient: publish to latex.retry topic, commit offset (move forward).
        On permanent: publish to latex.dlq topic, commit offset (move forward).

        CRITICAL: we ALWAYS commit the offset at the end, even on failure.
        Failing to commit would block the entire partition indefinitely.
        """
        offset_key = f"{message.topic}:{message.partition}:{message.offset}"
        concept_id: str | None = None
        message_data: dict | None = None

        try:
            # ── 1. Decode ────────────────────────────────────────────────────
            try:
                message_data = json.loads(message.value.decode("utf-8"))
            except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                logger.error(f"[{offset_key}] Malformed message — sending to DLQ: {exc}")
                await self._publish_dlq(
                    original_data={"raw": message.value.decode("utf-8", errors="replace")},
                    error=str(exc),
                    retry_count=MAX_RETRY_COUNT,  # mark as unrecoverable
                    offset_key=offset_key,
                )
                await consumer.commit()
                return

            concept_id = message_data.get("concept_id", "unknown")

            # ── 2. Distributed idempotency check (Redis) ─────────────────────
            idem_key = f"idem:{concept_id}:{offset_key}"
            already_done = not await self.redis_client.set_nx_ex(
                idem_key, "1", IDEMPOTENCY_TTL
            )
            if already_done:
                logger.info(f"[{concept_id}] Duplicate — already processed, skipping")
                await consumer.commit()
                return

            # ── 3. Distributed retry count (Redis, survives restarts) ─────────
            retry_key = f"retry:{concept_id}"
            retry_count_raw = await self.redis_client.get(retry_key)
            retry_count = int(retry_count_raw) if retry_count_raw else 0

            if retry_count >= MAX_RETRY_COUNT:
                logger.warning(
                    f"[{concept_id}] Exceeded max retries ({retry_count}) — DLQ"
                )
                await self._publish_dlq(
                    original_data=message_data,
                    error=f"Max retries exceeded ({retry_count}/{MAX_RETRY_COUNT})",
                    retry_count=retry_count,
                    offset_key=offset_key,
                )
                await self.redis_client.delete(retry_key)
                await consumer.commit()
                return

            # ── 4. Validate payload ───────────────────────────────────────────
            concept_data_dict = message_data.get("concept_data", {})
            if "prerequisites" in message_data:
                concept_data_dict["prerequisites"] = message_data["prerequisites"]
            if "next_concepts" in message_data:
                concept_data_dict["next_concepts"] = message_data["next_concepts"]

            concept_data = ConceptData(**concept_data_dict)
            latex_input = LatexInput(
                concept_id=concept_id,
                course_id=message_data["course_id"],
                actor_id=message_data["actor_id"],
                concept_data=concept_data,
            )

            # ── 5. Generate LaTeX + compile PDF + upload ──────────────────────
            # Update Mongo: status -> generating
            await self._update_mongo_status(
                course_id=latex_input.course_id,
                concept_id=concept_id,
                status="generating",
            )

            logger.info(f"[{concept_id}] Starting LaTeX generation (attempt {retry_count + 1})")
            storage_paths = await self.latex_generator.generate_latex(
                concept_id=latex_input.concept_id,
                course_id=latex_input.course_id,
                actor_id=latex_input.actor_id,
                concept_data=latex_input.concept_data,
                temperature=0.3,
                max_tokens=16_000,
                regeneration=latex_input.regeneration,
                feedback=latex_input.feedback,
            )

            # ── 6. Publish success event ──────────────────────────────────────
            await self._publish_completed(
                concept_id=concept_id,
                course_id=latex_input.course_id,
                actor_id=latex_input.actor_id,
                storage_paths=storage_paths,
            )

            # Update Mongo: status -> completed + paths
            await self._update_mongo_status(
                course_id=latex_input.course_id,
                concept_id=concept_id,
                status="completed",
                storage_paths=storage_paths,
            )

            # Clear retry counter on success
            await self.redis_client.delete(retry_key)
            logger.info(f"[{concept_id}] ✅ Done — committing offset {offset_key}")

        except Exception as exc:
            logger.error(f"[{concept_id or offset_key}] Processing error: {exc}", exc_info=True)
            if concept_id:
                # Increment Redis retry counter
                retry_key = f"retry:{concept_id}"
                current = int((await self.redis_client.get(retry_key)) or 0)
                new_count = current + 1
                await self.redis_client.setex(retry_key, RETRY_TTL, str(new_count))

                if new_count >= MAX_RETRY_COUNT:
                    # Update Mongo: final failure
                    await self._update_mongo_status(
                        course_id=message_data.get("course_id", "unknown"),
                        concept_id=concept_id,
                        status="failed",
                        error=str(exc),
                    )

                    await self._publish_dlq(
                        original_data=message_data or {},
                        error=str(exc),
                        retry_count=new_count,
                        offset_key=offset_key,
                    )
                    await self.redis_client.delete(retry_key)
                else:
                    # Update Mongo: retryable
                    await self._update_mongo_status(
                        course_id=message_data.get("course_id", "unknown"),
                        concept_id=concept_id,
                        status="retrying",
                        error=str(exc),
                    )

                    logger.info(
                        f"[{concept_id}] Retryable failure "
                        f"({new_count}/{MAX_RETRY_COUNT}) — routing to latex.retry"
                    )
                    await self._publish_retry(message_data or {}, str(exc))

        finally:
            # ALWAYS commit — never let a bad message block the partition
            try:
                await consumer.commit()
            except Exception as commit_exc:
                logger.error(f"Failed to commit offset {offset_key}: {commit_exc}")

    # ── Publishing helpers ────────────────────────────────────────────────────

    async def _publish(self, topic: str, payload: dict) -> None:
        """Low-level send using the shared KafkaProducer."""
        value_bytes = json.dumps(payload).encode("utf-8")
        key_bytes = str(payload.get("concept_id", "")).encode("utf-8")
        await self.kafka_client.producer.send_and_wait(
            topic=topic, key=key_bytes, value=value_bytes
        )
        logger.info(f"📤 Published to topic={topic} | concept_id={payload.get('concept_id')}")

    async def _publish_completed(
        self,
        concept_id: str,
        course_id: str,
        actor_id: str,
        storage_paths: dict,
    ) -> None:
        await self._publish(
            settings.KAFKA_PROCESSED_TOPIC,
            {
                "concept_id": concept_id,
                "course_id": course_id,
                "actor_id": actor_id,
                "status": "latex_generation_pdf_compiled_completed",
                "tex_gcs_path": storage_paths.get("tex_gcs_path"),
                "pdf_gcs_path": storage_paths.get("pdf_gcs_path"),
            },
        )

    async def _publish_retry(self, original_data: dict, error: str) -> None:
        await self._publish(
            settings.KAFKA_RETRY_TOPIC,
            {**original_data, "_retry_error": error},
        )

    async def _publish_dlq(
        self,
        original_data: dict,
        error: str,
        retry_count: int,
        offset_key: str,
    ) -> None:
        from datetime import datetime

        await self._publish(
            settings.KAFKA_DLQ_TOPIC,
            {
                "original_message": original_data,
                "error_details": {
                    "error_message": error,
                    "retry_count": retry_count,
                    "failed_at": datetime.utcnow().isoformat(),
                    "offset_key": offset_key,
                },
                "metadata": {
                    "concept_id": original_data.get("concept_id"),
                    "course_id": original_data.get("course_id"),
                    "status": "failed",
                },
            },
        )

    async def _update_mongo_status(
        self,
        course_id: str,
        concept_id: str,
        status: str,
        storage_paths: dict | None = None,
        error: str | None = None,
    ) -> None:
        """
        Updates the concept state within the course document in MongoDB.
        Uses dot-notation to target the specific concept in the 'concepts' array.
        """
        from datetime import datetime

        update_fields = {
            "concepts.$.status": status,
            "concepts.$.updated_at": datetime.utcnow(),
        }

        if storage_paths:
            update_fields["concepts.$.tex_path"] = storage_paths.get("tex_gcs_path")
            update_fields["concepts.$.pdf_path"] = storage_paths.get("pdf_gcs_path")

        if error:
            update_fields["concepts.$.error_message"] = error

        try:
            logger.info(f"Updating Mongo: course={course_id}, concept={concept_id}, status={status}")
            
            # 1. Attempt to update the existing concept in the array
            result = await self.mongodb_client.courses.update_one(
                {"course_id": course_id, "concepts.concept_id": concept_id},
                {"$set": update_fields},
                upsert=False,
            )

            # 2. If no match, the course might exist but the concept is missing, 
            #    OR the course itself is missing.
            if result.matched_count == 0:
                logger.info(f"Mongo: Record missing for {course_id}/{concept_id}. Attempting auto-creation...")
                
                # Check if the course exists at all
                course_exists = await self.mongodb_client.courses.find_one({"course_id": course_id})
                
                if course_exists:
                    # Course exists, but this specific concept is missing in the array. Add it.
                    new_concept = {
                        "concept_id": concept_id,
                        "status": status,
                        "created_at": datetime.utcnow(),
                        "updated_at": datetime.utcnow(),
                    }
                    if storage_paths:
                        new_concept["tex_path"] = storage_paths.get("tex_gcs_path")
                        new_concept["pdf_path"] = storage_paths.get("pdf_gcs_path")
                    if error:
                        new_concept["error_message"] = error
                        
                    await self.mongodb_client.courses.update_one(
                        {"course_id": course_id},
                        {"$push": {"concepts": new_concept}}
                    )
                    logger.info(f"✅ Mongo: Added new concept {concept_id} to existing course {course_id}")
                else:
                    # Entire course is missing. Create the whole skeleton.
                    new_course = {
                        "course_id": course_id,
                        "status": "active",
                        "created_at": datetime.utcnow(),
                        "updated_at": datetime.utcnow(),
                        "concepts": [{
                            "concept_id": concept_id,
                            "status": status,
                            "created_at": datetime.utcnow(),
                            "updated_at": datetime.utcnow(),
                        }]
                    }
                    # Add paths/errors to the first concept if available
                    if storage_paths:
                        new_course["concepts"][0]["tex_path"] = storage_paths.get("tex_gcs_path")
                        new_course["concepts"][0]["pdf_path"] = storage_paths.get("pdf_gcs_path")
                    if error:
                        new_course["concepts"][0]["error_message"] = error

                    await self.mongodb_client.courses.insert_one(new_course)
                    logger.info(f"✅ Mongo: Created brand new course skeleton for {course_id}")
            else:
                logger.info(f"✅ Mongo Update Success: concept {concept_id} is now {status}")

        except Exception as e:
            logger.error(f"❌ Failed to update MongoDB status for {concept_id}: {e}")

    # ── Metrics ───────────────────────────────────────────────────────────────

    def get_metrics(self) -> dict:
        return {
            "running": self._running,
            "active_tasks": len(self._active_tasks),
            "max_concurrent_tasks": MAX_CONCURRENT_TASKS,
            "max_retry_count": MAX_RETRY_COUNT,
            "broker": "kafka",
            "topic": settings.KAFKA_CONCEPT_TOPIC,
            "group_id": settings.KAFKA_CONSUMER_GROUP,
        }
