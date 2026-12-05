"""Test secret-manager commands with mocked Google and proxy requests."""

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

from click.testing import CliRunner
from google.api_core.exceptions import DeadlineExceeded, InvalidArgument, NotFound, PermissionDenied, RetryError, ServiceUnavailable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from commands.create import create as create_command
from commands.delete import delete as delete_command
from commands.describe import describe as describe_command
from commands.get_service_account import get_service_account as get_sa_command
from commands.update import update as update_command

SECRET_ID = "my-collection__aws__key"
# EXPIRED_LOGIN is the text Google reports for an expired or revoked login.
EXPIRED_LOGIN = "Getting metadata from plugin failed with error: ('invalid_grant: Token has been expired or revoked.')"


def fake_client():
    """fake_client returns a mocked Secret Manager client that builds resource paths."""
    client = MagicMock()
    client.secret_path.side_effect = lambda project, secret: f"projects/{project}/secrets/{secret}"
    return client


class CommandsTest(unittest.TestCase):
    """Exercise create, update, and delete without Google credentials."""

    def run_command(self, command, module, args, client, **patches):
        """run_command invokes a command with a fake Secret Manager client."""
        with patch(f"commands.{module}.secretmanager.SecretManagerServiceClient", return_value=client):
            for name, value in patches.items():
                stack = patch(f"commands.{module}.{name}", return_value=value)
                stack.start()
                self.addCleanup(stack.stop)
            return CliRunner().invoke(command, args)

    def assert_index_untouched(self, client):
        """assert_index_untouched fails if the command read or wrote an index secret."""
        for call in client.mock_calls:
            self.assertNotIn("____index", str(call))
        client.access_secret_version.assert_not_called()

    def test_create(self):
        for name, args, get_error, add_error, delete_error, want_exit, want_output, want_created, want_deleted in [
            ("new secret is created", ["-l", "value"], NotFound("missing"), None, None,
             0, "created successfully", True, False),
            ("existing secret is rejected", ["-l", "value"], None, None, None,
             1, "already exists", False, False),
            ("missing permission is reported", ["-l", "value"], PermissionDenied("denied"), None, None,
             1, "Insufficient permissions", False, False),
            ("missing file is rejected before creating the secret", ["-f", "/nonexistent/secret.txt"],
             NotFound("missing"), None, None, 2, "does not exist", False, False),
            ("failed version add removes the empty secret", ["-l", "value"], NotFound("missing"),
             InvalidArgument("too large"), None, 1, "Please try again", True, True),
            ("failed cleanup asks the user to delete the secret", ["-l", "value"], NotFound("missing"),
             InvalidArgument("too large"), PermissionDenied("denied"), 1,
             "Run 'delete -c my-collection aws/key'", True, True),
        ]:
            with self.subTest(name=name):
                client = fake_client()
                client.get_secret.side_effect = get_error
                client.create_secret.return_value.name = f"projects/openshift-ci-secrets/secrets/{SECRET_ID}"
                client.add_secret_version.side_effect = add_error
                client.delete_secret.side_effect = delete_error
                result = self.run_command(
                    create_command,
                    "create",
                    ["-c", "my-collection", "aws/key", *args],
                    client,
                    check_if_collection_exists=True,
                    prompt_for_labels={},
                    prompt_for_annotations={},
                )
                self.assertEqual(result.exit_code, want_exit, result.output)
                self.assertIn(want_output, result.output)
                self.assertEqual(client.create_secret.called, want_created)
                self.assertEqual(client.add_secret_version.call_count, int(want_created))
                if want_created:
                    self.assertEqual(client.create_secret.call_args.kwargs["request"]["secret_id"], SECRET_ID)
                if want_deleted:
                    client.delete_secret.assert_called_once_with(
                        name=f"projects/openshift-ci-secrets/secrets/{SECRET_ID}"
                    )
                else:
                    client.delete_secret.assert_not_called()
                self.assert_index_untouched(client)

    def test_update(self):
        for name, get_error, want_exit, want_output in [
            ("existing secret gets a new version", None, 0, "updated successfully"),
            ("missing secret is reported", NotFound("missing"), 1, "does not exist in collection"),
            ("missing permission is reported", PermissionDenied("denied"), 1, "don't have permission"),
            ("other Google error is reported", DeadlineExceeded("slow"), 1, "Failed to access secret 'aws/key'"),
            ("Google outage is not reported as a login problem", ServiceUnavailable("backend unavailable"), 1, "Failed to access secret 'aws/key'"),
            ("expired login is passed on to main", ServiceUnavailable(EXPIRED_LOGIN), 1, ""),
        ]:
            with self.subTest(name=name):
                client = fake_client()
                client.get_secret.side_effect = get_error
                result = self.run_command(
                    update_command,
                    "update",
                    ["-c", "my-collection", "aws/key", "-l", "value"],
                    client,
                    destroy_previous_versions=None,
                )
                self.assertEqual(result.exit_code, want_exit, result.output)
                self.assertIn(want_output, result.output)
                self.assertEqual(client.add_secret_version.called, want_exit == 0)
                self.assertEqual(isinstance(result.exception, ServiceUnavailable), want_output == "")
                if want_exit == 0:
                    self.assertEqual(
                        client.add_secret_version.call_args.kwargs["parent"],
                        f"projects/openshift-ci-secrets/secrets/{SECRET_ID}",
                    )
                self.assert_index_untouched(client)

    def test_delete(self):
        for name, delete_error, want_exit, want_output in [
            ("existing secret is deleted", None, 0, "successfully deleted"),
            ("missing secret is reported", NotFound("missing"), 1, "does not exist"),
            ("missing permission is reported", PermissionDenied("denied"), 1, "don't have permission to delete"),
            ("expired login is passed on to main", ServiceUnavailable(EXPIRED_LOGIN), 1, ""),
        ]:
            with self.subTest(name=name):
                client = fake_client()
                client.delete_secret.side_effect = delete_error
                result = self.run_command(delete_command, "delete", ["-c", "my-collection", "aws/key"], client)
                self.assertEqual(result.exit_code, want_exit, result.output)
                self.assertIn(want_output, result.output)
                self.assertEqual(isinstance(result.exception, ServiceUnavailable), isinstance(delete_error, ServiceUnavailable))
                client.delete_secret.assert_called_once_with(
                    name=f"projects/openshift-ci-secrets/secrets/{SECRET_ID}"
                )
                self.assert_index_untouched(client)

    def test_describe(self):
        payload = {
            "create_time": "2026-11-05T12:30:45.123456789Z",
            "metadata": {
                "jira_project": "dptp",
                "rotation_instructions": "rotate yearly",
                "request_information": "ticket-123",
            },
            "etag": "not-part-of-cli-output",
        }
        metadata = {
            "create-time": "2026-11-05 12:30:45 UTC",
            "jira-project": "dptp",
            "rotation-instructions": "rotate yearly",
            "request-information": "ticket-123",
        }
        unset = dict.fromkeys(metadata, "(not set)")
        test_cases = [
            {"name": "text output is preserved", "metadata": metadata},
            {"name": "JSON output is preserved", "format": "json", "metadata": metadata},
            {"name": "nested group", "path": "aws/prod/key", "metadata": metadata},
            {"name": "missing metadata fields", "payload": {"metadata": {}}, "metadata": unset},
            {"name": "empty metadata fields", "payload": {"metadata": dict.fromkeys(payload["metadata"], "")}, "metadata": unset},
            {"name": "null metadata fields", "payload": {"metadata": dict.fromkeys(payload["metadata"])}, "metadata": unset},
            {"name": "missing metadata in JSON output", "format": "json", "payload": {"metadata": {}}, "metadata": unset},
            {"name": "timestamp normalized to UTC", "payload": {**payload, "create_time": "2026-11-05T14:30:45+02:00"}, "metadata": metadata},
            {"name": "expired SSO login", "status": 401, "error": "Run the `login` command"},
            {"name": "permission error is preserved", "status": 403, "error": "You don't have permission to access secrets in collection 'my-collection'."},
            {"name": "missing secret error is preserved", "status": 404, "error": "Secret 'aws/key' does not exist in collection 'my-collection'."},
            {"name": "proxy error hides upstream details", "status": 500, "error": "Failed to describe secret 'aws/key' (HTTP 500)"},
            {"name": "redirect is not followed", "status": 302, "error": "HTTP 302"},
            {"name": "network failure", "request_error": requests.ConnectionError("upstream-sensitive-detail"), "error": "network connection"},
            {"name": "invalid JSON", "json_error": ValueError("upstream-sensitive-detail"), "error": "invalid response"},
            {"name": "non-object response", "payload": [], "error": "invalid response"},
            {"name": "missing metadata object", "payload": {}, "error": "invalid response"},
            {"name": "invalid metadata object", "payload": {"metadata": []}, "error": "invalid response"},
            {"name": "invalid metadata value", "payload": {"metadata": {"jira_project": 123}}, "error": "invalid response"},
            {"name": "invalid timestamp type", "payload": {**payload, "create_time": 123}, "error": "invalid response"},
            {"name": "invalid timestamp", "payload": {**payload, "create_time": "invalid"}, "error": "invalid response"},
            {"name": "timestamp without timezone", "payload": {**payload, "create_time": "2026-11-05T12:30:45"}, "error": "invalid response"},
            {"name": "outdated wrapper", "outdated_wrapper": True, "error": "git pull", "no_request": True},
            {"name": "reserved path is rejected", "path": "aws/__index", "error": "reserved for internal use", "no_request": True},
        ]
        for case in test_cases:
            with self.subTest(name=case["name"]), patch.dict(os.environ, {"SM_AUTH_DIR": "/unused"}), patch(
                "proxy_auth.get_token", return_value="cached"
            ) as token, patch("proxy_client.requests.get") as get, patch(
                "google.cloud.secretmanager.SecretManagerServiceClient"
            ) as google_client:
                if case.get("outdated_wrapper"):
                    del os.environ["SM_AUTH_DIR"]
                response = MagicMock(status_code=case.get("status", 200))
                response.json.return_value = case.get("payload", payload)
                response.json.side_effect = case.get("json_error")
                response.text = "upstream-sensitive-detail"
                get.return_value = response
                get.side_effect = case.get("request_error")
                path = case.get("path", "aws/key")
                output = case.get("format", "text")
                result = CliRunner().invoke(describe_command, ["-c", "my-collection", path, "-o", output])
                google_client.assert_not_called()
                self.assertNotIn("upstream-sensitive-detail", result.output)
                if case.get("no_request"):
                    token.assert_not_called()
                    get.assert_not_called()
                else:
                    token.assert_called_once_with()
                    get.assert_called_once_with(
                        f"https://gsm-proxy.ci.openshift.org/api/v1/collections/my-collection/secrets/{path}",
                        headers={"Authorization": "Bearer cached"},
                        timeout=30,
                        allow_redirects=False,
                    )
                if "error" in case:
                    self.assertEqual(result.exit_code, 1, result.output)
                    self.assertIn(case["error"], result.output)
                    continue
                self.assertEqual(result.exit_code, 0, result.output)
                expected = case["metadata"]
                if output == "json":
                    self.assertEqual(json.loads(result.output), expected)
                else:
                    self.assertEqual(result.output, (
                        f"Created:               {expected['create-time']}\n"
                        f"JIRA project:          {expected['jira-project']}\n"
                        f"Rotation instructions: {expected['rotation-instructions']}\n"
                        f"Request information:   {expected['request-information']}\n"
                    ))

    def test_get_service_account(self):
        for name, access_error, want_exit in [
            ("key is printed", None, 0),
            ("expired login is passed on to main", ServiceUnavailable(EXPIRED_LOGIN), 1),
            ("retry timeout after an expired login is passed on", RetryError("timeout", ServiceUnavailable(EXPIRED_LOGIN)), 1),
        ]:
            with self.subTest(name=name):
                client = fake_client()
                client.access_secret_version.side_effect = access_error
                client.access_secret_version.return_value.payload.data = b'{"type": "service_account"}'
                result = self.run_command(get_sa_command, "get_service_account", ["-c", "my-collection"], client)
                self.assertEqual(result.exit_code, want_exit, result.output)
                if access_error is None:
                    self.assertIn('"service_account"', result.output)
                else:
                    self.assertIs(result.exception, access_error)


if __name__ == "__main__":
    unittest.main()
