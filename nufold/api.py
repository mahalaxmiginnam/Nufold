"""FastAPI endpoints for Nufold exports and third-party integrations."""

import asyncio
import io
import ipaddress
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import RedirectResponse, Response
from PIL import Image, ImageDraw, ImageFont
from pydantic import BaseModel, Field

from nufold.app.rendering import CutoutUnavailable, render_board
from nufold.app.calendar import build_calendar_ics
from nufold.app.integrations import IntegrationEngine, IntegrationNotConfigured, IntegrationRequestError
from nufold.app.state.app_state import app_state

integration_engine = IntegrationEngine()
LOGGER = logging.getLogger(__name__)


def _firebase_messaging() -> Any | None:
    credentials_path = os.getenv("FIREBASE_CREDENTIALS") or os.getenv(
        "GOOGLE_APPLICATION_CREDENTIALS"
    )
    if not credentials_path:
        LOGGER.info("Push reminders are disabled; no Firebase credentials are configured.")
        return None
    try:
        import firebase_admin
        from firebase_admin import credentials, messaging

        try:
            firebase_admin.get_app("nufold-notifications")
        except ValueError:
            credential = credentials.Certificate(credentials_path)
            firebase_admin.initialize_app(credential, name="nufold-notifications")
        return messaging
    except Exception:
        LOGGER.exception("Firebase push reminders could not be initialized.")
        return None


async def _dispatch_notifications(messaging: Any) -> None:
    from firebase_admin.exceptions import UnregisteredError

    while True:
        try:
            now = datetime.now().astimezone()
            events = await asyncio.to_thread(app_state.due_notifications, now)
            for event in events:
                message = messaging.Message(
                    notification=messaging.Notification(
                        title=event["title"], body=event["body"]
                    ),
                    token=event["token"],
                )
                try:
                    await asyncio.to_thread(messaging.send, message)
                except UnregisteredError:
                    LOGGER.warning("Removing an expired Firebase device token.")
                    await asyncio.to_thread(app_state.unregister_device_token)
                    break
                await asyncio.to_thread(
                    app_state.mark_notification_sent, event["key"]
                )
        except asyncio.CancelledError:
            raise
        except Exception:
            LOGGER.exception("Nufold push reminder dispatch failed.")
        await asyncio.sleep(max(1, 60 - time.time() % 60))


@asynccontextmanager
async def lifespan(_: FastAPI):
    messaging = _firebase_messaging()
    task = (
        asyncio.create_task(_dispatch_notifications(messaging))
        if messaging is not None
        else None
    )
    yield
    if task is not None:
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


app = FastAPI(title="Nufold API", version="1.0.0", lifespan=lifespan)

EXPORT_SIZES = {
    "9:16": (2160, 3840),
    "19.5:9": (2160, 4680),
}


class CanvasElement(BaseModel):
    kind: Literal["text", "image"] = "text"
    text: str = Field(default="", max_length=500)
    x: float = Field(default=0.5, ge=0, le=1)
    y: float = Field(default=0.5, ge=0, le=1)
    color: str = Field(default="#FFFFFF", pattern=r"^#[0-9A-Fa-f]{6}$")


class WallpaperRequest(BaseModel):
    background_color: str = Field(
        default="#211A2C", pattern=r"^#[0-9A-Fa-f]{6}$"
    )
    elements: list[CanvasElement] = Field(default_factory=list, max_length=200)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.post("/exports/wallpaper")
def export_wallpaper(
    payload: WallpaperRequest,
    aspect_ratio: Annotated[Literal["9:16", "19.5:9"], Query()] = "9:16",
) -> Response:
    width, height = EXPORT_SIZES[aspect_ratio]
    image = Image.new("RGB", (width, height), payload.background_color)
    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=max(32, width // 28))

    for element in payload.elements:
        if element.kind == "text" and element.text:
            draw.text(
                (round(element.x * width), round(element.y * height)),
                element.text,
                fill=element.color,
                font=font,
            )

    output = io.BytesIO()
    image.save(output, format="PNG", optimize=True)
    return Response(
        content=output.getvalue(),
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="nufold-{aspect_ratio.replace(":", "-")}.png"'
        },
    )


