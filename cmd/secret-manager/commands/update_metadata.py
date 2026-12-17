# Ignore dynamic imports
# pylint: disable=E0401, C0413

import click
import proxy_client
from util import NOT_APPLICABLE, validate_collection, validate_path


def annotation_change(_ctx, _param, value: str | None) -> str | None:
    """Return the annotation value, an empty string to clear it, or None if omitted."""
    if value is None:
        return None
    value = value.strip()
    if not value:
        raise click.BadParameter(f"enter a value or '{NOT_APPLICABLE}' to clear it.")
    if value.lower() == NOT_APPLICABLE:
        return ""
    return value


@click.command("update-metadata")
@click.option(
    "-c",
    "--collection",
    required=True,
    help="The collection the secret belongs to.",
    callback=validate_collection,
    type=str,
)
@click.argument(
    "secret_path", required=True, callback=validate_path, metavar="SECRET_PATH"
)
@click.option("--jira-project", help="New Jira project key, for example DPTP. Cannot be cleared.")
@click.option(
    "--rotation-instructions",
    help=f"New rotation instructions. Use '{NOT_APPLICABLE}' to clear them.",
    callback=annotation_change,
)
@click.option(
    "--request-information",
    help=f"New request information. Use '{NOT_APPLICABLE}' to clear it.",
    callback=annotation_change,
)
def update_metadata(
    collection: str,
    secret_path: str,
    jira_project: str | None,
    rotation_instructions: str | None,
    request_information: str | None,
):
    """Update a secret's metadata."""
    project_label = jira_project.strip().lower() if jira_project is not None else None
    changes = {
        key: value
        for key, value in (
            ("jira_project", project_label),
            ("rotation_instructions", rotation_instructions),
            ("request_information", request_information),
        )
        if value is not None
    }
    if not changes:
        raise click.UsageError(
            "Specify --jira-project, --rotation-instructions, or --request-information."
        )

    response = proxy_client.patch(
        f"/api/v1/collections/{collection}/secrets/{secret_path}", changes
    )
    if response.status_code != 204:
        reason = proxy_client.error_reason(response)
        raise click.ClickException(
            f"Failed to update metadata for secret '{secret_path}': {reason}"
        )
    click.echo(f"Metadata for secret '{secret_path}' updated successfully.")
