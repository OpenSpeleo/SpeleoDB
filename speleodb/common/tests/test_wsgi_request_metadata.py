"""Sensitive process settings must stay out of Django's request metadata."""

from __future__ import annotations

import json
from importlib import import_module
from io import BytesIO
from io import StringIO
from typing import TYPE_CHECKING
from wsgiref.handlers import SimpleHandler

import pytest
from django.db import transaction
from django.http import JsonResponse
from django.test import override_settings
from django.urls import path
from django.views.decorators.csrf import csrf_exempt

if TYPE_CHECKING:
    from django.http import HttpRequest


@transaction.non_atomic_requests
@csrf_exempt
def request_details(request: HttpRequest) -> JsonResponse:
    return JsonResponse(
        {
            "method": request.method,
            "url": request.build_absolute_uri(),
            "header": request.headers["X-Request-Id"],
            "body": request.body.decode(),
            "private_keys": sorted(
                request.META.keys()
                & {"DATABASE_URL", "REDIS_URL", "CELERY_BROKER_URL", "HTTP_PROXY"}
            ),
        }
    )


urlpatterns = [path("inspect/", request_details, name="inspect")]


@pytest.mark.usefixtures("oidc_public_key")
@override_settings(
    ROOT_URLCONF=__name__,
    ALLOWED_HOSTS=["example.test"],
    DEBUG_PROPAGATE_EXCEPTIONS=True,
)
def test_wsgi_request_preserves_http_fields_and_excludes_service_credentials() -> None:
    # Granian supplies process variables alongside the incoming request's CGI fields.
    environ = {
        "DATABASE_URL": "postgres://test:private@db.invalid/example",
        "REDIS_URL": "redis://:private@cache.invalid/0",
        "CELERY_BROKER_URL": "redis://:private@broker.invalid/1",
        "HTTP_PROXY": "http://test:private@proxy.invalid",
        "HTTP_X_REQUEST_ID": "request-001",
        "HTTP_HOST": "example.test",
        "HTTPS": "on",
        "SERVER_NAME": "example.test",
        "SERVER_PORT": "443",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "REQUEST_METHOD": "POST",
        "PATH_INFO": "/inspect/",
        "QUERY_STRING": "page=2",
        "CONTENT_TYPE": "text/plain",
        "CONTENT_LENGTH": "4",
    }
    with BytesIO(b"data") as body, BytesIO() as output, StringIO() as errors:
        handler = SimpleHandler(body, output, errors, environ)
        handler.run(import_module("config.wsgi").application)
        headers, payload = output.getvalue().split(b"\r\n\r\n", 1)
        assert headers.startswith(b"HTTP/1.0 200 "), errors.getvalue()

    assert json.loads(payload) == {
        "method": "POST",
        "url": "https://example.test/inspect/?page=2",
        "header": "request-001",
        "body": "data",
        "private_keys": [],
    }
