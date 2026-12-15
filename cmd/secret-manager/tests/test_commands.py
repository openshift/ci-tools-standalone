"""Test secret-manager commands with mocked Google and proxy requests."""

import base64
import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import requests

import click
from click.testing import CliRunner
from google.api_core.exceptions import NotFound, PermissionDenied, RetryError, ServiceUnavailable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from commands.create import COLLECTION_DOCS
from commands.create import create as create_command
from commands.delete import delete as delete_command
from commands.describe import describe as describe_command
from commands.get_service_account import get_service_account as get_sa_command
from commands.update import update as update_command
from util import MAX_PAYLOAD_BYTES

# EXPIRED_LOGIN is the text Google reports for an expired or revoked login.
EXPIRED_LOGIN = "Getting metadata from plugin failed with error: ('invalid_grant: Token has been expired or revoked.')"


def fake_client():
    """fake_client returns a mocked Secret Manager client that builds resource paths."""
    client = MagicMock()
    client.secret_path.side_effect = lambda project, secret: f"projects/{project}/secrets/{secret}"
    return client


def network_failure(error):
    """network_failure returns a proxy_client stub that fails as proxy_client does when a request gets no response."""
    def send(*_):
        raise click.ClickException(
            "Did not receive a response from the secret service. Check your network connection."
        ) from error
    return send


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

    def test_create(self):
        cases = [
            {
                "name": "literal and all metadata with Jira normalized to lowercase",
                "input": "DPTP\nRotate quarterly\nTEAM-123\n",
                "metadata": {
                    "jira_project": "dptp",
                    "rotation_instructions": "Rotate quarterly",
                    "request_information": "TEAM-123",
                },
            },
            {"name": "binary file and no annotations", "args": ["-f", "secret.bin"], "payload": "AP8K"},
            {
                "name": "Jira cannot be skipped",
                "input": "NONE\ndptp\nnone\nnone\n",
                "output": "A Jira project is required",
            },
            {"name": "secret created concurrently", "status": 409, "exit": 1, "proxy_error": "the secret already exists"},
            {"name": "missing permission", "status": 403, "exit": 1, "proxy_error": "you are not a member of a rover group that owns this secret collection"},
            {"name": "invalid metadata", "status": 400, "exit": 1, "proxy_error": "the secret metadata is invalid"},
            {"name": "oversized request", "status": 413, "exit": 1, "proxy_error": "the request body must not exceed 256 KiB"},
            {"name": "server failure", "status": 500, "exit": 1, "proxy_error": "the request could not be completed", "hint": True},
            {"name": "initial write failure", "status": 500, "exit": 1, "proxy_error": "the secret was created, but writing its initial value could not be confirmed", "hint": True},
            {"name": "non-JSON gateway error", "status": 502, "exit": 1, "json_error": ValueError("private gateway detail"), "output": "HTTP 502", "hint": True},
            {"name": "unusable error field", "status": 500, "exit": 1, "proxy_error": "private\nupstream details", "output": "HTTP 500", "hint": True},
            {"name": "missing error field", "status": 500, "exit": 1, "output": "HTTP 500", "hint": True},
            {"name": "redirect is not success", "status": 307, "exit": 1, "output": "HTTP 307"},
            {"name": "request timeout", "post_error": requests.Timeout("private upstream detail"), "exit": 1, "output": "Did not receive a response", "hint": True},
            {"name": "existing secret is rejected before prompting", "preflight": 200, "exit": 1, "output": "already exists in collection 'my-collection'", "stage": "get"},
            {"name": "missing permission is rejected before prompting", "preflight": 403, "exit": 1, "output": COLLECTION_DOCS, "stage": "get"},
            {"name": "failed existence check", "preflight": 503, "exit": 1, "output": "Failed to check whether secret 'aws/prod/key' exists (HTTP 503)", "stage": "get"},
            {"name": "maximum payload size", "args": ["-f", "max.bin"], "payload": base64.b64encode(bytes(MAX_PAYLOAD_BYTES)).decode("ascii")},
            {"name": "oversized payload", "args": ["-f", "big.bin"], "exit": 1, "output": "between 1 byte and 64 KiB", "stage": "payload"},
            {"name": "empty payload", "args": ["-f", "empty.bin"], "exit": 1, "output": "between 1 byte and 64 KiB", "stage": "payload"},
            {"name": "missing file", "args": ["-f", "missing.txt"], "exit": 2, "output": "does not exist", "stage": "payload"},
        ]
        runner = CliRunner()
        for case in cases:
            with self.subTest(name=case["name"]), runner.isolated_filesystem(), patch(
                "proxy_client.get"
            ) as get, patch("proxy_client.post") as post:
                Path("secret.bin").write_bytes(b"\x00\xff\n")
                Path("max.bin").write_bytes(bytes(MAX_PAYLOAD_BYTES))
                Path("big.bin").write_bytes(bytes(MAX_PAYLOAD_BYTES + 1))
                Path("empty.bin").write_bytes(b"")
                get.return_value.status_code = case.get("preflight", 404)
                status = case.get("status", 201)
                post.return_value.status_code = status
                post.return_value.json.return_value = {"error": case["proxy_error"]} if "proxy_error" in case else {}
                post.return_value.json.side_effect = case.get("json_error")
                if "post_error" in case:
                    post.side_effect = network_failure(case["post_error"])
                result = runner.invoke(
                    create_command,
                    ["-c", "my-collection", "aws/prod/key", *case.get("args", ["-l", "value"])],
                    input=case.get("input", "dptp\nnone\nnone\n"),
                )
                self.assertEqual(result.exit_code, case.get("exit", 0), result.output)
                self.assertIn(case.get("output", case.get("proxy_error", "created successfully")), result.output)
                self.assertNotIn("private", result.output)
                hint = "Run 'describe -c my-collection aws/prod/key' to check; if it exists, run 'delete -c my-collection aws/prod/key'"
                if case.get("hint"):
                    self.assertIn(hint, result.output)
                else:
                    self.assertNotIn(hint, result.output)
                stage = case.get("stage")
                if stage == "payload":
                    get.assert_not_called()
                else:
                    get.assert_called_once_with("/api/v1/collections/my-collection/secrets/aws/prod/key")
                if stage is not None:
                    self.assertNotIn("Jira project", result.output)
                    post.assert_not_called()
                    continue
                post.assert_called_once_with(
                    "/api/v1/collections/my-collection/secrets",
                    {
                        "path": "aws/prod/key",
                        "payload": case.get("payload", "dmFsdWU="),
                        "metadata": case.get("metadata", {"jira_project": "dptp"}),
                    },
                )
                if "post_error" not in case:
                    self.assertEqual(post.return_value.json.call_count, int(400 <= status < 600))

    def test_update(self):
        cleanup_warning = "the secret was updated, but previous versions could not be cleaned up"
        cases = [
            {"name": "existing secret gets a new version"},
            {"name": "failed pruning warns without failing the update", "body": {"warning": cleanup_warning}, "output": cleanup_warning, "warning": True},
            {"name": "missing secret is reported", "status": 404, "body": {"error": "the secret does not exist"}, "exit": 1, "output": "Secret 'aws/prod/key' does not exist in collection 'my-collection'."},
            {"name": "forbidden response is shown", "status": 403, "body": {"error": "collection access denied"}, "exit": 1, "output": "collection access denied"},
            {"name": "missing error message falls back to HTTP status", "status": 502, "exit": 1, "output": "HTTP 502"},
            {"name": "maximum payload size", "args": ["-f", "max.bin"], "payload": base64.b64encode(bytes(MAX_PAYLOAD_BYTES)).decode("ascii")},
            {"name": "oversized payload is rejected locally", "args": ["-f", "big.bin"], "exit": 1, "output": "between 1 byte and 64 KiB", "local": True},
            {"name": "empty payload is rejected locally", "args": ["-f", "empty.bin"], "exit": 1, "output": "between 1 byte and 64 KiB", "local": True},
        ]
        runner = CliRunner()
        for case in cases:
            with self.subTest(name=case["name"]), runner.isolated_filesystem(), patch("proxy_client.put") as put:
                Path("max.bin").write_bytes(bytes(MAX_PAYLOAD_BYTES))
                Path("big.bin").write_bytes(bytes(MAX_PAYLOAD_BYTES + 1))
                Path("empty.bin").write_bytes(b"")
                put.return_value.status_code = case.get("status", 200)
                put.return_value.json.return_value = case.get("body", {})
                result = runner.invoke(
                    update_command,
                    ["-c", "my-collection", "aws/prod/key", *case.get("args", ["-l", "value"])],
                )
                self.assertEqual(result.exit_code, case.get("exit", 0), result.output)
                self.assertIn(case.get("output", "updated successfully"), result.output)
                if case.get("warning"):
                    self.assertIn("updated successfully", result.output)
                    self.assertIn(f"Warning: {cleanup_warning}", result.stderr)
                if case.get("local"):
                    put.assert_not_called()
                    continue
                put.assert_called_once_with(
                    "/api/v1/collections/my-collection/secrets/aws/prod/key",
                    {"payload": case.get("payload", "dmFsdWU=")},
                )

    def test_delete(self):
        for name, status, want_exit, want_output in [
            ("secret is deleted without confirmation", 204, 0, "successfully deleted"),
            ("missing secret is reported", 404, 1, "does not exist"),
            ("missing permission is reported", 403, 1, "don't have permission to delete"),
            ("invalid target is reported", 400, 1, "HTTP 400"),
            ("backend failure is reported", 500, 1, "HTTP 500"),
            ("redirect is not success", 301, 1, "HTTP 301"),
        ]:
            with self.subTest(name=name), patch("proxy_client.delete") as request:
                request.return_value.status_code = status
                result = CliRunner().invoke(delete_command, ["-c", "my-collection", "aws/prod/key"])
                self.assertEqual(result.exit_code, want_exit, result.output)
                self.assertIn(want_output, result.output)
                self.assertTrue(result.output.startswith("Deleting secret 'aws/prod/key'...\n"))
                request.assert_called_once_with("/api/v1/collections/my-collection/secrets/aws/prod/key")
                request.return_value.json.assert_not_called()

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
