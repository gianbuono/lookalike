"""Server input safety (QA round, 3 Dec)."""
import pytest
from fastapi import HTTPException


def test_portfolio_refresh_rejects_a_pattern_instead_of_an_address():
    # '%' used to reach "DELETE FROM cache WHERE key LIKE 'scan:%:%'" and wipe every wallet's cache
    from lookalike import api
    for bad in ("%", "_", "x' OR 1=1", "a" * 60):
        with pytest.raises(HTTPException):
            api.portfolio(bad, fresh=True)
