#!/usr/bin/env bash
# Validate the plugin and marketplace manifests, as CI does.
#
# Runs `claude plugin validate . --strict` with one exception. Claude Code
# 2.1.337 and later warn that claude.ai refuses a plugin with files in its
# bin/ folder. Synapse keeps its CLI in bin/ so that `synapse` is on the Bash
# PATH. Moving it is planned as a change of its own; until then that one
# warning is allowed. Any other warning, and any error, still fails.
#
# Remove this exception (and go back to a plain --strict run) when bin/ moves.
set -u

ALLOWED='bin: claude.ai refuses a plugin with files in its bin/ folder'

cd "$(dirname "$0")/.." || exit 1

out=$(claude plugin validate . --strict 2>&1)
rc=$?
printf '%s\n' "$out"
[ "$rc" -eq 0 ] && exit 0

echo
# --strict failed. Errors fail a plain run too; warnings do not.
if ! claude plugin validate . >/dev/null 2>&1; then
  echo "validate-plugin: validation also fails without --strict: errors, not only warnings." >&2
  exit 1
fi

# The warnings are the indented lines after each "Found N warning(s):" line,
# up to the next line that starts in column one.
declared=$(printf '%s\n' "$out" | awk '
  /Found [0-9]+ warnings?:/ { for (i = 1; i < NF; i++) if ($i == "Found") n += $(i + 1) }
  END { print n + 0 }')
warnings=$(printf '%s\n' "$out" | awk '
  /Found [0-9]+ warnings?:/ { w = 1; next }
  w && /^[^ \t]/ { w = 0 }
  w && /[^ \t]/ { print }')
found=$(printf '%s\n' "$warnings" | grep -c '[^[:space:]]')

if [ "$declared" -eq 0 ] || [ "$declared" -ne "$found" ]; then
  echo "validate-plugin: --strict failed and its warnings could not be read ($declared declared, $found found)." >&2
  exit 1
fi

other=$(printf '%s\n' "$warnings" | grep -vF "$ALLOWED")
if [ -n "$other" ]; then
  echo "validate-plugin: warnings other than the allowed bin/ one:" >&2
  printf '%s\n' "$other" >&2
  exit 1
fi

echo "validate-plugin: passed. The only warning is the allowed bin/ one (see the top of tools/validate-plugin.sh)."
exit 0
