"""Thin Claude client: tool calls for structured output, a disk cache so a
repeated request never costs twice, and a spend ledger with a hard per-run cap."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from .config import Settings, price_for


class BudgetExceeded(RuntimeError):
    pass


@dataclass
class Spend:
    input_tokens: int = 0
    output_tokens: int = 0
    usd: float = 0.0
    calls: int = 0
    cached: int = 0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def as_dict(self) -> dict:
        return {k: getattr(self, k) for k in ("input_tokens", "output_tokens", "usd", "calls", "cached")}


class LLM(Protocol):
    spend: Spend

    def call_tool(self, *, model: str, system: str, image_png: bytes | None, text: str,
                  tool: dict, max_tokens: int, tag: str) -> dict: ...


class ClaudeLLM:
    def __init__(self, settings: Settings):
        if not settings.api_key:
            raise SystemExit("No API key. Set PID_API_KEY (and ANTHROPIC_BASE_URL) in your environment or .env file.")
        import anthropic

        self.settings = settings
        self.client = anthropic.Anthropic(api_key=settings.api_key, base_url=settings.base_url, max_retries=4)
        self.spend = Spend()
        settings.cache_dir.mkdir(parents=True, exist_ok=True)
        settings.ledger_path.parent.mkdir(parents=True, exist_ok=True)

    def _key(self, *parts: Any) -> str:
        h = hashlib.sha256()
        for p in parts:
            h.update(p if isinstance(p, bytes) else json.dumps(p, sort_keys=True).encode())
        return h.hexdigest()[:32]

    def call_tool(self, *, model, system, image_png, text, tool, max_tokens, tag) -> dict:
        effort = self.settings.effort.strip()
        key = self._key(model, system, text, tool, max_tokens, effort, image_png or b"")
        path = self.settings.cache_dir / f"{key}.json"
        if path.exists():
            with self.spend.lock:
                self.spend.cached += 1
            return json.loads(path.read_text(encoding="utf-8"))["result"]

        content: list[dict] = []
        if image_png:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                        "data": base64.b64encode(image_png).decode()}})
        # Current models reject a forced tool call, so ask for it in words and check that it happened.
        content.append({"type": "text", "text": f"{text}\n\nAnswer only by calling the {tool['name']} tool."})
        extra = {"output_config": {"effort": effort}} if effort else {}
        for _ in range(2):  # one retry if the model answers in text instead
            with self.spend.lock:
                if self.spend.usd >= self.settings.max_run_usd:
                    raise BudgetExceeded(f"Run spend reached ${self.spend.usd:.2f} "
                                         f"(cap ${self.settings.max_run_usd:.2f}).")
            t0 = time.time()
            resp = self.client.messages.create(
                model=model, max_tokens=max_tokens, system=system,
                messages=[{"role": "user", "content": content}],
                tools=[tool], tool_choice={"type": "auto"}, **extra,
            )
            truncated = resp.stop_reason == "max_tokens"
            self._record(model, tag, resp.usage, time.time() - t0, truncated)
            result = next((b.input for b in resp.content if b.type == "tool_use" and b.name == tool["name"]), None)
            if truncated or result is not None or resp.stop_reason == "refusal":
                break
        if result is None:
            raise RuntimeError(f"{tag}: model returned no tool call (stop reason: {resp.stop_reason})")
        if truncated:  # incomplete: use what arrived, say so, and do not cache it
            result.setdefault("warnings", []).append("the model's answer was cut off, so items may be missing")
            return result
        path.write_text(json.dumps({"tag": tag, "model": model, "result": result}), encoding="utf-8")
        return result

    def _record(self, model: str, tag: str, usage, secs: float, truncated: bool) -> None:
        """Add one paid response to this run's spend and to the ledger."""
        with self.spend.lock:
            self.spend.usd += record_spend(self.settings.ledger_path, tag, model, usage, secs, truncated)
            self.spend.input_tokens += usage.input_tokens
            self.spend.output_tokens += usage.output_tokens
            self.spend.calls += 1


def record_spend(path: Path, tag: str, model: str, usage, secs: float, truncated: bool = False) -> float:
    """Write one paid response to the ledger and return its cost. Cached input is billed at its own rates."""
    pin, pout = price_for(model)
    written = getattr(usage, "cache_creation_input_tokens", None) or 0
    reread = getattr(usage, "cache_read_input_tokens", None) or 0
    usd = ((usage.input_tokens + 1.25 * written + 0.1 * reread) * pin + usage.output_tokens * pout) / 1e6
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a") as f:
        f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tag": tag, "model": model,
                            "in": usage.input_tokens + written + reread, "out": usage.output_tokens,
                            "usd": round(usd, 5), "secs": round(secs, 1), "truncated": truncated}) + "\n")
    return usd


def total_ledger_usd(path: Path, tag: str | None = None) -> float:
    if not path.exists():
        return 0.0
    entries = (json.loads(line) for line in path.read_text().splitlines() if line.strip())
    return sum(e["usd"] for e in entries if tag is None or e["tag"] == tag)
