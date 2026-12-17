"""Authenticated requests to the GSM proxy."""

import os

import click
import proxy_auth
import requests

PROXY_URL = "https://gsm-proxy.ci.openshift.org"


def get(path: str):
    """get retrieves an API path using the user's SSO token."""
    return _request(requests.get, path)


def delete(path: str):
    """delete sends a DELETE request for an API path using the user's SSO token."""
    return _request(requests.delete, path)


def post(path: str, body: dict):
    """post sends a JSON request to an API path using the user's SSO token."""
    return _request(requests.post, path, json=body)


def put(path: str, body: dict):
    """put sends a JSON PUT request using the user's SSO token."""
    return _request(requests.put, path, json=body)


def patch(path: str, body: dict):
    """patch sends a JSON PATCH request using the user's SSO token."""
    return _request(requests.patch, path, json=body)


def response_message(response, field: str) -> str:
    """response_message returns a printable JSON message or an empty string."""
    try:
        message = response.json()[field]
    except (KeyError, TypeError, ValueError):
        return ""
    return message.strip() if isinstance(message, str) and message.isprintable() else ""


def error_reason(response) -> str:
    """error_reason returns the proxy's error message or the HTTP status."""
    message = response_message(response, "error") if 400 <= response.status_code < 600 else ""
    return message or f"HTTP {response.status_code}"


def _request(send, path: str, **kwargs):
    """_request sends an authenticated request and returns the proxy response."""
    if "SM_AUTH_DIR" not in os.environ:
        raise click.ClickException(
            "Your hack/secret-manager.sh is outdated. Run `git pull` in your openshift/release checkout, then retry."
        )
    token = proxy_auth.get_token()
    headers = {"Authorization": "Bearer " + token}
    context = click.get_current_context(silent=True)
    if context is not None and context.find_root().params.get("admin", False):
        headers["GSM-Admin"] = "true"
    try:
        response = send(
            PROXY_URL + path,
            headers=headers,
            timeout=30,
            allow_redirects=False,
            **kwargs,
        )
    except requests.RequestException as error:
        raise click.ClickException(
            "Did not receive a response from the secret service. Check your network connection."
        ) from error
    if response.status_code == 401:
        raise click.ClickException(
            "Your SSO login was rejected or has expired. Run the `login` command, then retry."
        )
    if response.status_code == 403 and "GSM-Admin" in headers:
        raise click.ClickException("Admin access was denied.")
    return response
