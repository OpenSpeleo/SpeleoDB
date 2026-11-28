# -*- coding: utf-8 -*-

# ruff: noqa: E501

from __future__ import annotations

import base64
import logging
import os

import sentry_sdk
from sentry_sdk.integrations.boto3 import Boto3Integration

# from sentry_sdk.integrations.celery import CeleryIntegration
from sentry_sdk.integrations.django import DjangoIntegration
from sentry_sdk.integrations.logging import LoggingIntegration
from sentry_sdk.integrations.redis import RedisIntegration

from config.settings.base import *  # noqa: F403
from config.settings.base import DATABASES
from config.settings.base import INSTALLED_APPS
from config.settings.base import SPECTACULAR_SETTINGS
from config.settings.base import env

# GENERAL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#secret-key
SECRET_KEY = env("DJANGO_SECRET_KEY")
SPELEODB_OIDC_ISSUER = env.str("DJANGO_OIDC_ISSUER", default="https://www.speleodb.org")

# DATABASES
# ------------------------------------------------------------------------------
DATABASES["default"]["CONN_MAX_AGE"] = env.int("CONN_MAX_AGE", default=60)  # pyright: ignore[reportArgumentType]

# CACHES
# ------------------------------------------------------------------------------
CACHES = {
    "default": {
        "BACKEND": "django_redis.cache.RedisCache",
        "LOCATION": env("REDIS_URL"),
        "OPTIONS": {
            "CLIENT_CLASS": "django_redis.client.DefaultClient",
            "SOCKET_CONNECT_TIMEOUT": 3,
            "SOCKET_TIMEOUT": 5,
            # Mimicing memcache behavior.
            # https://github.com/jazzband/django-redis#memcached-exceptions-behavior
            "IGNORE_EXCEPTIONS": True,
        },
    },
}

# SECURITY
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-proxy-ssl-header
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-ssl-redirect
SECURE_SSL_REDIRECT = env.bool("DJANGO_SECURE_SSL_REDIRECT", default=True)  # pyright: ignore[reportArgumentType]
# https://docs.djangoproject.com/en/dev/ref/settings/#session-cookie-secure
SESSION_COOKIE_SECURE = True
# https://docs.djangoproject.com/en/dev/ref/settings/#csrf-cookie-secure
CSRF_COOKIE_SECURE = True
# https://docs.djangoproject.com/en/dev/topics/security/#ssl-https
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-hsts-seconds
# TODO: set this to 60 seconds first and then to 518400 once you prove the former works
SECURE_HSTS_SECONDS = 60
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-hsts-include-subdomains
SECURE_HSTS_INCLUDE_SUBDOMAINS = env.bool(
    "DJANGO_SECURE_HSTS_INCLUDE_SUBDOMAINS",
    default=True,  # pyright: ignore[reportArgumentType]
)
# https://docs.djangoproject.com/en/dev/ref/settings/#secure-hsts-preload
SECURE_HSTS_PRELOAD = env.bool("DJANGO_SECURE_HSTS_PRELOAD", default=True)  # pyright: ignore[reportArgumentType]
# https://docs.djangoproject.com/en/dev/ref/middleware/#x-content-type-options-nosniff
SECURE_CONTENT_TYPE_NOSNIFF = env.bool(
    "DJANGO_SECURE_CONTENT_TYPE_NOSNIFF",
    default=True,  # pyright: ignore[reportArgumentType]
)

# AWS S3 / CLOUDFRONT CONFIGURATION
# ------------------------------------------------------------------------------
# CloudFront signed-URL credentials: django-storages uses these to produce
# CloudFront signed URLs for private files instead of S3 presigned URLs.
AWS_CLOUDFRONT_KEY = base64.b64decode(os.environ["AWS_CLOUDFRONT_KEY_B64"]).decode()
AWS_CLOUDFRONT_KEY_ID = env("AWS_CLOUDFRONT_KEY_ID")
AWS_CLOUDFRONT_EXPIRE = 3600

# Enable signed URLs — with the CloudFront keys above, django-storages will
# produce CloudFront signed URLs (routed through the CDN) rather than
# S3 presigned URLs (which would bypass CloudFront).
AWS_QUERYSTRING_AUTH = True

# STATIC & MEDIA
# ------------------------
# Static files are served from S3 via settings in base when DEBUG=False.

# EMAIL
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#default-from-email
DEFAULT_FROM_EMAIL = env(
    "DJANGO_DEFAULT_FROM_EMAIL",
    default="SpeleoDB <noreply@mail.speleodb.org>",  # pyright: ignore[reportArgumentType]
)

# https://docs.djangoproject.com/en/dev/ref/settings/#server-email
SERVER_EMAIL = env("DJANGO_SERVER_EMAIL", default=DEFAULT_FROM_EMAIL)  # pyright: ignore[reportArgumentType]

# https://docs.djangoproject.com/en/dev/ref/settings/#email-subject-prefix
EMAIL_SUBJECT_PREFIX = env(
    "DJANGO_EMAIL_SUBJECT_PREFIX",
    default="[SpeleoDB] ",  # pyright: ignore[reportArgumentType]
)

# ADMIN
# ------------------------------------------------------------------------------
# Django Admin URL regex.
ADMIN_URL = env("DJANGO_ADMIN_URL")

