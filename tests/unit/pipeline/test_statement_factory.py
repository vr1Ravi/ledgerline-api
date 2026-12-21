import itertools
import json

from app.domain.models import Statement
from statement_factory import make_statement, make_statement_data


def test_answer_key_is_a_valid_domain_statement():
    _pdf, key = make_statement(seed=7)
    Statement.model_validate_json(json.dumps(key))  # the strict domain model accepts it


def test_balances_reconcile_on_every_page():
    _meta, pages = make_statement_data(seed=7)
    for p in pages:
        credits = sum(t.credit or 0 for t in p.transactions)
        debits = sum(t.debit or 0 for t in p.transactions)
        assert p.opening_balance + credits - debits == p.closing_balance
    for prev, nxt in itertools.pairwise(pages):
        assert prev.closing_balance == nxt.opening_balance


def test_same_seed_same_statement():
    assert make_statement(seed=3)[1] == make_statement(seed=3)[1]
    assert make_statement(seed=3)[1] != make_statement(seed=4)[1]
