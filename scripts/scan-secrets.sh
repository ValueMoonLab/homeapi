#!/usr/bin/env bash
set -u
cd "${1:-.}" || exit 2
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || { echo "scan-secrets: not a git repository" >&2; exit 2; }
patterns=(
  'ghp_'
  'sk-[a-zA-Z0-9]{20}'
  'BEGIN.*PRIVATE KEY'
  '10\.0\.0\.'
  '192\.168\.'
  '100\.(69|108|112)\.'
  'F:\\'
  'C:\\Users\\Ushop'
  'lao3lao4'
  'haiwaihai'
  'eimoon'
  'Ushop'
)
hits=0
while IFS= read -r -d '' file; do
  [ "$file" = "scripts/scan-secrets.sh" ] && continue
  [ -f "$file" ] || continue
  for pattern in "${patterns[@]}"; do
    if grep -nHE -e "$pattern" -- "$file"; then
      hits=1
    fi
  done
done < <(git ls-files -z)
if [ "$hits" -ne 0 ]; then
  echo "scan-secrets: FAILED" >&2
  exit 1
fi
echo "scan-secrets: clean"
exit 0
