from typing import Tuple

from fastapi import HTTPException, Request

from app.core.config import settings
from app.infra.clients.kafka_client import KafkaClient
from app.infra.clients.openai_client import OpenAIClient
from app.infra.clients.redis import RedisClient
from app.infra.clients.storage_client import StorageClient


def actor_from_headers(request: Request) -> Tuple[str, str]:
    """Extract actor_id and actor_type from request headers."""
    aid = request.headers.get(settings.header_actor_id)
    atype = request.headers.get(settings.header_actor_type)
    if not aid or not atype:
        raise HTTPException(status_code=400, detail="Missing actor headers")
    return aid, atype


def get_kafka(request: Request) -> KafkaClient:
    """Get Kafka client from app state"""
    return request.app.state.kafka


def get_redis(request: Request) -> RedisClient:
    """Get Redis client from app state"""
    return request.app.state.redis


def get_storage(request: Request) -> StorageClient:
    """Get unified Storage client from app state"""
    return request.app.state.storage


def get_openai(request: Request) -> OpenAIClient:
    """Get OpenAI client from app state"""
    return request.app.state.openai
