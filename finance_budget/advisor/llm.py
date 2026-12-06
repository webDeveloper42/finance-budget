"""Tiny Ollama chat client (standard library only): streaming text plus tool calls."""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

HOST = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
if not HOST.startswith("http"):
    HOST = "http://" + HOST

TUNED = "penny-advisor"     # built from persona.md by `penny --setup`
BASE = "qwen2.5:3b"         # best tool caller among the small local models
# Sampling tuned for money talk: low temperature keeps numbers faithful, 8k context fits
# the snapshot plus a long chat while staying inside a 7 GB laptop's memory.
OPTIONS = {"temperature": 0.15, "top_p": 0.9, "repeat_penalty": 1.05, "num_ctx": 8192}


class OllamaError(RuntimeError):
    pass


def _req(path, body=None, timeout=600):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(HOST + path, data=data, headers={"Content-Type": "application/json"})
    try:
        return urllib.request.urlopen(r, timeout=timeout)
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error", str(e))
        except ValueError:
            msg = str(e)
        raise OllamaError(msg) from None
    except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
        raise OllamaError(f"can't reach Ollama at {HOST} ({getattr(e, 'reason', e)}). "
                          "Start it with: ollama serve") from None


def models() -> list[str]:
    with _req("/api/tags", timeout=5) as r:
        return [m["name"] for m in json.load(r).get("models", [])]


def pick_model(wanted: str | None = None) -> str:
    have = models()
    names = set(have) | {n.removesuffix(":latest") for n in have}
    for m in [wanted, TUNED, BASE, "llama3.2:3b"]:
        if m and m in names:
            return m
    if wanted:
        raise OllamaError(f"model '{wanted}' isn't installed. Installed: {', '.join(have) or 'none'}")
    if not have:
        raise OllamaError(f"no Ollama models installed. Try: ollama pull {BASE}")
    return have[0]


def create_tuned(persona: str, base: str = BASE) -> None:
    """Bake the finance persona and sampling settings into a named Ollama model."""
    body = {"model": TUNED, "from": base, "system": persona, "parameters": OPTIONS, "stream": False}
    with _req("/api/create", body) as r:
        json.load(r)


def chat(model, messages, tools=None, on_text=None, stop=None, num_predict=None):
    """Stream one assistant turn. Calls on_text(chunk) as text arrives.

    Returns (content, tool_calls, stats). `stop` is a threading.Event that aborts the stream.
    """
    opts = dict(OPTIONS)
    if num_predict is not None:
        opts["num_predict"] = num_predict
    body = {"model": model, "messages": messages, "stream": True, "options": opts, "keep_alive": "30m"}
    if tools:
        body["tools"] = tools
    content, calls, stats = [], [], {}
    with _req("/api/chat", body) as r:
        for line in r:
            if stop is not None and stop.is_set():
                break
            if not line.strip():
                continue
            ev = json.loads(line)
            if ev.get("error"):
                raise OllamaError(ev["error"])
            msg = ev.get("message") or {}
            if msg.get("tool_calls"):
                calls.extend(msg["tool_calls"])
            if msg.get("content"):
                content.append(msg["content"])
                if on_text:
                    on_text(msg["content"])
            if ev.get("done"):
                stats = ev
                break
    text = "".join(content)
    if not calls and tools:
        text, calls = _calls_in_text(text, {t["function"]["name"] for t in tools})
    return text, calls, stats


_JSON_CALL = re.compile(r"(?:<tool_call>\s*)?(\{.*\})\s*(?:</tool_call>)?", re.S)


def _calls_in_text(text, names):
    """Small models sometimes write the tool call as plain JSON instead of using the API."""
    m = _JSON_CALL.fullmatch(text.strip())
    if not m:
        return text, []
    try:
        obj = json.loads(m.group(1))
    except ValueError:
        return text, []
    name = obj.get("name") if isinstance(obj, dict) else None
    args = obj.get("arguments", obj.get("parameters", {}))
    if name in names and isinstance(args, dict):
        return "", [{"function": {"name": name, "arguments": args}}]
    return text, []
