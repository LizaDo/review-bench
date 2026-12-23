"""Execution adapters: one per provider API and per product type.

Every adapter turns its provider's answer into the same shape: findings plus token usage (input,
cached input, output, reasoning). Reasoning tokens are part of output and billed as output by every
major provider, so the effort level shows up in cost through output tokens.

The provider adapters follow each provider's documented request and response shape but have not been
run against the live APIs from this repository yet: the first real run should be a few cases per
model. `Simulated` stands in for models and products when a run is planned with `simulate`: it
exercises planning, execution, storage and reporting without sending anything out. Its findings are
random, so its scores mean nothing.
"""

from __future__ import annotations

import hashlib
import json
import os
import random
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .builtin import BUILTINS, SkipTool

MAX_DIFF_CHARS = 60_000
MAX_CONTEXT_CHARS = 6_400
RETRY_STATUS = {408, 429, 500, 502, 503, 504, 529}
RETRIES = 4


@dataclass
class Usage:
    input: int = 0
    cached: int = 0
    output: int = 0
    reasoning: int = 0


@dataclass
class Result:
    findings: list[dict]
    usage: Usage = field(default_factory=Usage)
    latency_ms: int = 0
    cost_usd: float | None = None   # set by products that bill per case; models are priced by the worker


class BadAnswer(ValueError):
    """The provider answered, and charged, but the answer cannot be read."""

    def __init__(self, message: str, usage: Usage | None = None):
        super().__init__(message)
        self.usage = usage or Usage()


def render(prompt: str, case: dict) -> str:
    context = ""
    if "{context}" in prompt:
        parts, size = [], 0
        for path, text in case.get("files_after", {}).items():
            chunk = f"### {path}\n{text}"
            parts.append(chunk[: max(0, MAX_CONTEXT_CHARS - size)])
            size += len(chunk)
            if size >= MAX_CONTEXT_CHARS:
                break
        context = "\n\n".join(parts)
    values = {"description": case["description"], "diff": case["diff"][:MAX_DIFF_CHARS], "context": context}
    # one pass, so a diff that itself contains "{context}" is left as it is
    return re.sub(r"\{(description|diff|context)\}", lambda m: values[m.group(1)], prompt)


def parse_findings(text: str) -> list[dict]:
    """The model's JSON answer. An unreadable answer is an error, not "no findings"."""
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    try:
        found = json.loads(match.group(0))["findings"] if match else None
    except (json.JSONDecodeError, KeyError, TypeError):
        found = None
    if not isinstance(found, list):
        raise BadAnswer(f"the answer is not in the findings format: {(text or '')[:120]!r}")
    return normalise(found)


def normalise(found) -> list[dict]:
    """One common format: file, line, category, severity 1-5, message."""
    out = []
    for f in found:
        if not isinstance(f, dict):
            continue
        try:
            severity = min(5, max(1, int(f.get("severity") or 1)))
        except (TypeError, ValueError):
            severity = 1
        line = f.get("line")
        out.append({"file": str(f["file"]) if f.get("file") else None,
                    "line": line if isinstance(line, int) else None,
                    "category": str(f.get("category") or "")[:80], "severity": severity,
                    "message": str(f.get("message") or "")[:2000]})
    return out


def _post(url: str, body: dict, headers: dict, timeout: int = 600) -> dict:
    data = json.dumps(body).encode()
    for attempt in range(RETRIES):
        req = urllib.request.Request(url, data=data, headers={"Content-Type": "application/json", **headers})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRY_STATUS or attempt == RETRIES - 1:
                raise RuntimeError(f"HTTP {exc.code}: {exc.read()[:300]!r}") from exc
        except (urllib.error.URLError, TimeoutError) as exc:
            if attempt == RETRIES - 1:
                raise RuntimeError(f"endpoint not reachable: {exc}") from exc
        time.sleep(2 ** attempt + random.random())
    raise AssertionError("unreachable")


def _key(env: str | None) -> str:
    value = os.environ.get(env or "")
    if not value:
        raise SkipTool(f"{env} is not set")
    return value


class ModelAdapter:
    remote = True

    def __init__(self, model_row, effort: str, prompt: str, max_tokens: int):
        self.model, self.effort, self.prompt, self.max_tokens = model_row, effort, prompt, max_tokens

    def key(self) -> str:
        return _key(self.model["key_env"])

    def check(self) -> None:
        self.key()

    def review(self, case: dict) -> Result:
        start = time.perf_counter()
        text, usage = self.call(render(self.prompt, case))
        try:
            findings = parse_findings(text)
        except BadAnswer as exc:
            raise BadAnswer(str(exc), usage) from None
        return Result(findings, usage, int((time.perf_counter() - start) * 1000))

    def call(self, prompt: str) -> tuple[str, Usage]:
        raise NotImplementedError

    @property
    def has_effort(self) -> bool:
        return bool(self.effort) and self.effort != "default"


class Anthropic(ModelAdapter):
    """Messages API; effort goes in output_config.effort."""

    def call(self, prompt):
        body = {"model": self.model["id"], "max_tokens": self.max_tokens,
                "messages": [{"role": "user", "content": prompt}]}
        if self.has_effort:
            body["output_config"] = {"effort": self.effort}
        r = _post(f"{self.model['base_url']}/messages", body,
                  {"x-api-key": self.key(), "anthropic-version": "2023-06-01"})
        text = "".join(b.get("text", "") for b in r.get("content", []) if b.get("type") == "text")
        u = r.get("usage", {})
        return text, Usage(u.get("input_tokens", 0) + u.get("cache_read_input_tokens", 0),
                           u.get("cache_read_input_tokens", 0), u.get("output_tokens", 0), 0)


