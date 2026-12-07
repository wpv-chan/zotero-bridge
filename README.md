# Zotero for ChatGPT and desktop Codex

Use the same synced Zotero user or group library from two clients. Codex runs a local MCP server. A private custom GPT calls an HTTPS Action on a server you control. Both clients read and write through Zotero Web API v3.

[![Deploy to Render](https://render.com/images/deploy-to-render-button.svg)](https://render.com/deploy?repo=https://github.com/wpv-chan/zotero-bridge)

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

## Host the ChatGPT Action on Render

[Deploy to Render](https://render.com/deploy?repo=https://github.com/wpv-chan/zotero-bridge). Enter your Zotero library ID and API key in Render's setup form. The template requests the free instance and generates a separate bearer token. Once the service is live, import its HTTPS URL followed by `/openapi.json` into a private custom GPT Action. Select API Key and Bearer, and use the generated `ACTION_TOKEN` from the service's Environment tab. Save the GPT with visibility set to Only me. Free services can take time to wake after inactivity.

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
| search_papers | Searches top-level bibliographic records. Follow next_start for more results. |
| get_paper | Returns bibliographic metadata, Zotero key and current item version. |
| edit_paper | Changes title, abstractNote, DOI or date. Supply the version you reviewed. A stale edit returns a conflict. Fetch the record again before retrying. |
| sync_changes | Reads new and changed item metadata, trash state and permanently deleted item keys. Zotero desktop's normal sync exchanges edits with the online library. |
| get_introduction | Checks PDF children for synced full text and returns text following a standalone English Introduction heading. Includes the attachment key, truncation flag and whether a following section heading was detected. |

To build a local metadata mirror, start with an empty mirror and `since=0`. Stage each page, passing the original since, returned snapshot and next_start on subsequent calls. When next_start is null, apply the staged records by key, remove deleted_keys and save checkpoint together. On a version conflict, discard staged pages and restart from the previous completed checkpoint. Request subsequent changes using that checkpoint as since. Responses contain selected metadata. PDF file transfer and a forced sync of the desktop application are outside this implementation.

Introduction extraction uses headings in Zotero's indexed reading order. Unusual layouts can produce an incomplete section. If end_heading_detected is false, the excerpt may extend beyond the introduction. Results are capped at 12,000 characters. Missing indexed text or a missing heading produces an explicit error.

The included tests exercise MCP startup and discovery, Action authentication, version-checked edits, sync checkpoints and extraction using sample Zotero responses.
