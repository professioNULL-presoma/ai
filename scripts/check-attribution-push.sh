#!/usr/bin/env bash
# Usage: check-attribution-push.sh <before-sha> <sha>
# push 이벤트에서 AI 표시를 검사할 커밋 범위를 고른다.
# - 이전 커밋이 clone에 있으면 before..sha
# - 새 브랜치 첫 push나 force push라 이전 커밋이 없으면 origin/dev..sha (브랜치 고유 커밋)
# - dev가 없거나 범위가 비면(dev 자체 검사) 마지막 커밋 하나
set -euo pipefail
before="${1:-}"
sha="$2"
here="$(dirname "$0")"
if [ -n "$before" ] && git cat-file -e "$before^{commit}" 2>/dev/null; then
  exec "$here/check-attribution.sh" "$before..$sha"
elif git rev-parse -q --verify origin/dev >/dev/null && [ "$(git rev-list --count "origin/dev..$sha")" -gt 0 ]; then
  exec "$here/check-attribution.sh" "origin/dev..$sha"
else
  exec "$here/check-attribution.sh" -1 "$sha"
fi
