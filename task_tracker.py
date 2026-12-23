"""Simple Student Task Tracker website using Python's built-in http.server."""

from __future__ import annotations

import argparse
import json
import os
import threading
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

VALID_PRIORITIES = ("High", "Medium", "Low")
PRIORITY_MAP = {p.lower(): p for p in VALID_PRIORITIES}
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_STORAGE = BASE_DIR / "tasks.json"


def normalize_priority(priority: str) -> str:
    """Validate and normalize a priority string to High, Medium, or Low."""
    cleaned = priority.strip().lower()
    if cleaned not in PRIORITY_MAP:
        raise ValueError(
            f"Invalid priority '{priority}'. Choose from: {', '.join(VALID_PRIORITIES)}."
        )
    return PRIORITY_MAP[cleaned]


def validate_due_date(due_date: str) -> str:
    """Validate due_date as YYYY-MM-DD (or empty string if omitted)."""
    cleaned = due_date.strip()
    if not cleaned:
        return ""
    try:
        datetime.strptime(cleaned, "%Y-%m-%d")
    except ValueError as exc:
        raise ValueError(f"Invalid due date '{due_date}'. Expected format: YYYY-MM-DD.") from exc
    return cleaned


class TaskTracker:
    """Manages student tasks with JSON file persistence."""

    def __init__(self, storage_path: str | Path = DEFAULT_STORAGE) -> None:
        self.storage_path = Path(storage_path)
        self._lock = threading.Lock()
        self.tasks: list[dict[str, Any]] = self._load_tasks()

    def _load_tasks(self) -> list[dict[str, Any]]:
        if not self.storage_path.exists():
            return []
        raw = self.storage_path.read_text(encoding="utf-8").strip()
        if not raw:
            return []
        data = json.loads(raw)
        if not isinstance(data, list):
            raise ValueError("Task storage file must contain a JSON list.")
        return data

    def save_tasks(self) -> None:
        """Persist current tasks to the JSON storage file."""
        self.storage_path.parent.mkdir(parents=True, exist_ok=True)
        self.storage_path.write_text(json.dumps(self.tasks, indent=2), encoding="utf-8")

    def _next_id(self) -> int:
        if not self.tasks:
            return 1
        return max(int(task["id"]) for task in self.tasks) + 1

    def _find_task(self, task_id: int) -> dict[str, Any]:
        for task in self.tasks:
            if task["id"] == task_id:
                return task
        raise LookupError(f"Task with ID {task_id} not found.")

    def add_task(
        self,
        title: str,
        priority: str = "Medium",
        due_date: str = "",
    ) -> dict[str, Any]:
        """Create a new task, persist it, and return the task dict."""
        cleaned_title = title.strip()
        if not cleaned_title:
            raise ValueError("Task title cannot be empty.")

        normalized_priority = normalize_priority(priority)
        validated_due_date = validate_due_date(due_date)

        with self._lock:
            task: dict[str, Any] = {
                "id": self._next_id(),
                "title": cleaned_title,
                "priority": normalized_priority,
                "due_date": validated_due_date,
                "completed": False,
            }
            self.tasks.append(task)
            self.save_tasks()
            return dict(task)

    def search_tasks(
        self,
        keyword: str = "",
        priority: str | None = None,
        completed: bool | None = None,
    ) -> list[dict[str, Any]]:
        """Return tasks filtered by optional keyword, priority, and completion status."""
        target_priority = normalize_priority(priority) if priority and priority.strip() else None
        cleaned_keyword = keyword.strip().lower()

        with self._lock:
            results = [dict(t) for t in self.tasks]

        if target_priority is not None:
            results = [t for t in results if t["priority"] == target_priority]
        if completed is not None:
            results = [t for t in results if bool(t["completed"]) is completed]
        if cleaned_keyword:
            results = [t for t in results if cleaned_keyword in t["title"].lower()]
        return results

    def toggle_task(self, task_id: int, completed: bool | None = None) -> dict[str, Any]:
        """Toggle or explicitly set a task's completion status."""
        with self._lock:
            task = self._find_task(task_id)
            task["completed"] = (not bool(task["completed"])) if completed is None else bool(completed)
            self.save_tasks()
            return dict(task)

    def delete_task(self, task_id: int) -> dict[str, Any]:
        """Delete a task by ID, persist changes, and return the removed task."""
        with self._lock:
            task = self._find_task(task_id)
            self.tasks.remove(task)
            self.save_tasks()
            return dict(task)


