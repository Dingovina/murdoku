"""Shared backend-test setup.

The puzzle pool must never warm REAL puzzles during tests (an expert
generation can take minutes on this machine), so ``MURDOKU_POOL=0`` is
forced for every test; the pool tests override this explicitly and use
stubbed generators or fast difficulties only.  A bare ``TestClient(app)``
does not run the lifespan anyway, so the pool is doubly inactive there.
"""

import pytest


@pytest.fixture(autouse=True)
def _pool_disabled(monkeypatch):
    monkeypatch.setenv("MURDOKU_POOL", "0")
