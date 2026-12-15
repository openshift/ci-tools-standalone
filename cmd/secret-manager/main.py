#!/usr/bin/env python3

# Ignore dynamic imports
# pylint: disable=E0401, C0413

import sys

import click
from commands.create import create
from commands.delete import delete
from commands.describe import describe
from commands.get_service_account import get_service_account
from commands.list import list_secrets
from commands.login import login
from commands.update import update
from util import is_login_error


@click.group()
@click.option("--admin", is_flag=True, help="Execute with admin privileges.")
def cli(admin: bool):
    """CLI tool to manage OpenShift CI secrets."""
    if admin and click.get_current_context().invoked_subcommand not in ("list", "describe", "create", "update", "delete"):
        raise click.UsageError("--admin is only supported for proxy-backed list, describe, create, update, and delete commands.")


cli.add_command(login)
cli.add_command(list_secrets)
cli.add_command(create)
cli.add_command(describe)
cli.add_command(update)
cli.add_command(delete)
cli.add_command(get_service_account)


if __name__ == "__main__":
    try:
        cli(prog_name="secret-manager")
    except Exception as e:  # pylint: disable=broad-exception-caught
        if not is_login_error(e):
            raise
        click.echo("Error: Google login is missing or has expired. Run the `login` command, then retry.", err=True)
        sys.exit(1)
