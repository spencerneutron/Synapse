#!/usr/bin/env bash
# Find a working Python (3.11+ unless SYNAPSE_MIN_PY says otherwise) and exec
# the given script with it.
#
# Adapted from the launcher in Anthropic's security-guidance plugin
# (https://github.com/anthropics/claude-plugins-official/tree/main/plugins/security-guidance,
# hooks/sg-python.sh), which is licensed under the Apache License 2.0. This
# file is a modified version of that launcher; see NOTICE at the repo root.
# It handles the cases that break a bare `python3` in a hook command:
#   - Windows: `python3` is often the Microsoft Store stub, which exits silently
#     in a non-TTY subprocess, or a WindowsApps alias that starts slowly. Each
#     candidate is probed before use; on Windows `python` and `py -3` go first,
#     every PATH match of a name is tried, and a match under a WindowsApps
#     folder is tried only when nothing else works.
#   - Git Bash hands script paths over in POSIX form (/c/Users/...), which a
#     Windows python.exe misreads; absolute paths are converted with cygpath.
#   - macOS ships Python 3.9 as /usr/bin/python3; versioned binaries from
#     Homebrew or python.org are tried when the bare name is too old.
# PYTHONUTF8=1 keeps file and pipe I/O in UTF-8 on Windows (no-op elsewhere).
#
# Every hook runs through this file, so a start must be cheap: the interpreter
# it finds is remembered in <Synapse home>/launcher-cache, and the next start
# execs it with no probe (bash 4.2+ starts no other process at all; bash 3.2
# on macOS starts `date`). The home is resolved as lib/synapse/paths.py home()
# resolves it, and is never created here. Lines are tab-separated:
#   py1    <X.Y>  <epoch written>  <interpreter path>  <its real path>  [<one argument>]
#   path1  <script path as given>  <cygpath -w result>
# The entry is used while the interpreter is an executable file that is still
# the same file as its real path (a re-pointed symlink or venv is not), is no
# newer than the cache, meets the minimum version, the script is readable, and
# the entry is under a day old (an interpreter can be present and still
# broken; the daily probe bounds that). Anything else probes again and
# rewrites the entry. `synapse doctor` and `synapse setup` always look again.
#
# Usage: bash lib/py.sh [--optional] [--min-py X.Y] [--refresh] <script.py> [args...]
#        --min-py 3.9   lower the floor (env: SYNAPSE_MIN_PY=3.9)
#        --optional     no Python: exit 0 silently (env: SYNAPSE_OPTIONAL=1)
#        --refresh      ignore the remembered interpreter and look again
#        SYNAPSE_PY_CACHE=0 (env) turns the cache off.
#        SYNAPSE_PY_DEBUG=1 (env) says on stderr whether the start was a hit.
# The flags are plain arguments so a hook command needs no VAR=value prefix.
# Runs under bash 3.2 (macOS /bin/bash): no here-documents (they need a temp
# file there), no associative arrays.
set -e
export PYTHONUTF8=1
MIN="${SYNAPSE_MIN_PY:-3.11}"
OPTIONAL="${SYNAPSE_OPTIONAL:-}"
REFRESH=""
TTL=86400
TAB=$'\t'
NL=$'\n'

# Leading launcher flags; the first other argument is the script.
while [ $# -gt 0 ]; do
    case "$1" in
        --optional) OPTIONAL=1; shift ;;
        --min-py) MIN="${2:-$MIN}"; shift; [ $# -gt 0 ] && shift ;;
        --refresh) REFRESH=1; shift ;;
        *) break ;;
    esac
done

WINDOWS=""
case "${OS:-}:${OSTYPE:-}" in
    Windows_NT:*|*:msys*|*:cygwin*) WINDOWS=1 ;;
esac

debug() {
    if [ -n "${SYNAPSE_PY_DEBUG:-}" ]; then echo "synapse-py: $*" >&2; fi
}

