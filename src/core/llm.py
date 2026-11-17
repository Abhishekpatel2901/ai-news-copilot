import logging
import time
import httpx
from typing import Optional, List
from src.core.config import config

logger = logging.getLogger(__name__)


class BaseLLMClient:
    def generate(self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.3) -> str:
        raise NotImplementedError

    def get_embedding(self, text: str) -> List[float]:
        raise NotImplementedError


def _dedupe(items: List[str]) -> List[str]:
    seen = set()
    return [m for m in items if m and not (m in seen or seen.add(m))]


class GeminiClient(BaseLLMClient):
    def __init__(self):
        if not config.GEMINI_API_KEY:
            logger.warning("GEMINI_API_KEY is not set. Gemini calls will fail.")
        self.api_key = config.GEMINI_API_KEY

        raw_model = config.GEMINI_MODEL or "gemini-3.5-flash"
        if raw_model in ["gemini-1.5-flash", "gemini-2.0-flash", "gemini-2.5-flash"]:
            self.model_name = "gemini-3.5-flash"
        else:
            self.model_name = raw_model

    def generate(self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.3) -> str:
        if not self.api_key or self.api_key.startswith("your_"):
            raise ValueError("GEMINI_API_KEY is not configured in .env. Get a free key at https://aistudio.google.com/")

        model_chain = _dedupe([
            self.model_name,
            "gemini-3-flash-preview",
            "gemini-3.5-flash",
            "gemini-flash-lite-latest",
            "gemini-3.1-flash-lite-preview",
        ])

        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": temperature},
        }
        if system_prompt:
            payload["systemInstruction"] = {"parts": [{"text": system_prompt}]}

        last_error = None
        with httpx.Client(timeout=25.0) as client:
            for model in model_chain:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
                try:
                    resp = client.post(url, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        candidates = data.get("candidates", [])
                        if candidates:
                            parts = candidates[0].get("content", {}).get("parts", [])
                            text = "".join(p.get("text", "") for p in parts)
                            if text:
                                return text

                    err_snippet = resp.text[:150]
                    logger.warning(f"Gemini model '{model}' returned HTTP {resp.status_code}. Failing over...")
                    last_error = f"HTTP {resp.status_code}: {err_snippet}"
                    time.sleep(0.3)
                except Exception as e:
                    logger.warning(f"Gemini model '{model}' error: {e}. Failing over...")
                    last_error = str(e)

        raise RuntimeError(f"All Gemini models failed. Last error: {last_error}")

    def get_embedding(self, text: str) -> List[float]:
        raise NotImplementedError("Embeddings handled locally by ChromaDB.")


class OpenAICompatibleClient(BaseLLMClient):
    """Lightweight REST client for OpenAI-compatible providers (Groq, OpenRouter) with model failover."""

    def __init__(
        self,
        provider_label: str,
        api_url: str,
        api_key: str,
        model_chain: List[str],
        signup_url: str,
        extra_headers: Optional[dict] = None,
    ):
        self.provider_label = provider_label
        self.api_url = api_url
        self.api_key = (api_key or "").strip()
        self.model_chain = _dedupe(model_chain)
        self.signup_url = signup_url
        self.extra_headers = extra_headers or {}

    def generate(self, prompt: str, system_prompt: Optional[str] = None, temperature: float = 0.3) -> str:
        if not self.api_key or self.api_key.startswith("your_"):
            raise ValueError(
                f"{self.provider_label} API key is not configured in .env. "
                f"Get a free key at {self.signup_url} or switch back to Google Gemini."
            )

        messages = []
        if system_prompt:
            messages.append({"role": "system", "content": system_prompt})
        messages.append({"role": "user", "content": prompt})

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            **self.extra_headers,
        }

        last_error = None
        with httpx.Client(timeout=30.0) as client:
            for model in self.model_chain:
                payload = {
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                }
                try:
                    resp = client.post(self.api_url, headers=headers, json=payload)
                    if resp.status_code == 200:
                        data = resp.json()
                        choices = data.get("choices", [])
                        if choices:
                            content = choices[0].get("message", {}).get("content", "")
                            if content and content.strip():
                                return content.strip()

                    err_snippet = resp.text[:180]
                    logger.warning(f"{self.provider_label} model '{model}' returned HTTP {resp.status_code}. Failing over...")
                    last_error = f"HTTP {resp.status_code}: {err_snippet}"
                    time.sleep(0.3)
                except Exception as e:
                    logger.warning(f"{self.provider_label} model '{model}' error: {e}. Failing over...")
                    last_error = str(e)

        raise RuntimeError(f"All {self.provider_label} models failed. Last error: {last_error}")

    def get_embedding(self, text: str) -> List[float]:
        raise NotImplementedError("Embeddings handled locally by ChromaDB.")


