"""List prices for the paid providers Buddy calls, to estimate live cost (#296).

These are estimates for monitoring, not invoices: provider bills are authoritative and
promotions, credits and tiers change the real amount. Each entry carries the date it was
checked and where; update the numbers, the date and the source together.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    usd_per_million_input_tokens: float = 0.0
    usd_per_million_output_tokens: float = 0.0
    usd_per_audio_minute: float = 0.0
    checked: str = ""
    source: str = ""


PRICES: dict[str, Price] = {
    # Jev 1.14 (live slide decisions): input tokens billed, output tokens free.
    "jev": Price(
        usd_per_million_input_tokens=0.042,
        checked="2026-12-02",
        source="https://docs.typesafe.ai/models",
    ),
    # Cohere Command A (spoken web search queries and answers, Cohere decisions).
    "cohere_chat": Price(
        usd_per_million_input_tokens=2.50,
        usd_per_million_output_tokens=10.00,
        checked="2026-12-03",
        source="https://cohere.com/pricing",
    ),
    # Cohere Embed v5 (slide retrieval); the Pro document model's rate, the higher of the two.
    "cohere_embed": Price(
        usd_per_million_input_tokens=0.12,
        checked="2026-12-03",
        source="https://cohere.com/pricing",
    ),
    # Deepgram Nova-3 streaming, monolingual pay-as-you-go list rate (promotions run lower).
    "deepgram": Price(
        usd_per_audio_minute=0.0077,
        checked="2026-12-03",
        source="https://deepgram.com/pricing",
    ),
    # Claude Sonnet 4.6 judging visual QA screenshots (PDF and PowerPoint checks), same rate.
    "bedrock_visual_qa": Price(
        usd_per_million_input_tokens=3.30,
        usd_per_million_output_tokens=16.50,
        checked="2026-12-03",
        source="https://aws.amazon.com/bedrock/pricing/",
    ),
    # Claude Sonnet 4.6 on Bedrock through the EU inference profile (regional rate).
    "bedrock": Price(
        usd_per_million_input_tokens=3.30,
        usd_per_million_output_tokens=16.50,
        checked="2026-12-03",
        source="https://aws.amazon.com/bedrock/pricing/",
    ),
}


def estimated_cost_usd(
    provider: str,
    *,
    input_tokens: int = 0,
    output_tokens: int = 0,
    audio_seconds: float = 0.0,
) -> float:
    """Estimated list-price cost of one provider call; unknown providers cost 0."""
    price = PRICES.get(provider)
    if price is None:
        return 0.0
    return (
        input_tokens * price.usd_per_million_input_tokens / 1_000_000
        + output_tokens * price.usd_per_million_output_tokens / 1_000_000
        + audio_seconds / 60 * price.usd_per_audio_minute
    )
