#!/usr/bin/env bash
# Writes a Claude App installation token for this repository to the file in $1.
# Exits non-zero when the exchange fails, so callers can fall back or stop.
set -euo pipefail

out="$1"
oidc="$(curl -sS -H "Authorization: Bearer $ACTIONS_ID_TOKEN_REQUEST_TOKEN" \
  "$ACTIONS_ID_TOKEN_REQUEST_URL&audience=claude-code-github-action" | jq -r '.value // empty')"
if [ -z "$oidc" ]; then echo "could not get an OIDC token for the app exchange" >&2; exit 1; fi
echo "::add-mask::$oidc"
resp="$(curl -sS -X POST -H "Authorization: Bearer $oidc" https://api.anthropic.com/api/github/github-app-token-exchange)"
token="$(jq -r '.token // .app_token // empty' <<<"$resp")"
if [ -z "$token" ]; then
  echo "app token exchange failed: $(jq -c '.error.message // .message // "unknown"' <<<"$resp" 2>/dev/null || echo unknown)" >&2
  exit 1
fi
echo "::add-mask::$token"
(umask 077; printf '%s' "$token" > "$out")
