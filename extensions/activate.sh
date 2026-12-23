#!/bin/sh
# Run as the Cirno deployment user. Never start the old AstrBot on an upgrade failure.
set -eu
cd "$HOME/cirno"
dock() { sudo -n docker "$@"; }
previous=compose.before-plugins.yaml
restore() {
    if dock inspect cirno-plugins >/dev/null 2>&1; then
        dock update --restart=no cirno-plugins >/dev/null
        dock stop -t 12 cirno-plugins >/dev/null
    fi
    cp "$previous" compose.yaml
    dock compose up -d --no-deps --force-recreate cirno
    sleep 6
    dock exec cirno python3 /app/health.py
}
case "$1" in
    rollback) test -s "$previous"; restore; exit 0 ;;
    activate) ;;
    *) exit 2 ;;
esac
test "$(dock inspect -f '{{.State.Running}}' astrbot)" = false
test "$(dock inspect -f '{{.HostConfig.RestartPolicy.Name}}' astrbot)" = no
test "$(dock inspect -f '{{.State.Running}}' cirno)" = true
dock exec cirno python3 /app/probe.py
dock compose -f compose.plugins.yaml config -q
dock compose -f compose.plugins.yaml up -d --no-deps plugins
sleep 3
dock exec cirno-plugins python3 /runtime/health.py
if [ ! -f "$previous" ]; then
    grep -q '0.1-codex' compose.yaml
    cp compose.yaml "$previous"
fi
trap 'trap - EXIT; restore' EXIT
trap 'exit 1' HUP TERM INT
cp compose.plugins.yaml compose.yaml
dock compose up -d --no-deps --force-recreate cirno
sleep 7
dock exec cirno python3 /app/health.py
dock exec cirno python3 /app/probe.py
dock exec cirno codex login status
dock exec cirno-plugins python3 /runtime/health.py
dock exec cirno python3 -c 'import socket,struct,tomllib,json,time
owner,=tomllib.load(open("/app/cirno.toml","rb"))["owner_qq"]
s=socket.socket(socket.AF_UNIX)
s.settimeout(5)
s.connect("/ipc/plugins.sock")
s.sendall(json.dumps(dict(owner=str(owner),id=time.time_ns(),command="插件")).encode()+b"\n")
f=s.makefile("rb")
n=struct.unpack(">I",f.read(4))[0]
assert "森空岛" in json.loads(f.read(n))[0]["text"]
s.sendall(b"1")
print("Cirno plugin socket verified")'
test "$(dock inspect -f '{{.RestartCount}}' cirno)" = 0
trap - EXIT INT TERM HUP
dock compose ps
