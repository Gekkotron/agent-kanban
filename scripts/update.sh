#!/usr/bin/env bash
# Update this checkout to the latest code and restart the board.
#
#   bash scripts/update.sh            # update to origin/main
#   bash scripts/update.sh <branch>   # update to origin/<branch> instead
#
# Steps: refuse if tracked files have uncommitted changes, fetch origin,
# switch to the branch, fast-forward it to origin/<branch>, reinstall
# dependencies if requirements.txt changed, then restart the launchd service
# (com.agent-kanban.app) when it is installed, and wait for the UI to answer.
# No upstream tracking is needed: the branch is always pulled from origin.
#
# The whole body sits in main() so bash has read all of it before the
# checkout swaps this file under it.

set -euo pipefail

main() {
    local branch="${1:-main}"
    local repo label port before after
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
        for _ in $(seq 1 20); do
            if curl -fsS -o /dev/null "http://127.0.0.1:${port}/api/projects"; then
                echo "Board is up: http://localhost:${port}/"
                return 0
            fi
            sleep 0.5
        done
        echo "ERROR: the board did not answer on port ${port} within 10 s."
        echo "  Logs: ${HOME}/Library/Logs/agent-kanban/stderr.log"
        exit 1
    fi

    echo "The launchd service is not installed, so nothing was restarted."
    echo "  If the board is running in a terminal, stop it and run: make dev"
    echo "  To run it as a service instead: bash scripts/install_launchd.sh install"
}

main "$@"
