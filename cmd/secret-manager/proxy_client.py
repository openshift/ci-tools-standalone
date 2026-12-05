"""Authenticated requests to the GSM proxy."""

import os

import click
import proxy_auth
import requests

PROXY_URL = "https://gsm-proxy.ci.openshift.org"


def get(path: str):
    """get returns the proxy response for an API path using the user's SSO token."""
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
        response = requests.get(
            PROXY_URL + path,
            headers=headers,
            timeout=30,
            allow_redirects=False,
        )
    except requests.RequestException as error:
        raise click.ClickException(
            "Could not reach the secret service. Check your network connection, then retry."
        ) from error
    if response.status_code == 401:
        raise click.ClickException(
            "Your SSO login was rejected or has expired. Run the `login` command, then retry."
        )
    if response.status_code == 403 and "GSM-Admin" in headers:
        raise click.ClickException("Admin access was denied.")
    return response
