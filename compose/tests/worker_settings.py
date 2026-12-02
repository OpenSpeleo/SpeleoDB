"""Real worker startup tests configure Django check failures."""

from __future__ import annotations

import os

from config.settings.test_celery import *  # noqa: F403

# Exercise Django's actual urls.E006 check before the worker exec boundary.
if os.environ.get("SPELEODB_TEST_INVALID_STATIC_URL") == "1":
    STATIC_URL = "/static"
