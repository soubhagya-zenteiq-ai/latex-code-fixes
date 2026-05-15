"""
app/main.py — Updated for Kafka + MinIO/GCS storage backend.

Changes from the original:
- PubSubClient  →  KafkaClient
- GCSClient     →  StorageClient  (MinIO in dev, GCS in prod)
- ConceptConsumerService (Pub/Sub callback)  →  KafkaConsumerService (async polling)
- MongoDB + Redis are now properly initialised at startup (fixes P1-5 health-check crash)
- MongoDB indexes are ensured on startup (fixes P1-7)
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from lib.utils.logger import logger

from app.api.api import api_router
from app.core.config import settings
from app.infra.clients.kafka_client import KafkaClient
from app.infra.clients.mongodb import MongoDBClient
from app.infra.clients.openai_client import OpenAIClient
from app.infra.clients.redis import RedisClient
from app.infra.clients.storage_client import StorageClient
from app.services.kafka_consumer_service import KafkaConsumerService


@asynccontextmanager
async def lifespan(app_: FastAPI):
    # ── Connect all infrastructure clients ────────────────────────────────────
    app_.state.kafka = KafkaClient()
    app_.state.storage = StorageClient()
    app_.state.openai = OpenAIClient()
    app_.state.mongodb = MongoDBClient()
    app_.state.redis = RedisClient()

    await app_.state.kafka.connect_producer()
    await app_.state.storage.connect()
    await app_.state.openai.connect()
    await app_.state.mongodb.connect()
    await app_.state.redis.connect()

    # Fix P1-7: ensure MongoDB indexes exist on every startup
    await app_.state.mongodb.ensure_collections_and_indexes()

    # ── Start the Kafka consumer (background polling loop) ────────────────────
    app_.state.consumer = KafkaConsumerService(
        kafka_client=app_.state.kafka,
        openai_client=app_.state.openai,
        storage_client=app_.state.storage,
        redis_client=app_.state.redis,
        mongodb_client=app_.state.mongodb,
    )
    consumer_task = asyncio.create_task(app_.state.consumer.start())

    logger.info("✅ Startup complete — Kafka consumer polling, all services connected")

    try:
        yield
    finally:
        # ── Graceful shutdown ─────────────────────────────────────────────────
        await app_.state.consumer.stop()
        consumer_task.cancel()
        try:
            await consumer_task
        except asyncio.CancelledError:
            pass

        await app_.state.kafka.close()
        await app_.state.storage.close()
        await app_.state.openai.close()
        await app_.state.redis.close()
        logger.info("✅ Shutdown complete")


app = FastAPI(
    title="Concept-LaTeX Generation Service",
    description="AI-powered platform for generating educational courses with LaTeX PDFs",
    version="3.0.0",  # bumped: Kafka + MinIO edition
    openapi_url=f"{settings.API_V1_STR}/openapi.json",
    docs_url=f"{settings.API_V1_STR}/docs",
    redoc_url=f"{settings.API_V1_STR}/redoc",
    lifespan=lifespan,
)

if settings.BACKEND_CORS_ORIGINS:
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

app.include_router(api_router, prefix=settings.API_V1_STR)


# ── Health helpers ────────────────────────────────────────────────────────────

async def _health_payload(app_: FastAPI) -> dict:
    kafka: KafkaClient = app_.state.kafka
    storage: StorageClient = app_.state.storage
    openai: OpenAIClient = app_.state.openai
    redis: RedisClient = app_.state.redis
    mongodb: MongoDBClient = app_.state.mongodb

    redis_status = "connected"
    try:
        await redis.ping() if hasattr(redis, "ping") else None
    except Exception as e:
        logger.error(f"Redis health check failed: {e}")
        redis_status = "unreachable"

    kafka_status = await kafka.health()
    storage_status = await storage.health()
    openai_status = await openai.health()
    mongodb_status = await mongodb.health()

    all_connected = all(
        s == "connected"
        for s in [kafka_status, storage_status, openai_status, mongodb_status]
    )

    return {
        "status": "healthy" if all_connected else "degraded",
        "broker": "kafka",
        "storage_backend": "minio" if settings.ENVIRONMENT != "production" else "gcs",
        "services": {
            "kafka": kafka_status,
            "storage": storage_status,
            "openai": openai_status,
            "redis": redis_status,
            "mongodb": mongodb_status,
        },
    }


@app.get("/health", tags=["health"])
async def health_root():
    return await _health_payload(app)


@app.get("/ready", tags=["health"])
async def ready_root():
    payload = await _health_payload(app)
    critical = ["kafka", "storage", "mongodb"]
    ready = all(payload["services"].get(s) == "connected" for s in critical)
    if ready:
        return {"status": "ready", "services": payload["services"]}
    return JSONResponse(
        status_code=503,
        content={"status": "not_ready", "services": payload["services"]},
    )


@app.get("/consumer/metrics", tags=["consumer"])
async def consumer_metrics():
    return app.state.consumer.get_metrics()


app.add_api_route("/api/v1/health", health_root, methods=["GET"], tags=["health"])
app.add_api_route("/api/v1/ready", ready_root, methods=["GET"], tags=["health"])
app.add_api_route("/api/v1/consumer/metrics", consumer_metrics, methods=["GET"], tags=["consumer"])
