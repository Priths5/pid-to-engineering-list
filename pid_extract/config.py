"""Settings, read from environment variables or a local .env file (never committed)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

SHELL_ENV = dict(os.environ)  # as started, before .env is added; the web app passes this on to runs

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # dotenv is optional
    pass

# USD per million tokens (input, output). Estimates for the cost ledger only;
# the gateway's own accounting is what actually counts against the budget.
PRICES: dict[str, tuple[float, float]] = {
    "claude-opus-5-5": (4.0, 20.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
}
DEFAULT_PRICE = (4.0, 20.0)  # assume the expensive end for unknown models


def price_for(model: str) -> tuple[float, float]:
    return PRICES.get(model, DEFAULT_PRICE)


@dataclass
class Settings:
    api_key: str | None = field(
        default_factory=lambda: os.getenv("PID_API_KEY")
        or os.getenv("ANTHROPIC_API_KEY")
        or os.getenv("ANTHROPIC_AUTH_TOKEN")
    )
    base_url: str | None = field(default_factory=lambda: os.getenv("ANTHROPIC_BASE_URL"))
    model: str = field(default_factory=lambda: os.getenv("PID_MODEL", "claude-sonnet-5-5"))
    repair_model: str = field(
        default_factory=lambda: os.getenv("PID_REPAIR_MODEL", os.getenv("PID_MODEL", "claude-sonnet-5-5"))
    )
    # How hard the model works on each request (low, medium, high). Newer models always think first,
    # and thinking is billed as output. Leave blank for models that do not take an effort setting.
    effort: str = field(default_factory=lambda: os.getenv("PID_EFFORT", "medium"))
    # Rendering and tiling
    dpi: int = 200               # tile render resolution
    repair_dpi: int = 300        # close-up re-read resolution
    tile_px: int = 1568          # Claude downsizes larger images, so stay at this edge length
    overlap_px: int = 220
    # Spend control
    max_run_usd: float = field(default_factory=lambda: float(os.getenv("PID_MAX_RUN_USD", "3.0")))
    max_repairs: int = 60
    workers: int = 4
    cache_dir: Path = field(default_factory=lambda: Path(os.getenv("PID_CACHE_DIR", ".cache/llm")))
    ledger_path: Path = field(default_factory=lambda: Path(os.getenv("PID_LEDGER", ".cache/cost_ledger.jsonl")))
