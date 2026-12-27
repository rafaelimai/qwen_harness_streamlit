import pytest

from context_budget import estimate_tokens, validate_context


def test_context_budget_passes_with_reserved_output():
    result = validate_context('Olá mundo', context_window=100,
                              max_output_tokens=20, tool_tokens=10, margin_tokens=5)
    assert result['status'] == 'PASS'
    assert result['remaining_output_tokens'] >= 20


def test_context_budget_reports_excess_without_truncating():
    text = 'x' * 400
    result = validate_context(text, context_window=100, max_output_tokens=20)
    assert result['status'] == 'EXCEEDED'
    assert result['excess_tokens'] > 0
    assert estimate_tokens(text) == 100


def test_context_budget_rejects_invalid_limits():
    with pytest.raises(ValueError):
        validate_context('x', context_window=0, max_output_tokens=10)