# True when $1 is an absolute path: POSIX, or a drive path where $WINDOWS is
# set (elsewhere "C:/x" is a relative name, and a cache that Git Bash wrote in
# a shared home must not run a file from the working directory).
absolute() {
    case "$1" in
        /*) return 0 ;;
        [A-Za-z]:[\\/]*) [ -n "$WINDOWS" ] && return 0 ;;
    esac
    return 1
}

# True when $1 can sit in one tab-separated field of the cache.
plain() {
    case "$1" in *"$TAB"*|*"$NL"*|*$'\r'*) return 1 ;; esac
    return 0
}

# True when version $1 is at least $2. Both must be X.Y; anything else is false.
at_least() {
    local v
    for v in "$1" "$2"; do
        case "$v" in
            *.*.*|*[!0-9.]*|.*|*.|""|*[0-9][0-9][0-9][0-9][0-9]*) return 1 ;;
            *.*) ;;
            *) return 1 ;;
        esac
    done
    [ "${1%%.*}" -gt "${2%%.*}" ] && return 0
    [ "${1%%.*}" -eq "${2%%.*}" ] && [ "${1#*.}" -ge "${2#*.}" ]
}

# Seconds since the epoch into NOW: a builtin from bash 4.2, `date` before
# that (macOS). 0 when neither works: then no entry is a hit and none is written.
NOW=0
clock() {
    printf -v NOW '%(%s)T' -1 2>/dev/null || NOW="$(date +%s 2>/dev/null)" || NOW=0
    case "$NOW" in ""|*[!0-9]*|????????????????*) NOW=0 ;; esac
}

# The Synapse home, as lib/synapse/paths.py home() resolves it. Python expands
# "~" from USERPROFILE on Windows and from HOME elsewhere. A home this cannot
# resolve the same way ("~user/x", or "~" with no HOME) simply gets no cache.
HOME_DIR="${SYNAPSE_HOME:-${EVAL_SYNAPSE_HOME:-}}"
if [ -z "$HOME_DIR" ]; then
    HOME_DIR="${CLAUDE_CONFIG_DIR:-}"
    # shellcheck disable=SC2088  # a literal tilde, expanded below as Python does
    [ -n "$HOME_DIR" ] || HOME_DIR="~/.claude"
    HOME_DIR="$HOME_DIR/synapse"
fi
USER_HOME="${HOME:-}"
if [ -n "$WINDOWS" ] && [ -n "${USERPROFILE:-}" ]; then
    USER_HOME="$USERPROFILE"
fi
# shellcheck disable=SC2088
case "$HOME_DIR" in
    "~"|"~/"*)
        if [ -n "$USER_HOME" ]; then
            HOME_DIR="$USER_HOME${HOME_DIR#?}"
        else
            HOME_DIR=""
        fi ;;
    "~"*) HOME_DIR="" ;;
esac
# CACHE: the file to read. WRITE: set when it may also be written. A symlink
# is never followed, so a write cannot land outside the home.
CACHE="" WRITE=""
if [ "${SYNAPSE_PY_CACHE:-1}" != "0" ] && [ -n "$HOME_DIR" ] && [ -d "$HOME_DIR" ] \
    && [ ! -L "$HOME_DIR/launcher-cache" ]; then
    CACHE="$HOME_DIR/launcher-cache"
    if [ -f "$CACHE" ]; then
        if [ -w "$CACHE" ]; then WRITE=1; fi
    elif [ ! -e "$CACHE" ] && [ -w "$HOME_DIR" ]; then
        WRITE=1
    fi
fi

# Read the cache: the interpreter, and the converted form of this script path.
TARGET="${1:-}"
C_VER="" C_STAMP="" C_EXE="" C_REAL="" C_ARG="" C_TARGET="" C_PATHS=0
if [ -n "$CACHE" ] && [ -z "$REFRESH" ] && [ -f "$CACHE" ] && [ -r "$CACHE" ]; then
    while IFS="$TAB" read -r kind f1 f2 f3 f4 f5; do
        case "$kind" in
            py1) C_VER="$f1"; C_STAMP="$f2"; C_EXE="$f3"; C_REAL="$f4"; C_ARG="$f5" ;;
            path1)
                C_PATHS=$((C_PATHS + 1))
                if [ "$f1" = "$TARGET" ] && [ -n "$f2" ]; then C_TARGET="$f2"; fi ;;
        esac
    done < "$CACHE" 2>/dev/null || true
fi

# A hit needs no probe: every check below is a bash builtin.
HIT=""
if [ -n "$C_EXE" ] && [ -n "$C_REAL" ] && absolute "$C_EXE" && at_least "$C_VER" "$MIN"; then
    case "$C_STAMP" in ""|*[!0-9]*|????????????????*) C_STAMP=0 ;; esac
    clock
    if [ "$NOW" -gt 0 ] && [ -f "$C_EXE" ] && [ -x "$C_EXE" ] && [ "$C_EXE" -ef "$C_REAL" ] \
        && [ ! "$C_EXE" -nt "$CACHE" ] \
        && [ "$NOW" -ge "$C_STAMP" ] && [ $((NOW - 10#$C_STAMP)) -lt "$TTL" ] \
        && [ -r "$TARGET" ]; then
        HIT=1
    fi
fi
# A miss rewrites the cache, so the script path is converted again too.
if [ -z "$HIT" ]; then C_TARGET=""; fi

NEW_TARGET=""
if command -v cygpath >/dev/null 2>&1; then
    converted=()
    first=1
    for a in "$@"; do
        case "$a" in
            /*)
                if [ -n "$first" ] && [ -n "$C_TARGET" ]; then
                    a="$C_TARGET"
                elif [ -n "$first" ]; then
                    a="$(cygpath -w "$a")"
                    NEW_TARGET="$a"
                else
                    a="$(cygpath -w "$a")"
                fi ;;
        esac
        converted+=("$a")
        first=""
    done
    set -- "${converted[@]}"
fi

if [ -n "$HIT" ]; then
    if [ -n "$NEW_TARGET" ] && [ -n "$WRITE" ] && [ "$C_PATHS" -lt 16 ] && plain "$TARGET$NEW_TARGET"; then
        { printf 'path1\t%s\t%s\n' "$TARGET" "$NEW_TARGET" >> "$CACHE"; } 2>/dev/null || true
    fi
    debug "hit $C_EXE"
    # With execfail a failed exec returns instead of ending the shell, so a
    # remembered file this machine cannot run falls through to the search.
    # bash 3.2 (macOS) still ends the shell there under set -e, even with
    # "|| true", so errexit is off around the exec. bash prints its own
    # "cannot execute" lines for that one launch, also under --optional.
    set +e
    shopt -s execfail
    if [ -n "$C_ARG" ]; then
        exec "$C_EXE" "$C_ARG" "$@"
    else
        exec "$C_EXE" "$@"
    fi
    shopt -u execfail
    set -e
    debug "cannot run $C_EXE"
    # Forget it, so the next launch does not try it again if the search finds nothing.
    if [ -n "$WRITE" ]; then { : > "$CACHE"; } 2>/dev/null || true; fi
fi
debug "miss"

# Succeeds when the interpreter runs, meets $MIN, and can read the target
# script; prints its version, its own path and that path's real path on one
# marked line. Kept on one line: some Windows shims pass arguments through
# cmd.exe, which cuts them at a newline.
probe() {
    "$@" -c 'import os, sys; t, m = sys.argv[1], tuple(map(int, sys.argv[2].split("."))); v = sys.version_info; ok = v[:2] >= m and os.access(t, os.R_OK); ok and print("\t".join(["synapse-py", str(v[0]) + "." + str(v[1]), sys.executable or "", os.path.realpath(sys.executable or ".")])); sys.exit(0 if ok else 1)' \
        "$SYNAPSE_TARGET" "$MIN" 2>/dev/null
}

# Probe a candidate command; a candidate that does not print the marked line
# is not a working Python (the Store stub can exit 0 and say nothing). On
# success FOUND_CMD is the candidate as given. When the cache can be written,
# FOUND_EXE (with FOUND_REAL, FOUND_ARG, FOUND_VER) names what to remember and
# exec instead: the candidate's own path when that is the interpreter itself,
# else the interpreter's path when it runs by itself (so an alias, a launcher
# or a shim is paid once), else the candidate's path.
FOUND_VER="" FOUND_EXE="" FOUND_REAL="" FOUND_ARG="" FOUND_CMD=()
try_candidate() {
    local out rest ver exe real path
    out="$(probe "$@")" || return 1
    rest="${out##*"synapse-py$TAB"}"
    if [ "$rest" = "$out" ]; then return 1; fi
    rest="${rest%%"$NL"*}"
    rest="${rest%$'\r'}"
    ver="${rest%%"$TAB"*}"
    at_least "$ver" "0.0" || return 1
    FOUND_VER="$ver" FOUND_EXE="" FOUND_REAL="" FOUND_ARG="" FOUND_CMD=("$@")
    if [ -z "$WRITE" ]; then return 0; fi

    exe="" real=""
    case "$rest" in
        *"$TAB"*"$TAB"*)
            rest="${rest#*"$TAB"}"
            exe="${rest%%"$TAB"*}"
            real="${rest#*"$TAB"}" ;;
    esac
    if [ -n "$WINDOWS" ]; then
        exe="${exe//\\//}"
        real="${real//\\//}"
    fi
    path="$(command -v "$1" 2>/dev/null)" || path=""
    if [ -z "${2:-}" ] && absolute "$path" && plain "$path" && [ "$path" -ef "$exe" ]; then
        FOUND_EXE="$path"
    elif absolute "$exe" && plain "$exe" && [ -f "$exe" ] && [ -x "$exe" ] && probe "$exe" >/dev/null; then
        FOUND_EXE="$exe"
    elif absolute "$path" && plain "$path${2:-}"; then
        FOUND_EXE="$path" FOUND_ARG="${2:-}"
    else
        return 0
    fi
    if [ -z "$FOUND_ARG" ] && plain "$real" && [ "$FOUND_EXE" -ef "$real" ]; then
        FOUND_REAL="$real"
    else
        FOUND_REAL="$FOUND_EXE"
    fi
    return 0
}

SYNAPSE_TARGET="${1:-}"
if [ -n "$WINDOWS" ]; then
    CANDIDATES=("python" "py -3" "python3")
else
    CANDIDATES=("python3" "python" "py -3")
fi
CANDIDATES+=("python3.14" "python3.13" "python3.12" "python3.11" \
             "python3.15" "python3.16" "python3.17" "python3.18" "python3.19")

# On Windows every PATH match of a name is a candidate, so an alias that comes
# first on PATH cannot hide a real install; matches under a WindowsApps folder
# (the Store stub, slow aliases) wait until everything else has failed.
DEFERRED=()
found=""
for cmd in "${CANDIDATES[@]}"; do
    name="${cmd%% *}"
    arg=""
    if [ "$name" != "$cmd" ]; then arg="${cmd#* }"; fi
    command -v "$name" >/dev/null 2>&1 || continue
    if [ -z "$WINDOWS" ]; then
        # shellcheck disable=SC2086
        if try_candidate $cmd; then found=1; break; fi
        continue
    fi
    matches="$(type -aP "$name" 2>/dev/null)" || matches=""
    while [ -n "$matches" ]; do
        p="${matches%%"$NL"*}"
        if [ "$p" = "$matches" ]; then matches=""; else matches="${matches#*"$NL"}"; fi
        p="${p%$'\r'}"
        if [ -z "$p" ] || ! plain "$p"; then continue; fi
        case "$p" in
            *[\\/][Ww]indows[Aa]pps[\\/]*) DEFERRED+=("$p$TAB$arg") ;;
            *)
                # shellcheck disable=SC2086
                if try_candidate "$p" $arg; then found=1; break; fi ;;
        esac
    done
    if [ -n "$found" ]; then break; fi
done
if [ -z "$found" ]; then
    for cmd in "${DEFERRED[@]}"; do
        # shellcheck disable=SC2086
        if try_candidate "${cmd%%"$TAB"*}" ${cmd#*"$TAB"}; then found=1; break; fi
    done
fi

if [ -n "$found" ]; then
    if [ -z "$FOUND_EXE" ]; then
        exec "${FOUND_CMD[@]}" "$@"
    fi
    clock
    if [ "$NOW" -eq 0 ]; then
        :  # no clock: an entry could never be used, so none is written
    elif [ -n "$NEW_TARGET" ] && plain "$TARGET$NEW_TARGET"; then
        { printf 'py1\t%s\t%s\t%s\t%s%s\npath1\t%s\t%s\n' "$FOUND_VER" "$NOW" "$FOUND_EXE" "$FOUND_REAL" \
            "${FOUND_ARG:+$TAB$FOUND_ARG}" "$TARGET" "$NEW_TARGET" > "$CACHE"; } 2>/dev/null || true
    else
        { printf 'py1\t%s\t%s\t%s\t%s%s\n' "$FOUND_VER" "$NOW" "$FOUND_EXE" "$FOUND_REAL" \
            "${FOUND_ARG:+$TAB$FOUND_ARG}" > "$CACHE"; } 2>/dev/null || true
    fi
    if [ -n "$FOUND_ARG" ]; then
        exec "$FOUND_EXE" "$FOUND_ARG" "$@"
    fi
    exec "$FOUND_EXE" "$@"
fi

# Optional hooks (recall hints, reminders) must never surface an error.
[ -n "$OPTIONAL" ] && exit 0
echo "synapse: no Python $MIN+ found (tried python3, python, py -3, python3.11-3.19)." >&2
echo "  macOS: brew install python   Windows: install from https://python.org (not the Microsoft Store)" >&2
exit 1
