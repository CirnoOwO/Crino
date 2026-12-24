#!/bin/sh
# First activation on a host that has already initialized and tested the maintenance release.
set -eu
umask 077
cd "$HOME/cirno"
dock() { sudo -n docker "$@"; }
manifest=$(readlink -f "$PWD/compose.yaml")
project=$(dirname "$manifest")
compose() { dock compose --project-directory "$project" --env-file "$project/.env" -f "$manifest" "$@"; }
unit=cirno-maint.service
src=maintenance/trusted
test "$(id -u)" = 1000
test ! -e "/etc/systemd/system/$unit"
test ! -e maintenance/rollback.json
test "$(dock inspect -f '{{.Config.Image}}' cirno)" = local/cirno:0.3-mentions
test "$(dock inspect -f '{{.State.Running}}' astrbot)" = false
dock image inspect local/cirno:0.4-maint >/dev/null
mkdir -p -m 700 maintenance/control
procs=$(dock top cirno -eo pid,comm)
test "$(echo "$procs" | awk 'NR>1{print $2}' | sort | tr '\n' ' ')" = 'cirno docker-init '
plugin=$(dock inspect -f '{{.Id}} {{.State.StartedAt}}' cirno-plugins)
qq=$(dock inspect -f '{{.Id}} {{.State.StartedAt}}' snowluma)
(cd "$src" && python3 -B - <<'PY'
import controller as c
assert c.production() and c.read(c.STATE)['active']=='initial'
base=c.RELEASES/'initial'
assert c.snapshot(base/'src') == c.snapshot(c.BUILD/'src/src')
assert c.snapshot(base/'extensions') == c.snapshot(c.APP/'addons/runtime')
assert c.snapshot(base/'plugins') == c.snapshot(c.APP/'addons/code')
c.health()
PY
)
backup=$(mktemp -d "$HOME/cirno/backup-maint-XXXXXXXX")
echo "Backup $(basename "$backup")"
cp -p "$manifest" "$backup/"
sed -e "s|@USER@|$(id -un)|g" -e "s|@HOME@|$HOME|g" "$src/$unit" > "$backup/$unit"
systemd-analyze verify "$backup/$unit" 2>&1 | grep -F "$unit:" && exit 1
started=0
undo() {
    trap - EXIT HUP INT TERM
    sudo -n systemctl disable --now "$unit" >/dev/null 2>&1 || true
    if dock inspect cirno-maint-listener >/dev/null 2>&1; then
        dock rm -f cirno-maint-listener >/dev/null
    fi
    cp -p "$backup/compose.yaml" "$manifest"
    if test "$started" = 1; then
        compose up -d --no-deps --force-recreate cirno
        sleep 6
    fi
    dock exec cirno python3 /app/health.py
    dock exec cirno python3 /app/probe.py
    echo 'Initial activation failed. Previous Cirno restored.'
    exit 1
}
trap undo EXIT
trap 'exit 1' HUP INT TERM
grep -q 'image: local/cirno:0.3-mentions$' "$manifest"
sed -i 's|image: local/cirno:0.3-mentions$|image: local/cirno:0.4-maint|' "$manifest"
compose config -q
compose run -T --rm --no-deps cirno --check </dev/null
started=1
compose up -d --no-deps --force-recreate cirno
sleep 6
dock exec cirno python3 /app/health.py
dock exec cirno python3 /app/probe.py
dock exec cirno codex login status
dock logs cirno 2>&1 | grep -q 'direct group mentions=true'
test "$(dock inspect -f '{{.Config.Image}}' cirno)" = local/cirno:0.4-maint
sudo -n install -o root -g root -m 644 "$backup/$unit" "/etc/systemd/system/$unit"
sudo -n systemctl daemon-reload
sudo -n systemctl enable --now "$unit"
compose up -d --no-deps maint-listener
for i in 1 2 3 4 5 6 7 8; do
    sleep 2
    if sudo -n journalctl -u "$unit" -b -n 4 --no-pager | grep -q 'private maintenance online'; then
        break
    fi
done
sudo -n systemctl is-active "$unit"
sudo -n journalctl -u "$unit" -b -n 4 --no-pager | grep -q 'private maintenance online'
test "$(dock inspect -f '{{.State.Running}}' cirno-maint-listener)" = true
test "$(dock inspect -f '{{.RestartCount}}' cirno)" = 0
test "$(dock inspect -f '{{.Id}} {{.State.StartedAt}}' cirno-plugins)" = "$plugin"
test "$(dock inspect -f '{{.Id}} {{.State.StartedAt}}' snowluma)" = "$qq"
dock exec cirno python3 /app/health.py
dock exec cirno-plugins python3 /runtime/health.py
trap - EXIT HUP INT TERM
echo "Cirno maintenance online. Existing plugin and QQ containers unchanged."
