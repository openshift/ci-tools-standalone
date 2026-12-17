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
from commands.update_metadata import update_metadata
from util import is_login_error


@click.group()
@click.option("--admin", is_flag=True, help="Request admin privileges for proxy operations.")
def cli(admin: bool):  # pylint: disable=unused-argument
    """CLI tool to manage OpenShift CI secrets."""


cli.add_command(login)
cli.add_command(list_secrets)
cli.add_command(create)
cli.add_command(describe)
cli.add_command(update)
cli.add_command(update_metadata)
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
