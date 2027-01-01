"""Reactive domain state with local-first persistence and debounced cloud sync."""

from __future__ import annotations

import asyncio
import copy
import io
import json
import math
import logging
import os
import threading
import uuid
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from PIL import Image, ImageOps

from nufold.app.config import load_local_config

load_local_config()

LOGGER = logging.getLogger(__name__)

ASPECTS = (
    {"id": 1, "name": "Career & Work", "color_hex": "#3B82F6", "icon_name": "work"},
    {"id": 2, "name": "Finance & Wealth", "color_hex": "#10B981", "icon_name": "payments"},
    {"id": 3, "name": "Health & Fitness", "color_hex": "#EF4444", "icon_name": "fitness_center"},
    {"id": 4, "name": "Relationships & Love", "color_hex": "#EC4899", "icon_name": "favorite"},
    {"id": 5, "name": "Personal Growth & Learning", "color_hex": "#8B5CF6", "icon_name": "school"},
    {"id": 6, "name": "Mindfulness & Spirituality", "color_hex": "#6366F1", "icon_name": "self_improvement"},
    {"id": 7, "name": "Fun, Travel & Adventure", "color_hex": "#F59E0B", "icon_name": "flight"},
    {"id": 8, "name": "Environment & Lifestyle", "color_hex": "#14B8A6", "icon_name": "home"},
)

StateListener = Callable[[dict[str, Any]], None]


def _today(value: date | str | None = None) -> date:
    if value is None:
        return date.today()
    if isinstance(value, date):
        return value
    return date.fromisoformat(value)


def _new_id() -> str:
    return str(uuid.uuid4())


def _date_string(value: date | str | None) -> str | None:
    return _today(value).isoformat() if value is not None else None


class SupabaseSync:
    """Writes a state snapshot and pending assets using a user's access token."""

    def __init__(self, client: Any, user_id: str) -> None:
        self.client = client
        self.user_id = user_id
        self._uploaded_assets: set[str] = set()

    @classmethod
    def from_environment(cls) -> SupabaseSync | None:
        url = os.getenv("SUPABASE_URL")
        key = os.getenv("SUPABASE_ANON_KEY")
        access_token = os.getenv("SUPABASE_ACCESS_TOKEN")
        user_id = os.getenv("NUFOLD_USER_ID")
        if not all((url, key, access_token, user_id)):
            return None

        from supabase import create_client

        client = create_client(url, key)
        client.postgrest.auth(access_token)
        return cls(client, user_id)

    def sync(self, snapshot: dict[str, Any]) -> None:
        if snapshot["user_id"] != self.user_id:
            raise ValueError("The configured Supabase user does not match local state.")

        for key, asset in snapshot["assets"].items():
            if key in self._uploaded_assets:
                continue
            path = Path(asset["local_path"])
            if path.is_file():
                self.client.storage.from_(asset["bucket"]).upload(
                    asset["storage_path"],
                    path.read_bytes(),
                    {
                        "content-type": asset["content_type"],
                        "upsert": "true",
                    },
                )
                self._uploaded_assets.add(key)

        tables = (
            ("boards", snapshot["boards"]),
            ("goals", snapshot["goals"]),
            ("goal_milestones", snapshot["milestones"]),
            ("habits", snapshot["habits"]),
            ("habit_logs", snapshot["habit_logs"]),
            ("bucket_list", snapshot["bucket_items"]),
        )
        for table_name, rows in tables:
            if rows:
                self.client.table(table_name).upsert(rows).execute()
        profile_updates = {}
        if snapshot.get("oauth_accounts"):
            profile_updates["connected_oauth"] = snapshot["oauth_accounts"]
        profile_updates["fcm_token"] = snapshot.get("fcm_token")
        if profile_updates:
            self.client.table("users").update(profile_updates).eq(
                "id", self.user_id
            ).execute()

    def download_asset(self, bucket: str, storage_path: str) -> bytes:
        return self.client.storage.from_(bucket).download(storage_path)


