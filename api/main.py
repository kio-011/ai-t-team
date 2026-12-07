import asyncio
import base64
import hashlib
import hmac
import json
import logging
import re
import secrets
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlencode
from uuid import UUID

import httpx
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI, Request, Response, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError

from .config import Settings
from .db import (
    Base,
    Connection,
    Notification,
    OAuthState,
    PairCode,
    Reminder,
    Session,
    User,
    database,
    now,
    uid,
)
from .gateway import LocalGateway, RemoteGateway
from .limits import BodyLimitMiddleware, BodyTooLarge
from .reminders import scheduler
from .schemas import (
    ConversationInput,
    ConversationPinInput,
    ConversationRenameInput,
    Credentials,
    MessageInput,
    PairInput,
    ReminderInput,
    TimezoneInput,
)
from .security import digest, fail, password_hash, password_valid

STATIC = Path(__file__).parent / "static"
PREFIX = "/api/v1"
COOKIE = "nemo_session"
GOOGLE_SCOPE = "https://www.googleapis.com/auth/calendar.events"


def create_app(settings: Settings | None = None, gateway=None):
    settings = settings or Settings.from_env()
    if not settings.dev_mode and settings.backend != "integrated" and (not settings.gateway_url or not settings.gateway_key):
        raise RuntimeError("Set NEMO_GATEWAY_URL and NEMO_GATEWAY_KEY, or enable NEMO_DEV_MODE=true locally")
    if settings.database_url.startswith("sqlite:///var/"):
        Path("var").mkdir(exist_ok=True)
    engine, sessions = database(settings.database_url)
    if settings.dev_mode:
        Base.metadata.create_all(engine)
    if gateway is None:
        if settings.gateway_url:
            gateway = RemoteGateway(settings.gateway_url, settings.gateway_key)
        elif settings.backend == "integrated":
            from .integrated import IntegratedGateway
            gateway = IntegratedGateway(settings, sessions)
        else:
            gateway = LocalGateway(sessions, "var/files")

    @asynccontextmanager
    async def lifespan(app):
        job = None
        try:
            if hasattr(gateway, "start"):
                await gateway.start()
            job = asyncio.create_task(scheduler(sessions))
            yield
        finally:
            if job:
                job.cancel()
                with suppress(asyncio.CancelledError):
                    await job
            await gateway.close()
            engine.dispose()

    app = FastAPI(title="nemo", version="0.1.0", lifespan=lifespan)
    app.state.sessions, app.state.settings, app.state.gateway = sessions, settings, gateway
    app.add_middleware(BodyLimitMiddleware, upload_limit=settings.max_upload)
    attempts = defaultdict(deque)
    logger = logging.getLogger("nemo")
    if not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    logger.propagate = False

    def throttle(request, category):
        key = (request.client.host if request.client else "unknown", category)
        current = time.monotonic()
        for stale in list(attempts):
            if not attempts[stale] or attempts[stale][-1] < current - 60:
                del attempts[stale]
        bucket = attempts[key]
        while bucket and bucket[0] < current - 60:
            bucket.popleft()
        if len(bucket) >= 15:
            fail(429, "rate_limited", "Слишком много попыток. Повторите через минуту")
        bucket.append(current)

    @app.middleware("http")
    async def request_context(request, call_next):
        request.state.request_id = uid()
        incoming_trace = request.headers.get("traceparent", "")
        request.state.traceparent = incoming_trace if re.fullmatch(r"00-[0-9a-f]{32}-[0-9a-f]{16}-0[01]", incoming_trace) else "00-" + secrets.token_hex(16) + "-" + secrets.token_hex(8) + "-01"
        start = time.monotonic()
        if request.url.path.startswith(PREFIX) and request.method not in ("GET", "HEAD", "OPTIONS"):
            # A custom header prevents cross-origin form CSRF. No permissive CORS is enabled.
            if request.headers.get("X-Nemo-Client") != "1":
                return JSONResponse({"error": {"code": "csrf", "message": "Недопустимый источник запроса"}}, 403)
            origin = request.headers.get("origin")
            if origin and origin != settings.public_url:
                return JSONResponse({"error": {"code": "csrf", "message": "Недопустимый источник запроса"}}, 403)
        try:
            response = await call_next(request)
        except Exception as error:
            logger.error(json.dumps({"service": "nemo-api", "request_id": request.state.request_id,
                                    "event": "unhandled_error", "error_type": type(error).__name__}))
            response = JSONResponse({"error": {"code": "internal_error", "message": "Внутренняя ошибка сервера"}}, 500)
        response.headers["X-Request-ID"] = request.state.request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'self'; form-action 'self'"
        if request.url.path in ("/docs", "/redoc"):
            response.headers["Content-Security-Policy"] = "default-src 'self'; script-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; style-src 'self' https://cdn.jsdelivr.net 'unsafe-inline'; img-src 'self' data: https://fastapi.tiangolo.com; connect-src 'self'; frame-ancestors 'none'"
        if request.url.path.startswith((PREFIX, "/internal")):
            response.headers["Cache-Control"] = "no-store"
        logger.info(json.dumps({"timestamp": datetime.now(UTC).isoformat(), "service": "nemo-api",
            "level": "INFO", "request_id": request.state.request_id, "method": request.method,
            "trace_id": request.state.traceparent.split("-")[1],
            "user_id": getattr(request.state, "user_id", None),
            "route": request.scope.get("route").path if request.scope.get("route") else "static",
            "status": response.status_code, "duration_ms": round((time.monotonic() - start) * 1000)}))
        return response

    from starlette.exceptions import HTTPException

    @app.exception_handler(HTTPException)
    async def http_error(request, exc):
        detail = exc.detail if isinstance(exc.detail, dict) else {"code": "http_error", "message": str(exc.detail)}
        return JSONResponse({"error": detail, "request_id": request.state.request_id}, exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request, exc):
        # Never echo rejected input: it may contain a password or credentials.
        return JSONResponse({"error": {"code": "invalid_args", "message": "Проверьте поля запроса",
                            "fields": [".".join(map(str, e["loc"])) for e in exc.errors()]}}, 422)

    @app.exception_handler(IntegrityError)
    async def conflict(request, exc):
        return JSONResponse({"error": {"code": "conflict", "message": "Данные уже изменены. Обновите страницу"}}, 409)

    @app.exception_handler(BodyTooLarge)
    async def body_too_large(request, exc):
        return JSONResponse({"error": {"code": "body_too_large", "message": "Слишком большой запрос"}}, 413)

    def token_from(request):
        header = request.headers.get("Authorization", "")
        return header[7:] if header.startswith("Bearer ") else request.cookies.get(COOKIE, "")

    def current_user(request: Request):
        token = token_from(request)
        with sessions() as db:
            session = db.get(Session, digest(token)) if token else None
            if not session or session.expires <= now():
                fail(401, "unauthorized", "Войдите в аккаунт")
            user = db.get(User, session.user_id)
            request.state.source = "cli" if session.kind == "cli" else "web"
            request.state.user_id = user.id
            return user

    def user_data(user):
        return {"id": user.id, "username": user.username, "timezone": user.timezone}

    def new_session(db, user_id, kind):
        token = secrets.token_urlsafe(32)
        db.add(Session(token_hash=digest(token), user_id=user_id, kind=kind,
                       expires=now() + (86400 * 30 if kind == "cli" else 86400 * 7)))
        return token

    def cookie(response, token):
        response.set_cookie(COOKIE, token, httponly=True, secure=settings.secure_cookie,
                            samesite="lax", max_age=86400 * 7)

    @app.get(PREFIX + "/health")
    async def health():
        return {"status": "ok", "name": "nemo", "execution": getattr(gateway, "execution",
            "remote" if settings.gateway_url else "local-without-worker")}

    @app.post(PREFIX + "/auth/register", status_code=201)
    def register(payload: Credentials, request: Request, response: Response):
        throttle(request, "auth")
        with sessions.begin() as db:
            db.execute(delete(Session).where(Session.expires <= now()))
            if db.scalar(select(User).where(User.username == payload.username)):
                fail(409, "username_taken", "Имя пользователя уже занято")
            user = User(id=uid(), username=payload.username, password_hash=password_hash(payload.password))
            db.add(user)
            db.flush()
            cookie(response, new_session(db, user.id, "web"))
            result = user_data(user)
        return result

    @app.post(PREFIX + "/auth/login")
    def login(payload: Credentials, request: Request, response: Response):
        throttle(request, "auth")
        with sessions.begin() as db:
            user = db.scalar(select(User).where(User.username == payload.username))
            # Same expensive hash for an unknown username to reduce timing disclosure.
            valid = False
            if user:
                valid = password_valid(payload.password, user.password_hash)
            else:
                password_hash(payload.password)
            if not valid:
                fail(401, "invalid_credentials", "Неверное имя пользователя или пароль")
            cookie(response, new_session(db, user.id, "web"))
            return user_data(user)

    @app.post(PREFIX + "/auth/logout")
    def logout(request: Request, response: Response, user=Depends(current_user)):
        with sessions.begin() as db:
            db.execute(delete(Session).where(Session.token_hash == digest(token_from(request))))
        response.delete_cookie(COOKIE)
        return {"ok": True}

    @app.get(PREFIX + "/me")
    def me(user=Depends(current_user)):
        return user_data(user)

    @app.patch(PREFIX + "/me")
    def change_timezone(payload: TimezoneInput, user=Depends(current_user)):
        with sessions.begin() as db:
            stored = db.get(User, user.id)
            stored.timezone = payload.timezone
            return user_data(stored)

    @app.post(PREFIX + "/auth/cli/pair-code")
    def pair_code(request: Request, user=Depends(current_user)):
        throttle(request, "pair")
        code = secrets.token_urlsafe(24)
        with sessions.begin() as db:
            db.execute(delete(PairCode).where(PairCode.user_id == user.id))
            db.add(PairCode(code_hash=digest(code), user_id=user.id, expires=now() + 300))
        return {"code": code, "expires_in": 300}

    @app.post(PREFIX + "/auth/cli/pair")
    def pair(payload: PairInput, request: Request):
        throttle(request, "pair")
        with sessions.begin() as db:
            code = db.execute(delete(PairCode).where(PairCode.code_hash == digest(payload.code),
                PairCode.expires > now()).returning(PairCode.user_id)).scalar_one_or_none()
            if not code:
                fail(400, "invalid_pair_code", "Код недействителен или уже использован")
            return {"access_token": new_session(db, code, "cli"), "token_type": "bearer"}

    @app.delete(PREFIX + "/auth/cli/sessions")
    def revoke_cli(user=Depends(current_user)):
        with sessions.begin() as db:
            db.execute(delete(Session).where(Session.user_id == user.id, Session.kind == "cli"))
        return {"ok": True}

    async def forward(request, user, method, path, payload=None, upload=None):
        return await gateway.call(method, path, user.id, payload, upload, request.state.request_id, request.state.traceparent)

    @app.get(PREFIX + "/conversations")
    async def conversations(request: Request, user=Depends(current_user)):
        return await forward(request, user, "GET", "/conversations")

    @app.post(PREFIX + "/conversations", status_code=201)
    async def create_conversation(payload: ConversationInput, request: Request, user=Depends(current_user)):
        return await forward(request, user, "POST", "/conversations", payload.model_dump())

    @app.patch(PREFIX + "/conversations/{conversation_id}")
    async def rename_conversation(conversation_id: UUID, payload: ConversationRenameInput, request: Request, user=Depends(current_user)):
        return await forward(request, user, "PATCH", f"/conversations/{conversation_id}", payload.model_dump())

    @app.delete(PREFIX + "/conversations/{conversation_id}")
    async def delete_conversation(conversation_id: UUID, request: Request, user=Depends(current_user)):
        return await forward(request, user, "DELETE", f"/conversations/{conversation_id}")

    @app.patch(PREFIX + "/conversations/{conversation_id}/pin")
    async def pin_conversation(conversation_id: UUID, payload: ConversationPinInput, request: Request, user=Depends(current_user)):
        return await forward(request, user, "PATCH", f"/conversations/{conversation_id}/pin", payload.model_dump())

    @app.get(PREFIX + "/conversations/{conversation_id}/messages")
    async def messages(conversation_id: UUID, request: Request, user=Depends(current_user)):
        return await forward(request, user, "GET", f"/conversations/{conversation_id}/messages")

    @app.post(PREFIX + "/conversations/{conversation_id}/messages", status_code=202)
    async def send_message(conversation_id: UUID, payload: MessageInput, request: Request, user=Depends(current_user)):
        return await forward(request, user, "POST", f"/conversations/{conversation_id}/messages",
                             {**payload.model_dump(), "source": request.state.source})

    @app.get(PREFIX + "/tasks/{task_id}")
    async def task(task_id: UUID, request: Request, user=Depends(current_user)):
        return await forward(request, user, "GET", f"/tasks/{task_id}")

    @app.post(PREFIX + "/tasks/{task_id}/cancel")
    async def cancel(task_id: UUID, request: Request, user=Depends(current_user)):
        return await forward(request, user, "POST", f"/tasks/{task_id}/cancel")

    @app.get(PREFIX + "/files")
    async def files(request: Request, user=Depends(current_user)):
        return await forward(request, user, "GET", "/files")

    @app.post(PREFIX + "/files", status_code=201)
    async def upload(request: Request, file: UploadFile, user=Depends(current_user)):
        name = file.filename or "file"
        if name in (".", "..") or any(c in name for c in ("/", "\\", "\x00", ":")) or len(name) > 180:
            fail(400, "invalid_filename", "Недопустимое имя файла")
        content = await file.read(settings.max_upload + 1)
        await file.close()
        if len(content) > settings.max_upload:
            fail(413, "file_too_large", "Максимальный размер файла — 10 МБ")
        return await forward(request, user, "POST", "/files", upload=(name, content))

    def reminder_data(record):
        return {"id": record.id, "text": record.text, "due_at": datetime.fromtimestamp(record.due_at, UTC).isoformat(),
                "timezone": record.timezone, "recurrence": record.recurrence, "status": record.status}

    @app.get(PREFIX + "/reminders")
    def reminders(user=Depends(current_user)):
        with sessions() as db:
            return [reminder_data(r) for r in db.scalars(select(Reminder).where(Reminder.user_id == user.id).order_by(Reminder.due_at))]

    @app.post(PREFIX + "/reminders", status_code=201)
    def add_reminder(payload: ReminderInput, user=Depends(current_user)):
        if payload.due_at.timestamp() <= now():
            fail(422, "past_reminder", "Время напоминания должно быть в будущем")
        with sessions.begin() as db:
            record = Reminder(id=uid(), user_id=user.id, text=payload.text, due_at=int(payload.due_at.timestamp()),
                              timezone=payload.timezone, recurrence=payload.recurrence, status="active")
            db.add(record)
            return reminder_data(record)

    def owned_reminder(db, reminder_id, user):
        record = db.get(Reminder, str(reminder_id))
        if not record or record.user_id != user.id:
            fail(404, "not_found", "Напоминание не найдено")
        return record

    @app.patch(PREFIX + "/reminders/{reminder_id}")
    def edit_reminder(reminder_id: UUID, payload: ReminderInput, user=Depends(current_user)):
        if payload.due_at.timestamp() <= now():
            fail(422, "past_reminder", "Время напоминания должно быть в будущем")
        with sessions.begin() as db:
            record = owned_reminder(db, reminder_id, user)
            record.text, record.timezone, record.recurrence = payload.text, payload.timezone, payload.recurrence
            record.due_at, record.status = int(payload.due_at.timestamp()), "active"
            return reminder_data(record)

    @app.delete(PREFIX + "/reminders/{reminder_id}")
    def cancel_reminder(reminder_id: UUID, user=Depends(current_user)):
        with sessions.begin() as db:
            record = owned_reminder(db, reminder_id, user)
            record.status = "cancelled"
        return {"ok": True}

    @app.get(PREFIX + "/notifications")
    def notifications(user=Depends(current_user)):
        with sessions() as db:
            return [{"id": n.id, "text": n.text, "due_at": n.due_at} for n in db.scalars(
                select(Notification).where(Notification.user_id == user.id).order_by(Notification.due_at.desc()).limit(100))]

    def cipher():
        if not settings.encryption_key:
            fail(503, "calendar_not_configured", "Подключение календаря ещё не настроено")
        return Fernet(settings.encryption_key.encode())

    def service_user(user_id: UUID, request: Request):
        supplied = request.headers.get("Authorization", "")
        if not settings.internal_key or not hmac.compare_digest(supplied, "Bearer " + settings.internal_key):
            fail(401, "unauthorized", "Требуется сервисная авторизация")
        with sessions() as db:
            user = db.get(User, str(user_id))
            if not user:
                fail(404, "not_found", "Пользователь не найден")
            return user

    @app.get("/internal/v1/users/{user_id}/reminders")
    def service_reminders(user=Depends(service_user)):
        return reminders(user)

    @app.post("/internal/v1/users/{user_id}/reminders", status_code=201)
    def service_create_reminder(payload: ReminderInput, user=Depends(service_user)):
        return add_reminder(payload, user)

    @app.delete("/internal/v1/users/{user_id}/reminders/{reminder_id}")
    def service_cancel_reminder(reminder_id: UUID, user=Depends(service_user)):
        return cancel_reminder(reminder_id, user)

    def google_ready():
        if not settings.google_client_id or not settings.google_client_secret:
            fail(503, "calendar_not_configured", "Подключение Google Calendar ещё не настроено")
        cipher()

    @app.get(PREFIX + "/integrations")
    def integrations(user=Depends(current_user)):
        with sessions() as db:
            return {"google": {"configured": bool(settings.google_client_id and settings.google_client_secret and settings.encryption_key),
                               "connected": db.get(Connection, user.id) is not None},
                    "external_calendar": {"configured": bool(settings.external_calendar_url)}}

    @app.post(PREFIX + "/integrations/google/connect")
    def google_connect(request: Request, user=Depends(current_user)):
        google_ready()
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
        with sessions.begin() as db:
            db.execute(delete(OAuthState).where(OAuthState.expires <= now()))
            db.add(OAuthState(state_hash=digest(state), user_id=user.id, session_hash=digest(token_from(request)),
                              verifier=verifier, expires=now() + 600))
        params = {"client_id": settings.google_client_id, "redirect_uri": settings.public_url + PREFIX + "/integrations/google/callback",
                  "response_type": "code", "scope": GOOGLE_SCOPE, "access_type": "offline", "prompt": "consent",
                  "state": state, "code_challenge": challenge, "code_challenge_method": "S256"}
        return {"url": "https://accounts.google.com/o/oauth2/v2/auth?" + urlencode(params)}

    @app.get(PREFIX + "/integrations/google/callback")
    async def google_callback(request: Request, state: str, code: str = "", error: str = "", user=Depends(current_user)):
        google_ready()
        with sessions.begin() as db:
            saved = db.execute(delete(OAuthState).where(OAuthState.state_hash == digest(state),
                OAuthState.user_id == user.id, OAuthState.session_hash == digest(token_from(request)),
                OAuthState.expires > now()).returning(OAuthState.verifier)).scalar_one_or_none()
        if not saved:
            fail(400, "invalid_oauth_state", "Подключение устарело. Попробуйте ещё раз")
        if error or not code:
            return RedirectResponse("/?calendar=denied", status_code=303)
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                result = await client.post("https://oauth2.googleapis.com/token", data={
                    "grant_type": "authorization_code", "code": code, "client_id": settings.google_client_id,
                    "client_secret": settings.google_client_secret, "code_verifier": saved,
                    "redirect_uri": settings.public_url + PREFIX + "/integrations/google/callback"})
                result.raise_for_status()
                tokens = result.json()
        except (httpx.HTTPError, ValueError):
            fail(502, "oauth_exchange_failed", "Не удалось завершить подключение Google")
        if not tokens.get("access_token") or not tokens.get("refresh_token"):
            fail(502, "oauth_missing_tokens", "Google не предоставил постоянный доступ. Подключите календарь заново")
        tokens["expires_at"] = now() + int(tokens.get("expires_in", 3600))
        encrypted = cipher().encrypt(json.dumps(tokens).encode()).decode()
        with sessions.begin() as db:
            record = db.get(Connection, user.id)
            if record:
                record.credentials = encrypted
            else:
                db.add(Connection(user_id=user.id, credentials=encrypted))
        return RedirectResponse("/?calendar=connected", status_code=303)

    @app.delete(PREFIX + "/integrations/google")
    async def disconnect_google(user=Depends(current_user)):
        with sessions() as db:
            record = db.get(Connection, user.id)
            tokens = json.loads(cipher().decrypt(record.credentials.encode())) if record else None
        if tokens:
            try:
                async with httpx.AsyncClient(timeout=15) as client:
                    result = await client.post("https://oauth2.googleapis.com/revoke", data={"token": tokens.get("refresh_token", tokens["access_token"])})
                    if result.status_code not in (200, 400):
                        fail(502, "revoke_failed", "Google не подтвердил отключение. Повторите попытку")
            except httpx.HTTPError:
                fail(502, "revoke_failed", "Google временно недоступен. Повторите отключение")
        with sessions.begin() as db:
            db.execute(delete(Connection).where(Connection.user_id == user.id))
        return {"ok": True}

    @app.post("/internal/v1/users/{user_id}/google-credentials")
    async def google_credentials(user_id: UUID, request: Request):
        # Only participant 1's trusted server gets credentials, never the browser.
        supplied = request.headers.get("Authorization", "")
        if not settings.internal_key or not hmac.compare_digest(supplied, "Bearer " + settings.internal_key):
            fail(401, "unauthorized", "Требуется сервисная авторизация")
        with sessions() as db:
            record = db.get(Connection, str(user_id))
            if not record:
                fail(404, "calendar_disconnected", "Календарь не подключён")
            tokens = json.loads(cipher().decrypt(record.credentials.encode()))
        if tokens.get("expires_at", 0) <= now() + 60:
            try:
                async with httpx.AsyncClient(timeout=20) as client:
                    response = await client.post("https://oauth2.googleapis.com/token", data={
                        "grant_type": "refresh_token", "refresh_token": tokens["refresh_token"],
                        "client_id": settings.google_client_id, "client_secret": settings.google_client_secret})
                    response.raise_for_status()
                    refreshed = response.json()
                    if not refreshed.get("access_token"):
                        raise ValueError("Missing token")
                    tokens.update(refreshed)
                    tokens["expires_at"] = now() + int(tokens.get("expires_in", 3600))
            except (httpx.HTTPError, ValueError, KeyError):
                fail(502, "calendar_reconnect_required", "Обновите подключение календаря")
            with sessions.begin() as db:
                record = db.get(Connection, str(user_id))
                if not record:
                    fail(409, "calendar_disconnected", "Календарь отключён")
                record.credentials = cipher().encrypt(json.dumps(tokens).encode()).decode()
        return {"access_token": tokens["access_token"], "expires_at": tokens["expires_at"]}

    @app.get(PREFIX + "/external-calendar/events")
    async def external_calendar(user=Depends(current_user)):
        if not settings.external_calendar_url:
            fail(503, "calendar_not_configured", "Внешний календарь ещё не настроен")
        from icalendar import Calendar
        try:
            async with httpx.AsyncClient(timeout=15, follow_redirects=False) as client:
                async with client.stream("GET", settings.external_calendar_url) as response:
                    response.raise_for_status()
                    content = bytearray()
                    async for chunk in response.aiter_bytes():
                        content.extend(chunk)
                        if len(content) > 2 * 1024 * 1024:
                            fail(502, "calendar_too_large", "Слишком большой ответ календаря")
            calendar = Calendar.from_ical(bytes(content))
            events = []
            for event in calendar.walk("VEVENT")[:500]:
                start = event.decoded("DTSTART", None)
                end = event.decoded("DTEND", None)
                events.append({"id": str(event.get("UID", "")), "title": str(event.get("SUMMARY", "")),
                    "starts_at": start.isoformat() if start else None, "ends_at": end.isoformat() if end else None,
                    "recurrence": str(event.get("RRULE", "")), "location": str(event.get("LOCATION", ""))})
            return {"events": events, "updated_at": now()}
        except (httpx.HTTPError, ValueError):
            fail(502, "external_calendar_unavailable", "Не удалось прочитать внешний календарь")

    @app.get("/internal/v1/users/{user_id}/external-calendar/events")
    async def service_external_calendar(user=Depends(service_user)):
        return await external_calendar(user)

    @app.get("/")
    def index():
        return FileResponse(STATIC / "index.html")

    if getattr(gateway, "execution", "") == "integrated":
        from fastapi import HTTPException
        from pydantic import ValidationError

        from agent_core.contracts import ErrorInfo, ToolDefinition, ToolResult
        from integrations.participant4_tools import TOOLS

        def tool_handler(name):
            async def execute(arguments, context):
                context.check_cancelled()
                with sessions() as db:
                    user = db.get(User, context.user_id)
                if user is None:
                    return ToolResult(error=ErrorInfo("not_found", "Пользователь не найден"))
                try:
                    if name == "reminders_create":
                        data = add_reminder(ReminderInput.model_validate(arguments), user)
                    elif name == "reminders_list":
                        data = reminders(user)
                    elif name == "reminders_cancel":
                        data = cancel_reminder(UUID(arguments["reminder_id"]), user)
                    else:
                        data = await external_calendar(user)
                    return ToolResult(data=data)
                except HTTPException as exc:
                    detail = exc.detail
                    return ToolResult(error=ErrorInfo(detail["code"], detail["message"]))
                except (ValidationError, ValueError):
                    return ToolResult(error=ErrorInfo("invalid_args", "Проверьте параметры инструмента"))
            return execute

        for tool in TOOLS:
            gateway.registry.register(ToolDefinition(tool["name"], tool["description"],
                tool["parameters"], tool_handler(tool["name"])))

    app.mount("/assets", StaticFiles(directory=STATIC), name="assets")
    return app
