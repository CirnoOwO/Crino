#!/bin/sh
set -eu
cd "$HOME/cirno"
dock() { sudo -n docker "$@"; }
manifest=$(readlink -f "$PWD/compose.yaml")
project=$(dirname "$manifest")
compose() { dock compose --project-directory "$project" --env-file "$project/.env" -f "$manifest" "$@"; }
rollback() {
    dock inspect astrbot >/dev/null
    compose stop maint-listener directory web emoji
    dock update --restart=no cirno >/dev/null 2>&1 || true
    if dock inspect cirno >/dev/null 2>&1; then
        dock stop -t 15 cirno >/dev/null
        test "$(dock inspect -f '{{.State.Running}}' cirno)" = false
    fi
    if dock inspect cirno-plugins >/dev/null 2>&1; then
        dock update --restart=no cirno-plugins >/dev/null
        dock stop -t 12 cirno-plugins >/dev/null
    fi
    dock update --restart=always astrbot >/dev/null
    dock start astrbot >/dev/null
    echo "AstrBot restarted. Verify its QQ reverse WebSocket."
}
case "${1:-}" in
    rollback) rollback; exit 0 ;;
    activate) ;;
    *) echo "Usage: sh switch.sh activate|rollback"; exit 2 ;;
esac
test "$(dock inspect -f '{{.State.Running}}' astrbot)" = true
test "$(dock inspect -f '{{.HostConfig.RestartPolicy.Name}}' astrbot)" = always
test "$(dock inspect -f '{{.State.Running}}' snowluma)" = true
compose config -q
compose run --rm --no-deps cirno --check
compose run --rm --no-deps --entrypoint codex cirno login status
trap 'trap - EXIT; rollback' EXIT
trap 'exit 1' INT TERM HUP
dock update --restart=no astrbot >/dev/null
dock stop -t 25 astrbot >/dev/null
if compose config --services | grep -qx plugins; then
    compose up -d plugins
fi
compose up -d --no-deps --force-recreate cirno
for i in 1 2 3 4 5 6 7 8; do
    sleep 2
    if dock exec cirno python3 /app/health.py && dock logs cirno 2>&1 | grep -Eq 'owner friend messages only|owner-only QQ'; then
        sleep 5
        dock exec cirno python3 /app/health.py
        test "$(dock inspect -f '{{.RestartCount}}' cirno)" = 0
        test "$(dock inspect -f '{{.State.Running}}' astrbot)" = false
        dock exec cirno python3 /app/probe.py
        trap - EXIT INT TERM HUP
        echo "Cirno ready"
        exit 0
    fi
done
exit 1
