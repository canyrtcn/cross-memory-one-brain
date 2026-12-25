"""Unified stdlib-only local and API embedding client with model discovery and private key storage."""
from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import ssl
import urllib.error
from urllib.parse import quote, urlsplit
import urllib.request

LOCAL_PROVIDERS = ("ollama", "local-openai")
API_PROVIDERS = ("gemini", "openai", "openrouter", "voyage", "cohere", "mistral", "custom-api")
PROVIDERS: dict[str, dict[str, object]] = {
    "ollama": {
        "label": "Ollama (Local)",
        "local": True,
        "default_endpoint": "http://127.0.0.1:11434",
        "default_model": "embeddinggemma",
        "default_key_env": "",
        "curated": ("embeddinggemma", "nomic-embed-text", "bge-m3", "mxbai-embed-large", "qwen3-embedding"),
    },
    "local-openai": {
        "label": "Local OpenAI-compatible",
        "local": True,
        "default_endpoint": "http://127.0.0.1:1234",
        "default_model": "text-embedding-nomic-embed-text-v1.5",
        "default_key_env": "",
        "curated": ("qwen3-embedding", "embeddinggemma", "nomic-embed-text", "bge-m3"),
    },
    "gemini": {
        "label": "Google AI Studio (Gemini)",
        "local": False,
        "default_endpoint": "https://generativelanguage.googleapis.com/v1beta",
        "default_model": "gemini-embedding-001",
        "default_key_env": "GEMINI_API_KEY",
        "fallback_envs": ("GOOGLE_API_KEY",),
        "curated": ("gemini-embedding-001", "text-embedding-004"),
    },
    "openai": {
        "label": "OpenAI",
        "local": False,
        "default_endpoint": "https://api.openai.com/v1",
        "default_model": "text-embedding-3-small",
        "default_key_env": "OPENAI_API_KEY",
        "curated": ("text-embedding-3-small", "text-embedding-3-large", "text-embedding-ada-002"),
    },
    "openrouter": {
        "label": "OpenRouter",
        "local": False,
        "default_endpoint": "https://openrouter.ai/api/v1",
        "default_model": "openai/text-embedding-3-small",
        "default_key_env": "OPENROUTER_API_KEY",
        "curated": (
            "openai/text-embedding-3-small",
            "openai/text-embedding-3-large",
            "google/gemini-embedding-001",
            "mistralai/mistral-embed-2312",
            "qwen/qwen3-embedding-8b",
        ),
    },
    "voyage": {
        "label": "Voyage AI",
        "local": False,
        "default_endpoint": "https://api.voyageai.com/v1",
        "default_model": "voyage-3.5",
        "default_key_env": "VOYAGE_API_KEY",
        "curated": ("voyage-4", "voyage-4-lite", "voyage-3.5", "voyage-3.5-lite", "voyage-3-large", "voyage-code-3", "voyage-multilingual-2"),
    },
    "cohere": {
        "label": "Cohere",
        "local": False,
        "default_endpoint": "https://api.cohere.com",
        "default_model": "embed-v4.0",
        "default_key_env": "COHERE_API_KEY",
        "curated": ("embed-v4.0", "embed-multilingual-v3.0", "embed-english-v3.0", "embed-multilingual-light-v3.0"),
    },
    "mistral": {
        "label": "Mistral AI",
        "local": False,
        "default_endpoint": "https://api.mistral.ai/v1",
        "default_model": "mistral-embed",
        "default_key_env": "MISTRAL_API_KEY",
        "curated": ("mistral-embed", "codestral-embed"),
    },
    "custom-api": {
        "label": "Custom OpenAI-compatible API",
        "local": False,
        "default_endpoint": "",
        "default_model": "",
        "default_key_env": "",
        "curated": (),
    },
}

PROVIDER_ORDER = tuple(PROVIDERS)
FORMATS = ("auto", "plain", "embeddinggemma")
MODEL_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:/-]{0,199}")
ENV_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,127}")
_EMBED_HINT_RE = re.compile(r"(?:embed|bge|e5|gte|minilm|nomic|snowflake-arctic|mxbai|voyage|jina)", re.I)


def normalize_provider(provider: str | None) -> str:
    key = (provider or "").strip().lower()
    if not key:
        return "local-openai"
    if key not in PROVIDERS:
        raise ValueError(f"Unsupported embedding provider: {provider}")
    return key


