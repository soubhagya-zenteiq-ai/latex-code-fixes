"""
# app/infra/clients/openai_client.py

This client provides a wrapper around the official OpenAI Python SDK. 
It supports multiple identities (API keys/Organizations) and multi-modal operations.

ROLE:
1. Handles Chat Completions for LaTeX generation.
2. Supports Text-to-Speech (TTS) for slide narration.
3. Provides Image Generation (DALL-E) and Transcription (Whisper).
4. Manages multiple concurrent clients for rate-limit distribution or multi-tenancy.

EXAMPLE USAGE:
    ai_client = OpenAIClient()
    await ai_client.connect()
    
    response = await ai_client.chat_completion(
        messages=[{"role": "user", "content": "Generate a slide about Gravity"}],
        temperature=0.3
    )
    print(response.choices[0].message.content)
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from lib.utils.logger import logger
from openai import OpenAI

from app.core.config import settings


class OpenAIClient:
    """
    Unified client for interacting with various OpenAI models and services.
    """

    def __init__(self):
        """
        Initializes the client container. The 'gpt-5.1' model is specified 
        as the default (future-proofed or project-specific alias).
        """
        self._clients = {}
        self._default_client_name = "default"
        self._model = "meta/llama-3.3-70b-instruct"

    async def connect(self):
        """
        Initializes the default OpenAI client using environment variables.
        """
        try:
            client = OpenAI(
                base_url="https://integrate.api.nvidia.com/v1",
                api_key=settings.NVIDIA_API_KEY,
            )
            self._clients[self._default_client_name] = client
            logger.info("OpenAI client initialized successfully")
        except Exception as e:
            logger.error(f"Failed to initialize OpenAI client: {e}")
            raise

    async def close(self) -> None:
        """
        Gracefully shuts down all active OpenAI clients.
        """
        for client in self._clients.values():
            if hasattr(client, "close"):
                client.close()
        self._clients.clear()
        logger.info("OpenAI connection closed")

    def add_client(
        self, client_name: str, api_key: str, organization: Optional[str] = None
    ):
        """
        Dynamically adds a new client with different credentials.
        Useful for switching between API keys if one hits a rate limit.
        """
        try:
            client = OpenAI(api_key=api_key, organization=organization)
            self._clients[client_name] = client
            logger.info(f"Added OpenAI client: {client_name}")
        except Exception as e:
            logger.error(f"Failed to add OpenAI client {client_name}: {e}")
            raise

    def _get_client(self, client_name: Optional[str] = None) -> OpenAI:
        """
        Internal helper to retrieve a client by name.
        """
        client_name = client_name or self._default_client_name
        if client_name not in self._clients:
            raise ValueError(
                f"Client '{client_name}' not found. Available: {list(self._clients.keys())}"
            )
        return self._clients[client_name]

    def disconnect(self):
        """
        Synchronous wrapper for close().
        """
        for client in self._clients.values():
            if hasattr(client, "close"):
                client.close()
        self._clients = {}

    async def chat_completion(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.3,
        max_tokens: Optional[int] = None,
        client_name: Optional[str] = None,
        **kwargs,
    ) -> Any:
        """
        Standard non-streaming chat completion. 
        Heavily used by 'LatexGeneratorService'.
        
        Args:
            messages: List of message objects (role/content).
            temperature: Randomness control (0.0 to 1.0).
            
        Returns:
            OpenAI response object.
        """
        client = self._get_client(client_name)
        try:
            response = client.chat.completions.create(
                model=self._model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                **kwargs,
            )
            return response
        except Exception as e:
            logger.error(f"Chat completion failed: {e}")
            raise

    async def stream_chat_completion(
        self,
        messages: List[Dict[str, str]],
        temperature: float = 0.7,
        max_tokens: Optional[int] = None,
        client_name: Optional[str] = None,
        **kwargs,
    ):
        """
        Streaming version of chat completion. 
        Returns a generator that yields response chunks.
        """
        client = self._get_client(client_name)
        try:
            stream = client.chat.completions.create(
                model=self._model,
                messages=messages,
                temperature=temperature,
                max_tokens=max_tokens,
                stream=True,
                **kwargs,
            )
            return stream
        except Exception as e:
            logger.error(f"Streaming chat completion failed: {e}")
            raise

    async def create_embedding(
        self,
        text: str | List[str],
        model: str = "text-embedding-3-small",
        client_name: Optional[str] = None,
        **kwargs,
    ) -> Any:
        """
        Converts text into high-dimensional vectors for search or comparison.
        """
        client = self._get_client(client_name)
        try:
            response = client.embeddings.create(model=model, input=text, **kwargs)
            return response
        except Exception as e:
            logger.error(f"Embedding creation failed: {e}")
            raise

    def create_image(
        self,
        prompt: str,
        size: str = "1024x1024",
        quality: str = "standard",
        n: int = 1,
        client_name: Optional[str] = None,
        **kwargs,
    ) -> Any:
        """
        Generates images from a text description using DALL-E 3.
        """
        client = self._get_client(client_name)
        try:
            response = client.images.generate(
                model="dall-e-3",
                prompt=prompt,
                size=size,
                quality=quality,
                n=n,
                **kwargs,
            )
            return response
        except Exception as e:
            logger.error(f"Image generation failed: {e}")
            raise

    def transcribe_audio(
        self,
        file_path: str,
        language: Optional[str] = None,
        client_name: Optional[str] = None,
        **kwargs,
    ) -> Any:
        """
        Converts speech-to-text using the Whisper model.
        """
        client = self._get_client(client_name)
        try:
            with open(file_path, "rb") as audio_file:
                response = client.audio.transcriptions.create(
                    model="whisper-1", file=audio_file, language=language, **kwargs
                )
            return response
        except Exception as e:
            logger.error(f"Audio transcription failed: {e}")
            raise

    def text_to_speech(
        self,
        text: str,
        voice: str = "alloy",
        model: str = "tts-1",
        client_name: Optional[str] = None,
        **kwargs,
    ) -> bytes:
        """
        Converts text into natural-sounding audio bytes.
        """
        client = self._get_client(client_name)
        try:
            response = client.audio.speech.create(
                model=model, voice=voice, input=text, **kwargs
            )
            return response.content
        except Exception as e:
            logger.error(f"Text-to-speech failed: {e}")
            raise

    def health_check(self, client_name: Optional[str] = None) -> Dict[str, Any]:
        """
        Verifies connectivity by listing available models.
        """
        try:
            client = self._get_client(client_name)
            # Minimal API call to verify API key is active
            client.models.list()
            return {
                "healthy": True,
                "client": client_name or self._default_client_name,
                "model": self._model,
            }
        except Exception as e:
            return {
                "healthy": False,
                "error": str(e),
                "client": client_name or self._default_client_name,
            }

    @property
    def is_connected(self) -> bool:
        """
        Returns True if at least one OpenAI client is initialized.
        """
        return len(self._clients) > 0

    def list_clients(self) -> List[str]:
        """
        Returns a list of all active client names.
        """
        return list(self._clients.keys())

