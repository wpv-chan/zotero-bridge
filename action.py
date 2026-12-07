import os
import secrets
from contextlib import asynccontextmanager
from urllib.parse import urlsplit

from desktop import make_server
from mcp.server.transport_security import TransportSecuritySettings

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from library import Problem, edit_paper, get_introduction, get_paper, search_papers, sync_changes


def valid_token(value):
    secret = os.getenv("ACTION_TOKEN", "")
    return bool(secret) and secrets.compare_digest(value.encode(), secret.encode())


def authenticate(credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer())):
    if not valid_token(credentials.credentials):
        raise HTTPException(401, "Invalid action token")


origin = os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL")
security = TransportSecuritySettings(
    allowed_hosts=["localhost:*", "127.0.0.1:*"] + ([urlsplit(origin).netloc] if origin else []),
    allowed_origins=[origin.rstrip("/")] if origin else [],
)
remote = make_server(stateless_http=True, json_response=True, streamable_http_path="/",
                     transport_security=security)
mcp_app = remote.streamable_http_app()


async def authorize_mcp(request, call_next):
    scheme, _, value = request.headers.get("Authorization", "").partition(" ")
    if scheme.lower() != "bearer" or not valid_token(value):
        return JSONResponse({"detail": "Bearer token required"}, status_code=401,
                            headers={"WWW-Authenticate": "Bearer"})
    return await call_next(request)


mcp_app.add_middleware(BaseHTTPMiddleware, dispatch=authorize_mcp)


@asynccontextmanager
async def lifespan(app):
    async with remote.session_manager.run():
        yield


app = FastAPI(lifespan=lifespan, title="Personal Zotero Library", version="1.0.0",
              servers=[{"url": origin.rstrip("/")}] if origin else [],
              dependencies=[Depends(authenticate)])


@app.exception_handler(Problem)
async def library_error(request: Request, error: Problem):
    return JSONResponse({"detail": str(error)}, status_code=error.status)


for method, path, handler in [
    ("GET", "/papers", search_papers), ("GET", "/papers/{key}", get_paper),
    ("PATCH", "/papers/{key}", edit_paper), ("GET", "/changes", sync_changes),
    ("GET", "/papers/{key}/introduction", get_introduction),
]:
    app.add_api_route(path, handler, methods=[method], operation_id=handler.__name__,
                      openapi_extra={"x-openai-isConsequential": method == "PATCH"})

app.mount("/mcp", mcp_app)