def _integration_error(error: Exception) -> HTTPException:
    if isinstance(error, IntegrationNotConfigured):
        return HTTPException(status_code=503, detail=str(error))
    if isinstance(error, ValueError):
        return HTTPException(status_code=422, detail=str(error))
    return HTTPException(status_code=502, detail=str(error))


@app.get("/auth/{provider}/login")
@app.get("/integrations/{provider}/authorize")
def authorize_integration(
    provider: Literal["pinterest", "instagram", "canva"],
) -> dict[str, str]:
    try:
        return {"authorize_url": integration_engine.authorization_url(provider)}
    except (IntegrationNotConfigured, ValueError) as error:
        raise _integration_error(error) from error


@app.get("/auth/{provider}/callback")
async def oauth_callback(
    provider: Literal["pinterest", "instagram", "canva"],
    code: str = Query(min_length=1),
    state: str = Query(min_length=1),
) -> RedirectResponse:
    try:
        tokens = await integration_engine.exchange_code(provider, code, state)
        app_state.store_oauth_account(provider, tokens)
    except (IntegrationNotConfigured, IntegrationRequestError, ValueError) as error:
        raise _integration_error(error) from error
    app_url = os.getenv("NUFOLD_APP_REDIRECT_URI", "http://localhost:8550")
    return RedirectResponse(url=app_url, status_code=303)


class ShareRequest(BaseModel):
    text: str = Field(default="", max_length=2000)
    image_url: str | None = Field(default=None, max_length=2048)


@app.post("/integrations/{provider}/share")
def share_integration(
    provider: Literal["pinterest", "instagram", "canva"],
    payload: ShareRequest,
) -> dict[str, str]:
    return {
        "provider": provider,
        "status": "stub",
        "message": "Native share-sheet handoff is not configured yet.",
    }


class ProviderImportRequest(BaseModel):
    external_id: str = Field(min_length=1, max_length=128)
    aspect_id: int = Field(default=1, ge=1, le=8)


def _provider_token(provider: str) -> str:
    account = app_state.oauth_account(provider)
    if not account:
        raise HTTPException(
            status_code=401,
            detail=f"Connect {provider.title()} before importing content.",
        )
    expires_at = account.get("expires_at")
    if expires_at and expires_at <= datetime.now(timezone.utc).timestamp():
        raise HTTPException(
            status_code=401,
            detail=f"{provider.title()} connection expired; reconnect the account.",
        )
    return account["access_token"]


async def _list_provider_items(
    provider: str, request: Request, authorization: str | None
) -> list[dict]:
    _authorize_local_state(request, authorization)
    try:
        app_state.refresh_from_disk()
        return await integration_engine.list_items(
            provider, _provider_token(provider)
        )
    except (IntegrationNotConfigured, IntegrationRequestError, ValueError) as error:
        raise _integration_error(error) from error


