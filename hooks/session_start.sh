#!/usr/bin/env bash
# Print one of Synapse's always-on rule sets as SessionStart additionalContext.
#   core      instructions/core.md
#   platform  the profile for this OS (macOS or Windows Git Bash); none elsewhere
# The JSON is prebuilt by tools/build_context.py, so this needs only bash.
#
# The core call also puts the plugin's scripts/ folder first on the Bash tool's
# PATH by appending one line to $CLAUDE_ENV_FILE (Claude Code sources that file
# before each Bash command), so `synapse` works with no top-level bin/. The env
# file lives as long as the session, so a resumed session after a plugin update
# holds the old version's line too: prepending makes the last line written win.
# The line is skipped when it is already the file's last non-empty line, so
# repeated SessionStarts of one version add nothing. Bash builtins only (each
# process start costs about 350 ms on Windows); any failure is silent, so stdout
# stays exactly the JSON and the exit status stays 0.
add_path_line() {
    local ef="${CLAUDE_ENV_FILE:-}" d esc="" c i=0 line l last="" nonl=0
    [ -n "$ef" ] || return 0
    # Only a new file or a plain one: /dev/stdout would put the line ahead of
    # the JSON, a FIFO would hang, a link could point anywhere.
    if [ -e "$ef" ] || [ -L "$ef" ]; then
        { [ -f "$ef" ] && [ ! -L "$ef" ]; } || return 0
    fi
    d="${DIR%/context}"
    d="${d%/*}/scripts"
    [ -d "$d" ] || return 0
    case "$d" in *:*|*$'\n'*) return 0 ;; esac
    while [ "$i" -lt "${#d}" ]; do
        c="${d:$i:1}"
        # shellcheck disable=SC1003
        case "$c" in
            '\'|'"'|'$'|'`') esc="$esc\\$c" ;;
            *) esc="$esc$c" ;;
        esac
        i=$((i + 1))
    done
    # shellcheck disable=SC2016
    line='export PATH="'"$esc"':$PATH"'
    if [ -f "$ef" ]; then
        while :; do
            if IFS= read -r l; then
                l="${l%$'\r'}"
                [ -n "$l" ] && last="$l"
            else
                l="${l%$'\r'}"
                [ -n "$l" ] && { last="$l"; nonl=1; }
                break
            fi
        done < "$ef"
    fi
    [ "$last" = "$line" ] && return 0
    if [ "$nonl" -eq 1 ]; then printf '\n%s\n' "$line" >> "$ef"; else printf '%s\n' "$line" >> "$ef"; fi
}
DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/context"
case "${1:-core}" in
    core) f="$DIR/core.json"; add_path_line 2>/dev/null || true ;;
    platform)
        case "$(uname -s 2>/dev/null)" in
            Darwin) f="$DIR/platform-macos.json" ;;
            MINGW*|MSYS*|CYGWIN*) f="$DIR/platform-windows.json" ;;
            *) exit 0 ;;
        esac ;;
    *) exit 0 ;;
esac
[ -f "$f" ] && cat "$f"
exit 0