def is_loopback_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    host = "127.0.0.1" if hostname.lower() == "localhost" else hostname
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def validate_endpoint(endpoint: str, provider: str = "local-openai") -> tuple[str, str, int | None, str]:
    """Validate an embedding endpoint: loopback HTTP or remote HTTPS, never credentials or plain remote HTTP."""
    prov = normalize_provider(provider)
    raw = (endpoint or "").strip().rstrip("/")
    if not raw:
        raw = str(PROVIDERS[prov]["default_endpoint"]).rstrip("/")
    if not raw:
        raise ValueError("Enter an embedding API base URL.")
    parsed = urlsplit(raw)
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("The embedding URL cannot contain credentials, query strings, or fragments.")
    host = parsed.hostname or ""
    loopback = is_loopback_host(host)
    if parsed.scheme == "http":
        if not loopback:
            raise ValueError("Remote embedding endpoints must use HTTPS.")
    elif parsed.scheme == "https":
        if not host:
            raise ValueError("Enter a valid HTTPS host for the embedding endpoint.")
    else:
        raise ValueError("Embedding endpoints must use http:// (local loopback) or https://.")
    if prov in LOCAL_PROVIDERS and not loopback:
        raise ValueError("Local embedding providers require a loopback address (127.0.0.1 or localhost).")
    return parsed.scheme, host, parsed.port, parsed.path.rstrip("/")


def secret_path(index_path: Path) -> Path:
    return index_path.with_name("secret.json")


def save_secret(index_path: Path, provider: str, api_key: str) -> None:
    """Persist an optional direct API key outside the vault in owner-only storage."""
    from payload.scripts.review_queue import private_directory, replace_private

    target = secret_path(index_path)
    key = (api_key or "").strip()
    if not key:
        return
    private_directory(target.parent)
    payload = json.dumps({"version": 1, "provider": normalize_provider(provider), "api_key": key}, sort_keys=True) + "\n"
    replace_private(target, payload.encode("utf-8"))


def load_secret(index_path: Path | None) -> str:
    if index_path is None:
        return ""
    try:
        from payload.scripts.review_queue import ReviewError, read_private
        raw = read_private(secret_path(index_path))
        if not raw:
            return ""
        data = json.loads(raw)
        if isinstance(data, dict) and isinstance(data.get("api_key"), str):
            return data["api_key"].strip()
    except (OSError, ValueError, ImportError):
        pass
    except Exception:
        pass
    return ""


def clear_secret(index_path: Path) -> None:
    try:
        secret_path(index_path).unlink(missing_ok=True)
    except OSError:
        pass


def resolve_api_key(
    provider: str,
    *,
    api_key: str = "",
    key_env: str = "",
    index_path: Path | None = None,
) -> str:
    prov = normalize_provider(provider)
    direct = (api_key or "").strip()
    if direct:
        return direct
    stored = load_secret(index_path)
    if stored:
        return stored
    env_name = (key_env or "").strip()
    if env_name:
        if not ENV_NAME.fullmatch(env_name):
            raise ValueError("Enter a valid environment variable name (for example GEMINI_API_KEY).")
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    default_env = str(PROVIDERS[prov].get("default_key_env") or "")
    if default_env:
        val = os.environ.get(default_env, "").strip()
        if val:
            return val
    for alt in PROVIDERS[prov].get("fallback_envs", ()):
        val = os.environ.get(str(alt), "").strip()
        if val:
            return val
    return ""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise OSError("The embedding endpoint attempted an unexpected redirect.")


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: dict | None = None,
    timeout: float = 15.0,
    max_bytes: int = 8_000_000,
) -> dict:
    parsed = urlsplit(url)
    host = parsed.hostname or ""
    loopback = is_loopback_host(host)
    req_headers = {"Accept": "application/json", "User-Agent": "CM1B-Embeddings/1.29"}
    if headers:
        req_headers.update(headers)
    payload = None
    if body is not None:
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req_headers.setdefault("Content-Type", "application/json")

    if loopback:
        # Never route loopback traffic through HTTP_PROXY or follow redirects.
        conn_host = "127.0.0.1" if host.lower() == "localhost" else host
        path = parsed.path + (f"?{parsed.query}" if parsed.query else "")
        conn_cls = http.client.HTTPSConnection if parsed.scheme == "https" else http.client.HTTPConnection
        conn = conn_cls(conn_host, parsed.port, timeout=timeout)
        try:
            conn.request(method, path or "/", payload, req_headers)
            resp = conn.getresponse()
            raw = resp.read(max_bytes + 1)
            if resp.status >= 400:
                detail = raw.decode("utf-8", errors="replace").strip()[:220]
                raise OSError(f"Embedding endpoint HTTP {resp.status}: {detail or resp.reason}")
            if resp.status >= 300:
                raise OSError(f"Embedding endpoint refused redirect (HTTP {resp.status}).")
            if len(raw) > max_bytes:
                raise ValueError("Embedding response exceeded size limit.")
            return json.loads(raw.decode("utf-8"))
        finally:
            conn.close()

    if parsed.scheme != "https":
        raise ValueError("Remote embedding endpoints must use HTTPS.")
    req = urllib.request.Request(url, data=payload, headers=req_headers, method=method)
    ctx = ssl.create_default_context()
    opener = urllib.request.build_opener(_NoRedirect(), urllib.request.HTTPSHandler(context=ctx))
    try:
        with opener.open(req, timeout=timeout) as resp:
            raw = resp.read(max_bytes + 1)
            if len(raw) > max_bytes:
                raise ValueError("Embedding response exceeded size limit.")
            return json.loads(raw.decode("utf-8"))
    except urllib.error.HTTPError as err:
        detail = ""
        try:
            detail = err.read(300).decode("utf-8", errors="replace").strip()
        except Exception:
            pass
        raise OSError(f"Embedding API HTTP {err.code}: {detail or err.reason}") from None


