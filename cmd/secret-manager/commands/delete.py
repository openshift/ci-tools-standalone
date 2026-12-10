# Ignore dynamic imports
# pylint: disable=E0401, C0413

import click
import proxy_client
from util import validate_collection, validate_path


@click.command("delete")
@click.option(
    "-c",
    "--collection",
    required=True,
    help="The collection the secret belongs to.",
    type=str,
    callback=validate_collection,
)
@click.argument("secret_path", required=True, callback=validate_path, metavar="SECRET_PATH")
def delete(collection: str, secret_path: str):
    """Delete a secret from the specified collection.

    The SECRET_PATH should be in the format 'group/field' (e.g., 'aws/password').
    """

    click.echo(f"Deleting secret '{secret_path}'...")
    response = proxy_client.delete(
        f"/api/v1/collections/{collection}/secrets/{secret_path}"
    )
    if response.status_code == 404:
        raise click.ClickException(
            f"Secret '{secret_path}' does not exist within the collection."
        )
    if response.status_code == 403:
        raise click.ClickException(
            f"You don't have permission to delete secrets in collection '{collection}'."
        )
    if response.status_code != 204:
        raise click.ClickException(
            f"Failed to delete secret '{secret_path}' (HTTP {response.status_code})."
        )

    click.echo(f"Secret '{secret_path}' successfully deleted.")
