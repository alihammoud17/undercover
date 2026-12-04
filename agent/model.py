"""The model behind both agents, and what its calls cost."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AnyMessage

load_dotenv(override=True)

DEFAULT_MODEL = "claude-haiku-5-5"

# Claude Haiku 5.5's prices in US dollars per million tokens.
INPUT_PRICE = 0.10
CACHE_WRITE_PRICE = 0.125
CACHE_READ_PRICE = 0.01
OUTPUT_PRICE = 0.50


def model() -> ChatAnthropic:
    """Return the model named in MODEL_NAME, or Claude Haiku 5.5, at low effort."""
    return ChatAnthropic(
        model_name=os.getenv("MODEL_NAME") or DEFAULT_MODEL,
        output_config={"effort": "low"},
        timeout=120,
        max_retries=3,
        stop=None,
    )


@dataclass
class Usage:
    """The tokens the model reports across a run, and what they cost."""

    input: int = 0
    cache_write: int = 0
    cache_read: int = 0
    output: int = 0

    def add(self, message: AnyMessage) -> None:
        """Add the tokens one model reply reports."""
        usage = getattr(message, "usage_metadata", None)
        if not usage:
            return
        details = usage.get("input_token_details", {})
        cache_write = details.get("cache_creation", 0)
        cache_read = details.get("cache_read", 0)
        self.input += usage["input_tokens"] - cache_write - cache_read
        self.cache_write += cache_write
        self.cache_read += cache_read
        self.output += usage["output_tokens"]

    def cost(self) -> float:
        """Return the cost in US dollars."""
        return (
            self.input * INPUT_PRICE
            + self.cache_write * CACHE_WRITE_PRICE
            + self.cache_read * CACHE_READ_PRICE
            + self.output * OUTPUT_PRICE
        ) / 1_000_000

    def __str__(self) -> str:
        total_in = self.input + self.cache_write + self.cache_read
        return (
            f"Tokens: {total_in:,} in ({self.cache_read:,} cached), "
            f"{self.output:,} out, about ${self.cost():.4f}"
        )
