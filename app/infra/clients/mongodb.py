"""
# app/infra/clients/mongodb.py

This client provides an asynchronous interface to MongoDB Atlas using the 'motor' library.
It is the primary database for the entire platform, storing state that persists 
across different microservices.

ROLE:
1. Manages course metadata (status, blueprint, progress).
2. Stores 'Checkpoints' for the LangGraph Orchestrator (allowing long-running tasks to resume).
3. Tracks resource budgets (LLM token usage, TTS usage) per course.
4. Handles automatic cleanup via TTL (Time-To-Live) indexes.

EXAMPLE USAGE:
    db_client = MongoDBClient()
    await db_client.connect()
    
    # Accessing the courses collection
    course = await db_client.courses.find_one({"course_id": "math101"})
"""

from typing import Optional

from lib.utils.logger import logger
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorDatabase
from pymongo.errors import ConnectionFailure, ServerSelectionTimeoutError

from app.core.config import settings


class MongoDBClient:
    """
    Asynchronous MongoDB client with built-in schema and index management.
    """

    def __init__(self):
        """
        Initializes state. Connection is established via .connect().
        """
        self.client: Optional[AsyncIOMotorClient] = None
        self.db: Optional[AsyncIOMotorDatabase] = None
        self._connected = False

    async def connect(self) -> None:
        """
        Establishes a connection pool to MongoDB Atlas.
        Configures pooling settings (min/max size) for high-performance async access.
        """
        try:
            self.client = AsyncIOMotorClient(
                settings.MONGODB_URI,
                maxPoolSize=50,
                minPoolSize=10,
                maxIdleTimeMS=30000,
                serverSelectionTimeoutMS=5000,
            )

            # Verification ping
            await self.client.admin.command("ping")

            self.db = self.client[settings.MONGODB_DATABASE]
            self._connected = True
            logger.info(f"✅ Connected to MongoDB: {settings.MONGODB_DATABASE}")

        except (ConnectionFailure, ServerSelectionTimeoutError) as e:
            logger.error(f"❌ Failed to connect to MongoDB: {e}")
            raise

    async def close(self) -> None:
        """
        Closes the connection pool.
        """
        if self.client:
            self.client.close()
            self._connected = False
            logger.info("MongoDB connection closed")

    async def health(self) -> str:
        """
        Returns the health status of the database connection.
        
        Returns:
            str: 'connected', 'disconnected', or 'unhealthy'.
        """
        if not self._connected or not self.client:
            return "disconnected"

        try:
            await self.client.admin.command("ping")
            return "connected"
        except Exception as e:
            logger.error(f"MongoDB health check failed: {e}")
            return "unhealthy"

    async def ensure_collections_and_indexes(self) -> None:
        """
        Bootstrapping method that ensures all required collections exist 
        and creates indexes for performance and data integrity.
        
        Key Indexes:
        - TTL Index on 'completed_at' (archives courses after 90 days).
        - TTL Index on 'checkpoints' (cleans up stale states after 7 days).
        - Unique Index on 'course_id' and 'concept_id'.
        """
        if self.db is None:
            raise RuntimeError("MongoDB not connected")

        # Configuration for all platform-critical collections
        collections = {
            "courses": {
                "indexes": [
                    {"keys": [("course_id", 1)], "unique": True},
                    {"keys": [("actor_id", 1)]},
                    {"keys": [("status", 1)]},
                    {"keys": [("updated_at", -1)]},
                    {"keys": [("concepts.concept_id", 1)]},
                    {"keys": [("concepts.status", 1)]},
                    # Automatically remove finished courses after 90 days
                    {
                        "keys": [("completed_at", 1)],
                        "expireAfterSeconds": 7776000,
                    },
                ]
            },
            "templates": {
                "indexes": [
                    {"keys": [("template_id", 1)], "unique": True},
                    {"keys": [("grade_level", 1)]},
                    {"keys": [("subject", 1)]},
                ]
            },
            "checkpoints": {
                "indexes": [
                    {"keys": [("checkpoint_id", 1)], "unique": True},
                    {"keys": [("course_id", 1)]},
                    {"keys": [("thread_id", 1)]},
                    {"keys": [("updated_at", -1)]},
                    # LangGraph states are volatile; clean up after 7 days
                    {
                        "keys": [("created_at", 1)],
                        "expireAfterSeconds": 604800,
                    },
                ]
            },
            "budgets": {
                "indexes": [
                    {"keys": [("course_id", 1)], "unique": True},
                    {"keys": [("updated_at", -1)]},
                ]
            },
        }

        existing_collections = await self.db.list_collection_names()

        for collection_name, config in collections.items():
            # Create collection if missing
            if collection_name not in existing_collections:
                await self.db.create_collection(collection_name)
                logger.info(f"Created collection: {collection_name}")

            # Create/Update indexes
            collection = self.db[collection_name]
            for index_spec in config["indexes"]:
                try:
                    # Construct index options, only including TTL if specified
                    index_options = {"unique": index_spec.get("unique", False)}
                    ttl = index_spec.get("expireAfterSeconds")
                    if ttl is not None:
                        index_options["expireAfterSeconds"] = ttl

                    await collection.create_index(
                        index_spec["keys"],
                        **index_options
                    )
                except Exception as e:
                    logger.warning(
                        f"Index creation skipped for {collection_name}: "
                        f"{str(e)}"
                    )

        logger.info("✅ MongoDB collections and indexes ensured")

    def get_collection(self, name: str):
        """
        Helper to retrieve a specific collection object.
        """
        if self.db is None:
            raise RuntimeError("MongoDB not connected")
        return self.db[name]

    @property
    def courses(self):
        """Metadata for all courses in the platform."""
        return self.get_collection("courses")

    @property
    def templates(self):
        """Re-usable LaTeX and content templates."""
        return self.get_collection("templates")

    @property
    def checkpoints(self):
        """Serialized LangGraph state for workflow persistence."""
        return self.get_collection("checkpoints")

    @property
    def budgets(self):
        """Budget tracking for token and API usage limits."""
        return self.get_collection("budgets")

    @property
    def course_execution_state(self):
        """Current execution status of course generation nodes."""
        return self.get_collection("course_execution_state")

