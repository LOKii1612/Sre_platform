"""Runtime config: .env loading + per-role model selection.

Model tiering is by task difficulty (see docs/STATUS / the Step-2 notes):
  * diagnose -> Opus (highest stakes; drives remediation). Default.
  * present  -> Haiku (pure formatting of an already-decided Decision; cheap). Future presenter role.
  * escalate -> Opus at higher effort (hard/novel incidents).

Defaults are Opus-first on purpose: downgrading the safety-critical reasoner is a decision the Step-7
eval must justify, not a hunch. Override any role with an env var (e.g. SRE_MODEL_DIAGNOSE=claude-sonnet-5-5).
"""

from __future__ import annotations

import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]

_DEFAULT_MODELS: dict[str, dict[str, str]] = {
    "claude": {
        "diagnose": "claude-opus-5-5",
        "present": "claude-haiku-5-5",
        "escalate": "claude-opus-5-5",
    },
    # GroqCloud. Verified 2026-12-07: the Llama ids (llama-3.3-70b-versatile,
    # llama-3.1-8b-instant) were retired from the free and developer tiers in August 2026 and are
    # Enterprise-only, so the production text models are the GPT-OSS pair. 131k context on both.
    # Check https://console.groq.com/docs/models before changing these -- Groq retires ids often,
    # and a dead id fails at call time with a 404, not at startup.
    "groq": {
        "diagnose": "openai/gpt-oss-120b",
        "present": "openai/gpt-oss-20b",
        "escalate": "openai/gpt-oss-120b",
    },
}


def load_env(path: Path | None = None) -> None:
    """Load KEY=VALUE pairs from .env into the environment (does not override already-set vars).

    Minimal, dependency-free. Real secrets live only in .env, which is gitignored.
    """
    path = path or (REPO_ROOT / ".env")
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def model_for(role: str, provider: str = "claude") -> str:
    """Model id for a role on a provider.

    Resolution order: `SRE_MODEL_<PROVIDER>_<ROLE>`, then `SRE_MODEL_<ROLE>`, then the provider's
    default. The provider-specific var exists so setting `SRE_MODEL_DIAGNOSE` for Claude work does
    not accidentally hand a Claude model id to Groq, which would 404 at call time.
    """
    provider = (provider or "claude").strip().lower()
    scoped = os.getenv(f"SRE_MODEL_{provider.upper()}_{role.upper()}")
    if scoped:
        return scoped
    table = _DEFAULT_MODELS.get(provider, _DEFAULT_MODELS["claude"])
    fallback = table.get(role) or table["diagnose"]
    # The unscoped override stays honoured for the default provider, so existing .env files work.
    if provider == "claude":
        return os.getenv(f"SRE_MODEL_{role.upper()}") or fallback
    return fallback


# USD per 1,000,000 tokens (input, output). Used only to print a run's real dollar cost from the
# API's reported token usage -- an unknown model yields None and prints "n/a", never a wrong number.
_PRICE_PER_MTOK = {
    # Claude. Source: claude-api pricing table (2026-11).
    "claude-opus-5-5": (4.0, 20.0),
    "claude-opus-5": (5.0, 25.0),
    "claude-sonnet-5-5": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
    "claude-haiku-5-5": (0.10, 0.50),
    # GroqCloud (2026-12-07). Sources disagree: Groq's own docs page showed 0.33/0.71 for
    # gpt-oss-120b while most third-party trackers list 0.15/0.60, and that docs page looked
    # stale. The lower figure is used because more sources agree on it; either way this is ~2
    # orders of magnitude under Opus, which is the point. Verify at groq.com/pricing if the
    # printed cost needs to be exact -- it is a display, not a control.
    "openai/gpt-oss-120b": (0.15, 0.60),
    "openai/gpt-oss-20b": (0.10, 0.50),
}


def cost_usd(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """Exact USD cost for a call, or None if the model's price isn't known here."""
    price = _PRICE_PER_MTOK.get(model)
    if price is None:
        return None
    price_in, price_out = price
    return input_tokens / 1_000_000 * price_in + output_tokens / 1_000_000 * price_out
