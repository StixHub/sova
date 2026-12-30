"""Same-origin Mini App factory. Run with uvicorn --factory --no-access-log."""

import json
import re
from datetime import UTC, date, datetime
from ipaddress import ip_address, ip_network
from pathlib import Path
from typing import Literal

import anyio
from fastapi import FastAPI, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import ConfigDict, Field
from starlette.concurrency import run_in_threadpool
from starlette.exceptions import HTTPException as StarletteError
from starlette.middleware.gzip import GZipMiddleware

from . import account_api, account_catalog, browser_login, conversations, folders
from .auth import LIFETIME, Sessions, _unique
from .config import Config
from .digests import releases_version
from .lifecycle import StaleCollection
from .settings import (
    DigestInput,
    DigestPermissionError,
    GrantInput,
    Id,
    Ids,
    Input,
    Preferences,
    ProviderChanged,
    ScopedInput,
    SettingsChanged,
    SettingsRepo,
    check_selection_versions,
)
from .store import ApprovalPeriodError
from .study_writer import Unavailable

OK = {"ok": True}


class ListCompression(GZipMiddleware):
    """Keep the repeated owner snapshots small. Never buffer the answer stream."""

    async def __call__(self, scope, receive, send):
        if (
            scope["type"] == "http"
            and scope["method"] == "GET"
            and scope["path"] in ("/api/state", "/api/catalog")
            and any(
                b"gzip" in (part.strip() for part in value.split(b","))
                for key, value in scope["headers"]
                if key == b"accept-encoding"
            )
        ):
            return await super().__call__(scope, receive, send)
        return await self.app(scope, receive, send)


class Launch(Input):
    model_config = ConfigDict(str_strip_whitespace=False)
    init_data: str = Field(max_length=16384, strict=True)
    embedded: bool = False


class BrowserLaunch(Input):
    model_config = ConfigDict(str_strip_whitespace=False)
    verifier: str = Field(pattern=r"^[a-f0-9]{64}$", strict=True)


class PreferencesRequest(Preferences):
    settings_version: str | None = Field(default=None, max_length=128)
    model_config_version: str | None = Field(default=None, max_length=128)


class SourceAction(Input):
    selection_version: str | None = Field(default=None, max_length=128)

    def viewed_version(self) -> str:
        if not self.selection_version:
            raise StaleCollection
        return self.selection_version


class Selection(SourceAction):
    dialog_id: Id
    topic_ids: Ids
    since: str
    label: str = Field(max_length=160)
    context: str = Field(max_length=4000)


class Question(ScopedInput):
    question: str = Field(min_length=1, max_length=4000)
    source_ids: Ids
    conversation_id: Id | None = None
    parent_turn_id: Id | None = None
    request_id: str | None = Field(default=None, max_length=64)


def _error(status, *, demo=False):
    detail = {
        400: "Проверьте данные запроса",
        401: (
            "Сессия демо истекла. Нажмите «Повторить», чтобы продолжить."
            if demo
            else "Откройте приложение заново через бота"
        ),
        403: "Доступ запрещён",
        404: "Запись не найдена",
        405: "Действие недоступно",
        409: "Настройки поставщика изменились. Проверьте получателя и подтвердите выбор ещё раз.",
        413: "Слишком большой запрос",
        415: "Ожидается JSON",
        422: "Проверьте заполненные поля",
        503: "Сервис временно недоступен",
    }.get(status, "Не удалось выполнить запрос")
    return JSONResponse(
        {"detail": detail}, status_code=status, headers={"Cache-Control": "no-store"}
    )