@app.get("/integrations/{provider}/items")
async def list_provider_items(
    provider: Literal["pinterest", "instagram", "canva"],
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> list[dict]:
    return await _list_provider_items(provider, request, authorization)


@app.get("/integrations/pinterest/pins")
async def list_pinterest_pins(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> list[dict]:
    return await _list_provider_items("pinterest", request, authorization)


@app.get("/integrations/instagram/media")
async def list_instagram_media(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> list[dict]:
    return await _list_provider_items("instagram", request, authorization)


@app.get("/integrations/canva/designs")
async def list_canva_designs(
    request: Request, authorization: Annotated[str | None, Header()] = None
) -> list[dict]:
    return await _list_provider_items("canva", request, authorization)


async def _import_provider_item(
    provider: str,
    external_id: str,
    aspect_id: int,
    request: Request,
    authorization: str | None,
) -> dict:
    _authorize_local_state(request, authorization)
    try:
        app_state.refresh_from_disk()
        content, filename, caption = await integration_engine.import_image(
            provider, external_id, _provider_token(provider)
        )
        asset_key, _ = app_state.store_image(content, filename)
        element = app_state.add_board_element(
            caption=caption,
            image_url=asset_key,
            aspect_id=aspect_id,
            canva_design_id=external_id if provider == "canva" else None,
        )
        return element
    except (IntegrationNotConfigured, IntegrationRequestError, ValueError) as error:
        raise _integration_error(error) from error
    except OSError as error:
        raise HTTPException(status_code=422, detail="Imported image could not be processed.") from error


@app.post("/integrations/{provider}/import")
async def import_provider_item(
    provider: Literal["pinterest", "instagram", "canva"],
    payload: ProviderImportRequest,
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> dict:
    return await _import_provider_item(
        provider, payload.external_id, payload.aspect_id, request, authorization
    )


@app.post("/integrations/canva/sync/{design_id}")
async def sync_canva_design(
    design_id: str,
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> dict[str, Any]:
    _authorize_local_state(request, authorization)
    app_state.refresh_from_disk()
    matching = [
        element
        for board in app_state.snapshot()["boards"]
        for element in board["canvas_json"]["elements"]
        if element.get("canva_design_id") == design_id
    ]
    if not matching:
        raise HTTPException(status_code=404, detail="Canva design is not linked to a card.")
    try:
        content, filename, caption = await integration_engine.import_image(
            "canva", design_id, _provider_token("canva")
        )
        asset_key, _ = app_state.store_image(content, filename)
        app_state.update_board_element(
            matching[0]["id"], image_url=asset_key, caption=caption
        )
    except (IntegrationNotConfigured, IntegrationRequestError, ValueError) as error:
        raise _integration_error(error) from error
    except OSError as error:
        raise HTTPException(status_code=422, detail="Canva image could not be processed.") from error
    return app_state.board_element(matching[0]["id"])


class RenderRequest(BaseModel):
    board_id: str = Field(min_length=1, max_length=64)
    preset: Literal["lockscreen_9_16", "ig_story", "desktop_16_9"] = "lockscreen_9_16"
    show_manifested_badges: bool = True
    watermark: bool = True


def _authorize_local_state(request: Request, bearer_token: str | None) -> None:
    if app_state.remote:
        if not bearer_token or not bearer_token.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="A Supabase access token is required.")
        token = bearer_token.removeprefix("Bearer ").strip()
        try:
            response = app_state.remote.client.auth.get_user(token)
        except Exception as error:
            raise HTTPException(status_code=401, detail="Invalid Supabase access token.") from error
        if response.user.id != app_state.user_id:
            raise HTTPException(status_code=403, detail="The token does not own this Nufold data.")
        return

    client_host = request.client.host if request.client else ""
    try:
        is_local = ipaddress.ip_address(client_host).is_loopback
    except ValueError:
        is_local = client_host == "testclient"
    if not is_local:
        raise HTTPException(
            status_code=401,
            detail="Offline data is only available to local clients. Configure Supabase auth for remote access.",
        )


@app.post("/export/render")
def render_export(
    payload: RenderRequest,
    request: Request,
    authorization: Annotated[str | None, Header()] = None,
) -> Response:
    _authorize_local_state(request, authorization)
    try:
        app_state.refresh_from_disk()
        board = app_state.board_for_render(payload.board_id)
        content = render_board(
            board,
            payload.preset,
            app_state.load_asset,
            show_manifested_badges=payload.show_manifested_badges,
            watermark=payload.watermark,
        )
    except KeyError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except FileNotFoundError as error:
        raise HTTPException(status_code=404, detail=str(error)) from error
    except CutoutUnavailable as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=422, detail=str(error)) from error

    return Response(
        content=content,
        media_type="image/png",
        headers={
            "Content-Disposition": f'attachment; filename="nufold-{payload.preset}.png"'
        },
    )


@app.get("/calendar/export.ics")
def export_calendar(
    request: Request,
    user_id: str = Query(min_length=1, max_length=64),
    authorization: Annotated[str | None, Header()] = None,
) -> Response:
    _authorize_local_state(request, authorization)
    try:
        app_state.refresh_from_disk()
    except (OSError, ValueError) as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    if user_id != app_state.user_id:
        raise HTTPException(status_code=404, detail="Calendar not found.")

    return Response(
        content=build_calendar_ics(app_state.all_calendar_events()),
        media_type="text/calendar",
        headers={"Content-Disposition": 'attachment; filename="nufold.ics"'},
    )
