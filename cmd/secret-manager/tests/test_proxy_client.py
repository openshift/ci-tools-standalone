"""Test authenticated proxy requests without network access or credentials."""

import base64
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
    def test_request(self):
        cases = [
            {"name": "normal request"},
            {"name": "explicit admin request", "admin": True},
            {"name": "unauthorized", "status": 401, "error": "Run the `login` command"},
            {"name": "normal forbidden response belongs to command", "status": 403},
            {"name": "admin denial", "admin": True, "status": 403, "error": "Admin access was denied."},
            {"name": "backend error belongs to command", "status": 500},
            {"name": "outdated wrapper", "outdated": True, "error": "git pull"},
            {"name": "network failure", "request_error": requests.ConnectionError("private upstream detail"), "error": "network connection"},
            {"name": "delete timeout does not retry", "method": "delete", "request_error": requests.Timeout("private upstream detail"), "error": "network connection"},
            {"name": "delete with expired SSO", "method": "delete", "status": 401, "error": "Run the `login` command"},
            {"name": "post sends JSON", "method": "post", "status": 201},
            {"name": "put sends JSON", "method": "put"},
            {"name": "patch sends JSON with the admin header", "method": "patch", "status": 204, "admin": True},
            {"name": "post timeout does not retry", "method": "post", "request_error": requests.Timeout("private upstream detail"), "error": "network connection"},
        ]
        collection_endpoint = "/api/v1/collections/team/secrets"
        item_endpoint = collection_endpoint + "/aws/key"
        payload = base64.b64encode(bytes(range(3))).decode("ascii")
        args_by_method = {
            "get": (item_endpoint,),
            "delete": (item_endpoint,),
            "post": (collection_endpoint, {"path": "aws/key", "payload": payload, "metadata": {"jira_project": "dptp"}}),
            "put": (item_endpoint, {"payload": payload}),
            "patch": (item_endpoint, {"request_information": ""}),
        }
        for case in cases:
            method = case.get("method", "get")
            send = getattr(proxy_client, method)
            args = args_by_method[method]
            request_kwargs = {"json": args[1]} if len(args) == 2 else {}
            with self.subTest(name=case["name"]), patch.dict(os.environ, {"SM_AUTH_DIR": "/unused"}), patch(
                "proxy_auth.get_token", return_value="cached"
            ) as token, patch(f"proxy_client.requests.{method}") as request:
                if case.get("outdated"):
                    del os.environ["SM_AUTH_DIR"]
                response = Mock(status_code=case.get("status", 200))
                request.return_value = response
                request.side_effect = case.get("request_error")
                root = click.Context(click.Command("sm"))
                root.params["admin"] = case.get("admin", False)
                with root, click.Context(click.Command("describe"), parent=root):
                    if "error" in case:
                        with self.assertRaises(click.ClickException) as caught:
                            send(*args)
                        self.assertIn(case["error"], str(caught.exception))
                        if case.get("admin") and case.get("status") == 403:
                            self.assertEqual(str(caught.exception), case["error"])
                        self.assertNotIn("private upstream detail", str(caught.exception))
                    else:
                        self.assertIs(send(*args), response)
                if case.get("outdated"):
                    token.assert_not_called()
                    request.assert_not_called()
                    continue
                token.assert_called_once_with()
                headers = {"Authorization": "Bearer cached"}
                if case.get("admin"):
                    headers["GSM-Admin"] = "true"
                request.assert_called_once_with(
                    "https://gsm-proxy.ci.openshift.org" + args[0],
                    headers=headers,
                    timeout=30,
                    allow_redirects=False,
                    **request_kwargs,
                )


if __name__ == "__main__":
    unittest.main()
