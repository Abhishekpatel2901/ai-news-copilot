import logging
import time
import httpx
from typing import Optional, List, Dict, Any
from src.core.config import config

logger = logging.getLogger(__name__)

PROVIDER_LABELS = {
    "gemini": "Google Gemini (3.5 Flash)",
    "groq": "Groq (GPT-OSS 120B / Qwen)",
    "openrouter": "OpenRouter (Gemma 4 / Free Hub)",
}


def _extract_rate_limit(headers: httpx.Headers) -> Optional[Dict[str, Optional[int]]]:
    """Parse standard x-ratelimit-*-requests headers when provided by an upstream LLM API."""
    rem_raw = headers.get("x-ratelimit-remaining-requests")
    lim_raw = headers.get("x-ratelimit-limit-requests")
    if rem_raw is None and lim_raw is None:
        return None
    try:
        rem = int(rem_raw) if rem_raw is not None else None
    except ValueError:
        rem = None
    try:
        lim = int(lim_raw) if lim_raw is not None else None
    except ValueError:
        lim = None
    if rem is None and lim is None:
        return None
    return {"api_remaining": rem, "api_limit": lim}


def is_quota_error(error_text: str) -> bool:
    """Detect whether an upstream LLM error indicates quota/rate-limit exhaustion."""
    lower = (error_text or "").lower()
    markers = (
        "429",
        "402",
        "resource_exhausted",
        "quota",
        "rate limit",
        "rate_limit",
        "ratelimit",
        "limit exceeded",
        "insufficient credits",
        "too many requests",
    )
    return any(m in lower for m in markers)


def summarize_error_brief(provider_id: str, error_text: str) -> str:
    """Return a short user-friendly summary of an LLM provider failure."""
    label = PROVIDER_LABELS.get(provider_id, provider_id)
    lower = (error_text or "").lower()
    if "not configured" in lower or "api_key" in lower and "not configured" in lower:
        return f"{label} API key is not configured"
    if is_quota_error(error_text):
        return f"{label} quota/rate limit reached"
    if "503" in lower or "502" in lower or "unavailable" in lower or "overloaded" in lower:
        return f"{label} is temporarily overloaded or unavailable"
    if "timeout" in lower or "timed out" in lower:
        return f"{label} request timed out"
    if "401" in lower or "403" in lower or "invalid" in lower:
        return f"{label} authentication failed"
    return f"{label} encountered an unexpected error"


class AllProvidersFailedError(RuntimeError):
    """Raised when every configured LLM provider fails for a request."""

    def __init__(self, brief: str, detail: str):
        super().__init__(brief)
        self.brief = brief
        self.detail = detail


class BaseLLMClient:
    last_rate_limit: Optional[Dict[str, Optional[int]]] = None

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
        self.last_rate_limit = None
        with httpx.Client(timeout=25.0) as client:
            for model in model_chain:
                url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={self.api_key}"
                try:
                    resp = client.post(url, json=payload)
                    self.last_rate_limit = _extract_rate_limit(resp.headers)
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
        self.last_rate_limit = None
        with httpx.Client(timeout=30.0) as client:
            for model in self.model_chain:
                payload = {
                    "model": model,
                    "messages": messages,
                    "temperature": temperature,
                }
                try:
                    resp = client.post(self.api_url, headers=headers, json=payload)
                    self.last_rate_limit = _extract_rate_limit(resp.headers)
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


