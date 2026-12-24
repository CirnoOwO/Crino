#!/bin/sh
# Manage the shared plugin runtime without replacing the deployed manifest.
set -eu
cd "$HOME/cirno"
dock() { sudo -n docker "$@"; }
manifest=$(readlink -f "$PWD/compose.yaml")
project=$(dirname "$manifest")
compose() { dock compose --project-directory "$project" --env-file "$project/.env" -f "$manifest" "$@"; }
compose config -q
case "${1:-}" in
    activate) compose up -d --no-deps --force-recreate --wait plugins ;;
    stop) compose stop plugins; exit 0 ;;
    *) echo 'Usage: plugins.sh activate|stop' >&2; exit 2 ;;
esac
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
compose ps