# Anymail
# ------------------------------------------------------------------------------
# https://anymail.readthedocs.io/en/stable/installation/#installing-anymail
INSTALLED_APPS += ["anymail"]
# https://docs.djangoproject.com/en/dev/ref/settings/#mailers
# https://anymail.readthedocs.io/en/stable/installation/#anymail-settings-reference
# https://anymail.readthedocs.io/en/stable/esps/mailgun/
MAILERS = {"default": {"BACKEND": "anymail.backends.mailersend.EmailBackend"}}
ANYMAIL = {
    "MAILERSEND_API_TOKEN": env("MAILERSEND_API_TOKEN"),
}

# LOGGING
# ------------------------------------------------------------------------------
# https://docs.djangoproject.com/en/dev/ref/settings/#logging
# See https://docs.djangoproject.com/en/dev/topics/logging for
# more details on how to customize your logging configuration.
# A sample logging configuration. The only tangible logging
# performed by this configuration is to send an email to
# the site admins on every HTTP 500 error when DEBUG=False.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"require_debug_false": {"()": "django.utils.log.RequireDebugFalse"}},
    "formatters": {
        "verbose": {
            "format": "%(levelname)s %(asctime)s %(module)s %(process)d %(thread)d %(message)s",
        },
    },
    "handlers": {
        "mail_admins": {
            "level": "ERROR",
            "filters": ["require_debug_false"],
            "class": "django.utils.log.AdminEmailHandler",
        },
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
        },
    },
    "root": {"level": "INFO", "handlers": ["console"]},
    "loggers": {
        "django.db.backends": {
            "level": "ERROR",
            "handlers": ["console"],
            "propagate": False,
        },
        "django.request": {
            "level": "ERROR",
            "handlers": ["console", "mail_admins"],
            "propagate": False,
        },
        # Errors logged by the SDK itself
        "sentry_sdk": {
            "level": "ERROR",
            "handlers": ["console"],
            "propagate": False,
        },
        "django.security.DisallowedHost": {
            "level": "ERROR",
            "handlers": ["console", "mail_admins"],
            "propagate": False,
        },
    },
}


# Sentry
# ------------------------------------------------------------------------------
SENTRY_DSN: str | None = env("SENTRY_DSN", None)

if SENTRY_DSN is not None:
    SENTRY_LOG_LEVEL: int = env.int("DJANGO_SENTRY_LOG_LEVEL", logging.INFO)
    SENTRY_SEND_DEFAULT_PII: bool = env.bool("SENTRY_SEND_DEFAULT_PII", default=True)
    SENTRY_SENSITIVE_TERMS: list[str] = ["cookie", "phpsessid", "symfony"] + (
        []
        if SENTRY_SEND_DEFAULT_PII
        else [
            "forwarded",
            "-ip",
            "_ip",
            "ip_address",
            "remote-",
            "remote_",
            "via",
            "-user",
        ]
    )

    sentry_logging = LoggingIntegration(
        breadcrumb_level=SENTRY_LOG_LEVEL,  # Capture info and above as breadcrumbs
        level=logging.INFO,
        event_level=logging.ERROR,  # Send errors as events
    )
    integrations = [
        sentry_logging,
        DjangoIntegration(),
        # CeleryIntegration(monitor_beat_tasks=True),
        Boto3Integration(),
        RedisIntegration(),
    ]
    sentry_sdk.init(
        dsn=SENTRY_DSN,
        integrations=integrations,
        environment=env("SENTRY_ENVIRONMENT", default="production"),
        data_collection={
            "user_info": SENTRY_SEND_DEFAULT_PII,
            "http_bodies": ["incoming_request", "outgoing_request", "outgoing_response"]
            if SENTRY_SEND_DEFAULT_PII
            else [],
            "graphql": {
                "document": SENTRY_SEND_DEFAULT_PII,
                "variables": SENTRY_SEND_DEFAULT_PII,
            },
            "gen_ai": {
                "inputs": SENTRY_SEND_DEFAULT_PII,
                "outputs": SENTRY_SEND_DEFAULT_PII,
            },
            "mcp": {
                "inputs": SENTRY_SEND_DEFAULT_PII,
                "outputs": SENTRY_SEND_DEFAULT_PII,
            },
            "database_query_data": SENTRY_SEND_DEFAULT_PII,
            "queues": SENTRY_SEND_DEFAULT_PII,
            "stack_frame_variables": {
                "mode": "denylist",
                "terms": SENTRY_SENSITIVE_TERMS,
            },
            "http_headers": {
                "request": {"mode": "denylist", "terms": SENTRY_SENSITIVE_TERMS}
            },
            "cookies": {"mode": "denylist", "terms": SENTRY_SENSITIVE_TERMS},
            "url_query_params": {"mode": "denylist", "terms": SENTRY_SENSITIVE_TERMS},
        },
        attach_stacktrace=False,
        traces_sample_rate=env.float("SENTRY_TRACES_SAMPLE_RATE", default=0.1),
        profile_session_sample_rate=env.float(
            "SENTRY_PROFILE_SESSION_SAMPLE_RATE", default=0.1
        ),
        profile_lifecycle=env("SENTRY_PROFILE_LIFECYCLE", default="trace"),
        enable_backpressure_handling=True,
    )


# django-rest-framework
# -------------------------------------------------------------------------------
# Tools that generate code samples can use SERVERS to point to the correct domain
SPECTACULAR_SETTINGS["SERVERS"] = [
    {
        "url": env("DJANGO_SPECTALUR_SERVER", default="https://www.speleodb.org"),  # pyright: ignore[reportArgumentType]
        "description": "Production server",
    },
]
