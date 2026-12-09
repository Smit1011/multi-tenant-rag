import os
import httpx
import asyncio
import json
from typing import AsyncIterator
from dotenv import load_dotenv

load_dotenv()

class GroqClient:
    def __init__(self):
        self.api_key = os.getenv("GROQ_API_KEY")
        self.model = os.getenv("GROQ_MODEL", "openai/gpt-oss-120b")
        self.base_url = os.getenv("GROQ_BASE_URL", "https://api.groq.com/openai/v1")
        self.timeout = float(os.getenv("GROQ_TIMEOUT", "30"))
        self.max_retries = int(os.getenv("GROQ_MAX_RETRIES", "3"))
        
        if not self.api_key:
            raise ValueError("GROQ_API_KEY not set in environment")

    async def generate(self, prompt: str, max_tokens: int = 1000, temperature: float = 0.1) -> AsyncIterator[str]:
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json"
        }
        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
            "stream": True
        }
        
        async with httpx.AsyncClient(timeout=self.timeout) as client:
            for attempt in range(self.max_retries):
                try:
                    async with client.stream(
                        "POST",
                        f"{self.base_url}/chat/completions",
                        headers=headers,
                        json=payload
                    ) as response:
                        response.raise_for_status()
                        async for line in response.aiter_lines():
                            if line.startswith("data: "):
                                data = line[6:]
                                if data == "[DONE]":
                                    return
                                try:
                                    chunk = json.loads(data)
                                    delta = chunk["choices"][0]["delta"]
                                    if "content" in delta and delta["content"]:
                                        yield delta["content"]
                                except json.JSONDecodeError:
                                    continue
                        return
                except httpx.HTTPError as e:
                    if attempt == self.max_retries - 1:
                        raise
                    await asyncio.sleep(2 ** attempt)