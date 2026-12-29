import pytest

from app.llm.pricing import Budget, BudgetExceeded, Price, cost_paise

PRICE = Price(input_paise_per_mtok=100_000, output_paise_per_mtok=400_000)


def test_cost_in_paise():
    # 1M input tokens at Rs 1,000 + 1M output tokens at Rs 4,000 = Rs 5,000
    assert cost_paise(PRICE, 1_000_000, 1_000_000) == 500_000


def test_cost_rounds_up_to_the_next_paisa():
    assert cost_paise(PRICE, 1, 0) == 1  # 0.1 paisa still costs 1
    assert cost_paise(PRICE, 10, 0) == 1
    assert cost_paise(PRICE, 11, 0) == 2


def test_no_tokens_costs_nothing():
    assert cost_paise(PRICE, 0, 0) == 0


def test_unknown_price_costs_nothing():
    assert cost_paise(None, 1_000, 1_000) == 0


def test_returns_an_int():
    assert type(cost_paise(PRICE, 12_345, 678)) is int


def test_budget_allows_spending_up_to_the_limit():
    budget = Budget(limit_paise=100)
    budget.add(99)
    budget.check()  # still under
    budget.add(1)
    with pytest.raises(BudgetExceeded) as err:
        budget.check()
    assert (err.value.spent, err.value.limit) == (100, 100)


def test_budget_starts_from_earlier_spending():
    with pytest.raises(BudgetExceeded):
        Budget(limit_paise=100, already_spent=150).check()
