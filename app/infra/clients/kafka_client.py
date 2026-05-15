"""
# app/infra/clients/kafka_client.py

Manages the lifecycle of both an AIOKafka Producer and Consumer.
Replaces the Google Cloud Pub/Sub client for all message broker operations.

ROLE:
1. Establishes async connections to the Kafka broker on startup.
2. Provides a shared producer instance for publishing success/DLQ events.
3. Provides a shared consumer instance for the polling loop in the consumer service.

TOPIC NAMING:
    latex.requested   — Inbound: concepts to be compiled
    latex.completed   — Outbound: success events
    latex.retry       — Outbound: transient failures (up to MAX_RETRY_COUNT)
    latex.dlq         — Outbound: permanently failed messages
"""

from __future__ import annotations

from aiokafka import AIOKafkaConsumer, AIOKafkaProducer
from lib.utils.logger import logger

from app.core.config import settings


class KafkaClient:
    """
    Wrapper that owns the lifecycle of the AIOKafka Producer and Consumer.

    Usage (inside FastAPI lifespan):
        kafka = KafkaClient()
        await kafka.connect_producer()
        app.state.kafka = kafka
    """

    def __init__(self):
        self.producer: AIOKafkaProducer | None = None
        self.consumer: AIOKafkaConsumer | None = None

    async def connect_producer(self) -> None:
        """Start the Kafka producer. Call this during app startup."""
        self.producer = AIOKafkaProducer(
            bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS,
            # Strongest durability: wait for all in-sync replicas to confirm
            acks="all",
            # Automatically retry transient send failures
            retry_backoff_ms=200,
            request_timeout_ms=30_000,
        )
        await self.producer.start()
        logger.info(
            f"✅ Kafka producer connected to {settings.KAFKA_BOOTSTRAP_SERVERS}"
        )

    async def connect_consumer(self, topic: str, group_id: str) -> None:
        """
        Start the Kafka consumer.

        Args:
            topic:    The topic to subscribe to (e.g. 'latex.requested').
            group_id: Consumer group name — shared by all pods for load-balancing.
        """
        self.consumer = AIOKafkaConsumer(
            topic,
            bootstrap_servers=settings.KAFKA_BOOTSTRAP_SERVERS,
            group_id=group_id,
            # CRITICAL: manual commits only — we commit AFTER successful processing
            enable_auto_commit=False,
            # On first start (no committed offset), read from the beginning
            auto_offset_reset="earliest",
            # Max bytes fetched per partition per poll — prevents memory spikes
            max_partition_fetch_bytes=1_048_576,  # 1 MB
            # CRITICAL for long-running tasks: allow 10 minutes for generation/compilation
            # before Kafka assumes the worker is dead and rebalances the group.
            max_poll_interval_ms=600_000,
            # Session timeout — how long without heartbeats before considered dead
            session_timeout_ms=30_000,
            # Frequency of heartbeats — must be < session_timeout_ms
            heartbeat_interval_ms=10_000,
        )
        await self.consumer.start()
        logger.info(
            f"✅ Kafka consumer connected — topic={topic}, group={group_id}"
        )

    async def close(self) -> None:
        """Gracefully stop producer and consumer. Call this during app shutdown."""
        if self.producer:
            await self.producer.stop()
            logger.info("Kafka producer stopped")
        if self.consumer:
            await self.consumer.stop()
            logger.info("Kafka consumer stopped")

    async def health(self) -> str:
        """Returns 'connected' if the producer is alive, otherwise 'disconnected'."""
        try:
            # A non-None producer that hasn't been stopped is our liveness signal
            if self.producer and self.producer._sender.sender_task is not None:
                return "connected"
            return "disconnected"
        except Exception:
            return "disconnected"
