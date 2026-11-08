# Copyright 2026 Ronny Trommer <ronny@no42.org>
# SPDX-License-Identifier: Apache-2.0
"""A small client for the Proxmox VE REST API, used for host checks."""

from __future__ import annotations

import http.client
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

TIMEOUT = 10


class ApiError(Exception):
    """A Proxmox API call failed. `status` is the HTTP status, or 0 when none was received.

    The message never contains the token.
    """

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message

    def __str__(self) -> str:
        return self.message


class ProxmoxApi:
    def __init__(self, endpoint: str, token: str | None, insecure: bool) -> None:
        self.endpoint = endpoint.rstrip("/")
        self._token = token
        self._context = ssl.create_default_context()
        if insecure:
            self._context.check_hostname = False
            self._context.verify_mode = ssl.CERT_NONE

    def _not_a_url(self) -> str:
        return f"{self.endpoint} is not a URL, use https://<host>:8006/"

    def get(self, path: str, params: dict[str, str] | None = None) -> Any:
        """GET `path` below /api2/json/ and return the `data` member of the answer."""
        # The endpoint comes from the config or from the wizard's request body. urllib would
        # also open file:// and ftp:// URLs, so only the two schemes the Proxmox API uses pass.
        if urllib.parse.urlsplit(self.endpoint).scheme not in ("http", "https"):
            raise ApiError(0, self._not_a_url())
        url = f"{self.endpoint}/api2/json/{path}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        try:
            request = urllib.request.Request(url)
            if self._token:
                request.add_header("Authorization", f"PVEAPIToken={self._token}")
            # The scheme check above keeps this to http(s) URLs.
            # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected  # noqa: E501
            with urllib.request.urlopen(
                request, timeout=TIMEOUT, context=self._context
            ) as response:
                body = response.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 401:
                raise ApiError(401, "token rejected") from None
            if exc.code == 403:
                raise ApiError(403, f"token lacks permission for {path}") from None
            raise ApiError(exc.code, f"{exc.code} {exc.reason} for {path}") from None
        except urllib.error.URLError as exc:
            if str(exc.reason).startswith("unknown url type"):
                raise ApiError(0, self._not_a_url()) from None
            if isinstance(exc.reason, ssl.SSLCertVerificationError):
                raise ApiError(
                    0,
                    "certificate not trusted, set insecure: true if the host "
                    "uses a self-signed certificate",
                ) from None
            raise ApiError(0, f"{self.endpoint} does not answer: {exc.reason}") from None
        except OSError as exc:
            raise ApiError(0, f"{self.endpoint} does not answer: {exc}") from None
        except (ValueError, http.client.InvalidURL):
            # urllib refuses an endpoint without a scheme or with a bad port.
            raise ApiError(0, self._not_a_url()) from None
        try:
            payload = json.loads(body)
        except ValueError:
            payload = None
        if not isinstance(payload, dict) or "data" not in payload:
            raise ApiError(
                0,
                f"{self.endpoint} did not answer with JSON, is it the Proxmox API on port 8006?",
            )
        return payload["data"]


api_factory = ProxmoxApi
