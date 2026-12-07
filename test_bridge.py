import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from action import app


class BridgeTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, ZOTERO_LIBRARY_ID="1", ZOTERO_API_KEY="test", ACTION_TOKEN="example")
        env.start()
        self.addCleanup(env.stop)
        self.http = TestClient(app)
        self.auth = {"Authorization": "Bearer example"}
        self.key = "ABCD2345"

    @patch("library.httpx.request")
    def test_edit(self, send):
        url = "/papers/" + self.key
        self.assertIn(self.http.patch(url, json={"version": 2, "title": "New"}).status_code, (401, 403))
        send.assert_not_called()
        send.return_value = httpx.Response(204, headers={"Last-Modified-Version": "3"})
        result = self.http.patch(url, headers=self.auth, json={"version": 2, "title": "New"})
        self.assertEqual(result.json()["updated"], ["title"])
        self.assertEqual(send.call_args.kwargs["json"], {"title": "New"})
        self.assertEqual(send.call_args.kwargs["headers"]["If-Unmodified-Since-Version"], "2")
        send.return_value = httpx.Response(412)
        self.assertEqual(self.http.patch(url, headers=self.auth, json={"version": 2, "title": "X"}).status_code, 409)

    @patch("library.httpx.request")
    def test_introduction(self, send):
        send.side_effect = [httpx.Response(200, json=[{"key": "PDFD2345", "data": {"contentType": "application/pdf"}}]),
                            httpx.Response(200, json={"content": "Abstract\nSummary\n1. Introduction\nActual text.\n2 Methods\nRecipe"})]
        result = self.http.get(f"/papers/{self.key}/introduction", headers=self.auth).json()
        self.assertEqual((result["text"], result["attachment_key"]), ("Actual text.", "PDFD2345"))

    @patch("library.httpx.request")
    def test_sync(self, send):
        def page(data, version):
            return httpx.Response(200, json=data, headers={"Last-Modified-Version": str(version)})
        send.side_effect = [page([], 5), page({"items": [self.key]}, 5), page([], 6)]
        result = self.http.get("/changes?since=2", headers=self.auth).json()
        self.assertEqual((result["checkpoint"], result["deleted_keys"]), (5, [self.key]))
        self.assertEqual(self.http.get("/changes?since=2&snapshot=5", headers=self.auth).status_code, 409)

    def test_mcp(self):
        async def check():
            params = StdioServerParameters(command=sys.executable, args=[str(Path(__file__).with_name("desktop.py"))])
            async with stdio_client(params) as pipes, ClientSession(*pipes) as client:
                await client.initialize()
                self.assertEqual({tool.name for tool in (await client.list_tools()).tools},
                                 {"search_papers", "get_paper", "edit_paper", "sync_changes", "get_introduction"})
                invalid = await client.call_tool("get_paper", {"key": "../other"})
                self.assertTrue(invalid.isError)
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
