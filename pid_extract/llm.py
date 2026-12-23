"""Thin Claude client: forced tool calls for structured output, a disk cache so a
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
        key = self._key(model, system, text, tool, max_tokens, image_png or b"")
        path = self.settings.cache_dir / f"{key}.json"
        if path.exists():
            with self.spend.lock:
                self.spend.cached += 1
            return json.loads(path.read_text())["result"]

        with self.spend.lock:
            if self.spend.usd >= self.settings.max_run_usd:
                raise BudgetExceeded(f"Run spend reached ${self.spend.usd:.2f} (cap ${self.settings.max_run_usd:.2f}).")

        content: list[dict] = []
        if image_png:
            content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                                        "data": base64.b64encode(image_png).decode()}})
        content.append({"type": "text", "text": text})
        t0 = time.time()
        resp = self.client.messages.create(
            model=model, max_tokens=max_tokens, system=system,
            messages=[{"role": "user", "content": content}],
            tools=[tool], tool_choice={"type": "tool", "name": tool["name"]},
        )
        result = next((b.input for b in resp.content if b.type == "tool_use"), None)
        if result is None:
            raise RuntimeError(f"{tag}: model returned no tool call")
        pin, pout = price_for(model)
        usd = resp.usage.input_tokens * pin / 1e6 + resp.usage.output_tokens * pout / 1e6
        truncated = resp.stop_reason == "max_tokens"
        with self.spend.lock:
            self.spend.input_tokens += resp.usage.input_tokens
            self.spend.output_tokens += resp.usage.output_tokens
            self.spend.usd += usd
            self.spend.calls += 1
            with self.settings.ledger_path.open("a") as f:
                f.write(json.dumps({"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "tag": tag, "model": model,
                                    "in": resp.usage.input_tokens, "out": resp.usage.output_tokens,
                                    "usd": round(usd, 5), "secs": round(time.time() - t0, 1),
                                    "truncated": truncated}) + "\n")
        if truncated:
            result.setdefault("warnings", []).append("response truncated at max_tokens")
        path.write_text(json.dumps({"tag": tag, "model": model, "result": result}))
        return result


def total_ledger_usd(path: Path) -> float:
    if not path.exists():
        return 0.0
    return sum(json.loads(line)["usd"] for line in path.read_text().splitlines() if line.strip())
