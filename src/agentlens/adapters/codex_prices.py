"""What a model reply in Codex would cost at OpenAI's list prices for its API, for the monthly budget (agentlens.budget).

Codex itself gives no month's cost: its app-server has an estimate for one session at a time, which it asks OpenAI for, and
only some plans have it (account/usage/read, 0.180). So it's worked out here from Codex's own token counts, as Claude
Code's is from its.
"""

from __future__ import annotations

# US dollars per million tokens: (input, output, read from the cache, written to it for 30 minutes). Standard prices, as
# https://developers.openai.com/api/docs/pricing had them on 2027-01-01. Listed by the start of the model's name; the
# longest wins. A model without a price for writing pays its input price for that.
PRICES = {
    "gpt-6.3-astra": (8.0, 40.0, 0.40, 10.0),
    "gpt-6.2-astra": (8.0, 40.0, 0.40, 10.0),
    "gpt-6-astra": (10.0, 50.0, 1.00, 12.5),
    "gpt-6.2-sol": (2.0, 10.0, 0.10, 2.5),
    "gpt-6.1-sol": (2.0, 10.0, 0.10, 2.5),
    "gpt-6-sol": (2.0, 10.0, 0.20, 2.5),
    "gpt-6.1-terra": (1.0, 5.0, 0.05, 1.25),
    "gpt-6-luna": (0.10, 0.50, 0.01, 0.125),
    "gpt-5.6-sol": (5.0, 30.0, 0.50, 6.25),
    "gpt-5.6-terra": (2.0, 12.0, 0.20, 2.5),
    "gpt-5.6-luna": (0.20, 1.20, 0.02, 0.25),
    "gpt-5.5": (5.0, 30.0, 0.50, 5.0),
    "gpt-5.4": (2.5, 15.0, 0.25, 2.5),
    "gpt-5.4-mini": (0.75, 4.50, 0.075, 0.75),
    "gpt-5.3-codex": (1.75, 14.0, 0.175, 1.75),
}
FALLBACK = PRICES["gpt-6.2-sol"]  # a model with no list price, as Codex's own reviewer: priced like a mid-range one
# A request with more in it than this pays more for all of it: twice for what goes in, half as much again for what comes out.
LONG, LONG_IN, LONG_OUT = 272_000, 2.0, 1.5


def cost_of(model: str, usage: dict) -> float:
    """`usage`: a reply's counts as Codex gives them, whose input has what was read from the cache and written to it."""
    def count(name: str) -> int:
        n = usage.get(name)
        return n if isinstance(n, int) and not isinstance(n, bool) and n > 0 else 0

    best = max((p for p in PRICES if model.startswith(p)), key=len, default=None)
    rate_in, rate_out, rate_read, rate_write = PRICES[best] if best else FALLBACK
    given, read, written = count("input_tokens"), count("cached_input_tokens"), count("cache_write_input_tokens")
    into = rate_in * max(0, given - read - written) + rate_read * read + rate_write * written
    out = rate_out * count("output_tokens")
    return ((into * LONG_IN + out * LONG_OUT) if given > LONG else into + out) / 1e6
