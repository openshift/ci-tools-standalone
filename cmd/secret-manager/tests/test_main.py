"""Test CLI admin-mode selection without authenticating or accessing secrets."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

from click.testing import CliRunner

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from main import cli


class MainTest(unittest.TestCase):
    def test_cli(self):
        cases = [
            {"name": "normal list", "args": ["list", "-c", "team"]},
            {"name": "admin list", "args": ["--admin", "list", "-c", "team"], "admin": True},
            {"name": "admin describe", "args": ["--admin", "describe", "-c", "team", "aws/key"], "admin": True},
            {"name": "admin backend denial", "args": ["--admin", "list", "-c", "team"], "admin": True, "status": 403, "exit": 1, "error": "Admin access was denied"},
            {"name": "admin create", "args": ["--admin", "create", "-c", "team", "aws/key", "-l", "value"], "admin": True, "status": 201},
            {"name": "admin update", "args": ["--admin", "update", "-c", "team", "aws/key", "-l", "value"], "admin": True},
            {"name": "admin update metadata", "args": ["--admin", "update-metadata", "-c", "team", "aws/key", "--request-information=Ticket"], "admin": True, "status": 204},
            {"name": "normal delete", "args": ["delete", "-c", "team", "aws/key"], "status": 204},
            {"name": "admin delete", "args": ["--admin", "delete", "-c", "team", "aws/key"], "admin": True, "status": 204},
            {"name": "admin delete denial", "args": ["--admin", "delete", "-c", "team", "aws/key"], "admin": True, "status": 403, "exit": 1, "error": "Admin access was denied"},
            {"name": "admin get-sa", "args": ["--admin", "get-sa", "-c", "team"], "admin": True},
            {"name": "admin flag does not affect login", "args": ["--admin", "login"]},
        ]
        for case in cases:
            with self.subTest(name=case["name"]), patch.dict(os.environ, {"SM_AUTH_DIR": "/unused"}), patch(
                "proxy_auth.get_token", return_value="cached"
            ) as token, patch("proxy_client.requests.get") as get, patch(
                "proxy_client.requests.delete"
            ) as delete, patch("proxy_client.requests.post") as post, patch("proxy_client.requests.put") as put, patch(
                "proxy_client.requests.patch"
            ) as send_patch, patch("google.cloud.secretmanager.SecretManagerServiceClient") as google, patch("proxy_auth.login") as login:
                senders = {"delete": delete, "create": post, "update": put, "update-metadata": send_patch}
                args = case["args"]
                command = args[1] if args[0] == "--admin" else args[0]
                request = senders.get(command, get)
                # create checks that the secret is absent before sending it.
                used = [get, post] if command == "create" else [request]
                if command == "login":
                    used = []
                get.return_value = Mock(status_code=404)
                request.return_value = Mock(
                    status_code=case.get("status", 200),
                    json=Mock(return_value={"secrets": [], "metadata": {}, "payload": "e30="}),
                )
                result = CliRunner().invoke(cli, args, input="dptp\nnone\nnone\n")
                self.assertEqual(result.exit_code, case.get("exit", 0), result.output)
                google.assert_not_called()
                for other_request in (get, delete, post, put, send_patch):
                    if other_request not in used:
                        other_request.assert_not_called()
                if command == "login":
                    login.assert_called_once_with()
                else:
                    login.assert_not_called()
                self.assertEqual(token.call_count, len(used))
                headers = {"Authorization": "Bearer cached"}
                if case.get("admin"):
                    headers["GSM-Admin"] = "true"
                for sender in used:
                    self.assertEqual(sender.call_args.kwargs["headers"], headers)
                if command == "delete":
                    request.assert_called_once_with(
                        "https://gsm-proxy.ci.openshift.org/api/v1/collections/team/secrets/aws/key",
                        headers=headers,
                        timeout=30,
                        allow_redirects=False,
                    )
                if "error" in case:
                    self.assertIn(case["error"], result.output)


if __name__ == "__main__":
    unittest.main()