def _trusted(request, config, origin):
    headers = request.headers
    if len(headers.getlist("host")) != 1 or len(headers.getlist("origin")) > 1:
        return False
    host = headers["host"].lower()
    if config.home_key:
        if (
            "http://" + host != origin
            or request.url.scheme != "http"
            or not request.client
            or any(k.startswith(("x-forwarded-", "forwarded")) for k in headers)
            or len(headers.getlist("x-sova-browser")) > 1
        ):
            return False
        try:
            peer = ip_address(request.client.host)
        except ValueError:
            return False
        if not peer.is_loopback and not any(
            peer in ip_network(net)
            for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
        ):
            return False
    elif config.demo:
        suffix = "" if config.demo_port == 80 else f":{config.demo_port}"
        if (
            host not in {"127.0.0.1" + suffix, "localhost" + suffix}
            or request.url.scheme != "http"
            or not request.client
        ):
            return False
        try:
            peer = ip_address(request.client.host)
        except ValueError:
            return False
        if not peer.is_loopback and not (
            config.demo_docker
            and any(
                peer in ip_network(net)
                for net in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
            )
        ):
            return False
        origin = "http://" + host
    elif "https://" + host != origin or request.url.scheme != "https":
        return False
    if (request.method == "POST" or "origin" in headers) and headers.get(
        "origin"
    ) != origin:
        return False
    return (
        not request.url.path.startswith("/api/")
        or headers.get("sec-fetch-site", "same-origin") == "same-origin"
    )


def _day(s):
    if s and date.fromisoformat(s).isoformat() != s:
        raise ValueError
    return s or None


