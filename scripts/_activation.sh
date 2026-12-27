# Sourced, never executed: how a POSIX shell gets the Aither dev environment.
# `activate` (interactive, reversible) and `scripts/run-in-aither-env` (a child
# process, one-way) both build on it; neither owns any of it.
#
#   aither_sync REPO [FLAG]         bring the install up to date (setup-aither.sh)
#   aither_compose_env REPO DIALECT print the composed environment, `sh` or `fish`
#   aither_apply_env SCRIPT         evaluate a composed `sh` script into this shell
#   aither_activation_current REPO  is the inherited environment still REPO's?
#   aither_ensure_env REPO          sync, compose and apply unless it is current
#
# pm records, beside the installed-state file named by __AITHER_ACTIVATED, one
# stamp per dependency input carrying the exact mtime that input had when the
# install was last verified against it (pm.environments.record_activation_inputs).
# Any input whose mtime DIFFERS from its stamp (newer or older, since a branch
# switch can move it either way) means the inherited environment may not match
# its inputs. `-nt`/`-ot` are bash builtins, so the check costs no process
# spawn, and every successful sync re-records, so one re-sync settles it.
# Missing stamps or inputs, a dangling sentinel or a literal "1" all read as
# stale, and so does an install that did not build the test environment:
# every environment this library composes includes it.

# aither_sync REPO [--test-environment[=EXTRAS]]: run setup in a child, so a
# failure cannot exit or half-change the caller's shell and setup never
# republishes launchers or shell config. Progress goes to stderr.
aither_sync() {
    local repo="$1" test_environment="${2:---test-environment}"
    (
        unset PYTHONHOME PYTHONPATH VIRTUAL_ENV
        bash "$repo/setup-aither.sh" --runtime-only "$test_environment"
    ) >&2
}

# aither_bootstrap_python REPO: print the interpreter that can run pm before
# any dependency is importable. It only emits the environment; it installs nothing.
aither_bootstrap_python() {
    local repo="$1" store candidate
    for candidate in "$repo/.venv/bin/python" "$repo/.venv/Scripts/python.exe" \
                     "$repo/venv/bin/python" "$repo/venv/Scripts/python.exe"; do
        [ -x "$candidate" ] && { printf '%s\n' "$candidate"; return 0; }
    done
    for store in "${AITHER_RUNTIME_DIR:-}" "$repo/../tools" "${AITHER_HOME:-${HERMES_HOME:-$HOME/.aither}}/tui/tools" "${AITHER_HOME:-${HERMES_HOME:-$HOME/.aither}}/tools"; do
        [ -n "$store" ] || continue
        for candidate in "$store"/python-*/bin/python3 "$store"/python-*/python.exe \
                         "$store"/python-*/bin/python "$store"/python-*/bin/python.exe; do
            [ -x "$candidate" ] && { printf '%s\n' "$candidate"; return 0; }
        done
    done
    return 1
}

# aither_compose_env REPO DIALECT: print the environment of the installed state
# as a script for a shell of DIALECT (`sh` or `fish`).
aither_compose_env() {
    local repo="$1" dialect="$2" python script
    python="$(aither_bootstrap_python "$repo")" || {
        echo "no bootstrap Python found; run setup-aither.sh" >&2
        return 1
    }
    script="$(PYTHONHOME= PYTHONPATH="$repo" "$python" -m pm.environments --format "$dialect")" &&
        [ -n "$script" ] || {
        echo "could not read pm env (run ./setup-aither.sh first)" >&2
        return 1
    }
    printf '%s\n' "$script"
}

# aither_apply_env SCRIPT: evaluate a script from `aither_compose_env REPO sh`.
aither_apply_env() {
    # Resolved before the eval replaces PATH.
    local cygpath name
    cygpath="$(command -v cygpath 2>/dev/null || :)"
    eval "$1"
    # The MSYS/Cygwin runtime hands a native Windows Python these variables in
    # Windows form (`C:\a;C:\b`) and converts them back only for its own
    # children. Exported verbatim, bash splits PATH on ':' and finds no commands.
    if [ -n "$cygpath" ]; then
        PATH="$("$cygpath" -u -p "$PATH")"
        for name in HOME TMPDIR TMP TEMP; do
            if [ -n "${!name-}" ]; then
                printf -v "$name" '%s' "$("$cygpath" -u "${!name}")"
            fi
        done
    fi
}

# aither_activation_current REPO: status 0 when the inherited environment
# matches REPO's current inputs.
aither_activation_current() {
    local repo="$1" sentinel stamps stamp input stamped=0
    [ -n "${__AITHER_ACTIVATED:-}" ] && [ -e "${__AITHER_ACTIVATED}" ] || return 1
    # activate.ps1 records a Windows path; Git Bash accepts it with slashes.
    sentinel="${__AITHER_ACTIVATED//\\//}"
    stamps="${sentinel%/*}/inputs"
    [ -f "$stamps/.project-root" ] && [ -f "$stamps/.test-environment" ] || return 1
    local owner="$repo" recorded
    recorded="$(< "$stamps/.project-root")"
    if command -v cygpath >/dev/null 2>&1; then
        owner="$(cygpath -am "$repo")" || return 1
        recorded="${recorded//\\//}"
        [ "${owner,,}" = "${recorded,,}" ] || return 1
    else
        [ "$(cd "$owner" && pwd -P)" = "$recorded" ] || return 1
    fi
    for stamp in "$stamps"/* "$stamps"/*/*; do
        [ -f "$stamp" ] || continue
        stamped=1
        input="$repo/${stamp#"$stamps"/}"
        if [ ! -e "$input" ] || [ "$input" -nt "$stamp" ] || [ "$input" -ot "$stamp" ]; then
            return 1
        fi
    done
    [ "$stamped" = 1 ]
}

# aither_ensure_env REPO: leave this shell with REPO's environment, doing
# nothing when the inherited one is current.
aither_ensure_env() {
    local repo="$1" script
    aither_activation_current "$repo" && return 0
    # An ordinary git command must not bootstrap into the implicit user home.
    if [[ ${__AITHER_GIT_HOOK:-} == 1 ]] &&
       [[ ${AITHER_HOME:-} != *[![:space:]]* || ${AITHER_RUNTIME_DIR:-} != *[![:space:]]* ]]; then
        echo "git hook needs the Aither dev environment: run 'source ./activate' at the checkout root, then retry" >&2
        return 1
    fi
    aither_sync "$repo" || {
        echo "setup failed" >&2
        return 1
    }
    script="$(aither_compose_env "$repo" sh)" || return 1
    aither_apply_env "$script"
}
