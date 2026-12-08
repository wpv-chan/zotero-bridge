#!/usr/bin/env bash
set -euo pipefail

# Deploy zotero-bridge to Google Cloud Run (Free Tier defaults).
#
# Usage:
#   bash scripts/deploy-cloudrun.sh
#
# Optional environment variables:
#   PROJECT_ID           Google Cloud project ID (defaults to active gcloud project)
#   REGION               Cloud Run region (default: us-central1, Tier 1 free tier)
#   SERVICE_NAME         Cloud Run service name (default: zotero-bridge)
#   MAX_INSTANCES        Max container instances cap (default: 1)
#   ZOTERO_LIBRARY_TYPE  users or groups (default: users)
#   ZOTERO_LIBRARY_ID    Numeric Zotero user or group ID
#   ZOTERO_API_KEY       Zotero Web API key
#   ACTION_TOKEN         Bearer token for ChatGPT Actions and /mcp (auto-generated on first deploy)
#   PUBLIC_URL           Optional custom domain origin (not needed for default *.run.app URLs)

cd "$(dirname "$0")/.."

env_file=""
existing_file=""
policy_file=""
cleanup() {
    [[ -n "$env_file" && -f "$env_file" ]] && rm -f "$env_file"
    [[ -n "$existing_file" && -f "$existing_file" ]] && rm -f "$existing_file"
    [[ -n "$policy_file" && -f "$policy_file" ]] && rm -f "$policy_file"
}
trap cleanup EXIT

if ! command -v python3 >/dev/null 2>&1; then
    echo "python3 is required to run this deploy script." >&2
    exit 1
fi

if ! command -v gcloud >/dev/null 2>&1; then
    if [[ -x /opt/homebrew/bin/gcloud ]]; then
        export PATH="/opt/homebrew/bin:$PATH"
    else
        echo "Google Cloud CLI (gcloud) is not installed." >&2
        echo "Install it first: https://cloud.google.com/sdk/docs/install" >&2
        echo "On macOS with Homebrew: brew install --cask gcloud-cli" >&2
        exit 1
    fi
fi

if [[ -z "${CLOUDSDK_PYTHON:-}" ]]; then
    if ! python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
        for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3; do
            if [[ -x "$candidate" ]] && "$candidate" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; then
                export CLOUDSDK_PYTHON="$candidate"
                break
            fi
        done
    fi
fi

active_account=$(gcloud auth list --filter=status:ACTIVE --format='value(account)' 2>/dev/null | head -n 1 || true)
if [[ -z "$active_account" ]]; then
    echo "Not logged in to Google Cloud. Run 'gcloud auth login' first, then retry." >&2
    exit 1
fi

PROJECT_ID=${PROJECT_ID:-$(gcloud config get-value project 2>/dev/null || true)}
if [[ -z "$PROJECT_ID" || "$PROJECT_ID" == "(unset)" ]]; then
    echo "No Google Cloud project selected." >&2
    echo "Run 'gcloud config set project YOUR_PROJECT_ID' or pass PROJECT_ID=YOUR_PROJECT_ID." >&2
    exit 1
fi

SERVICE_NAME=${SERVICE_NAME:-zotero-bridge}
REGION=${REGION:-us-central1}
MAX_INSTANCES=${MAX_INSTANCES:-1}

if ! [[ "$SERVICE_NAME" =~ ^[a-z]([a-z0-9-]*[a-z0-9])?$ ]]; then
    echo "SERVICE_NAME must contain only lowercase letters, numbers, and hyphens: $SERVICE_NAME" >&2
    exit 2
fi

if ! [[ "$MAX_INSTANCES" =~ ^[1-9][0-9]*$ ]]; then
    echo "MAX_INSTANCES must be a positive integer: $MAX_INSTANCES" >&2
    exit 2
fi

case "$REGION" in
    us-central1|us-east1|us-west1) ;;
    *)
        echo "Warning: '$REGION' is outside the standard Tier 1 Always Free US regions (us-central1, us-east1, us-west1)." >&2
        ;;
esac

echo "Enabling required Google Cloud APIs on project '$PROJECT_ID'..."
gcloud services enable \
    run.googleapis.com \
    cloudbuild.googleapis.com \
    artifactregistry.googleapis.com \
    --project "$PROJECT_ID" \
    --quiet >/dev/null

service_exists=false
if gcloud run services describe "$SERVICE_NAME" --project "$PROJECT_ID" --region "$REGION" >/dev/null 2>&1; then
    service_exists=true