def _parse_status_param(status_value: str | None) -> bool | None:
    if status_value is None or not status_value.strip():
        return None
    cleaned = status_value.strip().lower()
    if cleaned in ("done", "complete", "completed", "true"):
        return True
    if cleaned in ("todo", "pending", "incomplete", "false"):
        return False
    raise ValueError("Invalid status filter. Use 'done' or 'todo'.")


def make_handler(tracker: TaskTracker, static_dir: Path = BASE_DIR) -> type[BaseHTTPRequestHandler]:
    """Create a request handler class bound to the given TaskTracker and static directory."""

    class TaskTrackerHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return

        def _send_json(self, status: HTTPStatus, payload: dict[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _send_file(self, filename: str, content_type: str) -> None:
            file_path = static_dir / filename
            if not file_path.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": f"{filename} not found."})
                return
            body = file_path.read_bytes()
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json_body(self) -> dict[str, Any]:
            length_header = self.headers.get("Content-Length", "0")
            try:
                length = int(length_header)
            except ValueError as exc:
                raise ValueError("Invalid Content-Length header.") from exc
            if length == 0:
                return {}
            raw = self.rfile.read(length)
            try:
                data = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                raise ValueError("Request body must be valid JSON.") from exc
            if not isinstance(data, dict):
                raise ValueError("JSON body must be an object.")
            return data

        def _extract_task_id(self, path: str) -> int | None:
            prefix = "/api/tasks/"
            if not path.startswith(prefix):
                return None
            raw_id = path[len(prefix):].strip("/")
            if not raw_id or "/" in raw_id:
                return None
            try:
                return int(raw_id)
            except ValueError as exc:
                raise ValueError("Task ID must be an integer.") from exc

        def do_GET(self) -> None:
            parsed = urlparse(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                self._send_file("index.html", "text/html; charset=utf-8")
                return
            if path == "/style.css":
                self._send_file("style.css", "text/css; charset=utf-8")
                return
            if path == "/api/tasks":
                try:
                    params = parse_qs(parsed.query)
                    keyword = params.get("q", [""])[0]
                    priority = params.get("priority", [None])[0]
                    completed = _parse_status_param(params.get("status", [None])[0])
                    tasks = tracker.search_tasks(
                        keyword=keyword,
                        priority=priority,
                        completed=completed,
                    )
                    self._send_json(HTTPStatus.OK, {"tasks": tasks})
                except ValueError as err:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})

        def do_POST(self) -> None:
            parsed = urlparse(self.path)
            if parsed.path != "/api/tasks":
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})
                return
            try:
                body = self._read_json_body()
                title = str(body.get("title", ""))
                priority = str(body.get("priority") or "Medium")
                due_date = str(body.get("due_date") or "")
                task = tracker.add_task(title=title, priority=priority, due_date=due_date)
                self._send_json(HTTPStatus.CREATED, {"task": task})
            except ValueError as err:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})

        def do_PATCH(self) -> None:
            parsed = urlparse(self.path)
            try:
                task_id = self._extract_task_id(parsed.path)
                if task_id is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})
                    return
                body = self._read_json_body()
                completed = body.get("completed")
                if completed is not None and not isinstance(completed, bool):
                    raise ValueError("'completed' must be a boolean.")
                task = tracker.toggle_task(task_id, completed=completed)
                self._send_json(HTTPStatus.OK, {"task": task})
            except ValueError as err:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})
            except LookupError as err:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(err)})

        def do_DELETE(self) -> None:
            parsed = urlparse(self.path)
            try:
                task_id = self._extract_task_id(parsed.path)
                if task_id is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found."})
                    return
                deleted = tracker.delete_task(task_id)
                self._send_json(HTTPStatus.OK, {"deleted": deleted})
            except ValueError as err:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(err)})
            except LookupError as err:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": str(err)})

    return TaskTrackerHandler


def run_server(
    host: str = "127.0.0.1",
    port: int = 8000,
    storage_path: str | Path = DEFAULT_STORAGE,
) -> None:
    """Start the Student Task Tracker HTTP server."""
    tracker = TaskTracker(storage_path=storage_path)
    handler = make_handler(tracker, static_dir=BASE_DIR)
    server = ThreadingHTTPServer((host, port), handler)
    print(f"Serving Student Task Tracker at http://{host}:{port}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Student Task Tracker Web Server")
    parser.add_argument("--host", default="127.0.0.1", help="Host to bind (default: 127.0.0.1)")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8000")),
        help="Port to listen on (default: 8000)",
    )
    args = parser.parse_args()
    run_server(host=args.host, port=args.port)
