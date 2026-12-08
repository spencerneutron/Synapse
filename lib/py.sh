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
SYN_MIN="${SYNAPSE_MIN_PY:-3.11}"
SYN_OPTIONAL="${SYNAPSE_OPTIONAL:-}"
SYN_REFRESH=""
SYN_TTL=86400
SYN_TAB=$'\t'
SYN_NL=$'\n'

# Leading launcher flags; the first other argument is the script.
while [ $# -gt 0 ]; do
    case "$1" in
        --optional) SYN_OPTIONAL=1; shift ;;
        --min-py) SYN_MIN="${2:-$SYN_MIN}"; shift; [ $# -gt 0 ] && shift ;;
        --refresh) SYN_REFRESH=1; shift ;;
        *) break ;;
    esac
done

SYN_WINDOWS=""
case "${OS:-}:${OSTYPE:-}" in
    Windows_NT:*|*:msys*|*:cygwin*) SYN_WINDOWS=1 ;;
esac

debug() {
    if [ -n "${SYNAPSE_PY_DEBUG:-}" ]; then echo "synapse-py: $*" >&2; fi
}

# True when $1 is an absolute path: POSIX, or a drive path where $SYN_WINDOWS is
# set (elsewhere "C:/x" is a relative name, and a cache that Git Bash wrote in
# a shared home must not run a file from the working directory).
absolute() {
    case "$1" in
        /*) return 0 ;;
        [A-Za-z]:[\\/]*) [ -n "$SYN_WINDOWS" ] && return 0 ;;
    esac
    return 1
}

# True when $1 can sit in one tab-separated field of the cache.
plain() {
    case "$1" in *"$SYN_TAB"*|*"$SYN_NL"*|*$'\r'*) return 1 ;; esac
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

# Seconds since the epoch into SYN_NOW: a builtin from bash 4.2, `date` before
# that (macOS). 0 when neither works: then no entry is a hit and none is written.
SYN_NOW=0
clock() {
    printf -v SYN_NOW '%(%s)T' -1 2>/dev/null || SYN_NOW="$(date +%s 2>/dev/null)" || SYN_NOW=0
    case "$SYN_NOW" in ""|*[!0-9]*|????????????????*) SYN_NOW=0 ;; esac
}

# The Synapse home, as lib/synapse/paths.py home() resolves it. Python expands
# "~" from USERPROFILE on Windows and from HOME elsewhere. A home this cannot
# resolve the same way ("~user/x", or "~" with no HOME) simply gets no cache.
SYN_HOME_DIR="${SYNAPSE_HOME:-${EVAL_SYNAPSE_HOME:-}}"
if [ -z "$SYN_HOME_DIR" ]; then
    SYN_HOME_DIR="${CLAUDE_CONFIG_DIR:-}"
    # shellcheck disable=SC2088  # a literal tilde, expanded below as Python does
    [ -n "$SYN_HOME_DIR" ] || SYN_HOME_DIR="~/.claude"
    SYN_HOME_DIR="$SYN_HOME_DIR/synapse"
fi
SYN_USER_HOME="${HOME:-}"
if [ -n "$SYN_WINDOWS" ] && [ -n "${USERPROFILE:-}" ]; then
    SYN_USER_HOME="$USERPROFILE"
fi
# shellcheck disable=SC2088
case "$SYN_HOME_DIR" in
    "~"|"~/"*)
        if [ -n "$SYN_USER_HOME" ]; then
            SYN_HOME_DIR="$SYN_USER_HOME${SYN_HOME_DIR#?}"
        else
            SYN_HOME_DIR=""
        fi ;;
    "~"*) SYN_HOME_DIR="" ;;
esac
# SYN_CACHE: the file to read. SYN_WRITE: set when it may also be written. A symlink
# is never followed, so a write cannot land outside the home.
SYN_CACHE="" SYN_WRITE=""
if [ "${SYNAPSE_PY_CACHE:-1}" != "0" ] && [ -n "$SYN_HOME_DIR" ] && [ -d "$SYN_HOME_DIR" ] \
    && [ ! -L "$SYN_HOME_DIR/launcher-cache" ]; then
    SYN_CACHE="$SYN_HOME_DIR/launcher-cache"
    if [ -f "$SYN_CACHE" ]; then
        if [ -w "$SYN_CACHE" ]; then SYN_WRITE=1; fi
    elif [ ! -e "$SYN_CACHE" ] && [ -w "$SYN_HOME_DIR" ]; then
        SYN_WRITE=1
    fi
fi

# Read the cache: the interpreter, and the converted form of this script path.
SYN_TARGET="${1:-}"
SYN_C_VER="" SYN_C_STAMP="" SYN_C_EXE="" SYN_C_REAL="" SYN_C_ARG="" SYN_C_TARGET="" SYN_C_PATHS=0
if [ -n "$SYN_CACHE" ] && [ -z "$SYN_REFRESH" ] && [ -f "$SYN_CACHE" ] && [ -r "$SYN_CACHE" ]; then
    while IFS="$SYN_TAB" read -r SYN_kind SYN_f1 SYN_f2 SYN_f3 SYN_f4 SYN_f5; do
        case "$SYN_kind" in
            py1) SYN_C_VER="$SYN_f1"; SYN_C_STAMP="$SYN_f2"; SYN_C_EXE="$SYN_f3"; SYN_C_REAL="$SYN_f4"; SYN_C_ARG="$SYN_f5" ;;
            path1)
                SYN_C_PATHS=$((SYN_C_PATHS + 1))
                if [ "$SYN_f1" = "$SYN_TARGET" ] && [ -n "$SYN_f2" ]; then SYN_C_TARGET="$SYN_f2"; fi ;;
        esac
    done < "$SYN_CACHE" 2>/dev/null || true
fi

# A hit needs no probe: every check below is a bash builtin.
SYN_HIT=""
if [ -n "$SYN_C_EXE" ] && [ -n "$SYN_C_REAL" ] && absolute "$SYN_C_EXE" && at_least "$SYN_C_VER" "$SYN_MIN"; then
    case "$SYN_C_STAMP" in ""|*[!0-9]*|????????????????*) SYN_C_STAMP=0 ;; esac
    clock
    if [ "$SYN_NOW" -gt 0 ] && [ -f "$SYN_C_EXE" ] && [ -x "$SYN_C_EXE" ] && [ "$SYN_C_EXE" -ef "$SYN_C_REAL" ] \
        && [ ! "$SYN_C_EXE" -nt "$SYN_CACHE" ] \
        && [ "$SYN_NOW" -ge "$SYN_C_STAMP" ] && [ $((SYN_NOW - 10#$SYN_C_STAMP)) -lt "$SYN_TTL" ] \
        && [ -r "$SYN_TARGET" ]; then
        SYN_HIT=1
    fi
fi
# A miss rewrites the cache, so the script path is converted again too.
if [ -z "$SYN_HIT" ]; then SYN_C_TARGET=""; fi

SYN_NEW_TARGET=""
if command -v cygpath >/dev/null 2>&1; then
    SYN_converted=()
    SYN_first=1
    for SYN_a in "$@"; do
        case "$SYN_a" in
            /*)
                if [ -n "$SYN_first" ] && [ -n "$SYN_C_TARGET" ]; then
                    SYN_a="$SYN_C_TARGET"
                elif [ -n "$SYN_first" ]; then
                    SYN_a="$(cygpath -w "$SYN_a")"
                    SYN_NEW_TARGET="$SYN_a"
                else
                    SYN_a="$(cygpath -w "$SYN_a")"
                fi ;;
        esac
        SYN_converted+=("$SYN_a")
        SYN_first=""
    done
    set -- "${SYN_converted[@]}"
fi

if [ -n "$SYN_HIT" ]; then
    if [ -n "$SYN_NEW_TARGET" ] && [ -n "$SYN_WRITE" ] && [ "$SYN_C_PATHS" -lt 16 ] && plain "$SYN_TARGET$SYN_NEW_TARGET"; then
        { printf 'path1\t%s\t%s\n' "$SYN_TARGET" "$SYN_NEW_TARGET" >> "$SYN_CACHE"; } 2>/dev/null || true
    fi
    debug "hit $SYN_C_EXE"
    # With execfail a failed exec returns instead of ending the shell, so a
    # remembered file this machine cannot run falls through to the search.
    # bash 3.2 (macOS) still ends the shell there under set -e, even with
    # "|| true", so errexit is off around the exec. bash prints its own
    # "cannot execute" lines for that one launch, also under --optional.
    set +e
    shopt -s execfail
    if [ -n "$SYN_C_ARG" ]; then
        exec "$SYN_C_EXE" "$SYN_C_ARG" "$@"
    else
        exec "$SYN_C_EXE" "$@"
    fi
    shopt -u execfail
    set -e
    debug "cannot run $SYN_C_EXE"
    # Forget it, so the next launch does not try it again if the search finds nothing.
    if [ -n "$SYN_WRITE" ]; then { : > "$SYN_CACHE"; } 2>/dev/null || true; fi
fi
debug "miss"

# Succeeds when the interpreter runs, meets $SYN_MIN, and can read the target
# script; prints its version, its own path and that path's real path on one
# marked line. Kept on one line: some Windows shims pass arguments through
# cmd.exe, which cuts them at a newline.
probe() {
    "$@" -c 'import os, sys; t, m = sys.argv[1], tuple(map(int, sys.argv[2].split("."))); v = sys.version_info; ok = v[:2] >= m and os.access(t, os.R_OK); ok and print("\t".join(["synapse-py", str(v[0]) + "." + str(v[1]), sys.executable or "", os.path.realpath(sys.executable or ".")])); sys.exit(0 if ok else 1)' \
        "$SYN_PROBE_TARGET" "$SYN_MIN" 2>/dev/null
}

# Probe a candidate command; a candidate that does not print the marked line
# is not a working Python (the Store stub can exit 0 and say nothing). On
# success SYN_FOUND_CMD is the candidate as given. When the cache can be written,
# SYN_FOUND_EXE (with SYN_FOUND_REAL, SYN_FOUND_ARG, SYN_FOUND_VER) names what to remember and
# exec instead: the candidate's own path when that is the interpreter itself,
# else the interpreter's path when it runs by itself (so an alias, a launcher
# or a shim is paid once), else the candidate's path.
SYN_FOUND_VER="" SYN_FOUND_EXE="" SYN_FOUND_REAL="" SYN_FOUND_ARG="" SYN_FOUND_CMD=()
try_candidate() {
    local out rest ver exe real path
    out="$(probe "$@")" || return 1
    rest="${out##*"synapse-py$SYN_TAB"}"
    if [ "$rest" = "$out" ]; then return 1; fi
    rest="${rest%%"$SYN_NL"*}"
    rest="${rest%$'\r'}"
    ver="${rest%%"$SYN_TAB"*}"
    at_least "$ver" "0.0" || return 1
    SYN_FOUND_VER="$ver" SYN_FOUND_EXE="" SYN_FOUND_REAL="" SYN_FOUND_ARG="" SYN_FOUND_CMD=("$@")
    if [ -z "$SYN_WRITE" ]; then return 0; fi

    exe="" real=""
    case "$rest" in
        *"$SYN_TAB"*"$SYN_TAB"*)
            rest="${rest#*"$SYN_TAB"}"
            exe="${rest%%"$SYN_TAB"*}"
            real="${rest#*"$SYN_TAB"}" ;;
    esac
    if [ -n "$SYN_WINDOWS" ]; then
        exe="${exe//\\//}"
        real="${real//\\//}"
    fi
    path="$(command -v "$1" 2>/dev/null)" || path=""
    if [ -z "${2:-}" ] && absolute "$path" && plain "$path" && [ "$path" -ef "$exe" ]; then
        SYN_FOUND_EXE="$path"
    elif absolute "$exe" && plain "$exe" && [ -f "$exe" ] && [ -x "$exe" ] && probe "$exe" >/dev/null; then
        SYN_FOUND_EXE="$exe"
    elif absolute "$path" && plain "$path${2:-}"; then
        SYN_FOUND_EXE="$path" SYN_FOUND_ARG="${2:-}"
    else
        return 0
    fi
    if [ -z "$SYN_FOUND_ARG" ] && plain "$real" && [ "$SYN_FOUND_EXE" -ef "$real" ]; then
        SYN_FOUND_REAL="$real"
    else
        SYN_FOUND_REAL="$SYN_FOUND_EXE"
    fi
    return 0
}

SYN_PROBE_TARGET="${1:-}"
if [ -n "$SYN_WINDOWS" ]; then
    SYN_CANDIDATES=("python" "py -3" "python3")
else
    SYN_CANDIDATES=("python3" "python" "py -3")
fi
SYN_CANDIDATES+=("python3.14" "python3.13" "python3.12" "python3.11" \
             "python3.15" "python3.16" "python3.17" "python3.18" "python3.19")

# On Windows every PATH match of a name is a candidate, so an alias that comes
# first on PATH cannot hide a real install; matches under a WindowsApps folder
# (the Store stub, slow aliases) wait until everything else has failed.
SYN_DEFERRED=()
SYN_found=""
for SYN_cmd in "${SYN_CANDIDATES[@]}"; do
    SYN_name="${SYN_cmd%% *}"
    SYN_arg=""
    if [ "$SYN_name" != "$SYN_cmd" ]; then SYN_arg="${SYN_cmd#* }"; fi
    command -v "$SYN_name" >/dev/null 2>&1 || continue
    if [ -z "$SYN_WINDOWS" ]; then
        # shellcheck disable=SC2086
        if try_candidate $SYN_cmd; then SYN_found=1; break; fi
        continue
    fi
    SYN_matches="$(type -aP "$SYN_name" 2>/dev/null)" || SYN_matches=""
    while [ -n "$SYN_matches" ]; do
        SYN_p="${SYN_matches%%"$SYN_NL"*}"
        if [ "$SYN_p" = "$SYN_matches" ]; then SYN_matches=""; else SYN_matches="${SYN_matches#*"$SYN_NL"}"; fi
        SYN_p="${SYN_p%$'\r'}"
        if [ -z "$SYN_p" ] || ! plain "$SYN_p"; then continue; fi
        case "$SYN_p" in
            *[\\/][Ww]indows[Aa]pps[\\/]*) SYN_DEFERRED+=("$SYN_p$SYN_TAB$SYN_arg") ;;
            *)
                # shellcheck disable=SC2086
                if try_candidate "$SYN_p" $SYN_arg; then SYN_found=1; break; fi ;;
        esac
    done
    if [ -n "$SYN_found" ]; then break; fi
done
if [ -z "$SYN_found" ]; then
    for SYN_cmd in "${SYN_DEFERRED[@]}"; do
        # shellcheck disable=SC2086
        if try_candidate "${SYN_cmd%%"$SYN_TAB"*}" ${SYN_cmd#*"$SYN_TAB"}; then SYN_found=1; break; fi
    done
fi

if [ -n "$SYN_found" ]; then
    if [ -z "$SYN_FOUND_EXE" ]; then
        exec "${SYN_FOUND_CMD[@]}" "$@"
    fi
    clock
    if [ "$SYN_NOW" -eq 0 ]; then
        :  # no clock: an entry could never be used, so none is written
    elif [ -n "$SYN_NEW_TARGET" ] && plain "$SYN_TARGET$SYN_NEW_TARGET"; then
        { printf 'py1\t%s\t%s\t%s\t%s%s\npath1\t%s\t%s\n' "$SYN_FOUND_VER" "$SYN_NOW" "$SYN_FOUND_EXE" "$SYN_FOUND_REAL" \
            "${SYN_FOUND_ARG:+$SYN_TAB$SYN_FOUND_ARG}" "$SYN_TARGET" "$SYN_NEW_TARGET" > "$SYN_CACHE"; } 2>/dev/null || true
    else
        { printf 'py1\t%s\t%s\t%s\t%s%s\n' "$SYN_FOUND_VER" "$SYN_NOW" "$SYN_FOUND_EXE" "$SYN_FOUND_REAL" \
            "${SYN_FOUND_ARG:+$SYN_TAB$SYN_FOUND_ARG}" > "$SYN_CACHE"; } 2>/dev/null || true
    fi
    if [ -n "$SYN_FOUND_ARG" ]; then
        exec "$SYN_FOUND_EXE" "$SYN_FOUND_ARG" "$@"
    fi
    exec "$SYN_FOUND_EXE" "$@"
fi

# Optional hooks (recall hints, reminders) must never surface an error.
[ -n "$SYN_OPTIONAL" ] && exit 0
echo "synapse: no Python $SYN_MIN+ found (tried python3, python, py -3, python3.11-3.19)." >&2
echo "  macOS: brew install python   Windows: install from https://python.org (not the Microsoft Store)" >&2
exit 1