fi

generate_token() {
    python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
}

deploy_args=(
    "$SERVICE_NAME"
    --project "$PROJECT_ID"
    --region "$REGION"
    --source .
    --allow-unauthenticated
    --min-instances 0
    --max-instances "$MAX_INSTANCES"
    --cpu 1
    --memory 512Mi
    --cpu-throttling
    --concurrency 20
    --timeout 60
    --quiet
)

generated_token=false
has_overrides=false
for var_name in ZOTERO_LIBRARY_TYPE ZOTERO_LIBRARY_ID ZOTERO_API_KEY ACTION_TOKEN PUBLIC_URL; do
    if [[ -n "${!var_name:-}" ]]; then
        has_overrides=true
        break
    fi
done

if [[ "$service_exists" == false ]]; then
    ZOTERO_LIBRARY_TYPE=${ZOTERO_LIBRARY_TYPE:-users}
    if [[ "$ZOTERO_LIBRARY_TYPE" != "users" && "$ZOTERO_LIBRARY_TYPE" != "groups" ]]; then
        echo "ZOTERO_LIBRARY_TYPE must be 'users' or 'groups'." >&2
        exit 2
    fi

    if [[ -z "${ZOTERO_LIBRARY_ID:-}" ]]; then
        read -r -p "Enter your numeric Zotero library ID (user or group ID): " ZOTERO_LIBRARY_ID
    fi
    if ! [[ "$ZOTERO_LIBRARY_ID" =~ ^[0-9]+$ ]]; then
        echo "ZOTERO_LIBRARY_ID must be numeric." >&2
        exit 2
    fi

    if [[ -z "${ZOTERO_API_KEY:-}" ]]; then
        read -r -s -p "Enter your Zotero API key (input hidden): " ZOTERO_API_KEY
        echo ""
    fi
    if [[ -z "$ZOTERO_API_KEY" ]]; then
        echo "ZOTERO_API_KEY cannot be empty." >&2
        exit 2
    fi

    if [[ -z "${ACTION_TOKEN:-}" ]]; then
        ACTION_TOKEN=$(generate_token)
        generated_token=true
    fi

    env_file=$(mktemp)
    chmod 600 "$env_file"
    ZOTERO_LIBRARY_TYPE="$ZOTERO_LIBRARY_TYPE" \
    ZOTERO_LIBRARY_ID="$ZOTERO_LIBRARY_ID" \
    ZOTERO_API_KEY="$ZOTERO_API_KEY" \
    ACTION_TOKEN="$ACTION_TOKEN" \
    PUBLIC_URL="${PUBLIC_URL:-}" \
    python3 - "$env_file" <<'PY'
import json
import os
import sys

payload = {
    "ZOTERO_LIBRARY_TYPE": os.environ["ZOTERO_LIBRARY_TYPE"],
    "ZOTERO_LIBRARY_ID": os.environ["ZOTERO_LIBRARY_ID"],
    "ZOTERO_API_KEY": os.environ["ZOTERO_API_KEY"],
    "ACTION_TOKEN": os.environ["ACTION_TOKEN"],
}
if os.environ.get("PUBLIC_URL"):
    payload["PUBLIC_URL"] = os.environ["PUBLIC_URL"]

with open(sys.argv[1], "w", encoding="utf-8") as fh:
    for key, value in payload.items():
        fh.write(f"{key}: {json.dumps(str(value))}\n")
PY
    deploy_args+=(--env-vars-file "$env_file")
elif [[ "$has_overrides" == true ]]; then
    if [[ -n "${ZOTERO_LIBRARY_TYPE:-}" && "$ZOTERO_LIBRARY_TYPE" != "users" && "$ZOTERO_LIBRARY_TYPE" != "groups" ]]; then
        echo "ZOTERO_LIBRARY_TYPE must be 'users' or 'groups'." >&2
        exit 2
    fi
    if [[ -n "${ZOTERO_LIBRARY_ID:-}" ]] && ! [[ "$ZOTERO_LIBRARY_ID" =~ ^[0-9]+$ ]]; then
        echo "ZOTERO_LIBRARY_ID must be numeric." >&2
        exit 2
    fi

    existing_file=$(mktemp)
    chmod 600 "$existing_file"
    gcloud run services describe "$SERVICE_NAME" \
        --project "$PROJECT_ID" \
        --region "$REGION" \
        --format=json > "$existing_file"

    env_file=$(mktemp)
    chmod 600 "$env_file"
    ZOTERO_LIBRARY_TYPE="${ZOTERO_LIBRARY_TYPE:-}" \
    ZOTERO_LIBRARY_ID="${ZOTERO_LIBRARY_ID:-}" \
    ZOTERO_API_KEY="${ZOTERO_API_KEY:-}" \
    ACTION_TOKEN="${ACTION_TOKEN:-}" \
    PUBLIC_URL="${PUBLIC_URL:-}" \
    python3 - "$existing_file" "$env_file" <<'PY'
