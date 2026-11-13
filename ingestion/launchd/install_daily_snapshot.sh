#!/usr/bin/env bash
#
# CLO-36 / P2-4 · install (or remove) the daily snapshot schedule on macOS.
#
#   ingestion/launchd/install_daily_snapshot.sh            # install / refresh
#   ingestion/launchd/install_daily_snapshot.sh --status   # is it loaded?
#   ingestion/launchd/install_daily_snapshot.sh --remove    # unload it
#
# The agent runs `sec_download.py --source daily` at 19:00 local time. Why the
# evening, and why launchd rather than cron, is explained in the plist next to
# this script and in docs/setup.md.
set -euo pipefail

LABEL="com.team6.sec-daily-snapshot"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
TEMPLATE="${REPO_ROOT}/ingestion/launchd/${LABEL}.plist.template"
TARGET="${HOME}/Library/LaunchAgents/${LABEL}.plist"
DOMAIN="gui/$(id -u)"

if [[ "$(uname -s)" != "Darwin" ]]; then
    echo "launchd is macOS only. On Linux use a systemd timer or wait for CLO-38." >&2
    exit 1
fi

case "${1:---install}" in
--status)
    launchctl print "${DOMAIN}/${LABEL}" 2>/dev/null | sed -n '/state =/p;/runs =/p;/last exit code/p' \
        || echo "not loaded"
    exit 0
    ;;
--remove)
    launchctl bootout "${DOMAIN}/${LABEL}" 2>/dev/null || true
    echo "unloaded ${LABEL}. The plist is still at ${TARGET}; delete it yourself if you want it gone."
    exit 0
    ;;
--install) ;;
*)
    echo "usage: $0 [--install|--status|--remove]" >&2
    exit 2
    ;;
esac

# Fail early on the two things that make the agent silently do nothing.
[[ -x "${REPO_ROOT}/.venv/bin/python" ]] || {
    echo "no ${REPO_ROOT}/.venv/bin/python — create the virtualenv first (see README)." >&2
    exit 1
}
[[ -f "${REPO_ROOT}/.env" ]] || {
    echo "no ${REPO_ROOT}/.env — copy .env.example and fill in SEC_USER_AGENT and GCS_BUCKET." >&2
    exit 1
}

mkdir -p "${HOME}/Library/LaunchAgents" "${REPO_ROOT}/data/logs"
sed "s#__REPO_ROOT__#${REPO_ROOT}#g" "${TEMPLATE}" > "${TARGET}"
plutil -lint "${TARGET}" > /dev/null

# bootstrap fails if the label is already loaded, so always unload first.
launchctl bootout "${DOMAIN}/${LABEL}" 2>/dev/null || true
launchctl bootstrap "${DOMAIN}" "${TARGET}"

echo "installed ${LABEL} -> ${TARGET}"
echo "  repo    ${REPO_ROOT}"
echo "  runs    every day at 19:00 local time"
echo "  log     ${REPO_ROOT}/data/logs/daily_snapshot.log"
echo
echo "Smoke test it now (same UTC date = all three files skip, nothing re-downloads):"
echo "  launchctl kickstart ${DOMAIN}/${LABEL} && sleep 5 && tail -5 ${REPO_ROOT}/data/logs/daily_snapshot.log"
