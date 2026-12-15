# Ignore dynamic imports
# pylint: disable=E0401, C0413

import base64

import click
import proxy_client
from util import (
    create_payload,
    validate_collection,
    validate_path,
    validate_secret_source,
)


@click.command("update")
@click.option(
    "-c",
    "--collection",
    required=True,
    help="The collection the secret belongs to.",
    type=str,
    callback=validate_collection,
)
@click.argument("secret_path", required=True, callback=validate_path, metavar="SECRET_PATH")
@click.option(
    "-f",
    "--from-file",
    default="",
    help="Path to file with secret data.",
    type=click.Path(file_okay=True, dir_okay=False, readable=True),
)
@click.option(
    "-l", "--from-literal", default="", help="Secret data as string input.", type=str
)
def update(collection: str, secret_path: str, from_file: str, from_literal: str):
    """Update an existing secret.

    The SECRET_PATH should be in the format 'group/field' (e.g., 'aws/password').
    """

    validate_secret_source(from_file, from_literal)
    payload = create_payload(from_file, from_literal)
    response = proxy_client.put(
        f"/api/v1/collections/{collection}/secrets/{secret_path}",
        {"payload": base64.b64encode(payload).decode("ascii")},
    )
    if response.status_code == 404:
        raise click.ClickException(f"Secret '{secret_path}' does not exist in collection '{collection}'.")
    if response.status_code != 200:
        reason = proxy_client.error_reason(response)
        raise click.ClickException(f"Failed to update secret '{secret_path}': {reason}")

    click.echo(f"Secret '{secret_path}' updated successfully.")
    warning = proxy_client.response_message(response, "warning")
    if warning:
        click.echo(f"Warning: {warning}", err=True)
