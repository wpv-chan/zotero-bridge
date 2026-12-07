import os
import secrets

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from library import Problem, edit_paper, get_introduction, get_paper, search_papers, sync_changes


def authenticate(credentials: HTTPAuthorizationCredentials = Depends(HTTPBearer())):
    secret = os.getenv("ACTION_TOKEN", "")
    if not secret or not secrets.compare_digest(credentials.credentials.encode(), secret.encode()):
        raise HTTPException(401, "Invalid action token")


origin = os.getenv("PUBLIC_URL") or os.getenv("RENDER_EXTERNAL_URL")
app = FastAPI(title="Personal Zotero Library", version="1.0.0",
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
