"""A tiny client for the local Ollama server: ask something, get JSON back that fits a schema.

Used where a person would otherwise have to decide between a few concrete options (which
MusicBrainz release is this album?). The model only ever CHOOSES; every value that ends up in
a tag comes from MusicBrainz, never from the model's own wording.

Environment: OLLAMA_URL (default http://127.0.0.1:11434), OLLAMA_MODEL (default qwen2.5:3b).
"""
import json
import os
import urllib.error
import urllib.request

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")
MODEL = os.environ.get("OLLAMA_MODEL", "qwen2.5:3b")


class AIUnavailable(Exception):
    """Ollama isn't running, or the model hasn't been pulled yet."""


def available(url=None, model=None):
    """True when the server answers and the model is installed."""
    url, model = (url or OLLAMA_URL), (model or MODEL)
    try:
        with urllib.request.urlopen(f"{url}/api/tags", timeout=5) as r:
            names = [m["name"] for m in json.load(r).get("models", [])]
    except (urllib.error.URLError, OSError, ValueError):
        return False
    return any(n == model or (":" not in model and n.startswith(model + ":")) for n in names)


def ask_json(system, user, schema, model=None, url=None, timeout=600):
    """One question, one JSON answer. Temperature 0 so the same question gets the same answer.
    Raises AIUnavailable if the server can't be reached, ValueError if the reply isn't JSON."""
    url, model = (url or OLLAMA_URL), (model or MODEL)
    body = json.dumps({
        "model": model,
        "stream": False,
        "format": schema,
        "options": {"temperature": 0, "num_ctx": 4096},
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
    }).encode()
    req = urllib.request.Request(f"{url}/api/chat", data=body, headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            reply = json.load(r)
    except (urllib.error.URLError, OSError) as e:
        raise AIUnavailable(f"can't reach Ollama at {url}: {e}") from e
    try:
        return json.loads(reply["message"]["content"])
    except (KeyError, ValueError) as e:
        raise ValueError(f"the model didn't return JSON: {e}") from e
