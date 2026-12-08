# Zotero for ChatGPT and desktop Codex

Use the same synced Zotero user or group library from two clients. Codex runs a local MCP server. A private custom GPT calls an HTTPS Action (or remote MCP client calls `/mcp/`) on a server you control. Both clients read and write through Zotero Web API v3.

## Set up the library

1. Enable sync in Zotero desktop and let the first sync finish. For introductions, enable full-text content syncing and index your PDF attachments. Image-only PDFs need searchable text.
2. Get your numeric user ID and create a key at [Zotero API keys](https://www.zotero.org/settings/keys). Grant read access to your intended library and grant write access if you want edits. For a group, use its numeric group ID and give the key access to that group.
3. Extract the project and install Python 3.11 or newer. In the project directory run the following on macOS or Linux.

   ```sh
   python3 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   .venv/bin/python -m unittest -v
   ```

   On Windows, create the environment with `py -m venv .venv` and use `.venv\Scripts\python.exe` for the remaining commands.

## macOS quick setup

With Python 3.11+ and Codex installed, run `bash scripts/setup-macos.sh YOUR_NUMERIC_USER_ID` from this checkout in Terminal. Enter the Zotero key at the Keychain prompt. The script installs the bridge dependencies and registers the server with Codex. Keep the checkout in place and restart Codex. If several Python versions are installed, set `PYTHON_BIN` to the desired interpreter.

## Host on Google Cloud Run (Free Tier)

Google Cloud Run scales to zero when idle and wakes in ~1–2 seconds, avoiding Render's long cold-start timeouts. Cloud Run's Always Free tier includes 2,000,000 requests, 180,000 vCPU-seconds, and 360,000 GiB-seconds per month in Tier 1 US regions (`us-central1`, `us-east1`, `us-west1`).

> **Note:** Google Cloud requires a billing account attached to your project even when usage stays within the Always Free tier ($0/month). Setting a $1 monthly budget alert in Google Cloud Billing is recommended.

### Option 1: One-command deploy with `gcloud` (recommended)

1. Install the [Google Cloud CLI](https://cloud.google.com/sdk/docs/install) (on macOS: `brew install --cask gcloud-cli`), then sign in and select your project:

   ```sh
   gcloud auth login
   gcloud config set project YOUR_PROJECT_ID
   ```

2. Run the deploy script from this project directory:

   ```sh
   bash scripts/deploy-cloudrun.sh
   ```

   On the first run, the script enables the required APIs, prompts for your numeric Zotero library ID and API key, generates a random `ACTION_TOKEN`, deploys the container to `us-central1` with free-tier settings (`--min-instances 0`, `--max-instances 1`, `512Mi`, `1 vCPU`, request-based billing), and configures an Artifact Registry cleanup policy (keeping the latest 2 images so storage stays under the 0.5 GB free tier).

   On later runs, `bash scripts/deploy-cloudrun.sh` rebuilds and redeploys your code while keeping your existing environment variables and `ACTION_TOKEN`.

### Option 2: Deploy from GitHub in Google Cloud Console (no CLI)

1. Push this repository to GitHub.
2. Open **Cloud Run** in the Google Cloud Console and click **Deploy container** -> **Service** -> **Continuously deploy from a repository** (select your GitHub repo and leave the build type as **Dockerfile**).
3. Choose a Tier 1 US region such as **`us-central1`**.
4. Under **Authentication**, select **Allow public access** (`--allow-unauthenticated`). Every API and `/mcp/` endpoint is protected by your `ACTION_TOKEN` Bearer secret.
5. Under **Billing / Scaling / Resources**, keep **Request-based billing** (CPU only allocated during request processing), set **Min instances** to `0`, **Max instances** to `1`, **Memory** to `512 MiB`, and **CPU** to `1`.
6. Under **Container(s) -> Variables & Secrets**, add:
   - `ZOTERO_LIBRARY_TYPE`: `users` (or `groups`)
   - `ZOTERO_LIBRARY_ID`: your numeric Zotero user or group ID
   - `ZOTERO_API_KEY`: your Zotero API key
   - `ACTION_TOKEN`: a random secret (generate with `python3 -c "import secrets; print(secrets.token_urlsafe(32))"`)
7. Click **Create**. You do not need to set `PUBLIC_URL` for the default `*.run.app` URL — `/openapi.json` and `/mcp/` automatically work with Cloud Run's HTTPS hostname.
8. *(Optional, to stay under Artifact Registry's 0.5 GB free storage)* In **Artifact Registry -> `cloud-run-source-deploy` -> Cleanup policies**, add a policy to keep only the 2 most recent image versions.

### Connect ChatGPT or a remote MCP client

Once Cloud Run prints your service URL (for example `https://zotero-bridge-xxxx.us-central1.run.app`):

- **Health check:** `GET https://YOUR_CLOUD_RUN_URL/health` returns `{"status":"ok"}`.
- **ChatGPT Custom GPT Action:** Import `https://YOUR_CLOUD_RUN_URL/openapi.json` into a private custom GPT Action, choose **API Key** with **Bearer**, enter your `ACTION_TOKEN`, and save with visibility set to **Only me**.
- **Remote MCP client (Bearer auth):** Point it at `https://YOUR_CLOUD_RUN_URL/mcp/` with header `Authorization: Bearer <ACTION_TOKEN>`.
- **Remote MCP client ("No authentication" mode, e.g. ChatGPT Connectors):** Use the secret-path URL `https://YOUR_CLOUD_RUN_URL/mcp/<ACTION_TOKEN>` and select **No authentication**. Keep this URL private.

## Connect desktop Codex

Add this entry to your Codex user configuration in `~/.codex/config.toml`. Replace the paths and credentials on your own machine. Store this file privately. On Windows, TOML single-quoted strings can hold absolute paths with backslashes.

```toml
[mcp_servers.zotero]
command = "/absolute/path/zotero-bridge/.venv/bin/python"
args = ["/absolute/path/zotero-bridge/desktop.py"]

[mcp_servers.zotero.env]
ZOTERO_LIBRARY_TYPE = "users"
ZOTERO_LIBRARY_ID = "YOUR_NUMERIC_ID"
ZOTERO_API_KEY = "YOUR_ZOTERO_KEY"
```

Use `groups` for a group library. Restart Codex and open a chat. Try “Find the papers by Smith in Zotero, then show the introduction of the 2023 paper with its attachment key.”

## Connect a private custom GPT in ChatGPT

This path requires access to the GPT editor and custom Actions, and an HTTPS host reachable from ChatGPT.

1. Install the project and requirements on your host. Set `ZOTERO_LIBRARY_TYPE`, `ZOTERO_LIBRARY_ID`, and `ZOTERO_API_KEY` in the service environment. Set `PUBLIC_URL` to the public HTTPS origin, for example `https://zotero.example.org`. Set `ACTION_TOKEN` to a separate random secret. Generate one with `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
2. In the project directory run `.venv/bin/python -m uvicorn action:app --host 127.0.0.1 --port 8765`. Configure the host's HTTPS reverse proxy to forward to that loopback port. On a managed host, bind to its required interface and port behind its HTTPS ingress.
3. In the GPT editor, create an Action and import the schema from `https://YOUR_HOST/openapi.json`. Select API Key authentication with Bearer auth and enter the value of `ACTION_TOKEN`. Save the GPT with visibility limited to yourself. Anyone allowed to use this GPT can act on the configured Zotero library with the server's permissions.
4. Try “Find my paper titled X and show its current title and date.” Then try “Change that paper's date to 2024.” Verify the result with a fresh read and let Zotero desktop sync.

## Tool behavior

| Tool | Behavior |
| --- | --- |
| search_papers | Searches top-level bibliographic records by query, collection key, tag, or group ID. Follow `next_start` for more results. |
| get_paper | Returns bibliographic metadata, tags, collections, Zotero key, and current item version. |
| add_paper | Creates a new paper from direct fields, a DOI, or an arXiv ID/URL (auto-fetches metadata when title is omitted), with optional tags, collections, and PDF upload (`attach_pdf`). |
| edit_paper | Updates bibliographic fields (title, authors, venue, abstract, DOI, date, url, extra), tags (`tags`/`add_tags`/`remove_tags`), or collection memberships (`collections`/`add_collections`/`remove_collections`) at the specified item version. |
| delete_paper | Moves a paper to Zotero Trash (default) or permanently deletes it (`permanent=true`) at the specified version. |
| export_citation | Exports BibTeX, BibLaTeX, RIS, CSL-JSON, or formatted bibliography entries (`style`, e.g. `ieee`, `apa`) for comma-separated item keys. |
| list_collections | Lists collections (folders) and their keys and versions, or nested subcollections under `parent_key`. |
| create_collection | Creates a new collection or nested subcollection (`parent_key`). |
| update_collection | Renames a collection or moves it under a different parent (`parent_key=""` moves to top level). |
| delete_collection | Deletes a collection folder at the specified version (papers remain in the library). |
| list_tags | Lists library tags with item counts, optionally filtered by query. |
| list_groups | Lists accessible Zotero group libraries so you can pass `group_id` to any other tool. |
| get_notes | Reads all child notes attached to a paper (returns both HTML and plain text). |
| add_note | Creates a child note attached to a paper from plain text or HTML, with optional tags. |
| edit_note | Updates an existing note's content or tags at the specified note version. |
| get_annotations | Reads synced PDF highlights, comments, page labels, and colors from a paper's PDF attachments. |
| get_fulltext | Reads (paged by `offset`/`limit`) or searches (`query`) the full synced PDF text of a paper. |
| get_introduction | Checks PDF children for synced full text and returns text following a standalone English Introduction heading. |
| list_attachments | Lists child file and URL attachments on a paper. |
| attach_file | Downloads a public PDF/file URL and uploads it to Zotero storage (`upload=true`), or attaches a linked URL (`upload=false`). |
| sync_changes | Reads new and changed item metadata, trash state and permanently deleted item keys. Zotero desktop's normal sync exchanges edits with the online library. |

To build a local metadata mirror, start with an empty mirror and `since=0`. Stage each page, passing the original since, returned snapshot and next_start on subsequent calls. When next_start is null, apply the staged records by key, remove deleted_keys and save checkpoint together. On a version conflict, discard staged pages and restart from the previous completed checkpoint. Request subsequent changes using that checkpoint as since. Responses contain selected metadata. PDF file transfer and a forced sync of the desktop application are outside this implementation.

Introduction extraction uses headings in Zotero's indexed reading order. Unusual layouts can produce an incomplete section. If end_heading_detected is false, the excerpt may extend beyond the introduction. Results are capped at 12,000 characters. Missing indexed text or a missing heading produces an explicit error.

The included tests exercise MCP startup and discovery, Action authentication, version-checked edits, sync checkpoints and extraction using sample Zotero responses.
