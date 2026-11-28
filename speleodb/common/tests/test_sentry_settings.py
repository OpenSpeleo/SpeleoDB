"""Production Sentry initialization and configured collection boundaries."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

REPOSITORY_ROOT = Path(__file__).resolve().parents[3]
SENTRY_PROBE = """
import json
import config.settings.production
import sentry_sdk

client = sentry_sdk.get_client()
snapshot = {key: client.options[key] for key in (
    'data_collection', 'traces_sample_rate', 'profile_session_sample_rate',
    'profile_lifecycle', 'attach_stacktrace',
)}
events = []
def record_event(event, hint):
    events.append(event)
    return None

def capture_collection_boundary():
    password = 'sensitive-password-value'
    cookie = 'sensitive-cookie-value'
    ip_address = '192.0.2.1'
    remote_addr = '192.0.2.2'
    x_real_ip = '192.0.2.3'
    try:
        raise ValueError('collection boundary')
    except ValueError:
        sentry_sdk.capture_exception()

sentry_sdk.init(**(client.options | {'before_send': record_event}))
capture_collection_boundary()
frames = events[0]['exception']['values'][0]['stacktrace']['frames']
snapshot['locals'] = next(frame['vars'] for frame in frames
                          if frame['function'] == 'capture_collection_boundary')
print(json.dumps(snapshot))
"""


@pytest.mark.parametrize("send_pii", [True, False])
def test_production_sentry_initializes_with_configured_collection(
    send_pii: bool,
) -> None:
    environment = os.environ | {
        "DJANGO_READ_DOT_ENV_FILE": "false",
        "DJANGO_SECRET_KEY": "sentry-settings-tests-only",
        "DJANGO_ADMIN_URL": "admin/",
        # Production settings require a cache URL; this probe does not use Redis.
        "REDIS_URL": "redis://localhost:6379/0",
        "AWS_CLOUDFRONT_KEY_B64": "",
        "AWS_CLOUDFRONT_KEY_ID": "settings-test",
        "MAILERSEND_API_TOKEN": "settings-test",
        "SENTRY_DSN": "",
        "SENTRY_SEND_DEFAULT_PII": str(send_pii),
        "SENTRY_TRACES_SAMPLE_RATE": "0.25",
        "SENTRY_PROFILE_SESSION_SAMPLE_RATE": "0.5",
        "SENTRY_PROFILE_LIFECYCLE": "trace",
    }
    result = subprocess.run(  # noqa: S603
        [sys.executable, "-c", SENTRY_PROBE],
        cwd=REPOSITORY_ROOT,
        env=environment,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    snapshot: dict[str, Any] = json.loads(result.stdout)
    collection = snapshot["data_collection"]
    assert collection["user_info"] is send_pii
    assert bool(collection["http_bodies"]) is send_pii
    assert collection["stack_frame_variables"]["mode"] == "denylist"
    if not send_pii:
        assert collection["database_query_data"] is False
        assert collection["queues"] is False
        assert collection["gen_ai"] == {"inputs": False, "outputs": False}
        assert collection["mcp"] == {"inputs": False, "outputs": False}
        assert collection["graphql"] == {"document": False, "variables": False}
    assert snapshot["traces_sample_rate"] == float(
        environment["SENTRY_TRACES_SAMPLE_RATE"]
    )
    assert snapshot["profile_session_sample_rate"] == float(
        environment["SENTRY_PROFILE_SESSION_SAMPLE_RATE"]
    )
    assert snapshot["profile_lifecycle"] == "trace"
    assert snapshot["attach_stacktrace"] is False
    captured_locals = snapshot["locals"]
    assert captured_locals["password"] == repr("[Filtered]")
    assert captured_locals["cookie"] == repr("[Filtered]")
    for name in ("ip_address", "remote_addr", "x_real_ip"):
        if send_pii:
            assert "192.0.2." in captured_locals[name]
        else:
            assert captured_locals[name] == repr("[Filtered]")
