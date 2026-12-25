import os
from uuid import uuid4

import pytest

from app import db


@pytest.fixture
def postgres_url():
    """A private, empty schema on TEST_DATABASE_URL, so parallel tests cannot collide."""
    base = os.environ.get("TEST_DATABASE_URL")
    if not base:
        pytest.skip("TEST_DATABASE_URL is not set")
    import psycopg

    schema = f"test_{uuid4().hex[:12]}"
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f"CREATE SCHEMA {schema}")
    url = f"{base}{'&' if '?' in base else '?'}options=-csearch_path%3D{schema}"
    yield url
    pool = db._POOLS.pop(url, None)
    if pool is not None:
        pool.close()
    db._POSTGRES_READY.discard(url)
    with psycopg.connect(base, autocommit=True) as conn:
        conn.execute(f"DROP SCHEMA {schema} CASCADE")
