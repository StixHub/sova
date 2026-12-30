"""Only the operator's loopback page may operate their own reader."""

import threading

import httpx
import pytest
from test_owner_web import QR, TAB, Pipe


@pytest.fixture
def local(tmp_path):
    from connector import server as app
    from connector.control import Site

    (tmp_path / "index.html").write_text("<html><head></head><body>Сова</body></html>")
    assets = tmp_path / "assets"
    assets.mkdir()
    (assets / "app.js").write_text("ok")
    (tmp_path / ".env").write_text("private")
    (assets / "bad.js").symlink_to(tmp_path / ".env")
    pipes = []
    approvals = []

    def factory(start):
        pipes.append(Pipe(start))
        return pipes[-1]

    site = Site(factory, authorize=lambda value: approvals.append(value) or True)
    with app.server(tmp_path, 0, site) as s:
        task = threading.Thread(target=s.serve_forever, args=(0.01,), daemon=True)
        task.start()
        try:
            with httpx.Client(base_url=s.origin, trust_env=False) as c:
                yield (
                    c,
                    site,
                    pipes,
                    approvals,
                    {
                        "Origin": s.origin,
                        "Content-Type": "application/json",
                        "X-Sova-Tab": TAB,
                    },
                )
        finally:
            s.shutdown()
            task.join()
            site.close()


def test_no_proxy_no_public_login_no_secret_in_markup(local):
    c, site, pipes, approvals, h = local
    grant = site.new_launch()
    r = c.get("/connect")
    assert r.status_code == 200 and "Сова" in r.text and grant not in r.text
    assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert "form-action 'none'" in r.headers["content-security-policy"]
    assert "connect-src 'self'" in r.headers["content-security-policy"]
    assert "unsafe-eval" not in r.headers["content-security-policy"]
    assert r.headers["referrer-policy"] == "no-referrer"
    assert c.get("/assets/app.js").text == "ok"
    for path in (
        "/assets/bad.js",
        "/.env",
        "/assets/../.env",
        "/connect?code=x",
        "/api/state",
        "/private/claim",
        "/api/session",
        "/local/begin",
    ):
        r = c.get(path)
        assert r.status_code in {403, 404, 405} and "private" not in r.text
    assert c.get("/", headers={"host": "attacker.example.org"}).status_code == 403
    assert c.get("/", headers={"Origin": "https://portal.example.test"}).status_code == 403
    assert c.post("/private/begin", headers=h, json={}).status_code == 401
    assert not pipes and not approvals


def test_strict_browser_boundary_and_no_cors(local):
    c, site, pipes, approvals, h = local
    url = "/private/claim"
    data = {"grant": site.new_launch()}
    for alt in (
        {"Origin": "null"},
        {"Origin": "https://portal.example.test"},
        {"Host": "evil.example.org"},
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"X-Sova-Tab": "123"},
    ):
        r = c.post(url, headers=h | alt, json=data)
        assert r.status_code == 403 and "access-control-allow-origin" not in r.headers
    for omit in ["Origin", "X-Sova-Tab"]:
        assert (
            c.post(
                url, headers={k: v for k, v in h.items() if k != omit}, json=data
            ).status_code
            == 403
        )
    assert (
        c.post(
            url, headers=list(h.items()) + [("Origin", h["Origin"])], json=data
        ).status_code
        == 403
    )
    assert (
        c.post(
            url, headers=h | {"Content-Type": "text/plain"}, content="{}"
        ).status_code
        == 415
    )
    assert c.post(url, headers=h, content="x" * 2300).status_code == 413
    for bad in (b"{", b'{"grant":"a","grant":"b"}', b'{"value":"\xff"}'):
        assert c.post(url, headers=h, content=bad).status_code == 400
    assert c.post(url + "?x=1", headers=h, json=data).status_code == 404
    assert c.post(url, headers=h, json=data).json() == {"active": True}
    assert c.post(url, headers=h, json=data).status_code == 403
    assert not pipes and not approvals


def test_ssh_approval_is_restricted_to_confirmed_owners_browser(local):
    c, site, pipes, approvals, h = local

    def post(path, data=None):
        response = c.post("/private/" + path, json=data or {}, headers=h)
        assert response.headers["cache-control"] == "no-store"
        assert "set-cookie" not in response.headers
        return response

    ch = {"challenge": "f" * 64}
    assert post("authorize", ch).status_code == 401
    assert post("claim", {"grant": site.new_launch()}).status_code == 200
    assert post("authorize", ch).status_code == 409
    flow = {"flow": post("begin").json()["flow"]}
    pipes[0].events.append(QR)
    assert post("poll", flow).json()["matrix"] == QR["matrix"]
    assert post("authorize", ch).status_code == 409
    assert not approvals
    pipes[0].events.append({"status": "connected"})
    assert post("poll", flow).json() == {"status": "connected"}
    assert post("authorize", {"challenge": "X" * 64}).status_code == 400
    assert post("authorize", ch | {"url": "https://other.invalid"}).status_code == 400
    assert post("authorize", ch).json() == {"status": "approved"}
    assert approvals == [ch["challenge"]]
    assert post("logout").status_code == 200
    assert post("authorize", ch).status_code == 401
    assert len(approvals) == 1


