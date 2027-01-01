"""OAuth, catalogue retrieval, and safe media import for supported providers."""

from __future__ import annotations

import base64
import asyncio
import hashlib
import os
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlparse

import httpx


PROVIDERS = {"pinterest", "instagram", "canva"}


class IntegrationNotConfigured(RuntimeError):
    pass


class IntegrationRequestError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProviderConfig:
    client_id: str
    client_secret: str
    redirect_uri: str
    authorize_url: str
    token_url: str
    scopes: str


def _config(provider: str) -> ProviderConfig:
    if provider not in PROVIDERS:
        raise ValueError(f"Unsupported provider: {provider}")
    prefix = provider.upper()
    values = {
        "client_id": os.getenv(f"{prefix}_CLIENT_ID"),
        "client_secret": os.getenv(f"{prefix}_CLIENT_SECRET"),
        "redirect_uri": os.getenv(f"{prefix}_REDIRECT_URI"),
    }
    if not all(values.values()):
        raise IntegrationNotConfigured(
            f"Set {prefix}_CLIENT_ID, {prefix}_CLIENT_SECRET, and "
            f"{prefix}_REDIRECT_URI to connect {provider.title()}."
        )
    if provider == "pinterest":
        authorize_url = "https://www.pinterest.com/oauth/"
        token_url = "https://api.pinterest.com/v5/oauth/token"
        scopes = "boards:read,pins:read,user_accounts:read"
    elif provider == "instagram":
        authorize_url = "https://www.facebook.com/v21.0/dialog/oauth"
        token_url = "https://graph.facebook.com/v21.0/oauth/access_token"
        scopes = "instagram_basic,pages_show_list"
    else:
        authorize_url = "https://www.canva.com/api/oauth/authorize"
        token_url = "https://api.canva.com/rest/v1/oauth/token"
        scopes = "design:content:read"
    return ProviderConfig(
        **values,
        authorize_url=authorize_url,
        token_url=token_url,
        scopes=os.getenv(f"{prefix}_SCOPES", scopes),
    )


