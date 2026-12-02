"""Keep real-worker tests out of development Redis databases."""

from __future__ import annotations

import os
import subprocess
import sys

import pytest

from speleodb.testing.celery import isolated_test_broker_url


@pytest.mark.parametrize(
    "broker_url",
    [
        "redis://redis:6379/0",
        "redis://redis:6379/1",
        "redis://remote:6379/2",
        "redis://redis:6381/2",
        "redis://redis:6379/2?db=1",
        "http://redis:6379/2",
    ],
)
def test_worker_broker_refuses_development_or_remote_state(broker_url: str) -> None:
    with pytest.raises(AssertionError, match="local Redis DB2"):
        isolated_test_broker_url(broker_url)


@pytest.mark.parametrize("prefix", [None, "", "development:"])
def test_worker_settings_refuse_an_unisolated_namespace(prefix: str | None) -> None:
    environment: dict[str, str] = os.environ.copy()
    environment.update(
        DJANGO_SETTINGS_MODULE="config.settings.test_celery",
        TEST_CELERY_BROKER_URL="redis://redis:6379/2",
    )
    environment.pop("SPELEODB_TEST_BROKER_PREFIX", None)
    if prefix is not None:
        environment["SPELEODB_TEST_BROKER_PREFIX"] = prefix
    result: subprocess.CompletedProcess[str] = subprocess.run(
        [sys.executable, "-c", "import django; django.setup()"],
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode != 0
    assert "Worker tests require a speleodb-test: namespace." in result.stderr
