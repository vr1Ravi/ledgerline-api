"""Turn token counts into paise. Prices come from config, never from code."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Price:
    input_paise_per_mtok: int  # paise per million input tokens
    output_paise_per_mtok: int


def cost_paise(price: Price | None, input_tokens: int, output_tokens: int) -> int:
    """Rounded UP to the next paisa: a budget should never be under-counted."""
    if price is None:
        return 0

    micro = input_tokens * price.input_paise_per_mtok + output_tokens * price.output_paise_per_mtok
    return -(-micro // 1_000_000)


class BudgetExceeded(Exception):
    def __init__(self, spent: int, limit: int) -> None:
        super().__init__(f"cost limit reached: spent {spent} of {limit} paise")
        self.spent = spent
        self.limit = limit


class Budget:
    """Per-document spending limit. One per job, shared by its page tasks.

    Safe without a lock: asyncio runs one task at a time and these methods never await.
    """

    def __init__(self, limit_paise: int, already_spent: int = 0) -> None:
        self.limit = limit_paise
        self.spent = already_spent

    def check(self) -> None:
        if self.spent >= self.limit:
            raise BudgetExceeded(self.spent, self.limit)

    def add(self, paise: int) -> None:
        self.spent += paise
