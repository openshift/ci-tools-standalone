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
            {"name": "create still uses Google", "args": ["--admin", "create"], "exit": 2},
            {"name": "update still uses Google", "args": ["--admin", "update"], "exit": 2},
            {"name": "normal delete", "args": ["delete", "-c", "team", "aws/key"], "status": 204},
            {"name": "admin delete", "args": ["--admin", "delete", "-c", "team", "aws/key"], "admin": True, "status": 204},
            {"name": "admin delete denial", "args": ["--admin", "delete", "-c", "team", "aws/key"], "admin": True, "status": 403, "exit": 1, "error": "Admin access was denied"},
            {"name": "get-sa still uses Google", "args": ["--admin", "get-sa"], "exit": 2},
            {"name": "login is not an admin operation", "args": ["--admin", "login"], "exit": 2},
        ]
        for case in cases:
            with self.subTest(name=case["name"]), patch.dict(os.environ, {"SM_AUTH_DIR": "/unused"}), patch(
                "proxy_auth.get_token", return_value="cached"
            ) as token, patch("proxy_client.requests.get") as get, patch(
                "proxy_client.requests.delete"
            ) as delete, patch(
                "google.cloud.secretmanager.SecretManagerServiceClient"
            ) as google:
                is_delete = "delete" in case["args"]
                request, other_request = (delete, get) if is_delete else (get, delete)
                request.return_value = Mock(
                    status_code=case.get("status", 200),
                    json=Mock(return_value={"secrets": [], "metadata": {}}),
                )
                result = CliRunner().invoke(cli, case["args"])
                self.assertEqual(result.exit_code, case.get("exit", 0), result.output)
                google.assert_not_called()
                other_request.assert_not_called()
                if case.get("exit") == 2:
                    self.assertIn("--admin is only supported for proxy-backed", result.output)
                    token.assert_not_called()
                    request.assert_not_called()
                    continue
                token.assert_called_once_with()
                headers = {"Authorization": "Bearer cached"}
                if case.get("admin"):
                    headers["GSM-Admin"] = "true"
                self.assertEqual(request.call_args.kwargs["headers"], headers)
                if is_delete:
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