class AppState:
    """Singleton-ready local-first state store for all Nufold app modules."""

    _singleton: AppState | None = None
    _singleton_lock = threading.Lock()

    @classmethod
    def instance(cls) -> AppState:
        with cls._singleton_lock:
            if cls._singleton is None:
                cls._singleton = cls()
            return cls._singleton

    def __init__(
        self,
        storage_path: str | Path | None = None,
        *,
        remote: SupabaseSync | None = None,
        use_environment: bool = True,
        debounce_seconds: float = 0.5,
    ) -> None:
        self.storage_path = Path(
            storage_path
            or os.getenv("NUFOLD_STATE_PATH", Path.home() / ".nufold" / "state.json")
        ).expanduser()
        self.media_dir = self.storage_path.parent / "media"
        self.debounce_seconds = debounce_seconds
        self._lock = threading.RLock()
        self._listeners: set[StateListener] = set()
        self._pending_sync: threading.Timer | None = None
        self._sync_lock = threading.Lock()
        self._remote = remote or (
            SupabaseSync.from_environment() if use_environment else None
        )
        self.last_sync_error: str | None = None
        self.sync_status = "Offline — changes are saved on this device."
        state_existed = self.storage_path.exists()
        self._state = self._load_state()
        configured_user = self._remote.user_id if self._remote else None
        if configured_user and self._state["user_id"] != configured_user:
            if not self._state["boards"] and not self._state["goals"]:
                self._state["user_id"] = configured_user
            else:
                self._remote = None
                self.last_sync_error = (
                    "Local data belongs to a different user; cloud sync is disabled."
                )
                LOGGER.error(self.last_sync_error)
        if self._remote:
            self.sync_status = "Cloud sync enabled."
        if not state_existed:
            self._commit()

    def _empty_state(self) -> dict[str, Any]:
        user_id = os.getenv("NUFOLD_USER_ID") or _new_id()
        board_id = _new_id()
        return {
            "user_id": user_id,
            "fcm_token": None,
            "sent_notification_keys": [],
            "selected_aspect_id": None,
            "aspects": [dict(aspect) for aspect in ASPECTS],
            "boards": [
                {
                    "id": board_id,
                    "user_id": user_id,
                    "aspect_id": None,
                    "title": "Master Board",
                    "aspect_ratio": "9:16",
                    "background_hex": "#211A2C",
                    "canvas_json": {
                        "canvas_size": {"width": 360, "height": 640},
                        "elements": [],
                    },
                }
            ],
            "goals": [],
            "milestones": [],
            "habits": [],
            "habit_logs": [],
            "bucket_items": [],
            "assets": {},
            "oauth_accounts": {},
        }

    def _load_state(self) -> dict[str, Any]:
        if not self.storage_path.exists():
            return self._empty_state()
        try:
            data = json.loads(self.storage_path.read_text(encoding="utf-8"))
            defaults = self._empty_state()
            for key, value in defaults.items():
                data.setdefault(key, value)
            if len(data["aspects"]) != 8:
                data["aspects"] = defaults["aspects"]
            return data
        except (OSError, json.JSONDecodeError, TypeError) as error:
            self.last_sync_error = f"Could not load local state: {error}"
            LOGGER.exception(self.last_sync_error)
            return self._empty_state()

    @property
    def user_id(self) -> str:
        return self._state["user_id"]

    @property
    def is_online(self) -> bool:
        return self._remote is not None and self.last_sync_error is None

    @property
    def remote(self) -> SupabaseSync | None:
        return self._remote

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._state)

    def refresh_from_disk(self) -> None:
        """Reload a newer local snapshot, used by the separate FastAPI process."""
        if not self.storage_path.is_file():
            return
        data = json.loads(self.storage_path.read_text(encoding="utf-8"))
        if data.get("user_id") != self.user_id:
            raise ValueError("The local state file belongs to a different user.")
        with self._lock:
            self._state = data

    def subscribe(self, listener: StateListener) -> Callable[[], None]:
        with self._lock:
            self._listeners.add(listener)

        def unsubscribe() -> None:
            with self._lock:
                self._listeners.discard(listener)

        return unsubscribe

    def _notify(self) -> None:
        state = self.snapshot()
        with self._lock:
            listeners = tuple(self._listeners)
        for listener in listeners:
            try:
                listener(state)
            except Exception:
                LOGGER.exception("Nufold state listener failed.")

    def _commit(self) -> None:
        snapshot = self.snapshot()
        try:
            self.storage_path.parent.mkdir(parents=True, exist_ok=True)
            temporary_path = self.storage_path.with_suffix(
                self.storage_path.suffix + ".tmp"
            )
            temporary_path.write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            temporary_path.replace(self.storage_path)
        except OSError as error:
            self.last_sync_error = f"Could not save local state: {error}"
            LOGGER.exception(self.last_sync_error)
        self._notify()
        if self._remote:
            self._schedule_sync()

    def _schedule_sync(self) -> None:
        with self._lock:
            if self._pending_sync:
                self._pending_sync.cancel()
            self._pending_sync = threading.Timer(
                self.debounce_seconds, self._start_sync
            )
            self._pending_sync.daemon = True
            self._pending_sync.start()

    def _start_sync(self) -> None:
        threading.Thread(target=self._sync_worker, daemon=True).start()

    def _sync_worker(self) -> None:
        if not self._remote or not self._sync_lock.acquire(blocking=False):
            return
        try:
            snapshot = self.snapshot()
            asyncio.run(asyncio.to_thread(self._remote.sync, snapshot))
            self.last_sync_error = None
            self.sync_status = "Synced."
        except Exception as error:
            self.last_sync_error = f"Cloud sync failed; local changes are safe: {error}"
            self.sync_status = "Offline — changes are saved on this device."
            LOGGER.exception("Nufold cloud sync failed.")
        finally:
            self._sync_lock.release()
            self._notify()

    def flush_sync(self) -> None:
        """Synchronously flush pending cloud writes, primarily for shutdown/tests."""
        if self._pending_sync:
            self._pending_sync.cancel()
            self._pending_sync = None
        self._sync_worker()

    def _board(self, board_id: str | None = None) -> dict[str, Any]:
        boards = self._state["boards"]
        if board_id:
            for board in boards:
                if board["id"] == board_id:
                    return board
            raise KeyError(f"Unknown board: {board_id}")
        return boards[0]

    def _element(self, element_id: str) -> dict[str, Any]:
        for board in self._state["boards"]:
            for element in board["canvas_json"]["elements"]:
                if element["id"] == element_id:
                    return element
        raise KeyError(f"Unknown board element: {element_id}")

    def board_element(self, element_id: str) -> dict[str, Any]:
        with self._lock:
            return copy.deepcopy(self._element(element_id))

    def set_selected_aspect(self, aspect_id: int | None) -> None:
        if aspect_id is not None and not 1 <= aspect_id <= 8:
            raise ValueError("aspect_id must be between 1 and 8.")
        with self._lock:
            self._state["selected_aspect_id"] = aspect_id
        self._commit()

    def add_board_element(
        self,
        *,
        caption: str = "",
        image_url: str | None = None,
        aspect_id: int | None = None,
        board_id: str | None = None,
        element_type: str = "image",
        bucket_item_id: str | None = None,
        canva_design_id: str | None = None,
        x: float = 50.0,
        y: float = 80.0,
    ) -> dict[str, Any]:
        selected_aspect = (
            aspect_id
            if aspect_id is not None
            else self._state["selected_aspect_id"] or 1
        )
        if not 1 <= selected_aspect <= 8:
            raise ValueError("aspect_id must be between 1 and 8.")
        with self._lock:
            board = self._board(board_id)
            elements = board["canvas_json"]["elements"]
            element = {
                "id": _new_id(),
                "aspect_id": selected_aspect,
                "type": element_type,
                "caption": caption or "New vision",
                "image_url": image_url,
                "voice_note_url": None,
                "canva_design_id": canva_design_id,
                "bucket_item_id": bucket_item_id,
                "x": min(360.0 - 160.0, max(0.0, float(x))),
                "y": min(640.0 - 160.0, max(0.0, float(y))),
                "width": 160.0,
                "height": 160.0,
                "rotation": 0.0,
                "scale": 1.0,
                "z_index": max((item["z_index"] for item in elements), default=0) + 1,
                "is_sticker": False,
                "is_manifested": False,
            }
            elements.append(element)
        self._commit()
        return copy.deepcopy(element)

    def update_board_element(self, element_id: str, **changes: Any) -> None:
        allowed = {
            "caption",
            "aspect_id",
            "x",
            "y",
            "width",
            "height",
            "rotation",
            "scale",
            "voice_note_url",
            "image_url",
            "is_sticker",
            "canva_design_id",
        }
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"Unsupported board element fields: {sorted(unknown)}")
        if "aspect_id" in changes and not 1 <= int(changes["aspect_id"]) <= 8:
            raise ValueError("aspect_id must be between 1 and 8.")
        numeric_fields = ("x", "y", "width", "height", "scale", "rotation")
        if any(
            key in changes
            and (
                not isinstance(changes[key], (int, float))
                or not math.isfinite(changes[key])
            )
            for key in numeric_fields
        ):
            raise ValueError("Position, size, scale, and rotation values must be finite numbers.")
        with self._lock:
            element = self._element(element_id)
            element.update(changes)
            element["width"] = min(360.0, max(1.0, float(element["width"])))
            element["height"] = min(640.0, max(1.0, float(element["height"])))
            if changes.get("scale") is not None:
                element["scale"] = min(2.5, max(0.5, float(element["scale"])))
            if changes.get("rotation") is not None:
                element["rotation"] = min(45.0, max(-45.0, float(element["rotation"])))
            element["x"] = min(
                360.0 - element["width"] * element["scale"],
                max(0.0, float(element["x"])),
            )
            element["y"] = min(
                640.0 - element["height"] * element["scale"],
                max(0.0, float(element["y"])),
            )
            element["z_index"] = max(
                (
                    item["z_index"]
                    for board in self._state["boards"]
                    for item in board["canvas_json"]["elements"]
                ),
                default=0,
            ) + 1
        self._commit()

    def delete_board_element(self, element_id: str) -> None:
        with self._lock:
            for board in self._state["boards"]:
                items = board["canvas_json"]["elements"]
                if any(item["id"] == element_id for item in items):
                    items[:] = [item for item in items if item["id"] != element_id]
                    break
            else:
                raise KeyError(f"Unknown board element: {element_id}")
        self._commit()

    def store_image(self, image_bytes: bytes, filename: str) -> tuple[str, str]:
        """Resize an image to at most 1600px and save it locally for offline use."""
        if not image_bytes:
            raise ValueError("Image content must not be empty.")
        with Image.open(io.BytesIO(image_bytes)) as source:
            image = ImageOps.exif_transpose(source)
            image.thumbnail((1600, 1600), Image.Resampling.LANCZOS)
            if image.mode not in ("RGB", "RGBA"):
                image = image.convert("RGBA")
            output = io.BytesIO()
            image.save(output, format="PNG", optimize=True)
            safe_name = f"{_new_id()}.png"
            target = self.media_dir / safe_name
            self.media_dir.mkdir(parents=True, exist_ok=True)
            target.write_bytes(output.getvalue())

        key = f"user-assets/{self.user_id}/{safe_name}"
        with self._lock:
            self._state["assets"][key] = {
                "local_path": str(target),
                "bucket": "user-assets",
                "storage_path": f"{self.user_id}/{safe_name}",
                "content_type": "image/png",
                "original_name": Path(filename).name,
            }
        self._commit()
        return key, str(target)

    def store_audio(self, audio_bytes: bytes, filename: str) -> tuple[str, str]:
        if not audio_bytes:
            raise ValueError("Audio content must not be empty.")
        safe_name = f"{_new_id()}{Path(filename).suffix or '.m4a'}"
        target = self.media_dir / safe_name
        self.media_dir.mkdir(parents=True, exist_ok=True)
        target.write_bytes(audio_bytes)
        key = f"user-audio/{self.user_id}/{safe_name}"
        with self._lock:
            self._state["assets"][key] = {
                "local_path": str(target),
                "bucket": "user-audio",
                "storage_path": f"{self.user_id}/{safe_name}",
                "content_type": (
                    "audio/wav"
                    if safe_name.endswith(".wav")
                    else "audio/mp4"
                ),
                "original_name": Path(filename).name,
            }
        self._commit()
        return key, str(target)

    def load_asset(self, key: str) -> bytes:
        asset = self._state["assets"].get(key)
        if asset:
            local_path = Path(asset["local_path"])
            if local_path.is_file():
                return local_path.read_bytes()
        if self._remote and key.startswith(("user-assets/", "user-audio/")):
            bucket, storage_path = key.split("/", 1)
            return self._remote.download_asset(bucket, storage_path)
        raise FileNotFoundError(f"Asset is not available offline: {key}")

    def attach_voice_note(self, element_id: str, audio_bytes: bytes) -> dict[str, Any]:
        key, _ = self.store_audio(audio_bytes, "affirmation.wav")
        self.update_board_element(element_id, voice_note_url=key)
        return self._element(element_id)

    def create_goal_from_element(
        self, element_id: str, title: str | None = None, target_date: date | str | None = None
    ) -> dict[str, Any]:
        with self._lock:
            element = self._element(element_id)
            board = next(
                board
                for board in self._state["boards"]
                if any(item["id"] == element_id for item in board["canvas_json"]["elements"])
            )
            goal = {
                "id": _new_id(),
                "user_id": self.user_id,
                "aspect_id": element["aspect_id"],
                "board_id": board["id"],
                "board_element_id": element_id,
                "title": title or element["caption"] or "New Goal",
                "description": None,
                "progress_pct": 0,
                "target_date": _date_string(target_date),
                "target_count": None,
                "status": "in_progress",
            }
            self._state["goals"].append(goal)
        self._commit()
        return copy.deepcopy(goal)

    def create_goal(
        self,
        title: str,
        aspect_id: int,
        target_date: date | str | None = None,
        target_count: int | None = None,
        board_element_id: str | None = None,
    ) -> dict[str, Any]:
        if not 1 <= aspect_id <= 8:
            raise ValueError("aspect_id must be between 1 and 8.")
        if target_count is not None and target_count < 1:
            raise ValueError("target_count must be positive.")
        with self._lock:
            goal = {
                "id": _new_id(),
                "user_id": self.user_id,
                "aspect_id": aspect_id,
                "board_id": None,
                "board_element_id": board_element_id,
                "title": title.strip() or "New Goal",
                "description": None,
                "progress_pct": 0,
                "target_date": _date_string(target_date),
                "target_count": target_count,
                "status": "not_started",
            }
            self._state["goals"].append(goal)
        self._commit()
        return copy.deepcopy(goal)

    def delete_goal(self, goal_id: str) -> None:
        with self._lock:
            goal = self._find(self._state["goals"], goal_id)
            self._state["goals"].remove(goal)
            self._state["milestones"] = [
                milestone
                for milestone in self._state["milestones"]
                if milestone["goal_id"] != goal_id
            ]
            for habit in self._state["habits"]:
                if habit.get("goal_id") == goal_id:
                    habit["goal_id"] = None
            self._refresh_element_manifestation(goal.get("board_element_id"))
        self._commit()

    def add_milestone(
        self, goal_id: str, title: str, due_date: date | str | None = None
    ) -> dict[str, Any]:
        with self._lock:
            self._find(self._state["goals"], goal_id)
            milestone = {
                "id": _new_id(),
                "goal_id": goal_id,
                "title": title.strip(),
                "is_completed": False,
                "due_date": _date_string(due_date),
                "completed_at": None,
            }
            if not milestone["title"]:
                raise ValueError("Milestone title must not be empty.")
            self._state["milestones"].append(milestone)
        self._commit()
        return copy.deepcopy(milestone)

    def toggle_milestone(self, milestone_id: str) -> dict[str, Any]:
        with self._lock:
            milestone = self._find(self._state["milestones"], milestone_id)
            milestone["is_completed"] = not milestone["is_completed"]
            milestone["completed_at"] = (
                datetime.now(timezone.utc).isoformat()
                if milestone["is_completed"]
                else None
            )
            goal = self._find(self._state["goals"], milestone["goal_id"])
            milestones = [
                item
                for item in self._state["milestones"]
                if item["goal_id"] == goal["id"]
            ]
            goal["progress_pct"] = round(
                sum(item["is_completed"] for item in milestones)
                / len(milestones)
                * 100
            )
            self._set_goal_completion(goal)
        self._commit()
        return copy.deepcopy(milestone)

    def set_goal_progress(self, goal_id: str, progress_pct: int) -> None:
        if not 0 <= progress_pct <= 100:
            raise ValueError("progress_pct must be between 0 and 100.")
        with self._lock:
            goal = self._find(self._state["goals"], goal_id)
            goal["progress_pct"] = progress_pct
            self._set_goal_completion(goal)
        self._commit()

    def _set_goal_completion(self, goal: dict[str, Any]) -> None:
        goal["status"] = (
            "manifested"
            if goal["progress_pct"] == 100
            else "in_progress"
            if goal["progress_pct"] > 0
            else "not_started"
        )
        self._refresh_element_manifestation(goal.get("board_element_id"))

    def _refresh_element_manifestation(self, element_id: str | None) -> None:
        if not element_id:
            return
        try:
            element = self._element(element_id)
        except KeyError:
            return
        goal_done = any(
            goal.get("board_element_id") == element_id
            and goal["status"] == "manifested"
            for goal in self._state["goals"]
        )
        bucket_item_id = element.get("bucket_item_id")
        bucket_done = any(
            item["id"] == bucket_item_id and item.get("is_manifested")
            for item in self._state["bucket_items"]
        )
        element["is_manifested"] = goal_done or bucket_done

    def create_bucket_item(
        self,
        title: str,
        aspect_id: int,
        *,
        image_url: str | None = None,
        target_year: int | None = None,
        estimated_budget: float | None = None,
    ) -> dict[str, Any]:
        if not 1 <= aspect_id <= 8:
            raise ValueError("aspect_id must be between 1 and 8.")
        if target_year is not None and not 1900 <= target_year <= 9999:
            raise ValueError("target_year must be between 1900 and 9999.")
        if estimated_budget is not None and estimated_budget < 0:
            raise ValueError("estimated_budget cannot be negative.")
        with self._lock:
            item = {
                "id": _new_id(),
                "user_id": self.user_id,
                "aspect_id": aspect_id,
                "title": title.strip(),
                "description": None,
                "image_url": image_url,
                "estimated_budget": estimated_budget,
                "target_year": target_year,
                "board_id": None,
                "is_manifested": False,
                "manifested_date": None,
            }
            if not item["title"]:
                raise ValueError("Bucket-list title must not be empty.")
            self._state["bucket_items"].append(item)
        self._commit()
        return copy.deepcopy(item)

    def pin_bucket_item(self, item_id: str) -> dict[str, Any]:
        with self._lock:
            item = self._find(self._state["bucket_items"], item_id)
            board = self._board(item.get("board_id"))
            existing = next(
                (
                    element
                    for element in board["canvas_json"]["elements"]
                    if element.get("bucket_item_id") == item_id
                ),
                None,
            )
            if existing:
                return copy.deepcopy(existing)
            element = {
                "id": _new_id(),
                "aspect_id": item["aspect_id"],
                "type": "image" if item["image_url"] else "goal",
                "caption": item["title"],
                "image_url": item["image_url"],
                "voice_note_url": None,
                "canva_design_id": None,
                "bucket_item_id": item_id,
                "x": 50.0,
                "y": 80.0,
                "width": 160.0,
                "height": 160.0,
                "rotation": 0.0,
                "scale": 1.0,
                "z_index": max(
                    (entry["z_index"] for entry in board["canvas_json"]["elements"]),
                    default=0,
                )
                + 1,
                "is_sticker": False,
                "is_manifested": item["is_manifested"],
            }
            board["canvas_json"]["elements"].append(element)
            item["board_id"] = board["id"]
            item["board_element_id"] = element["id"]
        self._commit()
        return copy.deepcopy(element)

    def complete_bucket_item(
        self, item_id: str, manifested: bool = True, completed_date: date | None = None
    ) -> None:
        with self._lock:
            item = self._find(self._state["bucket_items"], item_id)
            item["is_manifested"] = manifested
            item["manifested_date"] = (
                _date_string(completed_date or date.today()) if manifested else None
            )
            for board in self._state["boards"]:
                for element in board["canvas_json"]["elements"]:
                    if element.get("bucket_item_id") == item_id:
                        self._refresh_element_manifestation(element["id"])
        self._commit()

    def create_habit(
        self,
        title: str,
        aspect_id: int,
        *,
        goal_id: str | None = None,
        frequency_type: str = "daily",
        target_per_week: int = 3,
        days_of_week: list[int] | None = None,
        reminder_time: str | None = None,
        grace_days: int = 1,
        starts_on: date | str | None = None,
    ) -> dict[str, Any]:
        if not 1 <= aspect_id <= 8:
            raise ValueError("aspect_id must be between 1 and 8.")
        if frequency_type not in {"daily", "weekly_target", "specific_days"}:
            raise ValueError("frequency_type must be daily, weekly_target, or specific_days.")
        if not 0 <= grace_days <= 7:
            raise ValueError("grace_days must be between 0 and 7.")
        selected_days = sorted(set(days_of_week or []))
        if any(day < 0 or day > 6 for day in selected_days):
            raise ValueError("days_of_week values must be between 0 (Monday) and 6.")
        if frequency_type == "weekly_target" and not 1 <= target_per_week <= 7:
            raise ValueError("target_per_week must be between 1 and 7.")
        if frequency_type == "specific_days" and not selected_days:
            raise ValueError("specific_days habits require at least one weekday.")
        if reminder_time:
            datetime.strptime(reminder_time, "%H:%M")
        with self._lock:
            if goal_id:
                self._find(self._state["goals"], goal_id)
            habit = {
                "id": _new_id(),
                "user_id": self.user_id,
                "goal_id": goal_id,
                "aspect_id": aspect_id,
                "title": title.strip(),
                "frequency_type": frequency_type,
                "frequency_config": {
                    "target_per_week": target_per_week,
                    "days_of_week": selected_days,
                },
                "reminder_time": reminder_time,
                "current_streak": 0,
                "grace_days": grace_days,
                "is_active": True,
                "starts_on": _date_string(starts_on) or date.today().isoformat(),
            }
            if not habit["title"]:
                raise ValueError("Habit title must not be empty.")
            self._state["habits"].append(habit)
        self._commit()
        return copy.deepcopy(habit)

    @staticmethod
    def _scheduled_weekdays(habit: dict[str, Any]) -> set[int]:
        kind = habit["frequency_type"]
        config = habit.get("frequency_config", {})
        if kind == "daily":
            return set(range(7))
        if kind == "specific_days":
            return set(config.get("days_of_week", []))
        days = config.get("days_of_week", [])
        if days:
            return set(days)
        target = min(7, max(1, int(config.get("target_per_week", 3))))
        return {round(index * 7 / target) % 7 for index in range(target)}

    @classmethod
    def is_scheduled(cls, habit: dict[str, Any], when: date) -> bool:
        starts_on = date.fromisoformat(habit.get("starts_on", "1900-01-01"))
        return (
            habit.get("is_active", True)
            and when >= starts_on
            and when.weekday() in cls._scheduled_weekdays(habit)
        )

    def toggle_habit_log(
        self, habit_id: str, when: date | str | None = None
    ) -> dict[str, Any]:
        log_date = _today(when)
        if log_date > date.today():
            raise ValueError("Habit check-ins cannot be in the future.")
        with self._lock:
            habit = self._find(self._state["habits"], habit_id)
            if not habit["is_active"]:
                raise ValueError("Cannot check in to an archived habit.")
            existing = next(
                (
                    item
                    for item in self._state["habit_logs"]
                    if item["habit_id"] == habit_id
                    and item["log_date"] == log_date.isoformat()
                ),
                None,
            )
            if existing:
                existing["completed"] = not existing["completed"]
                log = existing
            else:
                log = {
                    "id": _new_id(),
                    "habit_id": habit_id,
                    "log_date": log_date.isoformat(),
                    "completed": True,
                    "note": None,
                }
                self._state["habit_logs"].append(log)
            habit["current_streak"] = self._calculate_streak(habit, date.today())
            self._boost_linked_goal(habit["goal_id"])
        self._commit()
        return copy.deepcopy(log)

    def _calculate_streak(self, habit: dict[str, Any], anchor: date) -> int:
        logs = {
            item["log_date"]: item["completed"]
            for item in self._state["habit_logs"]
            if item["habit_id"] == habit["id"]
        }
        if logs.get(anchor.isoformat()) is not True:
            anchor -= timedelta(days=1)
        streak = 0
        grace_by_week: dict[tuple[int, int], int] = {}
        current = anchor
        starts_on = date.fromisoformat(habit.get("starts_on", "1900-01-01"))
        while current >= starts_on and (anchor - current).days <= 3650:
            if self.is_scheduled(habit, current):
                if logs.get(current.isoformat()) is True:
                    streak += 1
                else:
                    week = current.isocalendar()[:2]
                    used = grace_by_week.get(week, 0)
                    if used < habit.get("grace_days", 0):
                        grace_by_week[week] = used + 1
                    else:
                        break
            current -= timedelta(days=1)
        return streak

    def _boost_linked_goal(self, goal_id: str | None) -> None:
        if not goal_id:
            return
        goal = self._find(self._state["goals"], goal_id)
        if any(item["goal_id"] == goal_id for item in self._state["milestones"]):
            return
        target = goal.get("target_count")
        if not target:
            return
        linked_habits = {
            item["id"]
            for item in self._state["habits"]
            if item["goal_id"] == goal_id
        }
        completed_count = sum(
            log["completed"]
            for log in self._state["habit_logs"]
            if log["habit_id"] in linked_habits
        )
        goal["progress_pct"] = min(100, round(completed_count / target * 100))
        self._set_goal_completion(goal)

    @staticmethod
    def _find(items: list[dict[str, Any]], item_id: str) -> dict[str, Any]:
        for item in items:
            if item["id"] == item_id:
                return item
        raise KeyError(f"Unknown item: {item_id}")

    def aspect_scores(self, today: date | None = None) -> list[dict[str, Any]]:
        today = today or date.today()
        start = today - timedelta(days=29)
        scores = []
        for aspect in self._state["aspects"]:
            aspect_id = aspect["id"]
            goals = [
                goal
                for goal in self._state["goals"]
                if goal["aspect_id"] == aspect_id and goal["status"] != "manifested"
            ]
            goal_progress = (
                sum(goal["progress_pct"] for goal in goals) / len(goals) if goals else 0
            )
            habits = [
                habit
                for habit in self._state["habits"]
                if habit["aspect_id"] == aspect_id and habit["is_active"]
            ]
            scheduled = [
                (habit, day)
                for habit in habits
                for offset in range(30)
                if self.is_scheduled(habit, day := start + timedelta(days=offset))
            ]
            scheduled_logs = len(scheduled)
            log_set = {
                (log["habit_id"], log["log_date"])
                for log in self._state["habit_logs"]
                if log["completed"]
            }
            completed = sum((habit["id"], day.isoformat()) in log_set for habit, day in scheduled)
            consistency = completed / scheduled_logs * 100 if scheduled_logs else 0
            cards = [
                element
                for board in self._state["boards"]
                for element in board["canvas_json"]["elements"]
                if element["aspect_id"] == aspect_id
            ]
            bucket_items = [
                item
                for item in self._state["bucket_items"]
                if item["aspect_id"] == aspect_id
            ]
            all_items = len(cards) + len(bucket_items)
            manifested = sum(item["is_manifested"] for item in cards) + sum(
                item["is_manifested"] for item in bucket_items
            )
            manifestation_ratio = manifested / all_items * 100 if all_items else 0
            score = round(
                0.4 * goal_progress + 0.4 * consistency + 0.2 * manifestation_ratio
            )
            scores.append(
                {
                    **aspect,
                    "score": score,
                    "goal_progress": round(goal_progress),
                    "habit_consistency_30d": round(consistency),
                    "manifestation_ratio": round(manifestation_ratio),
                    "scheduled_logs_30d": scheduled_logs,
                    "completed_logs_30d": completed,
                }
            )
        return scores

    def _logs_for(self, habit_id: str, when: date) -> bool:
        return any(
            log["habit_id"] == habit_id
            and log["log_date"] == when.isoformat()
            and log["completed"]
            for log in self._state["habit_logs"]
        )

    def daily_view(self, selected_date: date | str | None = None) -> dict[str, Any]:
        selected = _today(selected_date)
        habits = [
            {
                **copy.deepcopy(habit),
                "scheduled": self.is_scheduled(habit, selected),
                "completed": self._logs_for(habit["id"], selected),
            }
            for habit in self._state["habits"]
            if habit["is_active"] and self.is_scheduled(habit, selected)
        ]
        due_milestones = [
            {**copy.deepcopy(item), "goal_title": self._find(self._state["goals"], item["goal_id"])["title"]}
            for item in self._state["milestones"]
            if item["due_date"] == selected.isoformat()
        ]
        return {
            "date": selected.isoformat(),
            "habits": habits,
            "milestones": due_milestones,
            "affirmations": [
                copy.deepcopy(element)
                for board in self._state["boards"]
                for element in board["canvas_json"]["elements"]
                if element.get("voice_note_url")
            ],
        }

    def weekly_view(self, week_start: date | str | None = None) -> dict[str, Any]:
        start = _today(week_start)
        start -= timedelta(days=start.weekday())
        days = [start + timedelta(days=index) for index in range(7)]
        rows = []
        scheduled_count = completed_count = 0
        for habit in self._state["habits"]:
            if not habit["is_active"]:
                continue
            cells = []
            for day in days:
                scheduled = self.is_scheduled(habit, day)
                completed = self._logs_for(habit["id"], day)
                scheduled_count += scheduled
                completed_count += scheduled and completed
                cells.append(
                    {
                        "date": day.isoformat(),
                        "scheduled": scheduled,
                        "completed": completed,
                    }
                )
            rows.append({"habit": copy.deepcopy(habit), "days": cells})
        return {
            "week_start": start.isoformat(),
            "days": [day.isoformat() for day in days],
            "habits": rows,
            "scheduled_count": scheduled_count,
            "completed_count": completed_count,
            "completion_pct": round(completed_count / scheduled_count * 100)
            if scheduled_count
            else 0,
        }

    def monthly_view(self, year: int, month: int) -> dict[str, Any]:
        first = date(year, month, 1)
        next_month = date(year + (month == 12), month % 12 + 1, 1)
        days = []
        for offset in range((next_month - first).days):
            current = first + timedelta(days=offset)
            habits = [
                habit
                for habit in self._state["habits"]
                if habit["is_active"] and self.is_scheduled(habit, current)
            ]
            completed = sum(self._logs_for(habit["id"], current) for habit in habits)
            scheduled = len(habits)
            events = self.calendar_events(current)
            days.append(
                {
                    "date": current.isoformat(),
                    "scheduled": scheduled,
                    "completed": completed,
                    "score": completed / scheduled if scheduled else 0,
                    "has_milestone": bool(events),
                    "events": events,
                }
            )
        return {"year": year, "month": month, "days": days}

    def yearly_view(self, year: int) -> dict[str, Any]:
        first = date(year, 1, 1)
        count = (date(year + 1, 1, 1) - first).days
        cells: list[dict[str, Any] | None] = [None] * (53 * 7)
        for offset in range(count):
            current = first + timedelta(days=offset)
            col = (first.weekday() + offset) // 7
            row = current.weekday()
            habits = [
                habit
                for habit in self._state["habits"]
                if habit["is_active"] and self.is_scheduled(habit, current)
            ]
            completed_habits = [
                habit for habit in habits if self._logs_for(habit["id"], current)
            ]
            aspects: dict[int, int] = {}
            for habit in completed_habits:
                aspects[habit["aspect_id"]] = aspects.get(habit["aspect_id"], 0) + 1
            dominant_aspect = (
                max(aspects, key=aspects.get) if aspects else None
            )
            score = len(completed_habits) / len(habits) if habits else 0
            cells[row * 53 + col] = {
                "date": current.isoformat(),
                "score": score,
                "aspect_id": dominant_aspect,
                "events": self.calendar_events(current),
            }
        return {"year": year, "columns": 53, "rows": 7, "cells": cells}

    def calendar_events(self, when: date) -> list[dict[str, Any]]:
        events = []
        for goal in self._state["goals"]:
            if goal["target_date"] == when.isoformat():
                events.append({"kind": "goal", "title": goal["title"], "id": goal["id"]})
        for milestone in self._state["milestones"]:
            if milestone["due_date"] == when.isoformat():
                goal = self._find(self._state["goals"], milestone["goal_id"])
                events.append(
                    {
                        "kind": "milestone",
                        "title": milestone["title"],
                        "goal_title": goal["title"],
                        "id": milestone["id"],
                    }
                )
        for item in self._state["bucket_items"]:
            if item["target_year"] == when.year and when.month == 1 and when.day == 1:
                events.append(
                    {"kind": "bucket_list", "title": item["title"], "id": item["id"]}
                )
        return events

    def archive_habit(self, habit_id: str) -> None:
        with self._lock:
            self._find(self._state["habits"], habit_id)["is_active"] = False
        self._commit()

    def register_device_token(self, token: str) -> None:
        if not token or len(token) > 4096:
            raise ValueError("A valid Firebase messaging token is required.")
        with self._lock:
            self._state["fcm_token"] = token
        self._commit()

    def unregister_device_token(self) -> None:
        with self._lock:
            self._state["fcm_token"] = None
        self._commit()

    def mark_notification_sent(self, key: str) -> None:
        with self._lock:
            sent = self._state.setdefault("sent_notification_keys", [])
            if key not in sent:
                sent.append(key)
        self._commit()

    def due_notifications(self, when: datetime) -> list[dict[str, str]]:
        self.refresh_from_disk()
        token = self._state.get("fcm_token")
        if not token:
            return []
        current_date = when.date()
        sent = set(self._state.get("sent_notification_keys", []))
        events = []
        for habit in self._state["habits"]:
            reminder_time = habit.get("reminder_time")
            if (
                habit["is_active"]
                and reminder_time == when.strftime("%H:%M")
                and self.is_scheduled(habit, current_date)
                and not self._logs_for(habit["id"], current_date)
            ):
                key = f"habit:{habit['id']}:{current_date.isoformat()}"
                if key not in sent:
                    events.append(
                        {
                            "key": key,
                            "token": token,
                            "title": f"Time for {habit['title']}",
                            "body": "A small step today keeps your habit streak moving.",
                        }
                    )
        if when.hour == 9 and when.minute == 0:
            for goal in self._state["goals"]:
                if goal["target_date"]:
                    target = date.fromisoformat(goal["target_date"])
                    days_left = (target - current_date).days
                    if days_left in (1, 7):
                        key = f"goal:{goal['id']}:{days_left}:{current_date.isoformat()}"
                        if key not in sent:
                            events.append(
                                {
                                    "key": key,
                                    "token": token,
                                    "title": f"Goal coming up: {goal['title']}",
                                    "body": f"Your target date is in {days_left} day(s).",
                                }
                            )
        return events

    def store_oauth_account(self, provider: str, tokens: dict[str, Any]) -> None:
        if provider not in {"pinterest", "instagram", "canva"}:
            raise ValueError(f"Unsupported OAuth provider: {provider}")
        allowed = {"access_token", "refresh_token", "expires_at", "token_type", "scope"}
        account = {key: value for key, value in tokens.items() if key in allowed}
        if not account.get("access_token"):
            raise ValueError("OAuth response did not contain an access token.")
        with self._lock:
            self._state["oauth_accounts"][provider] = account
        self._commit()

    def oauth_account(self, provider: str) -> dict[str, Any] | None:
        account = self._state["oauth_accounts"].get(provider)
        return copy.deepcopy(account) if account else None

    def all_calendar_events(self) -> list[dict[str, Any]]:
        events = []
        for goal in self._state["goals"]:
            if goal["target_date"]:
                events.append(
                    {
                        "date": goal["target_date"],
                        "title": goal["title"],
                        "kind": "Goal",
                        "id": goal["id"],
                    }
                )
        for milestone in self._state["milestones"]:
            if milestone["due_date"]:
                goal = self._find(self._state["goals"], milestone["goal_id"])
                events.append(
                    {
                        "date": milestone["due_date"],
                        "title": f"{goal['title']}: {milestone['title']}",
                        "kind": "Milestone",
                        "id": milestone["id"],
                    }
                )
        for item in self._state["bucket_items"]:
            if item["target_year"]:
                events.append(
                    {
                        "date": date(item["target_year"], 1, 1).isoformat(),
                        "title": item["title"],
                        "kind": "Bucket list",
                        "id": item["id"],
                    }
                )
        return events

    def board_for_render(self, board_id: str) -> dict[str, Any]:
        board = self._board(board_id)
        return copy.deepcopy(board)


app_state = AppState.instance()
