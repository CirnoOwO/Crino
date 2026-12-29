"""Host-only GitHub App device authorization and a single create-Issue endpoint."""
import contextlib
import fcntl
import http.client
import json
import os
import re
import ssl
import stat
import sys
import tempfile
import time
from dataclasses import dataclass
from urllib.parse import urlencode

import controller as c
import publisher as p


class Unavailable(Exception):
    """A fixed reason, never a response body, URL, credential or exception message."""


def require(ok, reason="auth"):
    if not ok:
        raise Unavailable(reason)


def public_index(path):
    # Only the bound public project, fixed query and a bounded page number.
    prefix = "/repos/" + projects()[primary().lower()] + "/issues?state=all&per_page=50&page="
    return path.startswith(prefix) and bool(re.fullmatch(r"[1-9]|1[0-9]|20", path[len(prefix):]))


def api_route(method, path, data):
    if method == "GET":
        if data is not None:
            return False
        if path in ("/user", "/user/installations") or re.fullmatch(
                r"/user/installations/[1-9][0-9]*/repositories", path):
            return True
        return path in {"/repos/" + name for name in projects().values()} or public_index(path)
    return (method == "POST" and isinstance(data, dict) and set(data) == {"title", "body"}
            and path in {"/repos/" + name + "/issues" for name in projects().values()})


def request(host, method, path, *, bearer=None, data=None, expected=(200,)):
    """No redirects, cookies, arbitrary origins or automatic write retries."""
    headers = {"User-Agent": "Cirno-Private-Review", "Accept": "application/json"}
    body = None
    if host == "github.com":
        require(not bearer and method == "POST" and path in ("/login/device/code", "/login/oauth/access_token"))
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        body = urlencode(data).encode()
    else:
        require(host == "api.github.com" and bearer and api_route(method, path, data), "target")
        headers["Accept"] = "application/vnd.github+json"
        headers["Authorization"] = "Bearer " + bearer
        if data is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(data, ensure_ascii=False).encode()
    writing = bool(bearer) and method == "POST"
    conn = http.client.HTTPSConnection(host, timeout=10, context=ssl.create_default_context())
    try:
        conn.request(method, path, body=body, headers=headers)
        res = conn.getresponse()
        if res.status not in expected:
            if writing and res.status >= 500:
                raise Unavailable("unknown")
            raise Unavailable({401: "auth", 403: "denied", 404: "missing",
                               410: "disabled", 429: "denied"}.get(res.status, "refused"))
        if res.status == 204:
            return {}
        limit = 1024 * 1024
        raw = res.read(limit + 1)
        if len(raw) > limit:
            raise ValueError
        result = json.loads(raw)
        index = bool(bearer) and method == "GET" and "/issues?" in path and public_index(path)
        if not isinstance(result, list if index else dict):
            raise ValueError
        return result
    except (OSError, ValueError, RecursionError, http.client.HTTPException):
        raise Unavailable("unknown" if writing else "network") from None
    finally:
        conn.close()


def identity():
    email = p.cirno_author()
    require(email)
    uid, _, suffix = email.partition("+")
    login = suffix.split("@")[0]
    owner = p.destination().split("/")[-2]
    require(login.casefold() != owner.casefold())
    return int(uid), login, owner


def primary():
    # The publisher already validates the exact public project and remote syntax.
    return p.destination().rsplit("/", 1)[1].removesuffix(".git")


def projects():
    owner = identity()[2]
    name = primary()
    projects = {name.lower(): owner + "/" + name}
    # Optional manual-only project. Its real name is local and never a build input.
    path = c.ROOT / "github-user" / "private-project.json"
    if path.exists() or path.is_symlink():
        require(path.resolve() == path, "target")
        repo = load(path)
        require(isinstance(repo, str) and re.fullmatch(r"[a-zA-Z0-9_-][a-zA-Z0-9._-]{0,99}", repo)
                and repo.lower() != name.lower() and not repo.lower().endswith(".git"), "target")
        projects[repo.lower()] = owner + "/" + repo
    return projects


@dataclass(frozen=True)
class Target:
    name: str
    number: int
    private: bool