class OpenAIResponses(ModelAdapter):
    """Responses API; effort goes in reasoning.effort."""

    def call(self, prompt):
        body = {"model": self.model["id"], "input": prompt, "max_output_tokens": self.max_tokens}
        if self.has_effort:
            body["reasoning"] = {"effort": self.effort}
        r = _post(f"{self.model['base_url']}/responses", body, {"Authorization": f"Bearer {self.key()}"})
        text = "".join(c.get("text", "") for item in r.get("output", []) if item.get("type") == "message"
                       for c in item.get("content", []) if c.get("type") == "output_text")
        u = r.get("usage", {})
        return text, Usage(u.get("input_tokens", 0), (u.get("input_tokens_details") or {}).get("cached_tokens", 0),
                           u.get("output_tokens", 0), (u.get("output_tokens_details") or {}).get("reasoning_tokens", 0))


class Gemini(ModelAdapter):
    """generateContent; effort goes in generationConfig.thinkingConfig.thinkingLevel."""

    def call(self, prompt):
        cfg = {"maxOutputTokens": self.max_tokens}
        if self.has_effort:
            cfg["thinkingConfig"] = {"thinkingLevel": self.effort}
        r = _post(f"{self.model['base_url']}/models/{self.model['id']}:generateContent",
                  {"contents": [{"parts": [{"text": prompt}]}], "generationConfig": cfg},
                  {"x-goog-api-key": self.key()})
        parts = ((r.get("candidates") or [{}])[0].get("content") or {}).get("parts", [])
        text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
        u = r.get("usageMetadata", {})
        thoughts = u.get("thoughtsTokenCount", 0)
        return text, Usage(u.get("promptTokenCount", 0), u.get("cachedContentTokenCount", 0),
                           u.get("candidatesTokenCount", 0) + thoughts, thoughts)


class OpenAIChat(ModelAdapter):
    """OpenAI-compatible chat completions, used by most open-weight hosts."""

    def call(self, prompt):
        body = {"model": self.model["id"], "messages": [{"role": "user", "content": prompt}],
                "max_tokens": self.max_tokens}
        if self.has_effort:
            body["reasoning_effort"] = self.effort
        r = _post(f"{self.model['base_url']}/chat/completions", body, {"Authorization": f"Bearer {self.key()}"})
        text = (r.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
        u = r.get("usage", {})
        return text, Usage(u.get("prompt_tokens", 0), (u.get("prompt_tokens_details") or {}).get("cached_tokens", 0),
                           u.get("completion_tokens", 0),
                           (u.get("completion_tokens_details") or {}).get("reasoning_tokens", 0))


class Simulated:
    """Nothing goes out. Token usage follows catalog/cost.yaml with noise; findings are random.

    It cannot see labels (execution never can), so its alarms are unrelated to the truth."""

    remote = False

    def __init__(self, content: dict, effort: str | None, cost_cfg: dict, seed_key: str):
        self.content, self.effort, self.cost, self.seed_key = content, effort, cost_cfg, seed_key

    def check(self) -> None:
        pass

    def review(self, case):
        rng = random.Random(hashlib.sha256(f"{self.seed_key}|{case['id']}".encode()).hexdigest())
        findings = []
        if rng.random() < 0.3:
            findings.append({"file": None, "line": None, "category": "simulated", "severity": 3,
                             "message": "Simulated finding"})
        if self.content["kind"] != "prompt":
            return Result(findings, Usage(), int(20_000 * rng.uniform(0.7, 1.3)), self.content.get("price_per_case_usd") or 0.0)
        lvl = self.effort if self.effort in self.cost["output_tokens"] else "medium"
        tin = len(render(self.content["prompt"], case)) // 4
        tout = int(self.cost["output_tokens"][lvl] * rng.uniform(0.6, 1.4))
        reasoning = int(tout * (0.3 if lvl in ("none", "minimal", "low") else 0.7))
        latency = int(self.cost["seconds_per_call"][lvl] * rng.uniform(0.7, 1.3) * 1000)
        return Result(findings, Usage(tin, 0, tout, reasoning), latency)


class ProductApi:
    """A product behind an HTTP API. Contract: POST {id, description, diff, files_after};
    answer {"findings": [...], "cost_usd"?}."""

    remote = True

    def __init__(self, content: dict):
        self.c = content

    def check(self) -> None:
        if self.c.get("key_env"):
            _key(self.c["key_env"])

    def review(self, case):
        headers = {"Authorization": f"Bearer {_key(self.c['key_env'])}"} if self.c.get("key_env") else {}
        start = time.perf_counter()
        r = _post(self.c["endpoint"], {k: case[k] for k in ("id", "description", "diff", "files_after")}, headers, 120)
        if not isinstance(r.get("findings"), list):
            raise ValueError("the product's answer has no findings list")
        return Result(normalise(r["findings"]), Usage(), int((time.perf_counter() - start) * 1000),
                      float(r.get("cost_usd", self.c.get("price_per_case_usd") or 0.0)))


class ProductApp:
    remote = True

    def __init__(self, content: dict):
        self.c = content

    def check(self) -> None:
        raise SkipTool("replaying past changes into a sandbox repository is not built yet")

    def review(self, case):
        self.check()


class Builtin:
    remote = False

    def __init__(self, key: str):
        self.tool = BUILTINS[key]()

    def check(self) -> None:
        pass

    def review(self, case):
        start = time.perf_counter()
        out = self.tool.review(case)
        return Result(normalise(out["findings"]), Usage(), int((time.perf_counter() - start) * 1000), 0.0)


MODEL_ADAPTERS = {"anthropic": Anthropic, "openai_responses": OpenAIResponses, "gemini": Gemini,
                  "openai_chat": OpenAIChat}