import json
import os
import sys

with open(sys.argv[1], encoding="utf-8") as fh:
    service = json.load(fh)

containers = service.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
env_list = containers[0].get("env", []) if containers else []
if any("valueFrom" in entry for entry in env_list):
    sys.stderr.write(
        "Existing service uses Secret Manager env vars; update env vars via Cloud Console or gcloud directly.\n"
    )
    sys.exit(1)

merged = {entry["name"]: entry.get("value", "") for entry in env_list if "name" in entry}
for key in ("ZOTERO_LIBRARY_TYPE", "ZOTERO_LIBRARY_ID", "ZOTERO_API_KEY", "ACTION_TOKEN", "PUBLIC_URL"):
    val = os.environ.get(key)
    if val:
        merged[key] = val

with open(sys.argv[2], "w", encoding="utf-8") as fh:
    for key, value in merged.items():
        fh.write(f"{key}: {json.dumps(str(value))}\n")
PY
    deploy_args+=(--env-vars-file "$env_file")
else
    echo "Updating existing Cloud Run service '$SERVICE_NAME' (keeping existing environment variables)..."
fi

echo "Deploying '$SERVICE_NAME' to Google Cloud Run ($REGION)..."
gcloud run deploy "${deploy_args[@]}"

existing_policies=$(gcloud artifacts repositories describe cloud-run-source-deploy \
    --project "$PROJECT_ID" \
    --location "$REGION" \
    --format='value(cleanupPolicies)' 2>/dev/null || true)

if [[ -z "$existing_policies" ]]; then
    policy_file=$(mktemp)
    cat > "$policy_file" <<EOF
[
  {
    "name": "keep-latest-${SERVICE_NAME}",
    "action": {
      "type": "Keep"
    },
    "mostRecentVersions": {
      "packageNamePrefixes": ["${SERVICE_NAME}"],
      "keepCount": 2
    }
  },
  {
    "name": "delete-old-${SERVICE_NAME}",
    "action": {
      "type": "Delete"
    },
    "condition": {
      "tagState": "any",
      "olderThan": "86400s",
      "packageNamePrefixes": ["${SERVICE_NAME}"]
    }
  }
]
EOF
    if gcloud artifacts repositories set-cleanup-policies cloud-run-source-deploy \
        --project "$PROJECT_ID" \
        --location "$REGION" \
        --policy "$policy_file" \
        --no-dry-run \
        --quiet >/dev/null 2>&1; then
        echo "Configured Artifact Registry cleanup policy (keeps latest 2 images to stay under the 0.5 GB free tier)."
    else
        echo "Note: Could not set Artifact Registry cleanup policy automatically." >&2
        echo "Consider pruning old images in Artifact Registry repo 'cloud-run-source-deploy' ($REGION) to stay under 0.5 GB free storage." >&2
    fi
fi

service_url=$(gcloud run services describe "$SERVICE_NAME" \
    --project "$PROJECT_ID" \
    --region "$REGION" \
    --format='value(status.url)')

if command -v curl >/dev/null 2>&1; then
    if curl -fsS --max-time 15 "${service_url}/health" >/dev/null 2>&1; then
        echo "Health check passed: ${service_url}/health"
    else
        echo "Warning: Health check did not respond yet at ${service_url}/health" >&2
    fi
fi

echo ""
echo "Deployment complete!"
echo "  Service URL:       ${service_url}"
echo "  OpenAPI schema:    ${service_url}/openapi.json"
echo "  Remote MCP URL:    ${service_url}/mcp/"
echo "  Health check:      ${service_url}/health"
if [[ "$generated_token" == true ]]; then
    echo ""
    echo "Generated ACTION_TOKEN (save this now for ChatGPT Action / MCP auth):"
    echo "  ${ACTION_TOKEN}"
    echo "No-auth MCP URL (keep private, for clients that only support OAuth or No auth):"
    echo "  ${service_url}/mcp/${ACTION_TOKEN}"
fi