class GroqClient(OpenAICompatibleClient):
    def __init__(self):
        raw_model = config.GROQ_MODEL or "openai/gpt-oss-120b"
        if raw_model in ["llama-3.3-70b-versatile", "llama3-70b-8192", "mixtral-8x7b-32768"]:
            raw_model = "openai/gpt-oss-120b"

        super().__init__(
            provider_label="Groq",
            api_url="https://api.groq.com/openai/v1/chat/completions",
            api_key=config.GROQ_API_KEY,
            model_chain=[
                raw_model,
                "openai/gpt-oss-120b",
                "qwen/qwen3.8-27b",
                "openai/gpt-oss-20b",
            ],
            signup_url="https://console.groq.com/keys",
        )


class OpenRouterClient(OpenAICompatibleClient):
    def __init__(self):
        raw_model = config.OPENROUTER_MODEL or "google/gemma-4-31b-it:free"
        if raw_model in ["meta-llama/llama-3.3-70b-instruct:free"]:
            raw_model = "google/gemma-4-31b-it:free"

        super().__init__(
            provider_label="OpenRouter",
            api_url="https://openrouter.ai/api/v1/chat/completions",
            api_key=config.OPENROUTER_API_KEY,
            model_chain=[
                raw_model,
                "google/gemma-4-31b-it:free",
                "nvidia/nemotron-3.5-lightning:free",
                "google/gemma-4-26b-a4b-it:free",
                "openrouter/free",
            ],
            signup_url="https://openrouter.ai/settings/keys",
            extra_headers={
                "HTTP-Referer": config.WEB_BASE_URL,
                "X-Title": "AI News Copilot",
            },
        )


def get_available_models() -> List[dict]:
    """Return the 3 supported free-tier LLM providers and their configuration status."""
    def _is_set(val: str) -> bool:
        return bool(val and not val.strip().startswith("your_"))

    return [
        {
            "id": "gemini",
            "name": "Google Gemini (3.5 Flash)",
            "model": config.GEMINI_MODEL,
            "description": "Default • 1M context window + auto-failover",
            "configured": _is_set(config.GEMINI_API_KEY),
            "signup_url": "https://aistudio.google.com/",
        },
        {
            "id": "groq",
            "name": "Groq (GPT-OSS 120B / Qwen)",
            "model": config.GROQ_MODEL,
            "description": "Ultra-fast open-source inference",
            "configured": _is_set(config.GROQ_API_KEY),
            "signup_url": "https://console.groq.com/keys",
        },
        {
            "id": "openrouter",
            "name": "OpenRouter (Gemma 4 / Free Hub)",
            "model": config.OPENROUTER_MODEL,
            "description": "Flexible access to free open-source models",
            "configured": _is_set(config.OPENROUTER_API_KEY),
            "signup_url": "https://openrouter.ai/settings/keys",
        },
    ]


def get_llm_client(provider: Optional[str] = None) -> BaseLLMClient:
    """Factory function returning configured LLM client for the chosen provider."""
    chosen = (provider or config.LLM_PROVIDER or "gemini").lower().strip()
    if chosen == "groq":
        return GroqClient()
    elif chosen == "openrouter":
        return OpenRouterClient()
    return GeminiClient()


llm = get_llm_client()
