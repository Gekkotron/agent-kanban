#!/usr/bin/env bash
# Update this checkout to the latest code and restart the board.
#
#   bash scripts/update.sh            # update to origin/main
#   bash scripts/update.sh <branch>   # update to origin/<branch> instead
#
# Steps: refuse if tracked files have uncommitted changes, fetch origin,
# switch to the branch, fast-forward it to origin/<branch>, reinstall
# dependencies if requirements.txt changed, then restart the launchd service
# (com.agent-kanban.app) when it is installed, and wait for the UI to answer:
# up to KANBAN_UPDATE_WAIT seconds (default 60), since a board with a large
# database can take 20 s or more to start.
# No upstream tracking is needed: the branch is always pulled from origin.
#
# The whole body sits in main() so bash has read all of it before the
# checkout swaps this file under it.

set -euo pipefail

# Print how long to wait for the board after a restart, in seconds:
# KANBAN_UPDATE_WAIT, or 60. Fails on anything but a positive whole number.
update_wait_seconds() {
    local wait="${KANBAN_UPDATE_WAIT:-60}"
    if ! [[ "${wait}" =~ ^[1-9][0-9]*$ ]]; then
        echo "ERROR: KANBAN_UPDATE_WAIT must be a whole number of seconds above 0, not '${wait}'." >&2
        return 1
    fi
    echo "${wait}"
}

# Poll the board's API until it answers or <wait> seconds have passed.
#   wait_for_board <port> <wait>
# Prints one "Waiting…" line with a dot every 2 s, then the outcome.
# Returns 0 when the board answered, 1 when the wait ran out.
wait_for_board() {
    local port="$1" wait="$2" url deadline tries=0
    url="http://127.0.0.1:${port}/api/projects"
    # SECONDS counts whole seconds and ticks on the wall clock's second
    # boundaries, so SECONDS + wait can be up to 1 s short. The extra second
    # makes the wait at least <wait> s (and under <wait> + 1 s, plus one poll).
    deadline=$((SECONDS + wait + 1))
    printf 'Waiting for the board on port %s (up to %s s)…' "${port}" "${wait}"
    while true; do
        if curl -sf --max-time 2 -o /dev/null "${url}"; then
            printf '\n'
            echo "Board is up: http://localhost:${port}/"
            return 0
        fi
        if ((SECONDS >= deadline)); then
            break
        fi
        tries=$((tries + 1))
        if ((tries % 4 == 0)); then
            printf '.'
        fi
        sleep 0.5
    done
    printf '\n'
    echo "ERROR: the board did not answer on port ${port} within ${wait} s."
    echo "  Logs: ${HOME}/Library/Logs/agent-kanban/stderr.log"
    return 1
}

main() {
    local branch="${1:-main}"
    local repo label port wait before after
    wait="$(update_wait_seconds)"
    repo="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
    label="com.agent-kanban.app"
    port="${KANBAN_PORT:-7777}"
    cd "${repo}"

    if ! git diff --quiet || ! git diff --cached --quiet; then
        echo "ERROR: uncommitted changes to tracked files. Commit or stash them first:"
        git status --short --untracked-files=no
        exit 1
    fi

    before="$(git rev-parse HEAD)"
    echo "Fetching origin…"
    git fetch --quiet origin
    if ! git rev-parse --verify --quiet "origin/${branch}" >/dev/null; then
        echo "ERROR: origin/${branch} does not exist."
        exit 1
    fi

    if git rev-parse --verify --quiet "refs/heads/${branch}" >/dev/null; then
        git checkout --quiet "${branch}"
    else
        git checkout --quiet -b "${branch}" "origin/${branch}"
    fi
    git branch --quiet --set-upstream-to="origin/${branch}" "${branch}"
    if [[ -n "$(git rev-list "origin/${branch}..HEAD")" ]]; then
        echo "ERROR: local ${branch} has commits that origin/${branch} lacks; not touching them:"
        git log --oneline "origin/${branch}..HEAD" | head -10
        exit 1
    fi
    git merge --ff-only --quiet "origin/${branch}"
    after="$(git rev-parse HEAD)"

    if [[ "${before}" == "${after}" ]]; then
        echo "Already up to date: ${branch} @ $(git log -1 --format='%h %s')"
    else
        echo "Updated to ${branch} @ $(git log -1 --format='%h %s')"
        git log --oneline "${before}..${after}" 2>/dev/null | head -20 || true
    fi

    if ! git diff --quiet "${before}" "${after}" -- requirements.txt; then
        echo "requirements.txt changed: installing dependencies…"
        if command -v uv >/dev/null 2>&1; then
            uv pip install --quiet --python .venv/bin/python -r requirements.txt
        else
            .venv/bin/python -m pip install --quiet -r requirements.txt
        fi
    fi

    if launchctl list "${label}" >/dev/null 2>&1; then
        echo "Restarting ${label}…"
        launchctl kickstart -k "gui/$(id -u)/${label}"
        if wait_for_board "${port}" "${wait}"; then
            return 0
        fi
        exit 1
    fi

    echo "The launchd service is not installed, so nothing was restarted."
    echo "  If the board is running in a terminal, stop it and run: make dev"
    echo "  To run it as a service instead: bash scripts/install_launchd.sh install"
}

# Run main only when executed, not when sourced (the tests source this file
# to load its functions). The exit keeps bash from reading past this point
# after the checkout has swapped the file.
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    main "$@"
    exit 0
fi