def _openai_base(scheme: str, host: str, port: int | None, path: str) -> str:
    netloc = f"{host}:{port}" if port is not None else host
    base = f"{scheme}://{netloc}{path}"
    if not path:
        return f"{base}/v1"
    return base


_E5_MODEL_RE = re.compile(r"(?:^|[/:-])(?:multilingual-)?e5(?:[-_]|$)", re.I)
_BGE_EN_MODEL_RE = re.compile(r"bge-(?:small|base|large)-en", re.I)
_QWEN3_QUERY_INSTRUCT = "Instruct: Given a web search query, retrieve relevant passages that answer the query\nQuery: "
_BGE_QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


def _with_title(text: str, title: str | None) -> str:
    clean_title = (title or "").strip()
    return f"{clean_title}\n{text}" if clean_title else text


def _format_text(text: str, style: str, model: str, *, purpose: str, title: str | None = None) -> str:
    if style == "plain":
        return text
    if style == "embeddinggemma":
        if purpose == "query" or title is None:
            return f"task: search result | query: {text}"
        return f"title: {title} | text: {text}"
    if style != "auto":
        raise ValueError("Unsupported supplemental embedding format")

    low = model.lower()
    if "embeddinggemma" in low:
        if purpose == "query" or title is None:
            return f"task: search result | query: {text}"
        return f"title: {title} | text: {text}"
    if "qwen3-embedding" in low or "qwen3_embedding" in low:
        if purpose == "query":
            return f"{_QWEN3_QUERY_INSTRUCT}{text}"
        return _with_title(text, title)
    if "nomic-embed" in low:
        if purpose == "query":
            return f"search_query: {text}"
        return f"search_document: {_with_title(text, title)}"
    if _E5_MODEL_RE.search(low):
        if purpose == "query":
            return f"query: {text}"
        return f"passage: {_with_title(text, title)}"
    if "mxbai-embed" in low or _BGE_EN_MODEL_RE.search(low):
        if purpose == "query":
            return f"{_BGE_QUERY_PREFIX}{text}"
        return _with_title(text, title)
    if purpose == "document":
        return _with_title(text, title)
    return text


def _validate_vectors(vectors: list, expected_count: int) -> list[list[float]]:
    if (not isinstance(vectors, list) or len(vectors) != expected_count or not vectors
            or any(not isinstance(v, list) or not v or len(v) > 4096 or len(v) != len(vectors[0])
                   or not all(isinstance(x, (int, float)) and math.isfinite(x) for x in v) for v in vectors)):
        raise ValueError("Invalid embedding vectors returned by provider.")
    return [[float(x) for x in v] for v in vectors]


