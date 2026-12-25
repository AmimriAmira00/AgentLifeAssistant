"""LLM/embedding provider factory.

Keeps Ollama as the default (offline/local). Gemini is optional and selected via env.
Imports provider SDKs lazily so the unused provider does not need to be installed.
"""

from __future__ import annotations

import json

from app.config import settings


def _runtime(key: str, default):
    # Lazy import to avoid circular imports during config/bootstrap.
    try:
        from app.services import app_settings_service

        return app_settings_service.get(key, default)
    except Exception:
        return default


def _require_gemini_key() -> str:
    key = str(_runtime("gemini_api_key", settings.gemini_api_key) or "").strip()
    if not key:
        raise ValueError(
            "GEMINI_API_KEY is not set. Add it in Settings or .env, or switch LLM_PROVIDER back to 'ollama'."
        )
    return key


def _provider_name(value: str | None, default: str = "ollama") -> str:
    name = (value or default).strip().lower()
    if name not in {"ollama", "gemini"}:
        raise ValueError(f"Unsupported provider '{value}'. Use 'ollama' or 'gemini'.")
    return name


def chat_provider() -> str:
    return _provider_name(_runtime("llm_provider", settings.llm_provider))


def embedding_provider() -> str:
    # Default embeddings to the chat provider when EMBEDDING_PROVIDER is unset.
    raw = _runtime("embedding_provider", settings.embedding_provider) or chat_provider()
    return _provider_name(raw)


def build_chat_model(*, temperature: float = 0.2):
    """Return a LangChain chat model for the configured provider."""
    provider = chat_provider()
    if provider == "gemini":
        try:
            from langchain_google_genai import ChatGoogleGenerativeAI
        except Exception as exc:  # pragma: no cover - depends on optional package
            raise ValueError(
                "Gemini provider selected but langchain-google-genai is not installed. "
                "Run: pip install langchain-google-genai"
            ) from exc
        return ChatGoogleGenerativeAI(
            model=str(_runtime("gemini_model", settings.gemini_model) or settings.gemini_model),
            google_api_key=_require_gemini_key(),
            temperature=temperature,
        )
    from langchain_ollama import ChatOllama

    return ChatOllama(
        model=str(_runtime("ollama_model", settings.ollama_model) or settings.ollama_model),
        base_url=str(_runtime("ollama_base_url", settings.ollama_base_url) or settings.ollama_base_url),
        temperature=temperature,
    )


def build_embeddings():
    """Return an embeddings model for document indexing/search."""
    provider = embedding_provider()
    if provider == "gemini":
        try:
            from langchain_google_genai import GoogleGenerativeAIEmbeddings
        except Exception as exc:  # pragma: no cover - depends on optional package
            raise ValueError(
                "Gemini embeddings selected but langchain-google-genai is not installed. "
                "Run: pip install langchain-google-genai"
            ) from exc
        return GoogleGenerativeAIEmbeddings(
            model=str(_runtime('gemini_embedding_model', settings.gemini_embedding_model) or settings.gemini_embedding_model),
            google_api_key=_require_gemini_key(),
        )
    from langchain_ollama import OllamaEmbeddings

    return OllamaEmbeddings(
        model=str(_runtime('embedding_model', settings.embedding_model) or settings.embedding_model),
        base_url=str(_runtime("ollama_base_url", settings.ollama_base_url) or settings.ollama_base_url),
    )


def message_text(message) -> str:
    """Extract plain text from a LangChain message (handles both str and block content)."""
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
        if parts:
            return "\n".join(parts)
        return json.dumps(content, ensure_ascii=False)
    return str(content)


def chat_provider_label() -> str:
    provider = chat_provider()
    if provider == "gemini":
        model = _runtime("gemini_model", settings.gemini_model)
        return f"Gemini ({model})"
    model = _runtime("ollama_model", settings.ollama_model)
    return f"Ollama ({model})"


def embedding_provider_label() -> str:
    provider = embedding_provider()
    if provider == "gemini":
        return f"Gemini ({_runtime('gemini_embedding_model', settings.gemini_embedding_model)})"
    return f"Ollama ({settings.embedding_model})"


def is_transient_error(exc: Exception) -> bool:
    text = str(exc).lower()
    markers = (
        "429", "500", "502", "503", "504", "resource_exhausted", "unavailable",
        "deadline_exceeded", "timeout", "timed out", "connection", "remoteprotocolerror",
        "internal error", "try again",
    )
    return any(marker in text for marker in markers)


def _error_hint(exc: Exception | None) -> str:
    if exc is None:
        return ""
    text = str(exc)
    key = str(_runtime("gemini_api_key", settings.gemini_api_key) or "")
    if key:
        text = text.replace(key, "<redacted>")
    if "401" in text or "UNAUTHENTICATED" in text or "API key not valid" in text:
        return " The saved Gemini API key is invalid — paste a fresh key in Settings."
    if "429" in text or "RESOURCE_EXHAUSTED" in text or "quota" in text.lower():
        return " Gemini rate limit or quota reached — wait a bit, or check your Google AI Studio quota."
    if "404" in text and "model" in text.lower():
        return " The configured Gemini model is unavailable — try another model in Settings."
    if "thought_signature" in text:
        return " This Gemini model needs thought-signature support — update langchain-google-genai to >=4."
    if is_transient_error(exc):
        return " Google's Gemini service returned a temporary error — try again in a moment."
    short = " ".join(text.split())[:180]
    return f" Details: {short}" if short else ""


def chat_unavailable_message(exc: Exception | None = None) -> str:
    if chat_provider() == "gemini":
        return (
            "Gemini is unavailable or the agent failed. Check the API key, model, "
            "and your internet connection, or switch LLM provider back to Ollama in Settings."
            + _error_hint(exc)
        )
    return (
        "Local Ollama is unavailable or the agent failed. Check that Ollama is running and the "
        "configured model is installed."
    )


def embedding_unavailable_message(exc: Exception | None = None) -> str:
    if embedding_provider() == "gemini":
        return (
            "Could not embed this document with Gemini. Check the API key, "
            "embedding model, and your internet connection."
            + _error_hint(exc)
        )
    model = settings.embedding_model
    return (
        "Could not embed this document. Check that Ollama is running and "
        f"'{model}' is installed (ollama pull {model})."
    )