@pytest.mark.parametrize("linked", [False, True])
def test_reopen_checks_the_reader_without_requesting_a_new_qr(local, linked):
    c, site, pipes, approvals, h = local

    def post(path, **data):
        return c.post("/private/" + path, json=data, headers=h)

    assert post("status").status_code == 401
    assert not pipes
    assert post("claim", grant=site.new_launch()).status_code == 200
    assert post("status", start=True).status_code == 400
    response = post("status").json()
    assert response["status"] == "checking" and len(pipes) == 1
    assert pipes[0].dialog.status == "checking"
    assert post("begin").status_code == 409
    assert post("status").status_code == 409
    assert post("authorize", challenge="c" * 64).status_code == 409
    flow = response["flow"]
    assert post("poll", flow=flow).json() == {"status": "checking"}
    outcome = {"status": "connected" if linked else "idle"}
    pipes[0].events.append(outcome)
    assert post("poll", flow=flow).json() == outcome
    assert not pipes[0].open and not approvals
    if linked:
        assert post("authorize", challenge="c" * 64).status_code == 200
        assert approvals == ["c" * 64]
        checking = post("status").json()
        assert post("authorize", challenge="d" * 64).status_code == 409
        pipes[-1].events.append({"status": "idle"})
        assert post("poll", flow=checking["flow"]).json() == {"status": "idle"}
        assert post("authorize", challenge="d" * 64).status_code == 409
    else:
        assert post("authorize", challenge="c" * 64).status_code == 409
        assert post("begin").json()["status"] == "starting"
        assert pipes[1].dialog.status == "starting"
        assert post("status").status_code == 409


def test_operator_bookmark_is_private_rotates_and_is_removed(tmp_path):
    import re

    from connector.control import Site
    from connector.server import Bookmark

    now = [1000]
    site = Site(clock=lambda: now[0])
    path = tmp_path / "client" / "Войти.html"

    def key():
        return re.search(r'/connect#([a-zA-Z0-9_-]{43})"', path.read_text())[1]

    with Bookmark(site, "http://127.0.0.1:8767", path) as link:
        assert path.stat().st_mode & 0o777 == 0o600
        assert path.parent.stat().st_mode & 0o777 == 0o700
        first = key()
        assert site.call(TAB, "claim", {"grant": first})[0] == 200
        link.refresh()
        second = key()
        assert second != first and site.call(TAB, "claim", {"grant": first})[0] == 403
        assert site.call(TAB, "check", {})[1]["active"]
        now[0] += 301
        link.refresh()
        assert key() != second and site.call(TAB, "claim", {"grant": second})[0] == 403
        assert site.call(TAB, "check", {})[1]["active"]
    assert not path.exists()
    assert site.call(TAB, "check", {})[0] == 401


def test_bookmark_never_overwrites_others_files(tmp_path):
    from connector.control import Site
    from connector.server import Bookmark

    path = tmp_path / "client" / "Войти.html"
    path.parent.mkdir(mode=0o700)
    path.write_text("owner-file")
    with (
        pytest.raises(FileExistsError),
        Bookmark(Site(), "http://127.0.0.1:8767", path),
    ):
        pytest.fail("unexpected entry")
    assert path.read_text() == "owner-file"


def test_personal_shortcut_follows_rotation_and_a_later_launch(tmp_path):
    from connector.control import Site
    from connector.server import Bookmark, shortcut

    folder = tmp_path / "Сова"
    for run in ("first", "second"):
        now = [1000]
        site = Site(clock=lambda clock=now: clock[0])
        target = tmp_path / ("sova-client-" + run) / "Вход в Сову.html"
        with Bookmark(site, "http://127.0.0.1:8767", target) as bookmark:
            path = shortcut(target, folder)
            assert path == folder / target.name
            assert path.is_symlink() and path.samefile(target)
            assert folder.stat().st_mode & 0o777 == 0o700
            assert shortcut(target, folder) == path
            old = path.stat().st_ino
            now[0] += 301
            bookmark.refresh()
            assert path.samefile(target) and old != path.stat().st_ino
        assert not path.exists()


def test_personal_shortcut_preserves_unrelated_files_and_avoids_public_folders(
    tmp_path,
):
    from connector.control import Site
    from connector.server import Bookmark, shortcut

    target = tmp_path / "sova-client-test" / "Вход в Сову.html"
    folder = tmp_path / "Сова"
    with Bookmark(Site(), "http://127.0.0.1:8767", target):
        folder.mkdir(mode=0o700)
        path = folder / target.name
        path.write_text("owner-file")
        with pytest.raises(FileExistsError):
            shortcut(target, folder)
        assert path.read_text() == "owner-file"
        path.unlink()
        path.symlink_to(tmp_path / "other")
        with pytest.raises(FileExistsError):
            shortcut(target, folder)
        assert path.readlink() == tmp_path / "other"
        path.unlink()
        folder.chmod(0o755)
        with pytest.raises(PermissionError):
            shortcut(target, folder)
        alias = tmp_path / "alias"
        alias.symlink_to(target.parent)
        with pytest.raises(PermissionError):
            shortcut(target, alias)
        assert not path.exists() and not path.is_symlink()
