"""
Pub/Sub configuration for production and development environments
"""

from app.core.config import settings


class PubSubConfig:
    """
    Pub/Sub topic and subscription configuration
    Automatically switches between production and dev based on IS_DEVELOPMENT flag
    """

    # Determine environment suffix
    _ENV_SUFFIX = (
        "-dev"
        if settings.ENVIRONMENT == "development"
        else "-stage"
        if settings.ENVIRONMENT == "staging"
        else ""
    )


    # ==================== MAIN TOPICS ====================

    # Existing keys - keeping the same variable names
    LATEX_PROCESSED_TOPIC = f"concept-latex-generation-processed-queue{_ENV_SUFFIX}"

    # Additional topics not in original config
    CONCEPT_GENERATION_TOPIC = f"concept-generation-queue{_ENV_SUFFIX}"

    # ==================== MAIN SUBSCRIPTIONS ====================

    # Existing keys - keeping the same variable names
    LATEX_PROCESSED_SUB = f"concept-latex-generation-processed-queue-sub{_ENV_SUFFIX}"

    # Additional subscriptions not in original config
    CONCEPT_GENERATION_SUB = f"concept-generation-queue-sub{_ENV_SUFFIX}"

    # ==================== DLQ TOPICS ====================

    # Existing keys - keeping the same variable names
    LATEX_DLQ_TOPIC = f"concept-latex-generation-processed-dlq{_ENV_SUFFIX}"

    # Additional DLQ topics not in original config
    CONCEPT_GENERATION_DLQ_TOPIC = f"concept-generation-queue-dlq{_ENV_SUFFIX}"

    # ==================== DLQ SUBSCRIPTIONS ====================

    # Existing keys - keeping the same variable names
    LATEX_DLQ_SUB = f"concept-latex-generation-processed-dlq-sub{_ENV_SUFFIX}"

    # Additional DLQ subscriptions not in original config
    CONCEPT_GENERATION_DLQ_SUB = f"concept-generation-queue-dlq-sub{_ENV_SUFFIX}"

    # ==================== RETRY CONFIGURATION ====================

    MAX_DELIVERY_ATTEMPTS = 5
    ACK_DEADLINE_SECONDS = 10  # 10 seconds (matching your actual config)
    MESSAGE_RETENTION_DURATION = 604800  # 7 days

    # Message ordering (only enabled for concept-generation-queue-sub)
    MESSAGE_ORDERING_ENABLED_SUBS = [f"concept-generation-queue-sub{_ENV_SUFFIX}"]

    @classmethod
    def is_message_ordering_enabled(cls, subscription: str) -> bool:
        """Check if message ordering is enabled for a subscription"""
        return subscription in cls.MESSAGE_ORDERING_ENABLED_SUBS

    @classmethod
    def get_environment(cls) -> str:
        """Get current environment (dev, staging, or production)"""
        return settings.ENVIRONMENT

