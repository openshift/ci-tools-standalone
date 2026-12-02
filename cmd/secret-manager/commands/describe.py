# Ignore dynamic imports
# pylint: disable=E0401, C0413

import json
from datetime import UTC, datetime

import click
import proxy_client
from util import (
    JIRA_LABEL,
    REQUEST_INFO,
    ROTATION_INSTRUCTIONS,
    validate_collection,
    validate_path,
)

NOT_SET = "(not set)"


@click.command("describe")
@click.option(
    "-o",
    "--output",
    type=click.Choice(["json", "text"], case_sensitive=False),
    default="text",
    help="Output format, defaults to plain text but can be set to 'json'.",
)
@click.option(
    "-c",
    "--collection",
    required=True,
    help="The collection the secret belongs to.",
    type=str,
    callback=validate_collection,
)
@click.argument(
    "secret_path", required=True, callback=validate_path, metavar="SECRET_PATH"
)
def describe(output: str, collection: str, secret_path: str):
    """describe shows metadata for the secret defined by collection and SECRET_PATH.
    The SECRET_PATH should be in the format 'group/field' (e.g., 'aws/password').
    """
    response = proxy_client.get(
        f"/api/v1/collections/{collection}/secrets/{secret_path}"
    )
    if response.status_code == 403:
        raise click.ClickException(
            f"You don't have permission to access secrets in collection '{collection}'."
        )
    if response.status_code == 404:
        raise click.ClickException(
            f"Secret '{secret_path}' does not exist in collection '{collection}'."
        )
    if response.status_code != 200:
        raise click.ClickException(
            f"Failed to describe secret '{secret_path}' (HTTP {response.status_code}). Retry later."
        )

    try:
        metadata = parse_metadata(response.json())
    except (ValueError, KeyError, TypeError, OverflowError) as error:
        raise click.ClickException(
            "Received an invalid response from the secret service."
        ) from error

    if output == "json":
        click.echo(json.dumps(metadata, indent=2))
        return

    click.echo(f"Created:               {metadata['create-time']}")
    click.echo(f"JIRA project:          {metadata[JIRA_LABEL]}")
    click.echo(f"Rotation instructions: {metadata[ROTATION_INSTRUCTIONS]}")
    click.echo(f"Request information:   {metadata[REQUEST_INFO]}")


def parse_metadata(description: dict) -> dict:
    """parse_metadata validates a proxy description and returns CLI metadata with a UTC creation time."""
    fields = description["metadata"]
    if not isinstance(fields, dict):
        raise TypeError("Invalid metadata")
    keys = {
        JIRA_LABEL: "jira_project",
        ROTATION_INSTRUCTIONS: "rotation_instructions",
        REQUEST_INFO: "request_information",
    }
    metadata = {"create-time": NOT_SET}
    for key, proxy_key in keys.items():
        value = fields.get(proxy_key)
        if value is not None and not isinstance(value, str):
            raise TypeError("Invalid metadata value")
        metadata[key] = value or NOT_SET
    created = description.get("create_time")
    if created is not None and not isinstance(created, str):
        raise TypeError("Invalid creation time")
    if created:
        created = datetime.fromisoformat(created)
        if created.tzinfo is None:
            raise ValueError("Creation time has no timezone")
        metadata["create-time"] = created.astimezone(UTC).strftime(
            "%Y-%m-%d %H:%M:%S UTC"
        )
    return metadata
