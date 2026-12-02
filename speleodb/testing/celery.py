"""Safety boundary for subprocess tests sharing the local Redis service."""

from __future__ import annotations

from urllib.parse import urlsplit

REDIS_PORT: int = 6379


def isolated_test_broker_url(broker_url: str) -> str:
    broker = urlsplit(broker_url)
    allowed: bool = (
        broker.scheme == "redis"
        and broker.hostname in {"localhost", "127.0.0.1", "redis"}
        and broker.port == REDIS_PORT
        and broker.path == "/2"
        and not broker.query
        and not broker.fragment
    )
    assert allowed, (
        "Use local Redis DB2 for tests; cache DB0 and development DB1 are refused."
    )
    return broker_url
