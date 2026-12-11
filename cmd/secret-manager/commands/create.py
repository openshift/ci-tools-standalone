# Ignore dynamic imports
# pylint: disable=E0401, C0413

import base64
import re

import click
import proxy_client
import requests
from util import (
    REQUEST_INFO,
    ROTATION_INSTRUCTIONS,
    create_payload,
    validate_collection,
    validate_path,
    validate_secret_source,
)

# A user can type this at either annotation prompt to leave that annotation unset.
NOT_APPLICABLE = "none"

# MAX_PAYLOAD_BYTES is the largest secret value Google Secret Manager accepts.
MAX_PAYLOAD_BYTES = 64 * 1024

COLLECTION_DOCS = "https://docs.ci.openshift.org/docs/how-tos/adding-a-new-secret-to-ci/"


@click.command("create")
@click.option(
    "-c",
    "--collection",
    required=True,
    help="The secret collection to store the secret.",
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
def create(collection: str, secret_path: str, from_file: str, from_literal: str):
    """Create a new secret in the specified collection.

    The SECRET_PATH should be in the format 'group/field' where:

    - group: Organizes related secrets (can be hierarchical: 'aws/prod')

    - field: The specific secret name (e.g., 'username', 'password')

    Example: secret-manager create -c my-collection aws/password -l "secret value"
    """
    validate_secret_source(from_file, from_literal)
    payload = create_payload(from_file, from_literal)
    if not 1 <= len(payload) <= MAX_PAYLOAD_BYTES:
        raise click.ClickException("Secret data must be between 1 byte and 64 KiB.")
    check_secret_absent(collection, secret_path)

    click.echo(
        "To help us track ownership and manage secrets effectively, we need to collect a few pieces of info.\n"
        "If a rotation or request annotation does not apply, type 'none' to continue.\n"
    )
    metadata = {"jira_project": prompt_for_jira_project()}
    annotations = prompt_for_annotations()
    if ROTATION_INSTRUCTIONS in annotations:
        metadata["rotation_instructions"] = annotations[ROTATION_INSTRUCTIONS]
    if REQUEST_INFO in annotations:
        metadata["request_information"] = annotations[REQUEST_INFO]

    try:
        response = proxy_client.post(
            f"/api/v1/collections/{collection}/secrets",
            {
                "path": secret_path,
                "payload": base64.b64encode(payload).decode("ascii"),
                "metadata": metadata,
            },
        )
    except click.ClickException as error:
        if isinstance(error.__cause__, requests.RequestException):
            raise click.ClickException(
                f"{error.message} {recovery_hint(collection, secret_path)}"
            ) from error.__cause__
        raise
    if response.status_code != 201:
        reason = f"HTTP {response.status_code}"
        if 400 <= response.status_code < 600:
            try:
                message = response.json()["error"]
            except (KeyError, TypeError, ValueError):
                pass
            else:
                if isinstance(message, str) and message.isprintable() and message.strip():
                    reason = message.strip()
        message = f"Failed to create secret '{secret_path}': {reason}"
        if response.status_code >= 500:
            message += f". {recovery_hint(collection, secret_path)}"
        raise click.ClickException(message)

    click.echo(f"Secret '{secret_path}' created successfully.")


def check_secret_absent(collection: str, secret_path: str):
    """check_secret_absent fails unless the caller can create secret_path in collection and it does not exist yet."""
    response = proxy_client.get(f"/api/v1/collections/{collection}/secrets/{secret_path}")
    if response.status_code == 404:
        return
    if response.status_code == 200:
        raise click.ClickException(f"Secret '{secret_path}' already exists in collection '{collection}'.")
    if response.status_code == 403:
        raise click.ClickException(
            f"You don't have permission to create secrets in collection '{collection}'. "
            "Check that the collection exists in the configuration file in the release repository "
            f"and that you are a member of a Rover group that owns it. See: {COLLECTION_DOCS}"
        )
    raise click.ClickException(
        f"Failed to check whether secret '{secret_path}' exists (HTTP {response.status_code}). Retry later."
    )


def recovery_hint(collection: str, secret_path: str) -> str:
    """recovery_hint returns instructions for a create request whose outcome is unknown."""
    return (
        f"The secret may have been created. Run 'describe -c {collection} {secret_path}' to check; "
        f"if it exists, run 'delete -c {collection} {secret_path}', then retry."
    )


def prompt_for_jira_project() -> str:
    """Prompt for a required Jira project and return its lowercase label."""
    click.echo(
        "Enter team JIRA project associated with this secret (e.g. 'art' for issues.redhat.com/browse/ART).\n"
        "Test Platform may open tickets in this project to help handle incidents requiring secret rotation."
    )
    while True:
        jira = click.prompt(
            text="Jira project (required)",
            type=str,
        ).strip().lower()
        if jira == NOT_APPLICABLE:
            click.echo("A Jira project is required; 'none' is not allowed.")
            continue
        if is_valid_label_value(jira):
            return jira
        click.echo(
            "JIRA project label must be 1-63 characters, lowercase alphanumeric or hyphen, and not start or end with a hyphen."
        )


def is_valid_label_value(value: str) -> bool:
    return bool(re.fullmatch(r"[a-z]([-a-z0-9]*[a-z0-9])?", value)) and (
        1 <= len(value) <= 63
    )


def prompt_for_annotations() -> dict[str, str]:
    annotations = {}

    click.echo(
        "\nProvide a short description of how this secret can/will be rotated.\n"
        "This can help future team members support token rotation requirements.\n"
        "Do not include sensitive information."
    )

    rotation = prompt_for_annotation("Rotation info (required)")
    if rotation is not None:
        annotations[ROTATION_INSTRUCTIONS] = rotation

    click.echo(
        "\nProvide a short description of how this secret was originally requested\n"
        "(e.g. links to service now tickets, Jira tickets, documentation).\n"
        "This can help future team members know who to contact in case of problems.\n"
        "Do not include sensitive information."
    )
    request = prompt_for_annotation("Request info (required)")
    if request is not None:
        annotations[REQUEST_INFO] = request
    check_annotations_size(annotations)
    return annotations


def prompt_for_annotation(msg: str) -> str | None:
    """Prompt for an annotation value.

    Returns the entered text, or None if the user typed 'none' to indicate the field does not apply.
    """
    while True:
        value = click.prompt(text=msg, type=str).strip()
        if not value:
            click.echo(f"Input cannot be empty. Please enter a value or '{NOT_APPLICABLE}'.")
            continue
        if value.lower() == NOT_APPLICABLE:
            return None
        return value


def check_annotations_size(annotations: dict):
    size = sum(
        len(key.encode("utf-8")) + len(value.encode("utf-8"))
        for key, value in annotations.items()
    )
    # The total size of annotation keys and values must be less than 16KiB.
    if size >= (16 * 1024):
        raise click.ClickException(
            "Total annotations size exceeds the allowed limit (16KiB)."
        )
