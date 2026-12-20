# shellcheck shell=sh
# Installed as /etc/profile.d/aither.sh. Debian's /etc/profile resets PATH for
# every login shell (`bash -l`, `docker exec <c> bash -l`, ssh, the terminal
# tool's background `bash -lic`), dropping the image's ENV PATH dirs, so bare
# `aither` exits 127 there. Put them back in the ENV PATH order; dirs a login
# PATH already lists keep their position.
__aither_dirs="/opt/aither/.venv/bin /opt/aither/bin"
# The aither user's ~/.local/bin (profile wrappers, pip --user, uv tool) lives on
# the aither-writable data volume: only non-root shells get it, after the venv bin.
[ "$(/usr/bin/id -u)" = 0 ] || __aither_dirs="/opt/data/.local/bin $__aither_dirs"
for __aither_p in $__aither_dirs; do
    case ":$PATH:" in
        *":$__aither_p:"*) ;;
        *) PATH="$__aither_p:$PATH" ;;
    esac
done
unset __aither_p __aither_dirs
export PATH