def target(row, name):
    full = row.get("full_name")
    require(full == name and full in projects().values(), "target")
    private = row.get("private")
    require(type(private) is bool and row.get("visibility") == ("private" if private else "public"), "target")
    require(type(row.get("id")) is int and row["id"] > 0, "target")
    return Target(full, row["id"], private)


def grant(raw):
    # Only short-lived device grants with a rotating refresh token are accepted.
    require(raw.get("token_type") == "bearer" and raw.get("scope") in ("", None))
    require(type(raw.get("expires_in")) is int and 60 < raw["expires_in"] <= 8 * 3600)
    require(type(raw.get("refresh_token_expires_in")) is int and raw["refresh_token_expires_in"] > 0)
    access, refresh = raw.get("access_token"), raw.get("refresh_token")
    require(isinstance(access, str) and re.fullmatch(r"ghu_[A-Za-z0-9_.-]+", access))
    require(isinstance(refresh, str) and re.fullmatch(r"ghr_[A-Za-z0-9_.-]+", refresh))
    now = int(time.time())
    return dict(access=access, refresh=refresh, expire=now + raw["expires_in"],
                renew_until=now + raw["refresh_token_expires_in"])


@contextlib.contextmanager
def locked(*, setup=False):
    folder = c.ROOT / "github-user"
    if setup:
        folder.mkdir(mode=0o700, exist_ok=True)
    require(folder.is_dir() and folder.resolve() == folder)
    st = folder.stat()
    require(st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700)
    fd = os.open(folder, os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield folder / "device.json"
    finally:
        os.close(fd)


def load(path):
    require(path.is_file() and not path.is_symlink())
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        require(stat.S_ISREG(st.st_mode) and st.st_uid == os.geteuid()
                and stat.S_IMODE(st.st_mode) == 0o600 and st.st_nlink == 1 and st.st_size <= 4096)
        return json.loads(f.read(4097))


def persist(path, config):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = f.name
        try:
            f.write(json.dumps(config).encode())
            f.flush()
            os.fsync(f.fileno())
            f.close()
            os.replace(tmp, path)
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(tmp)


def device_grant(client, notify):
    require(isinstance(client, str) and re.fullmatch(r"[A-Za-z0-9_.-]{4,80}", client))
    auth = request("github.com", "POST", "/login/device/code",
                   data=dict(client_id=client, scope="offline_access"))
    require(auth.get("verification_uri") == "https://github.com/login/device")
    require(re.fullmatch(r"[A-Z0-9]{4}-[A-Z0-9]{4}", auth["user_code"]))
    delay = max(5, int(auth["interval"]))
    deadline = time.monotonic() + min(int(auth["expires_in"]), 900)
    notify(auth["user_code"])
    while time.monotonic() + delay < deadline:
        time.sleep(delay)
        reply = request("github.com", "POST", "/login/oauth/access_token",
                        data=dict(client_id=client, device_code=auth["device_code"],
                                  grant_type="urn:ietf:params:oauth:grant-type:device_code"))
        if reply.get("error") == "slow_down":
            delay = max(delay + 5, int(reply.get("interval", 0)))
        elif reply.get("error") != "authorization_pending":
            return grant(reply)
    raise Unavailable("auth")


class Account:
    def __init__(self, credential):
        self._access = credential["access"]
        require(re.fullmatch(r"ghu_[A-Za-z0-9_.-]+", self._access))

    def get(self, path):
        return request("api.github.com", "GET", path, bearer=self._access)

    def inspect(self, app_id):
        """The GitHub account, installation owner, permissions and the configured repo IDs must agree."""
        uid, login, owner = identity()
        actor = self.get("/user")
        require(type(actor.get("id")) is int and actor["id"] == uid
                and actor.get("login") == login and actor.get("type") == "User")
        installations = self.get("/user/installations")
        require(installations.get("total_count") == 1 and len(installations["installations"]) == 1)
        app = installations["installations"][0]
        perms = app["permissions"]
        require(type(app_id) is int and app_id > 0 and type(app.get("app_id")) is int
                and app["app_id"] == app_id and app["account"].get("login") == owner
                and not app.get("suspended_at") and app["repository_selection"] == "selected")
        require(perms == {"issues": "write", "metadata": "read"})
        install = app["id"]
        require(type(install) is int and install > 0)
        repos = self.get(f"/user/installations/{install}/repositories")
        expected = projects()
        require(repos["total_count"] == len(expected) == len(repos["repositories"]))
        self.repos = {}
        for repo in repos["repositories"]:
            key = repo["name"].lower()
            require(key in expected and key not in self.repos)
            item = target(repo, expected[key])
            require(item.private == (key != primary().lower()), "target")
            self.repos[key] = item
        self.actor, self.login = uid, login
        self.installation = (app_id, install)
        return dict(user=uid, install=install, repositories={k:v.number for k,v in self.repos.items()})

    def issue_target(self, key):
        require(key in self.repos, "target")
        pinned = self.repos[key]
        row = self.get("/repos/" + pinned.name)
        require(target(row, pinned.name) == pinned, "target")
        require(row.get("has_issues") is True and row.get("archived") is False
                and row.get("disabled") is False, "disabled")
        return pinned

    def issue_titles(self, approved):
        require(approved == self.issue_target(primary().lower()) and approved.private is False, "target")
        for page in range(1, 21):
            rows = self.get(f"/repos/{approved.name}/issues?state=all&per_page=50&page={page}")
            require(isinstance(rows, list) and len(rows) <= 50, "network")
            for row in rows:
                require(isinstance(row, dict), "network")
                if "pull_request" in row:
                    continue
                require(type(row.get("number")) is int and row["number"] > 0
                        and isinstance(row.get("title"), str) and row["title"].strip(), "network")
                yield row["number"], row["title"]
            if len(rows) < 50:
                return
        # Never assume a partial list means the title is new.
        raise Unavailable("network")

    def create_issue(self, approved, title, body, check):
        key = approved.name.split("/")[-1].lower()
        require(self.issue_target(key) == approved, "target")
        check()
        row = request("api.github.com", "POST", "/repos/" + approved.name + "/issues",
                      bearer=self._access, data=dict(title=title, body=body), expected=(201,))
        number = row.get("number")
        require(type(number) is int and number > 0 and isinstance(row.get("user"), dict)
                and row["user"].get("id") == self.actor and row["user"].get("login") == self.login
                and row.get("title") == title and isinstance(row.get("body"), str)
                and row["body"].replace("\r\n", "\n") == body
                and row.get("html_url") == f"https://github.com/{approved.name}/issues/{number}", "unknown")
        return number


def connect(client, app_id, notify):
    """Interactive setup only. Installation and user authorization are separate operations."""
    require(type(app_id) is int and app_id > 0)
    identity()
    with locked(setup=True) as path:
        credential = device_grant(client, notify)
        fingerprint = Account(credential).inspect(app_id)
        persist(path, dict(client=client, app=app_id, binding=fingerprint, credential=credential))


@contextlib.contextmanager
def authorized():
    with locked() as path:
        config = load(path)
        auth = config["credential"]
        if time.time() + 120 >= auth["expire"]:
            require(time.time() + 60 < auth["renew_until"] and re.fullmatch(r"ghr_[A-Za-z0-9_.-]+", auth["refresh"]))
            payload = dict(client_id=config["client"], grant_type="refresh_token", refresh_token=auth["refresh"])
            auth = grant(request("github.com", "POST", "/login/oauth/access_token", data=payload))
            # GitHub consumes the old refresh token. Store the rotation before other network calls.
            persist(path, dict(config, credential=auth))
        account = Account(auth)
        require(account.inspect(config["app"]) == config["binding"])
        yield account


def main():
    if sys.argv[1:] != ["--connect"] or not sys.stdin.isatty() or not sys.stdout.isatty():
        raise SystemExit("仅限在受信主机的交互式终端使用 --connect。")
    os.umask(0o077)
    try:
        client = input("GitHub App Client ID > ").strip()
        app_id = int(input("GitHub App ID > ").strip())
        print("请核对专用应用、机器账号及指定仓库的授权范围。不要转发临时验证码。")
        connect(client, app_id, lambda code: print("打开 https://github.com/login/device 并输入", code))
        print("专用授权已核验并保存。管理台开关未变。")
    except Exception:
        raise SystemExit("授权未完成，请检查设备授权、账号、所选仓库和应用权限。") from None


if __name__ == "__main__":
    main()
