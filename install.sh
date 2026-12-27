#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
case "${1:-}" in
  ""|--install-clean) exec ./restart.sh --install-clean ;;
  --preserve-sessions) exec ./restart.sh --preserve-sessions ;;
  *) echo "Usage: $0 [--install-clean|--preserve-sessions]" >&2; exit 64 ;;
esac
