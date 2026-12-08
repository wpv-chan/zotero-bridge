import copy
import functools
import hashlib
import html
import ipaddress
import os
import re
import socket
import time
import xml.etree.ElementTree as ET
from typing import Annotated, Literal
from urllib.parse import quote, urlsplit

import httpx
from pydantic import BaseModel, ConfigDict, Field

Key = Annotated[str, Field(pattern=r"^[A-Z0-9]{8}$")]
GroupId = Annotated[str, Field(pattern=r"^[0-9]+$")]
Version = Annotated[int, Field(ge=0)]
Offset = Annotated[int, Field(ge=0)]
Limit = Annotated[int, Field(ge=1, le=50)]
FulltextLimit = Annotated[int, Field(ge=1, le=20000)]
CitationFormat = Literal["bibtex", "biblatex", "ris", "csljson", "bib"]

MAX_UPLOAD_BYTES = 30 * 1024 * 1024


class Problem(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


class Edit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Version
    title: str | None = None
    authors: list[str] | None = Field(
        default=None,
        description="Replaces the item's creators list, e.g. ['Jane Doe', 'Smith, John'].",
    )
    abstractNote: str | None = None
    publicationTitle: str | None = Field(
        default=None,
        description="Journal, proceedings, repository, website, or publisher name.",
    )
    DOI: str | None = None
    date: str | None = None
    url: str | None = None
    extra: str | None = None
    tags: list[str] | None = Field(default=None, description="Replaces all tags on the item.")
    add_tags: list[str] | None = Field(default=None, description="Adds tags while keeping existing tags.")
    remove_tags: list[str] | None = Field(default=None, description="Removes specific tags.")
    collections: list[Key] | None = Field(default=None, description="Replaces all collection memberships.")
    add_collections: list[Key] | None = Field(default=None, description="Adds item to collections while keeping existing ones.")
    remove_collections: list[Key] | None = Field(default=None, description="Removes item from specific collections.")


class NewPaper(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str | None = None
    itemType: str | None = Field(
        default=None,
        description="Zotero item type such as journalArticle, preprint, conferencePaper, book, or webpage.",
    )
    authors: list[str] | None = Field(
        default=None,
        description="Author names, e.g. ['Jane Doe', 'Smith, John'].",
    )
    abstractNote: str | None = None
    publicationTitle: str | None = Field(
        default=None,
        description="Journal, conference proceedings, repository, website, or publisher name.",
    )
    date: str | None = None
    DOI: str | None = Field(
        default=None,
        description="DOI or https://doi.org/... URL. If title is omitted, metadata is fetched automatically.",
    )
    arxiv: str | None = Field(
        default=None,
        description="arXiv ID or https://arxiv.org/abs/... URL. Fetches metadata automatically.",
    )
    url: str | None = None
    tags: list[str] | None = None
    collections: list[Key] | None = Field(
        default=None,
        description="8-character Zotero collection keys from list_collections.",
    )
    extra: str | None = None
    attach_pdf: bool = Field(
        default=False,
        description="If true, downloads and uploads the PDF (using pdf_url or arXiv PDF URL) to Zotero storage.",
    )
    pdf_url: str | None = Field(
        default=None,
        description="Optional direct PDF URL to download and attach when attach_pdf is true.",
    )


class NewCollection(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=255)
    parent_key: Key | None = Field(
        default=None,
        description="Optional parent collection key to create a nested subcollection.",
    )


class CollectionUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Version
    name: str | None = Field(default=None, min_length=1, max_length=255)
    parent_key: str | None = Field(
        default=None,
        description="New parent 8-character collection key, or empty string '' to move to top level.",
    )


class NewNote(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str = Field(min_length=1, description="Plain text or HTML content for the child note.")
    tags: list[str] | None = None


class NoteEdit(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: Version
    content: str | None = Field(default=None, description="Updated plain text or HTML note content.")
    tags: list[str] | None = Field(default=None, description="Replaces tags on the note.")


class AttachmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=1, description="Public http(s) URL of the PDF or webpage to attach.")
    title: str | None = Field(default=None, description="Attachment title shown in Zotero.")
    filename: str | None = Field(default=None, description="Filename for uploaded files, e.g. 'paper.pdf'.")
    upload: bool = Field(
        default=True,
        description="If true, downloads the file from url and uploads it into Zotero storage; if false, creates a linked URL attachment.",
    )
    contentType: str | None = Field(
        default=None,
        description="MIME type (defaults to 'application/pdf' for uploads or 'text/html' for links).",
    )
    tags: list[str] | None = None


def request(method, path, *, group_id=None, missing_ok=False, headers=None, **kwargs):
    kind = "groups" if group_id else os.getenv("ZOTERO_LIBRARY_TYPE", "users")
    library = str(group_id) if group_id else os.getenv("ZOTERO_LIBRARY_ID", "")
    token = os.getenv("ZOTERO_API_KEY")
    if kind not in ("users", "groups") or not re.fullmatch(r"[0-9]+", library) or not token:
        raise Problem(503, "Configure the Zotero library ID, library type and API key.")
    try:
        response = httpx.request(
            method,
            f"https://api.zotero.org/{kind}/{library}/{path}",
            headers={"Zotero-API-Key": token, "Zotero-API-Version": "3", **(headers or {})},
            timeout=25,
            **kwargs,
        )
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
    out = {
        "key": item["key"],
        "version": item["version"],
        **{
            k: data[k]
            for k in (
                "itemType",
                "title",
                "creators",
                "abstractNote",
                "publicationTitle",
                "proceedingsTitle",
                "repository",
                "DOI",
                "date",
                "url",
                "extra",
            )
            if k in data and data[k] not in ("", None)
        },
    }
    if "tags" in data:
        out["tags"] = [t["tag"] for t in data["tags"] if isinstance(t, dict) and "tag" in t]
    if "collections" in data:
        out["collections"] = list(data["collections"])
    return out


def strip_html(raw: str) -> str:
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</li>|</h[1-6]>", "\n", raw)
    text = re.sub(r"<[^>]+>", "", text)
    text = html.unescape(text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line).strip()


def to_note_html(content: str) -> str:
    stripped = content.strip()
    if re.match(r"^<(?:p|div|h[1-6]|ul|ol|blockquote|pre|table)\b", stripped, re.IGNORECASE):
        return stripped
    paragraphs = re.split(r"\r?\n\s*\r?\n", stripped)
    rendered = []
    for para in paragraphs:
        escaped = "<br/>".join(html.escape(line) for line in para.splitlines())
        rendered.append(f"<p>{escaped}</p>")
    return "\n".join(rendered)


def search_papers(
    query: str = "",
    collection_key: Key | None = None,
    tag: str | None = None,
    start: Offset = 0,
    limit: Limit = 10,
    group_id: GroupId | None = None,
) -> dict:
    """Search top-level library records by title, creator, year, collection, or tag."""
    path = f"collections/{collection_key}/items/top" if collection_key else "items/top"
    params = {
        "q": query,
        "start": start,
        "limit": limit,
        "itemType": "-attachment || note || annotation",
    }
    if tag:
        params["tag"] = tag
    rows = request("GET", path, group_id=group_id, params=params).json()
    return {"items": [record(row) for row in rows], "next_start": start + limit if len(rows) == limit else None}


def get_paper(key: Key, group_id: GroupId | None = None) -> dict:
    """Read metadata, tags, collections, and the version required for an edit."""
    return record(request("GET", f"items/{key}", group_id=group_id).json())


def edit_paper(key: Key, edit: Edit, group_id: GroupId | None = None) -> dict:
    """Update bibliographic fields, tags, or collection memberships at the specified item version."""
    patch = {}
    for field in ("title", "abstractNote", "DOI", "date", "url", "extra"):
        val = getattr(edit, field)
        if val is not None:
            patch[field] = normalize_doi(val) if field == "DOI" and val else val

    if edit.authors is not None:
        patch["creators"] = [c for c in (parse_creator(a) for a in edit.authors) if c]

    if edit.tags is not None:
        patch["tags"] = [{"tag": t.strip()} for t in edit.tags if t.strip()]

    if edit.collections is not None:
        patch["collections"] = list(edit.collections)

    needs_fetch = bool(
        edit.publicationTitle is not None
        or edit.add_tags
        or edit.remove_tags
        or edit.add_collections
        or edit.remove_collections
    )
    if needs_fetch:
        current = request("GET", f"items/{key}", group_id=group_id).json()
        data = current.get("data", {})
        if edit.publicationTitle is not None:
            item_type = data.get("itemType", "journalArticle")
            tpl = item_template(item_type)
            venue_field = next((f for f in VENUE_FIELDS if f in tpl), "publicationTitle")
            patch[venue_field] = edit.publicationTitle
        if edit.add_tags or edit.remove_tags:
            base_tags = (
                [t["tag"] for t in patch["tags"]]
                if "tags" in patch
                else [t["tag"] for t in data.get("tags", []) if isinstance(t, dict) and "tag" in t]
            )
            remove_set = {t.strip() for t in (edit.remove_tags or []) if t.strip()}
            merged = [t for t in base_tags if t not in remove_set]
            for tag in edit.add_tags or []:
                cleaned = tag.strip()
                if cleaned and cleaned not in merged:
                    merged.append(cleaned)
            patch["tags"] = [{"tag": t} for t in merged]
        if edit.add_collections or edit.remove_collections:
            base_cols = list(patch["collections"]) if "collections" in patch else list(data.get("collections", []))
            remove_cols = set(edit.remove_collections or [])
            merged_cols = [c for c in base_cols if c not in remove_cols]
            for col in edit.add_collections or []:
                if col not in merged_cols:
                    merged_cols.append(col)
            patch["collections"] = merged_cols

    if not patch:
        raise Problem(400, "Supply at least one metadata, tag, or collection field.")

    response = request(
        "PATCH",
        f"items/{key}",
        group_id=group_id,
        json=patch,
        headers={"If-Unmodified-Since-Version": str(edit.version)},
    )
    return {"key": key, "updated": list(patch), "version": response.headers.get("Last-Modified-Version")}


def delete_paper(
    key: Key,
    version: Version,
    permanent: bool = False,
    group_id: GroupId | None = None,
) -> dict:
    """Move a paper to Zotero Trash (default) or permanently delete it at the specified version."""
    headers = {"If-Unmodified-Since-Version": str(version)}
    if permanent:
        response = request("DELETE", f"items/{key}", group_id=group_id, headers=headers)
        return {"key": key, "deleted": True, "permanent": True, "version": response.headers.get("Last-Modified-Version")}
    response = request("PATCH", f"items/{key}", group_id=group_id, json={"deleted": 1}, headers=headers)
    return {"key": key, "trashed": True, "permanent": False, "version": response.headers.get("Last-Modified-Version")}


def export_citation(
    keys: str,
    format: CitationFormat = "bibtex",
    style: str = "ieee",
    group_id: GroupId | None = None,
) -> dict:
    """Export BibTeX, BibLaTeX, RIS, CSL-JSON, or formatted bibliography entries for comma-separated item keys."""
    parsed = [k.strip().upper() for k in keys.split(",") if k.strip()]
    if not parsed or len(parsed) > 50 or any(not re.fullmatch(r"[A-Z0-9]{8}", k) for k in parsed):
        raise Problem(400, "Supply 1 to 50 comma-separated 8-character Zotero item keys.")
    params = {"itemKey": ",".join(parsed), "format": format}
    if format == "bib":
        params["style"] = style
    response = request("GET", "items", group_id=group_id, params=params)
    return {
        "keys": parsed,
        "format": format,
        "style": style if format == "bib" else None,
        "content": response.text,
    }


def sync_changes(
    since: Version = 0,
    start: Offset = 0,
    limit: Limit = 25,
    snapshot: Version | None = None,
    group_id: GroupId | None = None,
) -> dict:
    """Page through library item changes. Reuse since and snapshot for all pages, then save the checkpoint."""
    r = request(
        "GET",
        "items",
        group_id=group_id,
        params={"since": since, "start": start, "limit": limit, "sort": "dateAdded", "direction": "asc", "includeTrashed": 1},
    )
    current = int(r.headers["Last-Modified-Version"])
    if since > current or (snapshot is not None and snapshot != current):
        raise Problem(409, "Library version mismatch. Restart paging from the last completed checkpoint.")
    rows = r.json()
    more = len(rows) == limit
    deleted = []
    if not more and since:
        tombstones = request("GET", "deleted", group_id=group_id, params={"since": since})
        if int(tombstones.headers["Last-Modified-Version"]) != current:
            raise Problem(409, "Library changed while paging. Restart from the last completed checkpoint.")
        deleted = tombstones.json()["items"]
    return {
        "items": [dict(record(row), trashed=bool(row["data"].get("deleted"))) for row in rows],
        "deleted_keys": deleted,
        "snapshot": current,
        "next_start": start + limit if more else None,
        "checkpoint": None if more else current,
    }


INTRO = re.compile(r"(?im)^[ \t]*(?:(?P<num>1|I)[.)]?[ \t]+)?introduction[ \t]*[:.]?[ \t]*\r?$")
NEXT = re.compile(
    r"(?im)^[ \t]*(?:(?:[2-9]\d*|II|III|IV)[.)]?[ \t]+[A-Z][^\n]{0,95}|"
    r"(?:materials and methods|methods|methodology|background|related work|results|discussion|references))[ \t]*\r?$"
)


def extract(text):
    match = INTRO.search(text)
    if not match:
        return None
    stop = NEXT.search(text, match.end())
    body = text[match.end():stop.start() if stop else None].strip()
    if body:
        return {
            "text": body[:12000],
            "truncated": len(body) > 12000,
            "end_heading_detected": stop is not None,
        }
    return None


def iter_children(key: Key, *, group_id: GroupId | None = None, item_type: str | None = None):
    start = 0
    while True:
        params = {"start": start, "limit": 100}
        if item_type:
            params["itemType"] = item_type
        children = request("GET", f"items/{key}/children", group_id=group_id, params=params).json()
        for child in children:
            yield child
        if len(children) < 100:
            break
        start += len(children)


def get_introduction(key: Key, group_id: GroupId | None = None) -> dict:
    """Extract a verbatim English Introduction from synced PDF attachment text and identify its source."""
    indexed = False
    for child in iter_children(key, group_id=group_id):
        if child["data"].get("contentType") != "application/pdf":
            continue
        attachment = child["key"]
        r = request("GET", f"items/{attachment}/fulltext", group_id=group_id, missing_ok=True)
        if r is None:
            continue
        content = r.json().get("content", "")
        indexed |= bool(content)
        section = extract(content)
        if section:
            return {"paper_key": key, "attachment_key": attachment, **section}
    raise Problem(
        404,
        "Introduction heading or body missing in indexed text."
        if indexed
        else "No synced PDF text found. Index the attachment in Zotero and sync full-text content.",
    )


def get_fulltext(
    key: Key,
    query: str = "",
    offset: Offset = 0,
    limit: FulltextLimit = 12000,
    group_id: GroupId | None = None,
) -> dict:
    """Read or search the full indexed PDF text of a paper (supports offset/limit paging or keyword search)."""
    for child in iter_children(key, group_id=group_id):
        if child["data"].get("contentType") != "application/pdf":
            continue
        attachment = child["key"]
        r = request("GET", f"items/{attachment}/fulltext", group_id=group_id, missing_ok=True)
        if r is None:
            continue
        payload = r.json()
        content = payload.get("content", "")
        if not content:
            continue
        total = len(content)
        if query.strip():
            needle = query.strip()
            matches = []
            for match in re.finditer(re.escape(needle), content, re.IGNORECASE):
                lo = max(0, match.start() - 250)
                hi = min(total, match.end() + 450)
                matches.append({"offset": match.start(), "snippet": content[lo:hi].strip()})
                if len(matches) >= 10:
                    break
            return {
                "paper_key": key,
                "attachment_key": attachment,
                "query": needle,
                "total_chars": total,
                "indexed_pages": payload.get("indexedPages"),
                "total_pages": payload.get("totalPages"),
                "matches": matches,
            }
        chunk = content[offset : offset + limit]
        next_offset = offset + len(chunk) if offset + len(chunk) < total else None
        return {
            "paper_key": key,
            "attachment_key": attachment,
            "text": chunk,
            "offset": offset,
            "total_chars": total,
            "next_offset": next_offset,
            "indexed_pages": payload.get("indexedPages"),
            "total_pages": payload.get("totalPages"),
        }
    raise Problem(404, "No synced PDF text found. Index the attachment in Zotero and sync full-text content.")


def get_notes(key: Key, group_id: GroupId | None = None) -> dict:
    """Read all child notes attached to a paper."""
    notes = []
    for child in iter_children(key, group_id=group_id, item_type="note"):
        data = child.get("data", {})
        raw_html = data.get("note", "")
        notes.append(
            {
                "key": child["key"],
                "version": child["version"],
                "html": raw_html,
                "text": strip_html(raw_html),
                "tags": [t["tag"] for t in data.get("tags", []) if isinstance(t, dict) and "tag" in t],
            }
        )
    return {"paper_key": key, "notes": notes}


def add_note(key: Key, note: NewNote, group_id: GroupId | None = None) -> dict:
    """Create a child note attached to a paper (accepts plain text or HTML)."""
    payload = {
        "itemType": "note",
        "parentItem": key,
        "note": to_note_html(note.content),
        "tags": [{"tag": t.strip()} for t in (note.tags or []) if t.strip()],
    }
    body = request("POST", "items", group_id=group_id, json=[payload]).json()
    failed = body.get("failed") or {}
    if "0" in failed:
        err = failed["0"]
        raise Problem(int(err.get("code", 400)), err.get("message", "Zotero rejected the note."))
    created = (body.get("successful") or {}).get("0")
    if not created:
        raise Problem(502, "Unexpected response from Zotero when creating note.")
    data = created.get("data", {})
    return {
        "key": created["key"],
        "version": created["version"],
        "paper_key": key,
        "text": strip_html(data.get("note", "")),
        "tags": [t["tag"] for t in data.get("tags", []) if isinstance(t, dict) and "tag" in t],
    }


def edit_note(key: Key, edit: NoteEdit, group_id: GroupId | None = None) -> dict:
    """Update an existing note's content or tags at the specified note version."""
    patch = {}
    if edit.content is not None:
        patch["note"] = to_note_html(edit.content)
    if edit.tags is not None:
        patch["tags"] = [{"tag": t.strip()} for t in edit.tags if t.strip()]
    if not patch:
        raise Problem(400, "Supply updated note content or tags.")
    response = request(
        "PATCH",
        f"items/{key}",
        group_id=group_id,
        json=patch,
        headers={"If-Unmodified-Since-Version": str(edit.version)},
    )
    return {"key": key, "updated": list(patch), "version": response.headers.get("Last-Modified-Version")}


def get_annotations(key: Key, group_id: GroupId | None = None) -> dict:
    """Read synced PDF highlights and annotations from a paper's PDF attachments."""
    annotations = []
    for child in iter_children(key, group_id=group_id):
        if child.get("data", {}).get("contentType") != "application/pdf":
            continue
        attachment_key = child["key"]
        for ann in iter_children(attachment_key, group_id=group_id, item_type="annotation"):
            data = ann.get("data", {})
            annotations.append(
                {
                    "key": ann["key"],
                    "attachment_key": attachment_key,
                    "type": data.get("annotationType", ""),
                    "text": data.get("annotationText", ""),
                    "comment": data.get("annotationComment", ""),
                    "page": data.get("annotationPageLabel", ""),
                    "color": data.get("annotationColor", ""),
                    "tags": [t["tag"] for t in data.get("tags", []) if isinstance(t, dict) and "tag" in t],
                }
            )
    return {"paper_key": key, "annotations": annotations}


def list_attachments(key: Key, group_id: GroupId | None = None) -> dict:
    """List child file and URL attachments on a paper."""
    attachments = []
    for child in iter_children(key, group_id=group_id, item_type="attachment"):
        data = child.get("data", {})
        attachments.append(
            {
                "key": child["key"],
                "version": child["version"],
                "title": data.get("title", ""),
                "linkMode": data.get("linkMode", ""),
                "contentType": data.get("contentType", ""),
                "filename": data.get("filename", ""),
                "url": data.get("url", ""),
            }
        )
    return {"paper_key": key, "attachments": attachments}


def check_public_url(url: str) -> str:
    parsed = urlsplit(url.strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise Problem(400, "Attachment URL must be a valid http(s) URL.")
    host = parsed.hostname.lower().rstrip(".")
    if host in ("localhost", "metadata.google.internal") or host.endswith((".local", ".internal")):
        raise Problem(400, "Private or local attachment URLs are not allowed.")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, None)
        except OSError:
            raise Problem(502, f"Could not resolve host: {host}") from None
        for info in infos:
            resolved = ipaddress.ip_address(info[4][0])
            if not resolved.is_global:
                raise Problem(400, "Attachment URL must point to a public internet host.")
    else:
        if not ip.is_global:
            raise Problem(400, "Attachment URL must point to a public internet host.")
    return url.strip()


def download_public_file(url: str) -> tuple[bytes, str]:
    safe_url = check_public_url(url)
    try:
        with httpx.stream(
            "GET",
            safe_url,
            headers={"User-Agent": "zotero-bridge/1.0"},
            follow_redirects=True,
            timeout=30,
        ) as response:
            if response.is_error:
                raise Problem(502, f"Could not download attachment URL (HTTP {response.status_code}).")
            check_public_url(str(response.url))
            chunks = []
            size = 0
            for chunk in response.iter_bytes():
                size += len(chunk)
                if size > MAX_UPLOAD_BYTES:
                    raise Problem(413, f"Attachment exceeds the {MAX_UPLOAD_BYTES // (1024 * 1024)} MB upload limit.")
                chunks.append(chunk)
            content_type = response.headers.get("content-type", "").split(";")[0].strip()
    except httpx.RequestError:
        raise Problem(502, "Could not download file from attachment URL.") from None
    return b"".join(chunks), content_type


def attach_file(key: Key, attachment: AttachmentInput, group_id: GroupId | None = None) -> dict:
    """Attach a PDF/file (downloaded from URL and uploaded to Zotero storage) or a linked URL to a paper."""
    raw_url = attachment.url.strip()
    parsed = urlsplit(raw_url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise Problem(400, "Attachment URL must be a valid http(s) URL.")

    tags = [{"tag": t.strip()} for t in (attachment.tags or []) if t.strip()]
    if not attachment.upload:
        item = {
            "itemType": "attachment",
            "parentItem": key,
            "linkMode": "linked_url",
            "title": attachment.title or parsed.path.rsplit("/", 1)[-1] or raw_url,
            "url": raw_url,
            "contentType": attachment.contentType or "text/html",
            "tags": tags,
        }
        body = request("POST", "items", group_id=group_id, json=[item]).json()
        failed = body.get("failed") or {}
        if "0" in failed:
            err = failed["0"]
            raise Problem(int(err.get("code", 400)), err.get("message", "Zotero rejected the linked attachment."))
        created = (body.get("successful") or {}).get("0")
        if not created:
            raise Problem(502, "Unexpected response from Zotero when creating attachment.")
        return {
            "key": created["key"],
            "paper_key": key,
            "linkMode": "linked_url",
            "title": created["data"].get("title", ""),
            "url": raw_url,
        }

    file_bytes, detected_type = download_public_file(raw_url)
    if not file_bytes:
        raise Problem(400, "Downloaded attachment file is empty.")

    content_type = attachment.contentType or (detected_type if detected_type else "application/pdf")
    default_name = parsed.path.rsplit("/", 1)[-1] or "paper.pdf"
    if content_type == "application/pdf" and not default_name.lower().endswith(".pdf"):
        default_name = f"{default_name}.pdf"
    filename = re.sub(r"[^A-Za-z0-9._-]+", "_", (attachment.filename or default_name).strip()) or "paper.pdf"

    item = {
        "itemType": "attachment",
        "parentItem": key,
        "linkMode": "imported_url",
        "title": attachment.title or filename,
        "url": raw_url,
        "filename": filename,
        "contentType": content_type,
        "tags": tags,
    }
    body = request("POST", "items", group_id=group_id, json=[item]).json()
    failed = body.get("failed") or {}
    if "0" in failed:
        err = failed["0"]
        raise Problem(int(err.get("code", 400)), err.get("message", "Zotero rejected the attachment item."))
    created = (body.get("successful") or {}).get("0")
    if not created:
        raise Problem(502, "Unexpected response from Zotero when creating attachment item.")
    attachment_key = created["key"]

    md5_hex = hashlib.md5(file_bytes).hexdigest()
    mtime_ms = int(time.time() * 1000)
    auth_resp = request(
        "POST",
        f"items/{attachment_key}/file",
        group_id=group_id,
        headers={"If-None-Match": "*"},
        data={"md5": md5_hex, "filename": filename, "filesize": str(len(file_bytes)), "mtime": str(mtime_ms)},
    ).json()

    if not auth_resp.get("exists"):
        upload_payload = auth_resp["prefix"].encode("utf-8") + file_bytes + auth_resp["suffix"].encode("utf-8")
        try:
            stage = httpx.post(
                auth_resp["url"],
                content=upload_payload,
                headers={"Content-Type": auth_resp["contentType"]},
                timeout=60,
            )
        except httpx.RequestError:
            raise Problem(502, "Failed uploading attachment file bytes to Zotero storage.") from None
        if stage.is_error:
            raise Problem(502, f"Zotero storage rejected the uploaded file (HTTP {stage.status_code}).")
        request(
            "POST",
            f"items/{attachment_key}/file",
            group_id=group_id,
            headers={"If-None-Match": "*"},
            data={"upload": auth_resp["uploadKey"]},
        )

    return {
        "key": attachment_key,
        "paper_key": key,
        "linkMode": "imported_url",
        "filename": filename,
        "contentType": content_type,
        "size_bytes": len(file_bytes),
        "deduplicated": bool(auth_resp.get("exists")),
    }


ARXIV_RE = re.compile(
    r"(?:arxiv\.org/(?:abs|pdf|html)/|arxiv:)?(?P<id>(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)(?:\.pdf)?",
    re.IGNORECASE,
)
DOI_PREFIX_RE = re.compile(r"^(?:https?://(?:dx\.)?doi\.org/|doi:\s*)", re.IGNORECASE)
CSL_TYPES = {
    "article-journal": "journalArticle",
    "paper-conference": "conferencePaper",
    "book": "book",
    "chapter": "bookSection",
    "posted-content": "preprint",
    "report": "report",
    "thesis": "thesis",
    "webpage": "webpage",
}
VENUE_FIELDS = (
    "publicationTitle",
    "proceedingsTitle",
    "repository",
    "websiteTitle",
    "bookTitle",
    "university",
    "institution",
    "publisher",
)


def parse_creator(name: str, creator_type: str = "author") -> dict | None:
    cleaned = " ".join(name.split())
    if not cleaned:
        return None
    if "," in cleaned:
        last, first = [part.strip() for part in cleaned.split(",", 1)]
        if first and last:
            return {"creatorType": creator_type, "firstName": first, "lastName": last}
        return {"creatorType": creator_type, "name": last or first}
    if " " in cleaned:
        first, last = cleaned.rsplit(" ", 1)
        return {"creatorType": creator_type, "firstName": first, "lastName": last}
    return {"creatorType": creator_type, "name": cleaned}


def extract_arxiv_id(value: str) -> str | None:
    match = ARXIV_RE.search(value.strip())
    return match.group("id") if match else None


def normalize_doi(value: str) -> str:
    return DOI_PREFIX_RE.sub("", value.strip()).strip()


def fetch_arxiv(raw: str) -> dict:
    arxiv_id = extract_arxiv_id(raw)
    if not arxiv_id:
        raise Problem(400, f"Invalid arXiv identifier or URL: {raw}")
    try:
        response = httpx.get(
            "https://export.arxiv.org/api/query",
            params={"id_list": arxiv_id},
            headers={"User-Agent": "zotero-bridge/1.0"},
            follow_redirects=True,
            timeout=15,
        )
    except httpx.RequestError:
        raise Problem(502, "Could not reach arXiv to fetch paper metadata.") from None
    if response.is_error:
        raise Problem(502, f"arXiv returned HTTP {response.status_code}.")
    try:
        root = ET.fromstring(response.text)
    except ET.ParseError:
        raise Problem(502, "Invalid response from arXiv.") from None

    atom = "{http://www.w3.org/2005/Atom}"
    arxiv_ns = "{http://arxiv.org/schemas/atom}"
    entry = root.find(f"{atom}entry")
    title = " ".join((entry.findtext(f"{atom}title") or "").split()) if entry is not None else ""
    if entry is None or not title or title.lower() == "error" or not entry.findtext(f"{atom}id"):
        raise Problem(404, f"arXiv paper not found: {arxiv_id}")

    authors = [
        " ".join((author.findtext(f"{atom}name") or "").split())
        for author in entry.findall(f"{atom}author")
    ]
    summary = " ".join((entry.findtext(f"{atom}summary") or "").split())
    published = (entry.findtext(f"{atom}published") or "")[:10]
    doi = (entry.findtext(f"{arxiv_ns}doi") or "").strip() or None
    journal_ref = " ".join((entry.findtext(f"{arxiv_ns}journal_ref") or "").split())

    return {
        "itemType": "preprint",
        "title": title,
        "authors": [a for a in authors if a],
        "abstractNote": summary or None,
        "publicationTitle": "arXiv",
        "date": published or None,
        "DOI": doi,
        "url": f"https://arxiv.org/abs/{arxiv_id}",
        "pdf_url": f"https://arxiv.org/pdf/{arxiv_id}.pdf",
        "archiveID": f"arXiv:{arxiv_id}",
        "extra": f"Journal Ref: {journal_ref}" if journal_ref else None,
    }


def fetch_doi(raw: str) -> dict:
    doi = normalize_doi(raw)
    if not re.match(r"^10\.\d{4,9}/\S+$", doi):
        raise Problem(400, f"Invalid DOI: {raw}")
    try:
        response = httpx.get(
            f"https://doi.org/{quote(doi, safe='/')}",
            headers={"Accept": "application/vnd.citationstyles.csl+json", "User-Agent": "zotero-bridge/1.0"},
            follow_redirects=True,
            timeout=15,
        )
    except httpx.RequestError:
        raise Problem(502, "Could not reach doi.org to fetch paper metadata.") from None
    if response.status_code == 404:
        raise Problem(404, f"DOI not found: {doi}")
    if response.is_error:
        raise Problem(502, f"DOI lookup returned HTTP {response.status_code}.")
    try:
        data = response.json()
    except ValueError:
        raise Problem(502, "DOI lookup did not return JSON metadata.") from None

    raw_title = data.get("title")
    if isinstance(raw_title, list):
        raw_title = raw_title[0] if raw_title else ""
    title = " ".join(re.sub(r"<[^>]+>", "", str(raw_title or "")).split())

    authors = []
    for author in data.get("author") or []:
        literal = author.get("literal") or author.get("name")
        if literal:
            authors.append(" ".join(str(literal).split()))
        else:
            parts = [str(author.get(k) or "").strip() for k in ("given", "family")]
            full = " ".join(p for p in parts if p)
            if full:
                authors.append(full)

    venue = data.get("container-title") or data.get("publisher") or ""
    if isinstance(venue, list):
        venue = venue[0] if venue else ""
    venue = " ".join(str(venue).split())

    date = None
    for key in ("issued", "published-print", "published-online", "created"):
        parts = ((data.get(key) or {}).get("date-parts") or [[]])[0]
        if parts and parts[0]:
            date = "-".join(f"{int(p):02d}" if idx else str(int(p)) for idx, p in enumerate(parts[:3]))
            break

    abstract = " ".join(re.sub(r"<[^>]+>", "", str(data.get("abstract") or "")).split())
    return {
        "itemType": CSL_TYPES.get(data.get("type", ""), "journalArticle"),
        "title": title or None,
        "authors": authors or None,
        "abstractNote": abstract or None,
        "publicationTitle": venue or None,
        "date": date,
        "DOI": data.get("DOI") or doi,
        "url": data.get("URL") or f"https://doi.org/{doi}",
    }


@functools.lru_cache(maxsize=32)
def item_template(item_type: str) -> dict:
    try:
        response = httpx.request(
            "GET",
            "https://api.zotero.org/items/new",
            params={"itemType": item_type},
            headers={"Zotero-API-Version": "3"},
            timeout=15,
        )
    except httpx.RequestError:
        raise Problem(502, "Could not reach Zotero to fetch item template.") from None
    if response.status_code == 400:
        raise Problem(400, f"Invalid Zotero itemType: {item_type}")
    if response.is_error:
        raise Problem(response.status_code, f"Zotero returned HTTP {response.status_code}.")
    return response.json()


def list_collections(
    parent_key: Key | None = None,
    start: Offset = 0,
    limit: Limit = 50,
    group_id: GroupId | None = None,
) -> dict:
    """List Zotero collections (folders) and their keys and versions (or subcollections under parent_key)."""
    path = f"collections/{parent_key}/collections" if parent_key else "collections"
    rows = request("GET", path, group_id=group_id, params={"start": start, "limit": limit, "sort": "title"}).json()
    return {
        "collections": [
            {
                "key": row["key"],
                "version": row.get("version"),
                "name": row["data"].get("name", ""),
                "parent_key": row["data"].get("parentCollection") or None,
            }
            for row in rows
        ],
        "next_start": start + limit if len(rows) == limit else None,
    }


def create_collection(collection: NewCollection, group_id: GroupId | None = None) -> dict:
    """Create a new Zotero collection (folder) or nested subcollection."""
    payload = {
        "name": collection.name.strip(),
        "parentCollection": collection.parent_key or False,
    }
    body = request("POST", "collections", group_id=group_id, json=[payload]).json()
    failed = body.get("failed") or {}
    if "0" in failed:
        err = failed["0"]
        raise Problem(int(err.get("code", 400)), err.get("message", "Zotero rejected the new collection."))
    created = (body.get("successful") or {}).get("0")
    if not created:
        raise Problem(502, "Unexpected response from Zotero when creating collection.")
    data = created.get("data", {})
    return {
        "key": created["key"],
        "version": created["version"],
        "name": data.get("name", ""),
        "parent_key": data.get("parentCollection") or None,
    }


def update_collection(key: Key, update: CollectionUpdate, group_id: GroupId | None = None) -> dict:
    """Rename a collection or move it under a different parent collection (empty string moves to top level)."""
    patch = {}
    if update.name is not None:
        patch["name"] = update.name.strip()
    if update.parent_key is not None:
        if update.parent_key == "":
            patch["parentCollection"] = False
        elif re.fullmatch(r"[A-Z0-9]{8}", update.parent_key):
            patch["parentCollection"] = update.parent_key
        else:
            raise Problem(400, "parent_key must be an 8-character collection key or empty string ''.")
    if not patch:
        raise Problem(400, "Supply a new name or parent_key.")
    response = request(
        "PATCH",
        f"collections/{key}",
        group_id=group_id,
        json=patch,
        headers={"If-Unmodified-Since-Version": str(update.version)},
    )
    return {"key": key, "updated": list(patch), "version": response.headers.get("Last-Modified-Version")}


def delete_collection(key: Key, version: Version, group_id: GroupId | None = None) -> dict:
    """Delete a collection folder at the specified version (papers remain in your library)."""
    response = request(
        "DELETE",
        f"collections/{key}",
        group_id=group_id,
        headers={"If-Unmodified-Since-Version": str(version)},
    )
    return {"key": key, "deleted": True, "version": response.headers.get("Last-Modified-Version")}


def list_tags(
    query: str = "",
    start: Offset = 0,
    limit: Limit = 50,
    group_id: GroupId | None = None,
) -> dict:
    """List tags in the library with item counts."""
    params = {"start": start, "limit": limit}
    if query:
        params["q"] = query
    rows = request("GET", "tags", group_id=group_id, params=params).json()
    return {
        "tags": [{"tag": row["tag"], "num_items": row.get("meta", {}).get("numItems", 0)} for row in rows],
        "next_start": start + limit if len(rows) == limit else None,
    }


def list_groups(start: Offset = 0, limit: Limit = 50) -> dict:
    """List Zotero group libraries accessible to the configured API key."""
    token = os.getenv("ZOTERO_API_KEY")
    if not token:
        raise Problem(503, "Configure the Zotero library ID, library type and API key.")
    kind = os.getenv("ZOTERO_LIBRARY_TYPE", "users")
    user_id = os.getenv("ZOTERO_LIBRARY_ID", "") if kind == "users" else ""
    if not re.fullmatch(r"[0-9]+", user_id):
        try:
            key_info = httpx.request(
                "GET",
                "https://api.zotero.org/keys/current",
                headers={"Zotero-API-Key": token, "Zotero-API-Version": "3"},
                timeout=15,
            )
        except httpx.RequestError:
            raise Problem(502, "Could not reach Zotero to look up user groups.") from None
        if key_info.is_error:
            raise Problem(key_info.status_code, f"Zotero returned HTTP {key_info.status_code}.")
        user_id = str(key_info.json().get("userID", ""))
    try:
        response = httpx.request(
            "GET",
            f"https://api.zotero.org/users/{user_id}/groups",
            params={"start": start, "limit": limit},
            headers={"Zotero-API-Key": token, "Zotero-API-Version": "3"},
            timeout=25,
        )
    except httpx.RequestError:
        raise Problem(502, "Could not reach Zotero to list groups.") from None
    if response.is_error:
        raise Problem(response.status_code, f"Zotero returned HTTP {response.status_code}.")
    rows = response.json()
    return {
        "groups": [
            {
                "id": str(row["id"]),
                "name": row.get("data", {}).get("name", ""),
                "type": row.get("data", {}).get("type", ""),
                "num_items": row.get("meta", {}).get("numItems", 0),
            }
            for row in rows
        ],
        "next_start": start + limit if len(rows) == limit else None,
    }


def add_paper(paper: NewPaper, group_id: GroupId | None = None) -> dict:
    """Create a new paper in Zotero from metadata fields, a DOI, or an arXiv ID/URL (optionally uploading its PDF)."""
    resolved = {}
    arxiv_input = paper.arxiv
    doi_input = paper.DOI
    if not arxiv_input and not doi_input and paper.url and not paper.title:
        if "arxiv.org/" in paper.url.lower():
            arxiv_input = paper.url
        elif "doi.org/" in paper.url.lower():
            doi_input = paper.url

    if arxiv_input:
        try:
            resolved = fetch_arxiv(arxiv_input)
        except Problem:
            if not paper.title:
                raise
    elif doi_input:
        try:
            resolved = fetch_doi(doi_input)
        except Problem:
            if not paper.title:
                raise

    title = (paper.title or resolved.get("title") or "").strip()
    if not title:
        raise Problem(400, "Supply at least a title, DOI, or arXiv identifier.")

    item_type = (paper.itemType or resolved.get("itemType") or "journalArticle").strip()
    item = copy.deepcopy(item_template(item_type))

    if "title" in item:
        item["title"] = title

    authors = paper.authors if paper.authors is not None else resolved.get("authors")
    if authors and "creators" in item:
        default_creator = "author"
        if item["creators"] and isinstance(item["creators"][0], dict):
            default_creator = item["creators"][0].get("creatorType", "author")
        item["creators"] = [c for c in (parse_creator(a, default_creator) for a in authors) if c]

    for field in ("abstractNote", "date", "url"):
        val = getattr(paper, field)
        if val is None:
            val = resolved.get(field)
        if val and field in item:
            item[field] = val

    venue = paper.publicationTitle if paper.publicationTitle is not None else resolved.get("publicationTitle")
    if venue:
        for candidate in VENUE_FIELDS:
            if candidate in item:
                item[candidate] = venue
                break

    extra_lines = []
    if paper.extra:
        extra_lines.append(paper.extra.strip())
    elif resolved.get("extra"):
        extra_lines.append(resolved["extra"].strip())

    doi = normalize_doi(paper.DOI) if paper.DOI else resolved.get("DOI")
    if doi:
        if "DOI" in item:
            item["DOI"] = doi
        elif "extra" in item:
            extra_lines.append(f"DOI: {doi}")

    archive_id = resolved.get("archiveID")
    if archive_id:
        if "archiveID" in item:
            item["archiveID"] = archive_id
        elif "extra" in item:
            extra_lines.append(archive_id)

    if extra_lines and "extra" in item:
        item["extra"] = "\n".join(extra_lines)

    if paper.tags and "tags" in item:
        item["tags"] = [{"tag": t.strip()} for t in paper.tags if t.strip()]

    if paper.collections and "collections" in item:
        item["collections"] = list(paper.collections)

    response = request("POST", "items", group_id=group_id, json=[item])
    body = response.json()
    failed = body.get("failed") or {}
    if "0" in failed:
        err = failed["0"]
        raise Problem(int(err.get("code", 400)), err.get("message", "Zotero rejected the new item."))
    created = (body.get("successful") or {}).get("0")
    if not created:
        raise Problem(502, "Unexpected response from Zotero when creating item.")

    result = record(created)
    pdf_source = paper.pdf_url or (resolved.get("pdf_url") if paper.attach_pdf else None)
    if paper.attach_pdf and pdf_source:
        try:
            result["attachment"] = attach_file(
                created["key"],
                AttachmentInput(url=pdf_source, title=f"{title}.pdf", upload=True, contentType="application/pdf"),
                group_id=group_id,
            )
        except Problem as err:
            result["attachment_error"] = str(err)
    return result
