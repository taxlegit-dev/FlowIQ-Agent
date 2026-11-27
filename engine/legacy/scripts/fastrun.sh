#!/bin/bash
# fastrun.sh - runs one processing step on a fast local copy and copies the results back.
# The Documents folder is shared with Windows and is slow, and one shell call may only run ~45 seconds.
# Usage (same arguments as daily_run.py):
#   bash scripts/fastrun.sh --step evidence --company <id>      (also: rules, actions)
#   bash scripts/fastrun.sh --pull                               (copy every company in; run this first, then:)
#   bash scripts/fastrun.sh --step dashboard --company <any id>  (rebuilds the bundle for all companies)
#   bash scripts/fastrun.sh --step reports --company <id> [--reports mis_daily,actionable_weekly]   (Download reports files)
set -e
SRC="$(cd "$(dirname "$0")/.." && pwd)"; F="$HOME/fa_fast"; mkdir -p "$F/companies" "$F/logs"
STEP=""; CID=""; a=("$@")
for ((i=0; i<${#a[@]}; i++)); do [ "${a[$i]}" = "--step" ] && STEP="${a[$((i+1))]}"; [ "${a[$((i+1))]}" ] && [ "${a[$i]}" = "--company" ] && CID="${a[$((i+1))]}"; done
EX=(--exclude staging --exclude raw --exclude history --exclude '*.lock' --exclude '_archive' --exclude 'archive')
if [ "$1" = "--pull" ]; then
  rsync -a --delete "$SRC/scripts" "$SRC/config" "$SRC/dashboard" "$F/"; rsync -a "$SRC"/logs/*.json "$F/logs/" 2>/dev/null || true
  rsync -a "${EX[@]}" "$SRC/companies/" "$F/companies/"; date +%s > "$F/.pulled"; echo "fastrun: pulled"; exit 0; fi
rsync -a --delete "$SRC/scripts" "$SRC/config" "$SRC/dashboard" "$F/"
rsync -a "$SRC"/logs/*.json "$F/logs/" 2>/dev/null || true
FRESH=0; [ -f "$F/.pulled" ] && [ $(( $(date +%s) - $(cat "$F/.pulled") )) -lt 900 ] && FRESH=1
if [ "$STEP" = "dashboard" ] || [ -z "$CID" ]; then [ "$FRESH" = 1 ] || rsync -a "${EX[@]}" "$SRC/companies/" "$F/companies/"
else rsync -a "${EX[@]}" "$SRC/companies/$CID/" "$F/companies/$CID/"; fi
# Documents folder that holds the install (<Documents>/FlowIQ/Automation): walk up from the project folder
DOCS="$SRC"; while [ "$DOCS" != "/" ] && [ "$(basename "$DOCS" | tr 'A-Z' 'a-z')" != "documents" ]; do DOCS="$(dirname "$DOCS")"; done
[ "$DOCS" = "/" ] && DOCS="$(dirname "$SRC")"
cd "$F" && FA_DOCS_ROOT="$DOCS" python3 scripts/daily_run.py "$@"
if [ "$STEP" = "dashboard" ]; then rsync -a "$F/dashboard/data.json" "$SRC/dashboard/"; [ -d "$F/dashboard/reports" ] && rsync -a "$F/dashboard/reports" "$SRC/dashboard/"
elif [ -n "$CID" ]; then rsync -a --update "${EX[@]}" --exclude 'evidence/_inbox' "$F/companies/$CID/" "$SRC/companies/$CID/"; fi
rsync -a --update "$F/logs/run_summary.json" "$SRC/logs/" 2>/dev/null || true
rsync -a --update "$F/logs/evidence_changes.jsonl" "$SRC/logs/" 2>/dev/null || true
echo "fastrun: done ($STEP ${CID})"