def create_app(config: Config | None = None, *, managed: bool = False) -> FastAPI:
    config = config or Config.from_env()
    origin = None if config.demo else config.api_origin()
    from .store import Store

    store = Store(config.db_path, demo=config.demo)
    remote_site = bool(config.installation and not config.home_key)
    if config.home_key or remote_site:
        from .home_reader import check_installation

        check_installation(store, config.owner_id)
    repo = SettingsRepo(store, config, authoritative=True)
    sessions = Sessions(config)
    repo.prune()
    if config.demo:
        from .demo import advance, seed

        seed(store)
    app = FastAPI(
        docs_url=None, redoc_url=None, openapi_url=None, redirect_slashes=False
    )
    if config.installation:
        app.add_middleware(ListCompression, minimum_size=4096, compresslevel=1)

    # Vite bundles the Telegram SDK locally. Inline styles are used by the
    # theme bridge and layout, while executable code comes only from this app.
    ancestors = (
        "'none'"
        if config.demo or config.home_key
        else "https://web.telegram.org https://webk.telegram.org https://webz.telegram.org"
    )
    policy = (
        "default-src 'none'; script-src 'self'; connect-src 'self'; "
        "style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src 'self'; "
        "base-uri 'none'; form-action 'none'; object-src 'none'; "
        f"frame-ancestors {ancestors}"
    )

    @app.middleware("http")
    async def boundary(request: Request, call_next):
        if not _trusted(request, config, origin):
            return _error(403)
        if remote_site:
            if request.url.path == "/connect" or request.url.path.startswith(
                "/api/browser/"
            ):
                return _error(404)
            if request.url.path in (
                "/api/account/begin",
                "/api/account/check",
                "/api/account/cancel",
            ):
                return _error(403)
        if request.url.path.startswith("/api/"):
            if request.method not in ("GET", "POST"):
                return _error(405)
            if request.method == "POST":
                if (
                    request.headers.get("content-type", "")
                    .split(";")[0]
                    .strip()
                    .lower()
                    != "application/json"
                ):
                    return _error(415)
                if request.url.query:
                    return _error(400)
                try:
                    bulk = re.fullmatch(
                        r"/api/(?:sources/batch|(?:folders|digests)(?:/[^/]+)?|preview|ask)",
                        request.url.path,
                    )
                    limit = 1048576 if bulk else 65536
                    if int(request.headers.get("content-length", 0)) > limit:
                        return _error(413)
                    body = bytearray()
                    async for chunk in request.stream():
                        if len(body) + len(chunk) > limit:
                            return _error(413)
                        body.extend(chunk)
                    parsed = json.loads(body.decode(), object_pairs_hook=_unique)
                    if not isinstance(parsed, dict):
                        return _error(422)
                    # Reject lone surrogate escapes before they reach SQLite.
                    json.dumps(parsed, ensure_ascii=False, allow_nan=False).encode()
                    request._body = bytes(body)
                except (ValueError, RecursionError):
                    return _error(400)
            if config.home_key:
                # HTTP loopback cookies would be shared with every port. Only
                # the approved tab carries the per-session capability.
                request.state.browser_token = request.headers.get("x-sova-browser")
                request.state.name = await run_in_threadpool(
                    sessions.resolve, request.state.browser_token
                )
            else:
                request.state.browser_token = request.cookies.get(sessions.cookie)
                request.state.name = await run_in_threadpool(
                    sessions.resolve_cookies, request.headers.getlist("cookie")
                )
            if (
                request.state.name is None
                and request.url.path != "/api/session"
                and not (not config.demo and request.url.path == "/api/browser/login")
            ):
                return _error(401, demo=config.demo)
        try:
            response = await call_next(request)
        except Exception:  # noqa: BLE001
            # Never include upstream exceptions, provider URLs or payloads in HTTP logs.
            return _error(500)
        response.headers.update(
            {
                "Cache-Control": "no-store",
                "Referrer-Policy": "no-referrer",
                "Content-Security-Policy": policy,
                "X-Content-Type-Options": "nosniff",
            }
        )
        if request.url.path == "/connect":
            response.headers["Content-Security-Policy"] = policy.replace(
                f"frame-ancestors {ancestors}", "frame-ancestors 'none'"
            )
        return response

    @app.exception_handler(StarletteError)
    def http_error(request, exc):
        return _error(exc.status_code)

    @app.exception_handler(RequestValidationError)
    @app.exception_handler(ValueError)
    def invalid(request, exc):
        return _error(422)

    @app.exception_handler(ProviderChanged)
    def changed(request, exc):
        return _error(409)

    @app.exception_handler(conversations.Conflict)
    def stale_conversation(request, exc):
        return JSONResponse(
            {"detail": "Обновите историю или начните новый диалог."}, status_code=409
        )

    @app.exception_handler(SettingsChanged)
    def stale_settings(request, exc):
        return JSONResponse(
            {
                "detail": "Настройки изменились. Откройте настройки заново и проверьте значения."
            },
            status_code=409,
        )

    @app.exception_handler(StaleCollection)
    def stale_source(request, exc):
        return JSONResponse(
            {
                "detail": "Источник или разрешения изменились. Откройте выбор источника заново."
            },
            status_code=409,
        )

    @app.exception_handler(ApprovalPeriodError)
    @app.exception_handler(DigestPermissionError)
    def permission_detail(request, exc):
        return JSONResponse({"detail": str(exc)}, status_code=403)

    @app.exception_handler(PermissionError)
    def forbidden(request, exc):
        return _error(403)

    @app.exception_handler(KeyError)
    def missing(request, exc):
        return _error(404)

    @app.post("/api/session")
    def session(data: Launch, request: Request, response: Response):
        name = request.state.name
        if name is None or data.init_data:
            embedded = data.embedded and not config.demo
            token, name = sessions.login(data.init_data, embedded=embedded)
            response.set_cookie(
                sessions.frame_cookie if embedded else sessions.cookie,
                token,
                httponly=True,
                secure=not config.demo,
                samesite="none" if embedded else "strict",
                max_age=LIFETIME,
                path="/",
            )
            if embedded:
                # Python 3.13 SimpleCookie lacks Partitioned. This endpoint
                # produces exactly one Set-Cookie with a server-generated value.
                response.headers["set-cookie"] += "; Partitioned"
        return {"mode": config.mode, "name": name}

    @app.post("/api/browser/login")
    def browser_session(data: BrowserLaunch, response: Response):
        token = browser_login.redeem(sessions, data.verifier)
        if config.home_key:
            return {"ok": True, "session": token}
        response.set_cookie(
            sessions.cookie,
            token,
            httponly=True,
            secure=True,
            samesite="strict",
            max_age=LIFETIME,
            path="/",
        )
        return OK

    @app.post("/api/browser/logout")
    def logout(data: Input, request: Request, response: Response):
        if not browser_login.is_browser(
            sessions, request.state.browser_token, logout=True
        ):
            raise PermissionError
        if config.home_key:
            return OK
        response.delete_cookie(
            sessions.cookie, secure=True, httponly=True, samesite="strict", path="/"
        )
        return OK

    @app.get("/api/state")
    def state(request: Request):
        extra = {}
        if config.study_proxy and store.study_archive():
            from .study_writer import EFFORT, MODEL

            extra["study_writer"] = (
                {"model": "ИИ Совы"}
                if managed
                else {
                    "model": MODEL,
                    "effort": EFFORT,
                    "origin": config.study_proxy.rstrip("/").removesuffix("/v1"),
                }
            )
        if config.home_key or remote_site:
            from .home_bot import availability

            extra["home_notifications"] = availability(store)
            if config.installation:
                from . import home_usage
                from .home_schedule import summary

                extra["home_setup"] = config.installation.summary(managed=managed)
                extra["home_scheduler"] = summary(repo)
                extra["home_usage"] = home_usage.status(config.installation)
                extra["home_usage"]["worker"] = home_usage.alive(
                    store.path.with_name("review.live"), config.installation.revision
                )
        if config.demo and store.connected():
            advance(store)
        prefs, settings_version = repo.settings_snapshot()
        return {
            **extra,
            "mode": config.mode,
            "browser_session": browser_login.is_browser(
                sessions, request.state.browser_token
            ),
            "name": request.state.name,
            "connected": store.connected(),
            "study_archive": store.study_archive(),
            "account_catalog": account_catalog.snapshot(store),
            "folders": folders.snapshot(repo),
            "sources": repo.state_sources(),
            "conversations_version": conversations.version(repo),
            "digests": repo.digests(),
            "releases_version": releases_version(repo),
            "settings": prefs,
            "settings_version": settings_version,
            "grants": repo.configured_grants(),
            "model_origin": None if managed else config.model_origin,
            "model_config_version": repo.model_config_version,
            "embedding_model": None
            if managed
            else config.embedding_model or config.model_name or None,
            "now": datetime.now(UTC).isoformat(),
        }

    @app.get("/api/catalog")
    def catalog():
        return store.catalog()

    def reconcile():
        repo.cleanup_cursors()
        repo.digests()

    @app.post("/api/sources")
    def select(data: Selection):
        if not _day(data.since):
            raise ValueError
        source = store.select(
            data.model_dump(exclude={"selection_version"}),
            generation=data.viewed_version(),
        )
        reconcile()
        return repo.source_permissions([source])[0]

    @app.post("/api/sources/{source_id}/{action}")
    def action(
        source_id: Id, action: Literal["pause", "resume", "delete"], data: SourceAction
    ):
        store.action(source_id, action, generation=data.viewed_version())
        reconcile()
        return OK

    @app.get("/api/search")
    def search(
        q: str = "",
        source_id: Id | None = None,
        topic_id: Id | None = None,
        since: str | None = None,
        until: str | None = None,
    ):
        if len(q) > 500 or (since and until and since > until):
            raise ValueError
        from .answers import search as search_answers

        rows = search_answers(
            repo,
            q,
            source_ids=[source_id] if source_id else None,
            topic_id=topic_id,
            since=_day(since),
            until=_day(until),
        )
        if rows and (
            not store.evidence_valid(rows)
            or any(
                (source_id and row["source_id"] != source_id)
                or (topic_id and row["topic_id"] != topic_id)
                or (since and row["sent_at"][:10] < since)
                or (until and row["sent_at"][:10] > until)
                for row in rows
            )
        ):
            raise PermissionError
        return rows

    @app.get("/api/messages/{source_id}/{message_id}")
    def message(source_id: Id, message_id: Id):
        row = store.message(source_id, message_id)
        context = store.context(source_id, message_id)
        if not store.evidence_valid([row, *context]):
            raise PermissionError
        return {"message": row, "context": context}

    def valid(answer, *, release=False):
        rows = answer["sources"]
        if not config.demo and answer["mode"] == "demo":
            return False
        if release:
            active = {
                s["id"]
                for s in store.sources()
                if s["status"] not in ("paused", "blocked")
            }
            if any(row["source_id"] not in active for row in rows):
                return False
        return not rows or store.evidence_valid(rows)

    @app.get("/api/conversations")
    def conversations_list():
        return conversations.listing(repo)

    @app.get("/api/conversations/{conversation_id}")
    def conversation(conversation_id: Id):
        return conversations.detail(repo, conversation_id)

    @app.post("/api/conversations/{conversation_id}/delete")
    def delete_conversation(conversation_id: Id, data: Input):
        conversations.delete(repo, conversation_id)
        return OK

    @app.post("/api/conversations/clear")
    def clear_conversations(data: Input):
        conversations.delete(repo)
        return OK

    def streamed(request, submit):
        # The sync generation worker and HTTP reader rendezvous for each
        # frame. Bound memory, keep polling responsive and never log prompts.
        async def frames():
            channel, messages = anyio.create_memory_object_stream(0)
            token = request.state.browser_token
            cookies = request.headers.getlist("cookie")

            def send(payload):
                name = (
                    sessions.resolve(token)
                    if config.home_key
                    else sessions.resolve_cookies(cookies)
                )
                if name is None:
                    raise StarletteError(401)
                anyio.from_thread.run(channel.send, payload)

            def generate():
                try:
                    result = submit(
                        on_progress=lambda d: send(
                            {"type": "draft", "text": d["plain"]}
                        )
                    )
                    send({"type": "final", "answer": result})
                    return
                except (conversations.Conflict, StaleCollection):
                    status = 409
                except StarletteError as e:
                    status = e.status_code
                except Unavailable:
                    status = 503
                except KeyError:
                    status = 404
                except PermissionError:
                    status = 403
                except ValueError:
                    status = 422
                except Exception:  # noqa: BLE001 - never echo writer or source data
                    status = 500
                anyio.from_thread.run(channel.send, {"type": "error", "status": status})

            async def produce():
                async with channel:
                    try:
                        await anyio.to_thread.run_sync(generate, abandon_on_cancel=True)
                    except (anyio.ClosedResourceError, anyio.BrokenResourceError):
                        pass

            async with anyio.create_task_group() as group, messages:
                group.start_soon(produce)
                async for frame in messages:
                    yield (
                        json.dumps(
                            frame, ensure_ascii=False, separators=(",", ":")
                        ).encode()
                        + b"\n"
                    )

        return StreamingResponse(
            frames(),
            media_type="application/x-ndjson",
            headers={"X-Accel-Buffering": "no"},
        )

    @app.post("/api/ask")
    def question(data: Question, request: Request):
        from .answers import ask

        if data.model_fields_set & {"conversation_id", "request_id", "parent_turn_id"}:
            if "conversation_id" not in data.model_fields_set or not data.request_id:
                raise ValueError
            from functools import partial

            submit = partial(
                conversations.submit,
                repo,
                data.question,
                data.source_ids,
                data.conversation_id,
                data.request_id,
                selection_versions=data.selection_versions,
                parent_turn_id=data.parent_turn_id
                if "parent_turn_id" in data.model_fields_set
                else conversations.UNSPECIFIED_PARENT,
            )
            if request.headers.get("accept") == "application/x-ndjson":
                return streamed(request, submit)
            return submit()
        if data.selection_versions is not None:
            with store._db() as db:
                check_selection_versions(db, data.source_ids, data.selection_versions)
                if any(not repo._source(db, sid, "read") for sid in data.source_ids):
                    raise PermissionError
            answer = ask(
                repo,
                data.question,
                data.source_ids or None,
                selection_versions=data.selection_versions,
            )
            with store._db() as db:
                check_selection_versions(db, data.source_ids, data.selection_versions)
        else:
            if any(not store.allowed(s, "read") for s in data.source_ids):
                raise PermissionError
            answer = ask(repo, data.question, data.source_ids or None)
        if not valid(answer) or any(
            data.source_ids and r["source_id"] not in data.source_ids
            for r in answer["sources"]
        ):
            raise PermissionError
        return answer

    @app.post("/api/new")
    def new(data: Input):
        from .answers import reset_legacy

        reset_legacy(repo)
        return OK

    @app.post("/api/digests")
    def create_digest(data: DigestInput):
        return repo.save_digest(data)

    @app.post("/api/digests/{digest_id}")
    def update_digest(digest_id: Id, data: DigestInput):
        return repo.save_digest(data, digest_id)

    @app.post("/api/digests/{digest_id}/delete")
    def delete_digest(digest_id: Id, data: Input):
        repo.delete_digest(digest_id)
        return OK

    @app.post("/api/preview")
    def preview_digest(data: DigestInput):
        from .digests import preview

        repo.validate_digest(data)
        answer = preview(repo, data)
        if data.selection_versions is not None:
            with store._db() as db:
                check_selection_versions(db, data.source_ids, data.selection_versions)
        if not valid(answer, release=True) or any(
            r["source_id"] not in data.source_ids for r in answer["sources"]
        ):
            raise PermissionError
        return answer

    @app.get("/api/history")
    def releases():
        from .digests import history

        return [
            r
            for r in history(repo)
            if (config.demo or r["status"] != "demo")
            and (
                r["answer"]["sources"]
                or (
                    config.installation
                    and r["status"] == "checked"
                    and r["answer"]["mode"] == "archive"
                )
            )
            and valid(r["answer"], release=True)
        ]

    @app.post("/api/settings")
    def settings(data: PreferencesRequest):
        return repo.update_settings(
            data.model_dump(exclude={"model_config_version", "settings_version"}),
            settings_version=data.settings_version,
            model_config_version=data.model_config_version,
        )

    @app.post("/api/grants")
    def grant(data: GrantInput):
        return repo.grant(data.model_dump())

    @app.post("/api/grants/{grant_id}/revoke")
    def revoke(grant_id: Id, data: Input):
        repo.revoke(grant_id)
        return OK

    @app.post("/api/disconnect")
    def disconnect(data: Input):
        store.set_connected(False)
        reconcile()
        return OK

    @app.post("/api/erase")
    def erase(data: Input):
        from .answers import reset

        store.erase()
        reset(repo)
        repo.cleanup_cursors()
        repo.erase()
        repo.prune()
        if not config.demo:
            sessions.clear()
        return OK

    @app.post("/api/demo/reset")
    def reset_demo(data: Input):
        if not config.demo:
            raise PermissionError
        erase(data)
        seed(store)
        return OK

    account_api.mount(app, store, home=bool(config.home_key))
    folders.mount(app, repo)
    dist = Path(__file__).resolve().parents[1] / "web" / "dist"
    if dist.is_dir():
        if not config.demo:

            @app.get("/connect")
            def web_connect():
                if config.setup_port:
                    html = (dist / "index.html").read_bytes()
                    marker = f'<meta name="sova-setup" content="{config.setup_port}">'.encode()
                    return Response(
                        html.replace(b"</head>", marker + b"</head>"),
                        media_type="text/html",
                    )
                return FileResponse(dist / "index.html")

        app.mount("/", StaticFiles(directory=dist, html=True))
    return app
