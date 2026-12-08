import os
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from desktop import make_server
from mcp.server.transport_security import TransportSecuritySettings

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from library import (
    Problem,
    add_note,
    add_paper,
    attach_file,
    create_collection,
    delete_collection,
    delete_paper,
    edit_note,
    edit_paper,
    export_citation,
    get_annotations,
    get_fulltext,
    get_introduction,
    get_notes,
    get_paper,
    list_attachments,
    list_collections,
    list_groups,
    list_tags,
    search_papers,
    sync_changes,
    update_collection,
)


def valid_token(value):
    secret = os.getenv("ACTION_TOKEN", "")
    return bool(secret) and secrets.compare_digest(value.encode(), secret.encode())


def authenticate(credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer())):
    if not valid_token(credentials.credentials):
        raise HTTPException(401, "Invalid action token")


def request_origin(request: Request, configured_origin: str, on_cloud_run: bool) -> str:
    if configured_origin:
        return configured_origin
    proto = request.headers.get("x-forwarded-proto", "").split(",")[0].strip().lower()
    if proto not in ("http", "https"):
        proto = ""
    scheme = proto or ("https" if on_cloud_run else request.url.scheme)
    host = request.headers.get("host") or request.url.netloc
    return f"{scheme}://{host}" if host else ""


class MCPAuthMiddleware:
    """Authenticate /mcp via Bearer header or secret URL path (/mcp/<ACTION_TOKEN>)."""

    def __init__(self, asgi_app):
        self.app = asgi_app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        root = scope.get("root_path", "").rstrip("/")
        path = scope.get("path", "")
        rel = path[len(root):] if root and path.startswith(root) else path
        stripped = rel.strip("/")
        authorized = False

        if stripped and "/" not in stripped and valid_token(stripped):
            authorized = True
            target = f"{root}/" if root else "/"
            scope = dict(scope, path=target, raw_path=target.encode("ascii"))
        else:
            auth = ""
            for key, value in scope.get("headers") or ():
                if key.lower() == b"authorization":
                    auth = value.decode("latin1")
                    break
            scheme, _, token = auth.partition(" ")
            if scheme.lower() == "bearer" and valid_token(token):
                authorized = True

        if not authorized:
            response = JSONResponse(
                {"detail": "Bearer token required"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)


def make_app() -> FastAPI:
    origin = (os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL") or "").strip().rstrip("/")
    on_cloud_run = bool(os.getenv("K_SERVICE"))
    if origin:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["localhost:*", "127.0.0.1:*", urlsplit(origin).netloc],
            allowed_origins=[origin],
        )
    elif on_cloud_run:
        # Cloud Run's Google Front End enforces valid service/custom-domain Host routing,
        # and authorize_mcp requires the ACTION_TOKEN bearer secret on every request.
        security = TransportSecuritySettings(enable_dns_rebinding_protection=False)
    else:
        security = TransportSecuritySettings(
            enable_dns_rebinding_protection=True,
            allowed_hosts=["localhost:*", "127.0.0.1:*"],
            allowed_origins=[],
        )

    remote = make_server(stateless_http=True, json_response=True, streamable_http_path="/",
                         transport_security=security)
    mcp_app = MCPAuthMiddleware(remote.streamable_http_app())

    @asynccontextmanager
    async def lifespan(app):
        async with remote.session_manager.run():
            yield

    app = FastAPI(lifespan=lifespan, title="Personal Zotero Library", version="1.0.0",
                  servers=[{"url": origin}] if origin else [],
                  dependencies=[Depends(authenticate)])

    app.router.routes = [r for r in app.router.routes if getattr(r, "path", None) != "/openapi.json"]

    async def openapi_schema(request: Request):
        schema = dict(app.openapi())
        if not schema.get("servers"):
            url = request_origin(request, origin, on_cloud_run)
            if url:
                schema["servers"] = [{"url": url}]
        return JSONResponse(schema)

    async def health(request: Request):
        return JSONResponse({"status": "ok"})

    app.add_route("/openapi.json", openapi_schema, include_in_schema=False)
    app.add_route("/health", health, include_in_schema=False)

    @app.exception_handler(Problem)
    async def library_error(request: Request, error: Problem):
        return JSONResponse({"detail": str(error)}, status_code=error.status)

    for method, path, handler in [
        ("GET", "/papers", search_papers),
        ("POST", "/papers", add_paper),
        ("GET", "/papers/{key}", get_paper),
        ("PATCH", "/papers/{key}", edit_paper),
        ("DELETE", "/papers/{key}", delete_paper),
        ("GET", "/citations", export_citation),
        ("GET", "/changes", sync_changes),
        ("GET", "/collections", list_collections),
        ("POST", "/collections", create_collection),
        ("PATCH", "/collections/{key}", update_collection),
        ("DELETE", "/collections/{key}", delete_collection),
        ("GET", "/tags", list_tags),
        ("GET", "/groups", list_groups),
        ("GET", "/papers/{key}/notes", get_notes),
        ("POST", "/papers/{key}/notes", add_note),
        ("PATCH", "/notes/{key}", edit_note),
        ("GET", "/papers/{key}/annotations", get_annotations),
        ("GET", "/papers/{key}/fulltext", get_fulltext),
        ("GET", "/papers/{key}/introduction", get_introduction),
        ("GET", "/papers/{key}/attachments", list_attachments),
        ("POST", "/papers/{key}/attachments", attach_file),
    ]:
        app.add_api_route(path, handler, methods=[method], operation_id=handler.__name__,
                          openapi_extra={"x-openai-isConsequential": method in ("POST", "PATCH", "DELETE")})

    app.mount("/mcp", mcp_app)
    return app


app = make_app()
