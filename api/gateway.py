"""Participant 3 boundary. No LLM calls, worker or production queue in this package."""
import json
from pathlib import Path
from uuid import UUID

import httpx
from sqlalchemy import select

from .db import DevRecord, now, uid
from .security import fail


class RemoteGateway:
    def __init__(self, url, key):
        self.client = httpx.AsyncClient(base_url=url, headers={"Authorization": f"Bearer {key}"}, timeout=30)

    async def close(self):
        await self.client.aclose()

    async def call(self, method, path, user_id, payload=None, upload=None, request_id="", traceparent=""):
        headers = {"X-User-ID": user_id, "X-Request-ID": request_id}
        if traceparent:
            headers["traceparent"] = traceparent
        try:
            response = await self.client.request(method, "/internal/v1" + path, headers=headers,
                json=payload if upload is None else None,
                files={"file": (upload[0], upload[1], "application/octet-stream")} if upload else None)
        except httpx.HTTPError:
            fail(503, "execution_unavailable", "Сервис выполнения временно недоступен")
        if response.status_code >= 400:
            status = response.status_code if response.status_code in (400, 404, 409, 413, 422) else 502
            fail(status, "execution_error", "Сервис выполнения отклонил запрос")
        try:
            return response.json()
        except ValueError:
            fail(502, "invalid_gateway_response", "Сервис выполнения вернул некорректный ответ")


class LocalGateway:
    """Persistent UI development adapter. Tasks remain queued until cancelled; no fake answers."""
    def __init__(self, sessions, root):
        self.sessions, self.root = sessions, Path(root).resolve()

    async def close(self):
        pass

    async def call(self, method, path, user_id, payload=None, upload=None, request_id="", traceparent=""):
        payload = payload or {}
        parts = path.strip("/").split("/")
        with self.sessions.begin() as db:
            def rows(kind, parent=None):
                q = select(DevRecord).where(DevRecord.user_id == user_id, DevRecord.kind == kind)
                if parent is not None:
                    q = q.where(DevRecord.parent == parent)
                return db.scalars(q.order_by(DevRecord.created, DevRecord.id)).all()

            def get(record_id, kind):
                record = db.get(DevRecord, record_id)
                if not record or record.user_id != user_id or record.kind != kind:
                    fail(404, "not_found", "Объект не найден")
                if kind == "conversation" and json.loads(record.data).get("deleted_at"):
                    fail(404, "not_found", "Чат удалён")
                if kind == "task":
                    get(json.loads(record.data)["conversation_id"], "conversation")
                return record

            def data(record):
                return {"id": record.id, **json.loads(record.data)}

            def add(kind, values, parent=None):
                record = DevRecord(id=uid(), user_id=user_id, kind=kind, parent=parent, data=json.dumps(values))
                db.add(record)
                db.flush()
                return data(record)

            if parts == ["conversations"]:
                if method == "POST":
                    return add("conversation", {"title": payload["title"], "created_at": now(), "pinned": False})
                activity = {}
                for message in rows("message"):
                    timestamp = json.loads(message.data).get("created_at", message.created)
                    activity[message.parent] = max(activity.get(message.parent, 0), timestamp)
                chats = [data(r) for r in rows("conversation") if not json.loads(r.data).get("deleted_at")]
                for chat in chats:
                    chat["last_message_at"] = max(chat["created_at"], activity.get(chat["id"], 0))
                return sorted(chats, key=lambda chat: chat["last_message_at"])
            if len(parts) == 2 and parts[0] == "conversations":
                record = get(parts[1], "conversation")
                values = json.loads(record.data)
                if method == "PATCH":
                    values["title"] = payload["title"]
                    record.data = json.dumps(values)
                    return data(record)
                if method == "DELETE":
                    # Soft deletion keeps history intact but removes every public access path.
                    values["deleted_at"] = now()
                    record.data = json.dumps(values)
                    for task_record in rows("task"):
                        task = json.loads(task_record.data)
                        if task["conversation_id"] == record.id and task["status"] in ("queued", "running"):
                            task["status"] = "cancelled"
                            task_record.data = json.dumps(task)
                    return {"ok": True}
            if len(parts) == 3 and parts[0] == "conversations" and parts[2] == "pin" and method == "PATCH":
                record = get(parts[1], "conversation")
                values = json.loads(record.data)
                if payload["pinned"] and not values.get("pinned"):
                    values["pinned_at"] = now()
                elif not payload["pinned"]:
                    values.pop("pinned_at", None)
                values["pinned"] = payload["pinned"]
                record.data = json.dumps(values)
                return data(record)
            if len(parts) == 3 and parts[0] == "conversations" and parts[2] == "messages":
                get(parts[1], "conversation")
                if method == "GET":
                    return [data(r) for r in rows("message", parts[1])]
                attachments = []
                for file_id in dict.fromkeys(map(str, payload.get("file_ids", []))):
                    file = data(get(file_id, "file"))
                    attachments.append({"id": file["id"], "name": file["name"], "size": file["size"]})
                task = add("task", {"conversation_id": parts[1], "status": "queued", "result": None,
                    "error": None, "execution_available": False, "source": payload.get("source", "web")})
                add("message", {"role": "user", "content": payload["message"], "task_id": task["id"], "attachments": attachments,
                    "created_at": now()}, parts[1])
                return {"task_id": task["id"], "conversation_id": parts[1], "status": "queued", "execution_available": False}
            if parts[0] == "tasks" and len(parts) in (2, 3):
                record = get(parts[1], "task")
                task = data(record)
                if len(parts) == 3 and parts[2] == "cancel" and method == "POST":
                    if task["status"] in ("queued", "running"):
                        task["status"] = "cancelled"
                        record.data = json.dumps(task)
                return {"task_id": task.pop("id"), **task}
            if parts == ["files"]:
                if method == "GET":
                    return [data(r) for r in rows("file")]
                name, content = upload
                # The local adapter owns its root; filenames never become path components.
                UUID(user_id)
                file_id = uid()
                folder = self.root / user_id
                folder.mkdir(parents=True, exist_ok=True)
                (folder / file_id).write_bytes(content)
                return add("file", {"name": name, "size": len(content), "storage_id": file_id})
            fail(404, "not_found", "Операция не найдена")
