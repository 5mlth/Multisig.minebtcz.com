#!/bin/bash
# Sourced from host entrypoints. Read only the path; never source .env as shell.
btcz_bin_path(){
  local file="$1" value="${BTCZ_BIN_HOST_DIR:-}"
  if [[ -z "$value" && -r "$file" ]]; then
    value="$(grep -E '^BTCZ_BIN_HOST_DIR=' "$file" | tail -1 | cut -d= -f2- || true)"
    value="${value%$'\r'}"
    value="${value%\"}"; value="${value#\"}"
    value="${value%\'}"; value="${value#\'}"
  fi
  if [[ -z "$value" && -r "$(dirname "$file")/.managed-bin-path" ]]; then
    IFS= read -r value < "$(dirname "$file")/.managed-bin-path" || true
  fi
  value="${value:-/root/btcz-bin}"
  [[ "$value" =~ ^/[A-Za-z0-9_./-]+$ && "$value" != / && "$value" != /root && "$value" != /usr && "$value" != /bin ]] || { echo "Invalid BTCZ_BIN_HOST_DIR" >&2; return 1; }
  printf '%s\n' "$value"
}
