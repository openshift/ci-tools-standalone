# Ignore dynamic imports
# pylint: disable=E0401, C0413

import base64
import json

import click
import proxy_client
from util import validate_collection


@click.command(name="get-sa")
@click.option(
    "-c",
    "--collection",
    required=True,
    help="Name of the secret collection.",
    type=str,
    callback=validate_collection,
)
def get_service_account(collection: str):
    """Print the updater service account credentials for a collection."""
    response = proxy_client.get(
        f"/api/v1/collections/{collection}/updater-service-account"
    )
    if response.status_code == 403:
        raise click.ClickException(
            f"You don't have permission to access secrets in collection '{collection}'."
        )
    if response.status_code == 404:
        raise click.ClickException(
            f"Service account credentials not found for collection '{collection}'"
        )
    if response.status_code != 200:
        raise click.ClickException(
            f"Failed to access service account credentials for collection '{collection}' (HTTP {response.status_code})."
        )

    try:
        encoded = response.json()["payload"]
        if not isinstance(encoded, str) or not encoded:
            raise ValueError("missing payload")
        payload = base64.b64decode(encoded, validate=True).decode("UTF-8")
    except (KeyError, TypeError, ValueError):
        raise click.ClickException("Received an invalid response from the secret service.") from None

    try:
        parsed = json.loads(payload)
        click.echo(json.dumps(parsed, indent=2))
    except json.JSONDecodeError:
        click.echo(payload)
