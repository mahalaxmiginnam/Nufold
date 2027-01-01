"""Just-in-time OS permission state management for Flet device features."""

from enum import Enum

from flet_permission_handler import Permission, PermissionHandler, PermissionStatus


class PermissionState(str, Enum):
    UNKNOWN = "unknown"
    PROMPTED = "prompted"
    GRANTED = "granted"
    DENIED = "denied"


PERMISSION_MAP = {
    "camera": Permission.CAMERA,
    "gallery": Permission.PHOTOS,
    "storage": Permission.STORAGE,
    "microphone": Permission.MICROPHONE,
    "calendar": Permission.CALENDAR_FULL_ACCESS,
    "notifications": Permission.NOTIFICATION,
}

_GRANTED_STATUSES = {
    PermissionStatus.GRANTED,
    PermissionStatus.LIMITED,
    PermissionStatus.PROVISIONAL,
}


class PermissionManager:
    def __init__(self, handler: PermissionHandler, *, web: bool = False) -> None:
        self.handler = handler
        self.web = web
        self.states = {name: PermissionState.UNKNOWN for name in PERMISSION_MAP}

    async def request(self, name: str) -> bool:
        if name not in PERMISSION_MAP:
            raise ValueError(f"Unknown permission: {name}")
        if self.states[name] == PermissionState.GRANTED:
            return True

        self.states[name] = PermissionState.PROMPTED
        if self.web and name in {"gallery", "storage", "calendar"}:
            return True

        status = await self.handler.get_status(PERMISSION_MAP[name])
        if status in _GRANTED_STATUSES:
            self.states[name] = PermissionState.GRANTED
            return True

        status = await self.handler.request(PERMISSION_MAP[name])
        granted = status in _GRANTED_STATUSES
        self.states[name] = (
            PermissionState.GRANTED if granted else PermissionState.DENIED
        )
        return granted

    def mark_granted(self, name: str) -> None:
        if name not in self.states:
            raise ValueError(f"Unknown permission: {name}")
        self.states[name] = PermissionState.GRANTED

    def state(self, name: str) -> PermissionState:
        return self.states[name]

    async def open_settings(self) -> bool:
        return await self.handler.open_app_settings()
