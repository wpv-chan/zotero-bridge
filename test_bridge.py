import asyncio
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

import httpx
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import library
from action import app, make_app


EXPECTED_TOOLS = {
    "search_papers",
    "get_paper",
    "add_paper",
    "edit_paper",
    "delete_paper",
    "export_citation",
    "sync_changes",
    "list_collections",
    "create_collection",
    "update_collection",
    "delete_collection",
    "list_tags",
    "list_groups",
    "get_notes",
    "add_note",
    "edit_note",
    "get_annotations",
    "get_fulltext",
    "get_introduction",
    "list_attachments",
    "attach_file",
}


class BridgeTests(unittest.TestCase):
    def setUp(self):
        library.item_template.cache_clear()
        env = patch.dict(os.environ, ZOTERO_LIBRARY_ID="1", ZOTERO_API_KEY="test", ACTION_TOKEN="example")
        env.start()
        self.addCleanup(env.stop)
        self.http = TestClient(app)
        self.auth = {"Authorization": "Bearer example"}
        self.key = "ABCD2345"

    def test_health_and_openapi(self):
        health = self.http.get("/health")
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json(), {"status": "ok"})

        with patch.dict(os.environ, {"K_SERVICE": "zotero-bridge"}, clear=False):
            os.environ.pop("PUBLIC_URL", None)
            os.environ.pop("RENDER_EXTERNAL_URL", None)
            cloud_http = TestClient(make_app())
            schema = cloud_http.get(
                "/openapi.json",
                headers={"Host": "zotero-bridge-abc-uc.a.run.app", "X-Forwarded-Proto": "https"},
            )
            self.assertEqual(schema.status_code, 200)
            body = schema.json()
            self.assertEqual(body["servers"], [{"url": "https://zotero-bridge-abc-uc.a.run.app"}])
            self.assertNotIn("/health", body["paths"])
            self.assertIn("/papers", body["paths"])
            self.assertIn("/collections", body["paths"])
            self.assertIn("/citations", body["paths"])

        with patch.dict(os.environ, {"PUBLIC_URL": "https://zotero.example.org/"}, clear=False):
            pinned_http = TestClient(make_app())
            schema = pinned_http.get("/openapi.json", headers={"Host": "ignored.example.com"})
            self.assertEqual(schema.json()["servers"], [{"url": "https://zotero.example.org"}])

    def test_remote_mcp_on_cloud_run(self):
        init_payload = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {
                "protocolVersion": "2025-03-26",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "1.0"},
            },
        }
        mcp_headers = {
            **self.auth,
            "Host": "zotero-bridge-abc-uc.a.run.app",
            "Accept": "application/json, text/event-stream",
        }

        with patch.dict(os.environ, {"K_SERVICE": "zotero-bridge"}, clear=False):
            os.environ.pop("PUBLIC_URL", None)
            os.environ.pop("RENDER_EXTERNAL_URL", None)
            with TestClient(make_app(), follow_redirects=False) as cloud_http:
                unauth = cloud_http.post("/mcp/", json=init_payload, headers={"Host": "zotero-bridge-abc-uc.a.run.app"})
                self.assertEqual(unauth.status_code, 401)
                bad_path = cloud_http.post("/mcp/wrong-token", json=init_payload, headers={"Host": "zotero-bridge-abc-uc.a.run.app"})
                self.assertEqual(bad_path.status_code, 401)
                authed = cloud_http.post("/mcp/", json=init_payload, headers=mcp_headers)
                self.assertEqual(authed.status_code, 200)
                self.assertEqual(authed.json()["result"]["serverInfo"]["name"], "Zotero")
                path_headers = {
                    "Host": "zotero-bridge-abc-uc.a.run.app",
                    "Accept": "application/json, text/event-stream",
                }
                for path in ("/mcp/example", "/mcp/example/"):
                    via_path = cloud_http.post(path, json=init_payload, headers=path_headers)
                    self.assertEqual(via_path.status_code, 200)
                    self.assertEqual(via_path.json()["result"]["serverInfo"]["name"], "Zotero")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("K_SERVICE", None)
            os.environ.pop("PUBLIC_URL", None)
            os.environ.pop("RENDER_EXTERNAL_URL", None)
            with TestClient(make_app()) as local_http:
                blocked = local_http.post("/mcp/", json=init_payload, headers=mcp_headers)
                self.assertEqual(blocked.status_code, 421)

    @patch("library.httpx.request")
    def test_edit_and_delete(self, send):
        url = "/papers/" + self.key
        self.assertIn(self.http.patch(url, json={"version": 2, "title": "New"}).status_code, (401, 403))
        send.assert_not_called()
        send.return_value = httpx.Response(204, headers={"Last-Modified-Version": "3"})
        result = self.http.patch(url, headers=self.auth, json={"version": 2, "title": "New"})
        self.assertEqual(result.json()["updated"], ["title"])
        self.assertEqual(send.call_args.kwargs["json"], {"title": "New"})
        self.assertEqual(send.call_args.kwargs["headers"]["If-Unmodified-Since-Version"], "2")

        send.side_effect = [
            httpx.Response(200, json={"key": self.key, "version": 3, "data": {
                "itemType": "journalArticle", "tags": [{"tag": "old"}], "collections": ["COLL1111"],
            }}),
            httpx.Response(204, headers={"Last-Modified-Version": "4"}),
        ]
        merged = self.http.patch(url, headers=self.auth, json={
            "version": 3, "add_tags": ["new"], "remove_tags": ["old"],
            "add_collections": ["COLL2222"], "remove_collections": ["COLL1111"],
        })
        self.assertEqual(merged.status_code, 200)
        self.assertEqual(send.call_args.kwargs["json"]["tags"], [{"tag": "new"}])
        self.assertEqual(send.call_args.kwargs["json"]["collections"], ["COLL2222"])

        send.side_effect = None
        send.return_value = httpx.Response(412)
        self.assertEqual(self.http.patch(url, headers=self.auth, json={"version": 2, "title": "X"}).status_code, 409)

        send.return_value = httpx.Response(204, headers={"Last-Modified-Version": "5"})
        trashed = self.http.delete(f"{url}?version=4", headers=self.auth)
        self.assertEqual(trashed.status_code, 200)
        self.assertTrue(trashed.json()["trashed"])
        self.assertEqual(send.call_args.args[0], "PATCH")
        self.assertEqual(send.call_args.kwargs["json"], {"deleted": 1})

        deleted = self.http.delete(f"{url}?version=5&permanent=true", headers=self.auth)
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["permanent"])
        self.assertEqual(send.call_args.args[0], "DELETE")

    @patch("library.httpx.request")
    def test_search_filters_and_group_routing(self, send):
        send.return_value = httpx.Response(200, json=[])
        res = self.http.get("/papers?query=nerf&collection_key=COLL1234&tag=3dgs&group_id=999", headers=self.auth)
        self.assertEqual(res.status_code, 200)
        self.assertEqual(send.call_args.args[1], "https://api.zotero.org/groups/999/collections/COLL1234/items/top")
        self.assertEqual(send.call_args.kwargs["params"]["tag"], "3dgs")

    @patch("library.httpx.request")
    def test_collections_tags_groups_and_citations(self, send):
        send.return_value = httpx.Response(
            200,
            json=[{"key": "COLL1234", "version": 7, "data": {"name": "Graphics", "parentCollection": False}}],
        )
        cols = self.http.get("/collections", headers=self.auth)
        self.assertEqual(cols.status_code, 200)
        self.assertEqual(
            cols.json()["collections"],
            [{"key": "COLL1234", "version": 7, "name": "Graphics", "parent_key": None}],
        )

        send.return_value = httpx.Response(200, json={"successful": {"0": {
            "key": "SUBC1234", "version": 8, "data": {"name": "3DGS", "parentCollection": "COLL1234"},
        }}, "failed": {}})
        created = self.http.post("/collections", headers=self.auth, json={"name": "3DGS", "parent_key": "COLL1234"})
        self.assertEqual(created.status_code, 200)
        self.assertEqual(created.json()["parent_key"], "COLL1234")

        send.return_value = httpx.Response(204, headers={"Last-Modified-Version": "9"})
        updated = self.http.patch("/collections/SUBC1234", headers=self.auth, json={"version": 8, "name": "GS", "parent_key": ""})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(send.call_args.kwargs["json"], {"name": "GS", "parentCollection": False})

        deleted = self.http.delete("/collections/SUBC1234?version=9", headers=self.auth)
        self.assertEqual(deleted.status_code, 200)
        self.assertTrue(deleted.json()["deleted"])

        send.return_value = httpx.Response(200, json=[{"tag": "3dgs", "meta": {"numItems": 4}}])
        tags = self.http.get("/tags?query=3d", headers=self.auth)
        self.assertEqual(tags.json()["tags"], [{"tag": "3dgs", "num_items": 4}])

        send.return_value = httpx.Response(200, json=[{"id": 555, "data": {"name": "Lab", "type": "Private"}, "meta": {"numItems": 12}}])
        groups = self.http.get("/groups", headers=self.auth)
        self.assertEqual(groups.json()["groups"], [{"id": "555", "name": "Lab", "type": "Private", "num_items": 12}])

        send.return_value = httpx.Response(200, text="@article{test2026, title={Test}}")
        cite = self.http.get(f"/citations?keys={self.key}&format=bibtex", headers=self.auth)
        self.assertEqual(cite.status_code, 200)
        self.assertIn("@article", cite.json()["content"])
        self.assertEqual(self.http.get("/citations?keys=bad", headers=self.auth).status_code, 400)

    @patch("library.httpx.request")
    def test_notes_annotations_and_fulltext(self, send):
        send.return_value = httpx.Response(200, json=[
            {"key": "NOTE1234", "version": 4, "data": {"note": "<p>Key idea</p>", "tags": [{"tag": "summary"}]}},
        ])
        notes = self.http.get(f"/papers/{self.key}/notes", headers=self.auth)
        self.assertEqual(notes.json()["notes"][0]["text"], "Key idea")

        send.return_value = httpx.Response(200, json={"successful": {"0": {
            "key": "NOTE5678", "version": 5, "data": {"note": "<p>Summary line</p>", "tags": [{"tag": "ai"}]},
        }}, "failed": {}})
        added = self.http.post(f"/papers/{self.key}/notes", headers=self.auth, json={"content": "Summary line", "tags": ["ai"]})
        self.assertEqual(added.status_code, 200)
        self.assertEqual(send.call_args.kwargs["json"][0]["note"], "<p>Summary line</p>")

        send.return_value = httpx.Response(204, headers={"Last-Modified-Version": "6"})
        edited = self.http.patch("/notes/NOTE5678", headers=self.auth, json={"version": 5, "content": "Updated"})
        self.assertEqual(edited.status_code, 200)

        send.side_effect = [
            httpx.Response(200, json=[{"key": "PDFD2345", "data": {"contentType": "application/pdf"}}]),
            httpx.Response(200, json=[{"key": "ANNT1234", "data": {
                "annotationType": "highlight", "annotationText": "Important theorem",
                "annotationComment": "Check proof", "annotationPageLabel": "4", "annotationColor": "#ffd400", "tags": [],
            }}]),
        ]
        anns = self.http.get(f"/papers/{self.key}/annotations", headers=self.auth)
        self.assertEqual(anns.status_code, 200)
        self.assertEqual(anns.json()["annotations"][0]["text"], "Important theorem")

        send.side_effect = [
            httpx.Response(200, json=[{"key": "PDFD2345", "data": {"contentType": "application/pdf"}}]),
            httpx.Response(200, json={"content": "Intro text. Gaussian splatting achieves 100 FPS.", "indexedPages": 8, "totalPages": 8}),
        ]
        ft = self.http.get(f"/papers/{self.key}/fulltext?query=splatting", headers=self.auth)
        self.assertEqual(ft.status_code, 200)
        self.assertEqual(len(ft.json()["matches"]), 1)

    @patch("library.httpx.post")
    @patch("library.httpx.stream")
    @patch("library.socket.getaddrinfo")
    @patch("library.httpx.request")
    def test_attachments_and_ssrf_guard(self, send, getaddr, stream, post_stage):
        blocked = self.http.post(
            f"/papers/{self.key}/attachments",
            headers=self.auth,
            json={"url": "http://169.254.169.254/computeMetadata/v1/", "upload": True},
        )
        self.assertEqual(blocked.status_code, 400)

        send.return_value = httpx.Response(200, json={"successful": {"0": {
            "key": "LINK1234", "version": 2, "data": {"title": "Project Page"},
        }}, "failed": {}})
        linked = self.http.post(
            f"/papers/{self.key}/attachments",
            headers=self.auth,
            json={"url": "https://example.org/project", "title": "Project Page", "upload": False},
        )
        self.assertEqual(linked.status_code, 200)
        self.assertEqual(linked.json()["linkMode"], "linked_url")

        getaddr.return_value = [(2, 1, 6, "", ("93.184.216.34", 0))]
        mock_stream = MagicMock()
        mock_stream.__enter__.return_value = mock_stream
        mock_stream.is_error = False
        mock_stream.url = "https://arxiv.org/pdf/2308.04079.pdf"
        mock_stream.headers = {"content-type": "application/pdf"}
        mock_stream.iter_bytes.return_value = [b"%PDF-1.4 sample"]
        stream.return_value = mock_stream
        post_stage.return_value = httpx.Response(201)
        send.side_effect = [
            httpx.Response(200, json={"successful": {"0": {"key": "PDFU1234", "version": 3, "data": {}}}, "failed": {}}),
            httpx.Response(200, json={
                "url": "https://s3.example/upload", "contentType": "multipart/form-data; boundary=x",
                "prefix": "--x\r\n", "suffix": "\r\n--x--", "uploadKey": "UPKEY123",
            }),
            httpx.Response(204),
        ]
        uploaded = self.http.post(
            f"/papers/{self.key}/attachments",
            headers=self.auth,
            json={"url": "https://arxiv.org/pdf/2308.04079.pdf", "upload": True},
        )
        self.assertEqual(uploaded.status_code, 200)
        self.assertEqual(uploaded.json()["key"], "PDFU1234")
        self.assertEqual(uploaded.json()["size_bytes"], len(b"%PDF-1.4 sample"))
        self.assertEqual(post_stage.call_args.kwargs["content"], b"--x\r\n%PDF-1.4 sample\r\n--x--")

    @patch("library.httpx.request")
    def test_add_paper_direct(self, send):
        self.assertEqual(self.http.post("/papers", headers=self.auth, json={}).status_code, 400)
        template = {
            "itemType": "journalArticle", "title": "",
            "creators": [{"creatorType": "author", "firstName": "", "lastName": ""}],
            "abstractNote": "", "publicationTitle": "", "date": "", "DOI": "", "url": "",
            "extra": "", "tags": [], "collections": [],
        }
        created_item = {
            "key": "NEWP1234", "version": 10,
            "data": {
                "itemType": "journalArticle", "title": "Test Paper",
                "creators": [{"creatorType": "author", "firstName": "Jane", "lastName": "Doe"}],
                "DOI": "10.1234/example", "date": "2026", "url": "https://example.org/paper",
                "tags": [{"tag": "3dgs"}], "collections": ["COLL1234"],
            },
        }
        send.side_effect = [
            httpx.Response(200, json=template),
            httpx.Response(200, json={"successful": {"0": created_item}, "unchanged": {}, "failed": {}}),
        ]
        res = self.http.post("/papers", headers=self.auth, json={
            "title": "Test Paper", "authors": ["Jane Doe", "Smith, John"],
            "publicationTitle": "SIGGRAPH", "date": "2026",
            "DOI": "https://doi.org/10.1234/example", "url": "https://example.org/paper",
            "tags": ["3dgs"], "collections": ["COLL1234"],
        })
        self.assertEqual(res.status_code, 200)
        body = res.json()
        self.assertEqual((body["key"], body["tags"], body["collections"]), ("NEWP1234", ["3dgs"], ["COLL1234"]))

    @patch("library.httpx.get")
    @patch("library.httpx.request")
    def test_add_paper_from_arxiv_and_doi(self, send, fetch):
        arxiv_xml = """<?xml version="1.0" encoding="UTF-8"?>
        <feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
          <entry>
            <id>http://arxiv.org/abs/2308.04079v1</id>
            <published>2023-08-08T17:00:00Z</published>
            <title>3D Gaussian Splatting for Real-Time
              Radiance Field Rendering</title>
            <summary>Real-time novel view synthesis.</summary>
            <author><name>Bernhard Kerbl</name></author>
            <arxiv:doi>10.1145/3592433</arxiv:doi>
          </entry>
        </feed>"""
        preprint_tpl = {
            "itemType": "preprint", "title": "", "creators": [{"creatorType": "author"}],
            "abstractNote": "", "repository": "", "archiveID": "", "date": "", "DOI": "", "url": "",
            "extra": "", "tags": [], "collections": [],
        }
        fetch.return_value = httpx.Response(200, text=arxiv_xml)
        send.side_effect = [
            httpx.Response(200, json=preprint_tpl),
            httpx.Response(200, json={"successful": {"0": {
                "key": "ARXV1234", "version": 11,
                "data": {"itemType": "preprint", "title": "3D Gaussian Splatting for Real-Time Radiance Field Rendering",
                         "DOI": "10.1145/3592433", "date": "2023-08-08", "url": "https://arxiv.org/abs/2308.04079",
                         "tags": [], "collections": []},
            }}, "failed": {}}),
        ]
        res = self.http.post("/papers", headers=self.auth, json={"arxiv": "https://arxiv.org/abs/2308.04079"})
        self.assertEqual(res.status_code, 200)
        sent_item = send.call_args_list[-1].kwargs["json"][0]
        self.assertEqual(sent_item["repository"], "arXiv")
        self.assertEqual(sent_item["archiveID"], "arXiv:2308.04079")

        library.item_template.cache_clear()
        fetch.return_value = httpx.Response(200, json={
            "type": "paper-conference",
            "title": "NeRF: Representing Scenes as Neural Radiance Fields",
            "author": [{"given": "Ben", "family": "Mildenhall"}],
            "container-title": "ECCV",
            "issued": {"date-parts": [[2020, 8]]},
            "DOI": "10.1007/978-3-030-58452-8_24",
        })
        conf_tpl = {
            "itemType": "conferencePaper", "title": "", "creators": [{"creatorType": "author"}],
            "abstractNote": "", "proceedingsTitle": "", "date": "", "DOI": "", "url": "",
            "extra": "", "tags": [], "collections": [],
        }
        send.side_effect = [
            httpx.Response(200, json=conf_tpl),
            httpx.Response(200, json={"successful": {"0": {
                "key": "DOIP1234", "version": 12,
                "data": {"itemType": "conferencePaper", "title": "NeRF: Representing Scenes as Neural Radiance Fields",
                         "DOI": "10.1007/978-3-030-58452-8_24", "date": "2020-08", "url": "https://doi.org/10.1007/978-3-030-58452-8_24",
                         "tags": [], "collections": []},
            }}, "failed": {}}),
        ]
        res2 = self.http.post("/papers", headers=self.auth, json={"DOI": "10.1007/978-3-030-58452-8_24"})
        self.assertEqual(res2.status_code, 200)
        sent_conf = send.call_args_list[-1].kwargs["json"][0]
        self.assertEqual(sent_conf["proceedingsTitle"], "ECCV")

    @patch("library.httpx.request")
    def test_introduction(self, send):
        send.side_effect = [
            httpx.Response(200, json=[{"key": "PDFD2345", "data": {"contentType": "application/pdf"}}]),
            httpx.Response(200, json={"content": "Abstract\nSummary\n1. Introduction\nActual text.\n2 Methods\nRecipe"}),
        ]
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
                self.assertEqual({tool.name for tool in (await client.list_tools()).tools}, EXPECTED_TOOLS)
                invalid = await client.call_tool("get_paper", {"key": "../other"})
                self.assertTrue(invalid.isError)
        asyncio.run(check())


if __name__ == "__main__":
    unittest.main()
