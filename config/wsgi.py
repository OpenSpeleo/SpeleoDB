# -*- coding: utf-8 -*-

"""
WSGI config for SpeleoDB project.

This module contains the WSGI application used by Django's development server
and any production WSGI deployments. It should expose a module-level variable
named ``application``. Django's ``runserver`` and ``runfcgi`` commands discover
this application via the ``WSGI_APPLICATION`` setting.

Usually you will have the standard Django WSGI application here, but it also
might make sense to replace the whole Django WSGI application with a custom one
that later delegates to the Django one. For example, you could introduce WSGI
middleware here, or combine a Django application with an application of another
framework.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib.staticfiles.handlers import StaticFilesHandler
from django.core.exceptions import ImproperlyConfigured
from django.core.wsgi import get_wsgi_application

from speleodb.users.apps import check_oidc_signing_key

if TYPE_CHECKING:
    from wsgiref.types import StartResponse
    from wsgiref.types import WSGIEnvironment

    from django.http.response import HttpResponseBase

# This allows easy placement of apps within the interior
# speleodb directory.
BASE_DIR = Path(__file__).resolve(strict=True).parent.parent
sys.path.append(str(BASE_DIR / "speleodb"))
# We defer to a DJANGO_SETTINGS_MODULE already in the environment. This breaks
# if running multiple sites in the same mod_wsgi process. To fix this, use
# mod_wsgi daemon mode with each site in its own daemon process, or use
# os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings.production"
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings.production")

if signing_key_errors := check_oidc_signing_key():
    raise ImproperlyConfigured(str(signing_key_errors[0]))

django_application = get_wsgi_application()
if settings.DEBUG:
    # Asset requests in development must bypass session and last-login middleware.
    django_application = StaticFilesHandler(django_application)

# CGI fields populated by Granian alongside request headers and WSGI extensions.
CGI_REQUEST_FIELDS = frozenset(
    {
        "CONTENT_LENGTH",
        "CONTENT_TYPE",
        "GATEWAY_INTERFACE",
        "PATH_INFO",
        "QUERY_STRING",
        "REMOTE_ADDR",
        "REQUEST_METHOD",
        "SCRIPT_NAME",
        "SERVER_NAME",
        "SERVER_PORT",
        "SERVER_PROTOCOL",
        "SERVER_SOFTWARE",
    }
)


def application(
    environ: WSGIEnvironment, start_response: StartResponse
) -> HttpResponseBase:
    # Granian copies os.environ into each request. Django includes request.META
    # in error reports, where credential-bearing connection URLs can appear verbatim.
    for key in environ.keys() - CGI_REQUEST_FIELDS:
        if key.startswith("wsgi."):
            continue
        if (
            key.startswith("HTTP_")
            and key != "HTTP_PROXY"
            and environ[key] != os.environ.get(key)
        ):
            continue
        del environ[key]
    return django_application(environ, start_response)
