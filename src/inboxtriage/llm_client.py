"""The one place the rest of the code talks to a model.

The whole point of this module is that the model is a *one-line swap*. Every
other stage depends only on the :class:`LLMClient` protocol, never on Bedrock
directly, so:

  * production uses :class:`BedrockClient` (Amazon Nova by default),
  * tests/local runs use :class:`ScriptedClient` with canned responses.

The client is deliberately tiny: it takes a system prompt + user prompt and
returns text. All prompt construction lives in the calling stages.
"""

from __future__ import annotations

import json
from typing import Protocol

from .config import get_settings


class LLMClient(Protocol):
    def complete(self, system: str, user: str, *, max_tokens: int = 1024) -> str: ...


class BedrockClient:
    """Amazon Bedrock via the unified Converse API.

    Converse gives us a single call shape that works across Nova, Claude, and
    others — swapping ``BEDROCK_MODEL_ID`` is genuinely the only change needed
    to move between model families.
    """

    def __init__(self, model_id: str | None = None, region: str | None = None):
        import boto3

        s = get_settings()
        self.model_id = model_id or s.bedrock_model_id
        self._client = boto3.client("bedrock-runtime", region_name=region or s.bedrock_region)

    def complete(self, system: str, user: str, *, max_tokens: int = 1024) -> str:
        resp = self._client.converse(
            modelId=self.model_id,
            system=[{"text": system}],
            messages=[{"role": "user", "content": [{"text": user}]}],
            inferenceConfig={"maxTokens": max_tokens, "temperature": 0.2, "topP": 0.9},
        )
        parts = resp["output"]["message"]["content"]
        return "".join(p.get("text", "") for p in parts).strip()


class ScriptedClient:
    """Deterministic client for tests/local runs.

    You can either hand it a callable that maps (system, user) -> str, or rely
    on the built-in heuristic that returns plausible JSON for the classifier.
    """

    def __init__(self, responder=None):
        self._responder = responder

    def complete(self, system: str, user: str, *, max_tokens: int = 1024) -> str:
        if self._responder is not None:
            return self._responder(system, user)
        return json.dumps({"category": "FYI / Read", "priority": 0, "reason": "scripted"})


def default_client() -> LLMClient:
    """Factory used by the handler; returns a real Bedrock client."""
    return BedrockClient()


def extract_json(text: str) -> dict | list:
    """Pull the first JSON object/array out of a model response.

    Models occasionally wrap JSON in prose or a ```json fence; this is tolerant
    of both so a stray sentence never crashes a run.
    """
    text = text.strip()
    if text.startswith("```"):
        text = text.strip("`")
        if text.lstrip().lower().startswith("json"):
            text = text.lstrip()[4:]
    start = min(
        (i for i in (text.find("{"), text.find("[")) if i != -1),
        default=-1,
    )
    if start == -1:
        raise ValueError(f"no JSON found in model output: {text[:120]!r}")
    # Walk to the matching close by scanning bracket depth, ignoring brackets
    # that appear inside JSON string literals (e.g. {"reason": "use } here"}).
    open_ch = text[start]
    close_ch = "}" if open_ch == "{" else "]"
    depth = 0
    in_str = False
    escaped = False
    for i in range(start, len(text)):
        ch = text[i]
        if in_str:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_str = False
            continue
        if ch == '"':
            in_str = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return json.loads(text[start : i + 1])
    raise ValueError("unterminated JSON in model output")