class IntegrationEngine:
    def __init__(self) -> None:
        self._pending: dict[str, dict[str, Any]] = {}

    def authorization_url(self, provider: str) -> str:
        config = _config(provider)
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(48) if provider == "canva" else None
        pending = {
            "provider": provider,
            "expires_at": time.time() + 600,
            "verifier": verifier,
        }
        self._pending[state] = pending
        params = {
            "response_type": "code",
            "client_id": config.client_id,
            "redirect_uri": config.redirect_uri,
            "scope": config.scopes,
            "state": state,
        }
        if provider == "canva" and verifier:
            challenge = base64.urlsafe_b64encode(
                hashlib.sha256(verifier.encode("ascii")).digest()
            ).rstrip(b"=").decode("ascii")
            params.update(
                {"code_challenge": challenge, "code_challenge_method": "S256"}
            )
        return f"{config.authorize_url}?{urlencode(params)}"

    def _consume_state(self, provider: str, state: str) -> dict[str, Any]:
        pending = self._pending.pop(state, None)
        if (
            pending is None
            or pending["provider"] != provider
            or pending["expires_at"] < time.time()
        ):
            raise ValueError("OAuth state is invalid, expired, or already used.")
        return pending

    async def exchange_code(self, provider: str, code: str, state: str) -> dict[str, Any]:
        config = _config(provider)
        pending = self._consume_state(provider, state)
        data: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": config.redirect_uri,
        }
        if provider == "canva":
            data["code_verifier"] = pending["verifier"]
        auth = httpx.BasicAuth(config.client_id, config.client_secret)
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                if provider == "instagram":
                    response = await client.get(
                        config.token_url,
                        params={
                            **data,
                            "client_id": config.client_id,
                            "client_secret": config.client_secret,
                        },
                    )
                else:
                    response = await client.post(
                        config.token_url,
                        data=data,
                        auth=auth,
                    )
                response.raise_for_status()
                token_data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise IntegrationRequestError(
                f"{provider.title()} authorization-code exchange failed."
            ) from error
        if not token_data.get("access_token"):
            raise IntegrationRequestError(
                f"{provider.title()} response did not include an access token."
            )
        expires_in = int(token_data.get("expires_in", 0))
        return {
            "access_token": token_data["access_token"],
            "refresh_token": token_data.get("refresh_token"),
            "expires_at": int(time.time()) + expires_in if expires_in else None,
            "token_type": token_data.get("token_type", "bearer"),
            "scope": token_data.get("scope"),
        }

    async def list_items(
        self, provider: str, access_token: str
    ) -> list[dict[str, Any]]:
        if provider == "pinterest":
            url = "https://api.pinterest.com/v5/pins"
            params = {"page_size": 25}
        elif provider == "instagram":
            url = "https://graph.instagram.com/me/media"
            params = {
                "fields": "id,caption,media_type,media_url,thumbnail_url,permalink",
                "limit": 25,
            }
        elif provider == "canva":
            url = "https://api.canva.com/rest/v1/designs"
            params = {"ownership": "owned", "page_size": 25}
        else:
            raise ValueError(f"Unsupported provider: {provider}")
        data = await self._get_json(url, access_token, params=params)
        items = data.get("items", data.get("data", []))
        return items if isinstance(items, list) else []

    async def import_image(
        self, provider: str, external_id: str, access_token: str
    ) -> tuple[bytes, str, str]:
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", external_id):
            raise ValueError("Provider item IDs may only contain letters, numbers, _ or -.")
        if provider == "pinterest":
            data = await self._get_json(
                f"https://api.pinterest.com/v5/pins/{external_id}", access_token
            )
            image_data = data.get("media", {}).get("images", {})
            image_url = next(
                (
                    value.get("url")
                    for value in image_data.values()
                    if isinstance(value, dict) and value.get("url")
                ),
                None,
            )
            caption = data.get("title") or data.get("description") or "Pinterest pin"
            filename = f"pinterest-{external_id}.png"
        elif provider == "instagram":
            data = await self._get_json(
                f"https://graph.instagram.com/{external_id}",
                access_token,
                params={"fields": "id,caption,media_type,media_url,thumbnail_url"},
            )
            image_url = data.get("media_url") or data.get("thumbnail_url")
            caption = data.get("caption") or "Instagram media"
            filename = f"instagram-{external_id}.jpg"
        elif provider == "canva":
            image_url = await self._export_canva_design(external_id, access_token)
            data = {"title": "Canva design"}
            caption = data["title"]
            filename = f"canva-{external_id}.png"
        else:
            raise ValueError(f"Unsupported provider: {provider}")

        if not image_url:
            raise IntegrationRequestError(
                f"{provider.title()} item does not contain an importable image."
            )
        self._validate_media_url(provider, image_url)
        try:
            async with httpx.AsyncClient(timeout=20, follow_redirects=False) as client:
                async with client.stream("GET", image_url) as response:
                    response.raise_for_status()
                    content_type = response.headers.get(
                        "content-type", ""
                    ).split(";", 1)[0].lower()
                    if content_type not in {"image/jpeg", "image/png", "image/webp"}:
                        raise IntegrationRequestError(
                            "Provider returned an unsupported image type."
                        )
                    length = int(response.headers.get("content-length", "0"))
                    if length > 25 * 1024 * 1024:
                        raise IntegrationRequestError("Provider image exceeds 25 MB.")
                    chunks = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > 25 * 1024 * 1024:
                            raise IntegrationRequestError("Provider image exceeds 25 MB.")
                        chunks.append(chunk)
        except httpx.HTTPError as error:
            raise IntegrationRequestError("Could not download the provider image.") from error
        return b"".join(chunks), filename, caption

    async def _export_canva_design(self, design_id: str, token: str) -> str:
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with httpx.AsyncClient(timeout=20) as client:
                response = await client.post(
                    "https://api.canva.com/rest/v1/exports",
                    headers=headers,
                    json={"design_id": design_id, "format": {"type": "png"}},
                )
                response.raise_for_status()
                job = response.json().get("job", {})
                job_id = job.get("id")
                if not job_id:
                    raise IntegrationRequestError("Canva did not return an export job.")
                for _ in range(10):
                    await asyncio.sleep(1)
                    status_response = await client.get(
                        f"https://api.canva.com/rest/v1/exports/{job_id}",
                        headers=headers,
                    )
                    status_response.raise_for_status()
                    export = status_response.json().get("job", {})
                    if export.get("status") == "success":
                        urls = export.get("urls", [])
                        if urls:
                            return urls[0]
                        raise IntegrationRequestError("Canva export has no download URL.")
                    if export.get("status") == "failed":
                        raise IntegrationRequestError("Canva could not export this design.")
        except httpx.HTTPError as error:
            raise IntegrationRequestError("Canva design export failed.") from error
        raise IntegrationRequestError("Canva design export did not finish in time.")

    @staticmethod
    async def _get_json(
        url: str, token: str, *, params: dict[str, str | int] | None = None
    ) -> dict[str, Any]:
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.get(
                    url,
                    headers={"Authorization": f"Bearer {token}"},
                    params=params,
                )
                response.raise_for_status()
                data = response.json()
        except (httpx.HTTPError, ValueError) as error:
            raise IntegrationRequestError("The provider request failed.") from error
        if not isinstance(data, dict):
            raise IntegrationRequestError("The provider returned an invalid response.")
        return data

    @staticmethod
    def _validate_media_url(provider: str, url: str) -> None:
        parsed = urlparse(url)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username:
            raise IntegrationRequestError("Provider returned an unsafe media URL.")
        allowed = {
            "pinterest": ("i.pinimg.com",),
            "instagram": ("cdninstagram.com", "fbcdn.net"),
            "canva": ("canva.com", "canvausercontent.com"),
        }[provider]
        host = parsed.hostname.lower()
        if not any(host == domain or host.endswith(f".{domain}") for domain in allowed):
            raise IntegrationRequestError("Provider media host is not allow-listed.")


integration_engine = IntegrationEngine()
