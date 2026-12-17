# Ignore dynamic imports
# pylint: disable=E0401, C0413

import click
import proxy_client
from util import validate_collection, validate_path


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
    help="New rotation instructions. Pass an empty string to clear them.",
)
@click.option(
    "--request-information",
    help="New request information. Pass an empty string to clear it.",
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
