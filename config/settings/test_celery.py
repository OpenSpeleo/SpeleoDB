"""Child-worker settings for the default isolated Redis integration tests."""

from __future__ import annotations

import os

from django.core.exceptions import ImproperlyConfigured

from config.settings.test import *  # noqa: F403
from config.settings.test import CELERY_BROKER_TRANSPORT_OPTIONS
from config.settings.test import TEST_CELERY_BROKER_URL
from speleodb.testing.celery import isolated_test_broker_url

CELERY_BROKER_URL = isolated_test_broker_url(TEST_CELERY_BROKER_URL)
# Required from the owning fixture, shared by its publishers and child worker.
# Kombu prefixes broker keys AND Pub/Sub channels (events and remote control).
key_prefix: str = os.environ.get("SPELEODB_TEST_BROKER_PREFIX", "")
if not key_prefix.startswith("speleodb-test:") or not key_prefix.endswith(":"):
    raise ImproperlyConfigured("Worker tests require a speleodb-test: namespace.")

CELERY_BROKER_TRANSPORT_OPTIONS = {
    **CELERY_BROKER_TRANSPORT_OPTIONS,
    "global_keyprefix": key_prefix,
}
# Celery prefers this environment variable over its namespaced Django setting.
os.environ["CELERY_BROKER_URL"] = CELERY_BROKER_URL