def list_models(
    provider: str,
    endpoint: str = "",
    *,
    api_key: str = "",
    key_env: str = "",
    index_path: Path | None = None,
    timeout: float = 12.0,
) -> list[str]:
    """List available embedding models from the chosen local server or API provider."""
    prov = normalize_provider(provider)
    scheme, host, port, path = validate_endpoint(endpoint, prov)
    netloc = f"{host}:{port}" if port is not None else host
    origin = f"{scheme}://{netloc}{path}"
    token = resolve_api_key(prov, api_key=api_key, key_env=key_env, index_path=index_path)

    if prov == "ollama":
        found: list[str] = []
        try:
            data = _http_json("GET", f"{origin}/api/tags", timeout=timeout)
            for item in data.get("models") or []:
                name = str(item.get("name") or "").strip()
                if name:
                    found.append(name)
        except OSError:
            data = _http_json("GET", f"{_openai_base(scheme, host, port, path)}/models", timeout=timeout)
            for item in data.get("data") or []:
                name = str(item.get("id") or "").strip()
                if name:
                    found.append(name)
        embed_first = [m for m in found if _EMBED_HINT_RE.search(m)]
        others = [m for m in found if m not in embed_first]
        return list(dict.fromkeys([*embed_first, *others]))

    if prov == "gemini":
        if not token:
            raise ValueError("Enter a Google AI Studio API key or set GEMINI_API_KEY.")
        data = _http_json(
            "GET",
            f"{origin}/models?pageSize=200",
            headers={"x-goog-api-key": token},
            timeout=timeout,
        )
        models = []
        for item in data.get("models") or []:
            methods = item.get("supportedGenerationMethods") or []
            if "embedContent" in methods or "batchEmbedContents" in methods:
                name = str(item.get("name") or "").removeprefix("models/").strip()
                if name:
                    models.append(name)
        return list(dict.fromkeys(models)) or list(PROVIDERS["gemini"]["curated"])

    if prov == "voyage":
        # Voyage AI does not publish a public /v1/models listing endpoint; return curated models.
        return list(PROVIDERS["voyage"]["curated"])

    if prov == "cohere":
        if not token:
            return list(PROVIDERS["cohere"]["curated"])
        try:
            data = _http_json(
                "GET",
                f"{origin}/v1/models?endpoint=embed&page_size=100",
                headers={"Authorization": f"Bearer {token}"},
                timeout=timeout,
            )
            models = [str(m.get("name") or "").strip() for m in (data.get("models") or []) if m.get("name")]
            if models:
                return list(dict.fromkeys(models))
        except OSError:
            pass
        return list(PROVIDERS["cohere"]["curated"])

    if prov == "openrouter":
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        base = _openai_base(scheme, host, port, path)
        for route in ("/embeddings/models", "/models"):
            try:
                data = _http_json("GET", f"{base}{route}", headers=headers, timeout=timeout)
                rows = data.get("data") or []
                ids = [str(item.get("id") or "").strip() for item in rows if item.get("id")]
                if route == "/models":
                    ids = [m for m in ids if _EMBED_HINT_RE.search(m)]
                if ids:
                    return list(dict.fromkeys(ids))
            except OSError:
                continue
        return list(PROVIDERS["openrouter"]["curated"])

    # local-openai, openai, mistral, custom-api
    if prov in ("openai", "mistral") and not token:
        raise ValueError(f"Enter an API key or set {PROVIDERS[prov]['default_key_env']}.")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    base = _openai_base(scheme, host, port, path)
    data = _http_json("GET", f"{base}/models", headers=headers, timeout=timeout)
    ids = [str(item.get("id") or "").strip() for item in (data.get("data") or []) if item.get("id")]
    if prov in ("openai", "mistral"):
        filtered = [m for m in ids if _EMBED_HINT_RE.search(m)]
        return list(dict.fromkeys(filtered)) or list(PROVIDERS[prov]["curated"])
    embed_first = [m for m in ids if _EMBED_HINT_RE.search(m)]
    others = [m for m in ids if m not in embed_first]
    return list(dict.fromkeys([*embed_first, *others]))


