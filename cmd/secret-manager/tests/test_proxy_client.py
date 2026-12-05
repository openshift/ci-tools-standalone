"""Test authenticated proxy requests without network access or credentials."""

import os
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock, patch

import click
import requests

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import proxy_client


class ProxyClientTest(unittest.TestCase):
    def test_get(self):
        cases = [
            {"name": "normal request"},
            {"name": "unauthorized", "status": 401, "error": "Run the `login` command"},
            {"name": "normal forbidden response belongs to command", "status": 403},
            {"name": "backend error belongs to command", "status": 500},
            {"name": "outdated wrapper", "outdated": True, "error": "git pull"},
            {"name": "network failure", "request_error": requests.ConnectionError("private upstream detail"), "error": "network connection"},
        ]
        for case in cases:
            with self.subTest(name=case["name"]), patch.dict(os.environ, {"SM_AUTH_DIR": "/unused"}), patch(
                "proxy_auth.get_token", return_value="cached"
            ) as token, patch("proxy_client.requests.get") as request:
                if case.get("outdated"):
                    del os.environ["SM_AUTH_DIR"]
                response = Mock(status_code=case.get("status", 200))
                request.return_value = response
                request.side_effect = case.get("request_error")
                with click.Context(click.Command("describe")):
                    if "error" in case:
                        with self.assertRaises(click.ClickException) as caught:
                            proxy_client.get("/api/v1/collections/team/secrets/aws/key")
                        self.assertIn(case["error"], str(caught.exception))
                        self.assertNotIn("private upstream detail", str(caught.exception))
                    else:
                        self.assertIs(proxy_client.get("/api/v1/collections/team/secrets/aws/key"), response)
                if case.get("outdated"):
                    token.assert_not_called()
                    request.assert_not_called()
                    continue
                token.assert_called_once_with()
                request.assert_called_once_with(
                    "https://gsm-proxy.ci.openshift.org/api/v1/collections/team/secrets/aws/key",
                    headers={"Authorization": "Bearer cached"},
                    timeout=30,
                    allow_redirects=False,
                )


if __name__ == "__main__":
    unittest.main()