def get_available_models(database=None) -> List[dict]:
    """Return the 3 supported free-tier LLM providers, config status, and daily quota info."""
    def _is_set(val: str) -> bool:
        return bool(val and not val.strip().startswith("your_"))

    limits = {
        "gemini": config.GEMINI_DAILY_LIMIT,
        "groq": config.GROQ_DAILY_LIMIT,
        "openrouter": config.OPENROUTER_DAILY_LIMIT,
    }
    quotas = database.get_all_provider_quotas(limits) if database else {}

    def _quota_for(pid: str) -> Dict[str, Any]:
        if pid in quotas:
            return quotas[pid]
        lim = limits[pid]
        return {
            "provider": pid,
            "used": 0,
            "limit": lim,
            "remaining": lim,
            "api_remaining": None,
            "api_limit": None,
            "exhausted": False,
            "last_error": None,
        }

    return [
        {
            "id": "gemini",
            "name": PROVIDER_LABELS["gemini"],
            "model": config.GEMINI_MODEL,
            "description": "Default • 1M context window + auto-failover",
            "configured": _is_set(config.GEMINI_API_KEY),
            "signup_url": "https://aistudio.google.com/",
            "quota": _quota_for("gemini"),
        },
        {
            "id": "groq",
            "name": PROVIDER_LABELS["groq"],
            "model": config.GROQ_MODEL,
            "description": "Ultra-fast open-source inference",
            "configured": _is_set(config.GROQ_API_KEY),
            "signup_url": "https://console.groq.com/keys",
            "quota": _quota_for("groq"),
        },
        {
            "id": "openrouter",
            "name": PROVIDER_LABELS["openrouter"],
            "model": config.OPENROUTER_MODEL,
            "description": "Flexible access to free open-source models",
            "configured": _is_set(config.OPENROUTER_API_KEY),
            "signup_url": "https://openrouter.ai/settings/keys",
            "quota": _quota_for("openrouter"),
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


def generate_with_fallback(
    prompt: str,
    system_prompt: Optional[str] = None,
    temperature: float = 0.3,
    preferred_provider: Optional[str] = None,
    database=None,
) -> Dict[str, Any]:
    """Generate a response, automatically failing over across configured providers on error or quota exhaustion."""
    requested = (preferred_provider or config.LLM_PROVIDER or "gemini").lower().strip()
    models_meta = {m["id"]: m for m in get_available_models(database=database)}
    if requested not in models_meta:
        requested = "gemini"

    # Try requested provider first, then configured & non-exhausted alternatives
    candidate_order = [requested] + [pid for pid in ("gemini", "groq", "openrouter") if pid != requested]
    failure_details: List[str] = []
    first_brief_reason: Optional[str] = None

    for idx, pid in enumerate(candidate_order):
        meta = models_meta[pid]
        quota = meta.get("quota", {})

        # Skip secondary providers that aren't configured or are already exhausted
        if idx > 0 and (not meta.get("configured") or quota.get("exhausted")):
            continue

        # If requested provider is already marked exhausted in DB, record reason and fail over
        if idx == 0 and quota.get("exhausted"):
            reason = f"{meta['name']} daily quota is exhausted"
            first_brief_reason = reason
            failure_details.append(f"[{pid}] {quota.get('last_error') or reason}")
            continue

        try:
            client = get_llm_client(pid)
            text = client.generate(
                prompt=prompt,
                system_prompt=system_prompt,
                temperature=temperature,
            )
            if database is not None:
                rl = getattr(client, "last_rate_limit", None) or {}
                database.record_provider_success(
                    pid,
                    config.get_daily_limit(pid),
                    api_remaining=rl.get("api_remaining"),
                    api_limit=rl.get("api_limit"),
                )

            return {
                "text": text,
                "provider": pid,
                "provider_name": meta["name"],
                "requested_provider": requested,
                "requested_provider_name": models_meta[requested]["name"],
                "fallback_used": pid != requested,
                "fallback_reason_brief": first_brief_reason,
                "fallback_error_detail": "\n".join(failure_details) if failure_details else None,
            }
        except Exception as e:
            err_str = str(e)
            exhausted = is_quota_error(err_str)
            brief = summarize_error_brief(pid, err_str)
            if first_brief_reason is None:
                first_brief_reason = brief
            failure_details.append(f"[{pid}] {err_str}")
            logger.warning(f"LLM provider '{pid}' failed ({brief}): {err_str}")
            if database is not None:
                database.record_provider_error(
                    pid,
                    config.get_daily_limit(pid),
                    error_msg=err_str,
                    is_exhausted=exhausted,
                )

    raise AllProvidersFailedError(
        brief=first_brief_reason or "All configured AI models are currently unavailable or exhausted.",
        detail="\n".join(failure_details),
    )


llm = get_llm_client()