def embed_texts(
    provider: str,
    endpoint: str,
    model: str,
    texts: list[str],
    *,
    purpose: str = "document",
    style: str = "auto",
    title: str | None = None,
    api_key: str = "",
    key_env: str = "",
    index_path: Path | None = None,
    timeout: float = 30.0,
) -> list[list[float]]:
    """Embed one or more texts using any supported local or API provider."""
    prov = normalize_provider(provider)
    model_id = (model or "").strip().removeprefix("models/")
    if not MODEL_NAME.fullmatch(model_id):
        raise ValueError("Enter a valid embedding model name.")
    if style not in FORMATS:
        raise ValueError("Unsupported supplemental embedding format")
    if not texts:
        return []
    scheme, host, port, path = validate_endpoint(endpoint, prov)
    netloc = f"{host}:{port}" if port is not None else host
    origin = f"{scheme}://{netloc}{path}"
    token = resolve_api_key(prov, api_key=api_key, key_env=key_env, index_path=index_path)

    if prov == "gemini":
        if not token:
            raise ValueError("Enter a Google AI Studio API key or set GEMINI_API_KEY.")
        task_type = "RETRIEVAL_QUERY" if purpose == "query" else "RETRIEVAL_DOCUMENT"
        encoded_model = quote(model_id, safe="")
        requests_payload = []
        for raw in texts:
            item: dict = {
                "model": f"models/{model_id}",
                "content": {"parts": [{"text": raw}]},
                "taskType": task_type,
            }
            if purpose != "query" and title:
                item["title"] = title[:120]
            requests_payload.append(item)
        data = _http_json(
            "POST",
            f"{origin}/models/{encoded_model}:batchEmbedContents",
            headers={"x-goog-api-key": token},
            body={"requests": requests_payload},
            timeout=timeout,
        )
        embeddings = data.get("embeddings") or []
        vectors = [row.get("values") for row in embeddings if isinstance(row, dict)]
        return _validate_vectors(vectors, len(texts))

    if prov == "cohere":
        if not token:
            raise ValueError("Enter a Cohere API key or set COHERE_API_KEY.")
        cohere_texts = [
            _with_title(t, title) if (purpose == "document" and style == "auto") else t
            for t in texts
        ]
        data = _http_json(
            "POST",
            f"{origin}/v2/embed",
            headers={"Authorization": f"Bearer {token}"},
            body={
                "model": model_id,
                "texts": cohere_texts,
                "input_type": "search_query" if purpose == "query" else "search_document",
                "embedding_types": ["float"],
            },
            timeout=timeout,
        )
        emb = data.get("embeddings")
        vectors = emb.get("float") if isinstance(emb, dict) else emb
        return _validate_vectors(vectors, len(texts))

    formatted = [_format_text(t, style, model_id, purpose=purpose, title=title) for t in texts]

    if prov == "voyage":
        if not token:
            raise ValueError("Enter a Voyage AI API key or set VOYAGE_API_KEY.")
        base = _openai_base(scheme, host, port, path)
        data = _http_json(
            "POST",
            f"{base}/embeddings",
            headers={"Authorization": f"Bearer {token}"},
            body={
                "model": model_id,
                "input": formatted,
                "input_type": "query" if purpose == "query" else "document",
            },
            timeout=timeout,
        )
        ordered = sorted(data["data"], key=lambda row: row["index"])
        return _validate_vectors([row["embedding"] for row in ordered], len(texts))

    if prov == "ollama":
        base = _openai_base(scheme, host, port, path)
        try:
            data = _http_json("POST", f"{base}/embeddings", body={"model": model_id, "input": formatted}, timeout=timeout)
            ordered = sorted(data["data"], key=lambda row: row["index"])
            return _validate_vectors([row["embedding"] for row in ordered], len(texts))
        except OSError:
            data = _http_json("POST", f"{origin}/api/embed", body={"model": model_id, "input": formatted}, timeout=timeout)
            return _validate_vectors(data.get("embeddings") or [], len(texts))

    # local-openai, openai, openrouter, mistral, custom-api
    if prov in ("openai", "openrouter", "mistral") and not token:
        raise ValueError(f"Enter an API key or set {PROVIDERS[prov]['default_key_env']}.")
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    if prov == "openrouter":
        headers.setdefault("HTTP-Referer", "https://github.com/canyrtcn/cross-memory-one-brain")
        headers.setdefault("X-Title", "CM1B")
    base = _openai_base(scheme, host, port, path)
    data = _http_json(
        "POST",
        f"{base}/embeddings",
        headers=headers,
        body={"model": model_id, "input": formatted},
        timeout=timeout,
    )
    ordered = sorted(data["data"], key=lambda row: row["index"])
    if [row["index"] for row in ordered] != list(range(len(texts))):
        raise ValueError("Invalid supplemental embeddings")
    return _validate_vectors([row["embedding"] for row in ordered], len(texts))
