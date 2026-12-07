import os
import re
from typing import Annotated

import httpx
from pydantic import BaseModel, ConfigDict, Field

Key = Annotated[str, Field(pattern=r"^[A-Z0-9]{8}$")]
Version = Annotated[int, Field(ge=0)]
Offset = Annotated[int, Field(ge=0)]
Limit = Annotated[int, Field(ge=1, le=50)]


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Version
    title: str | None = None
    abstractNote: str | None = None
    DOI: str | None = None
    date: str | None = None


def request(method, path, *, missing_ok=False, headers=None, **kwargs):
    kind = os.getenv("ZOTERO_LIBRARY_TYPE", "users")
    library = os.getenv("ZOTERO_LIBRARY_ID", "")
    token = os.getenv("ZOTERO_API_KEY")
    if kind not in ("users", "groups") or not re.fullmatch(r"[0-9]+", library) or not token:
        raise Problem(503, "Configure the Zotero library ID, library type and API key.")
    try:
        response = httpx.request(method, f"https://api.zotero.org/{kind}/{library}/{path}",
                                 headers={"Zotero-API-Key": token, "Zotero-API-Version": "3",
                                          **(headers or {})}, timeout=25, **kwargs)
    except httpx.RequestError:
        raise Problem(502, "Could not reach Zotero. Read the current record before retrying an edit.") from None
    if missing_ok and response.status_code == 404:
        return None
    if response.status_code == 412:
        raise Problem(409, "This item has changed. Fetch it again and review the edit.")
    if response.is_error:
        raise Problem(response.status_code, f"Zotero returned HTTP {response.status_code}.")
    return response


def record(item):
    data = item["data"]
    return {"key": item["key"], "version": item["version"],
            **{k: data[k] for k in ("itemType", "title", "creators", "abstractNote", "DOI", "date") if k in data}}


def search_papers(query: str = "", start: Offset = 0, limit: Limit = 10) -> dict:
    """Search top-level library records by title, creator or year."""
    rows = request("GET", "items/top", params={"q": query, "start": start, "limit": limit,
                                             "itemType": "-attachment || note || annotation"}).json()
    return {"items": [record(row) for row in rows], "next_start": start + limit if len(rows) == limit else None}


def get_paper(key: Key) -> dict:
    """Read metadata and the version required for an edit."""
    return record(request("GET", f"items/{key}").json())


def edit_paper(key: Key, edit: Edit) -> dict:
    """Update supplied bibliographic fields at the specified item version. An empty string clears a field."""
    patch = edit.model_dump(exclude={"version"}, exclude_none=True)
    if not patch:
        raise Problem(400, "Supply at least one metadata field.")
    response = request("PATCH", f"items/{key}", json=patch,
                       headers={"If-Unmodified-Since-Version": str(edit.version)})
    return {"key": key, "updated": list(patch), "version": response.headers.get("Last-Modified-Version")}


def sync_changes(since: Version = 0, start: Offset = 0, limit: Limit = 25,
                 snapshot: Version | None = None) -> dict:
    """Page through library item changes. Reuse since and snapshot for all pages, then save the checkpoint."""
    r = request("GET", "items", params={"since": since, "start": start, "limit": limit,
                                       "sort": "dateAdded", "direction": "asc", "includeTrashed": 1})
    current = int(r.headers["Last-Modified-Version"])
    if since > current or (snapshot is not None and snapshot != current):
        raise Problem(409, "Library version mismatch. Restart paging from the last completed checkpoint.")
    rows = r.json()
    more = len(rows) == limit
    deleted = []
    if not more and since:
        tombstones = request("GET", "deleted", params={"since": since})
        if int(tombstones.headers["Last-Modified-Version"]) != current:
            raise Problem(409, "Library changed while paging. Restart from the last completed checkpoint.")
        deleted = tombstones.json()["items"]
    return {"items": [dict(record(row), trashed=bool(row["data"].get("deleted"))) for row in rows],
            "deleted_keys": deleted, "snapshot": current, "next_start": start + limit if more else None,
            "checkpoint": None if more else current}


INTRO = re.compile(r"(?im)^[ \t]*(?:(?P<num>1|I)[.)]?[ \t]+)?introduction[ \t]*[:.]?[ \t]*\r?$")
NEXT = re.compile(r"(?im)^[ \t]*(?:(?:[2-9]\d*|II|III|IV)[.)]?[ \t]+[A-Z][^\n]{0,95}|"
                  r"(?:materials and methods|methods|methodology|background|related work|results|discussion|references))[ \t]*\r?$")


def extract(text):
    match = INTRO.search(text)
    if not match:
        return None
    stop = NEXT.search(text, match.end())
    body = text[match.end():stop.start() if stop else None].strip()
    if body:
        return {"text": body[:12000], "truncated": len(body) > 12000,
                "end_heading_detected": stop is not None}
    return None


def get_introduction(key: Key) -> dict:
    """Extract a verbatim English Introduction from synced PDF attachment text and identify its source."""
    start = 0
    indexed = False
    while True:
        children = request("GET", f"items/{key}/children", params={"start": start, "limit": 100}).json()
        for child in children:
            if child["data"].get("contentType") != "application/pdf":
                continue
            attachment = child["key"]
            r = request("GET", f"items/{attachment}/fulltext", missing_ok=True)
            if r is None:
                continue
            content = r.json().get("content", "")
            indexed |= bool(content)
            section = extract(content)
            if section:
                return {"paper_key": key, "attachment_key": attachment, **section}
        if len(children) < 100:
            break
        start += len(children)
    raise Problem(404, "Introduction heading or body missing in indexed text." if indexed
                  else "No synced PDF text found. Index the attachment in Zotero and sync full-text content.")
