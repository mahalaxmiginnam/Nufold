import io

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from nufold.api import app

client = TestClient(app)


@pytest.mark.parametrize(
    ("aspect_ratio", "expected_size"),
    [("9:16", (2160, 3840)), ("19.5:9", (2160, 4680))],
)
def test_wallpaper_exports_requested_4k_dimensions(
    aspect_ratio: str, expected_size: tuple[int, int]
) -> None:
    response = client.post(
        "/exports/wallpaper",
        params={"aspect_ratio": aspect_ratio},
        json={"elements": [{"text": "Nufold", "x": 0.1, "y": 0.2}]},
    )

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.size == expected_size


def test_wallpaper_rejects_unsupported_aspect_ratio() -> None:
    response = client.post("/exports/wallpaper?aspect_ratio=1:1", json={})

    assert response.status_code == 422


def test_oauth_login_requires_provider_credentials() -> None:
    response = client.get("/integrations/pinterest/authorize")

    assert response.status_code == 503
    assert "PINTEREST_CLIENT_ID" in response.json()["detail"]


def test_share_stub_identifies_provider_and_status() -> None:
    response = client.post(
        "/integrations/canva/share",
        json={"text": "My vision"},
    )

    assert response.status_code == 200
    assert response.json()["provider"] == "canva"
    assert response.json()["status"] == "stub"


def test_story_renderer_uses_instagram_dimensions(monkeypatch, tmp_path) -> None:
    from nufold.app.state.app_state import AppState
    import nufold.api as api

    state = AppState(tmp_path / "api-state.json", use_environment=False)
    board_id = state.snapshot()["boards"][0]["id"]
    monkeypatch.setattr(api, "app_state", state)

    response = client.post(
        "/export/render",
        json={"board_id": board_id, "preset": "ig_story"},
    )

    assert response.status_code == 200
    with Image.open(io.BytesIO(response.content)) as image:
        assert image.size == (1080, 1920)


def test_ics_export_includes_goals_milestones_and_bucket_year(
    monkeypatch, tmp_path
) -> None:
    from datetime import date, timedelta

    from nufold.app.state.app_state import AppState
    import nufold.api as api

    state = AppState(tmp_path / "calendar-state.json", use_environment=False)
    event_date = date.today() + timedelta(days=10)
    goal = state.create_goal("Finish, strong", aspect_id=1, target_date=event_date)
    state.add_milestone(goal["id"], "First; milestone", due_date=event_date)
    state.create_bucket_item("Visit Iceland", aspect_id=7, target_year=event_date.year)
    monkeypatch.setattr(api, "app_state", state)

    response = client.get(
        "/calendar/export.ics",
        params={"user_id": state.user_id},
    )

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/calendar")
    assert "SUMMARY:Finish\\, strong" in response.text
    assert "SUMMARY:Finish\\, strong: First\\; milestone" in response.text
    assert "SUMMARY:Visit Iceland" in response.text


def test_oauth_login_reports_missing_provider_configuration(monkeypatch) -> None:
    monkeypatch.delenv("PINTEREST_CLIENT_ID", raising=False)
    monkeypatch.delenv("PINTEREST_CLIENT_SECRET", raising=False)
    monkeypatch.delenv("PINTEREST_REDIRECT_URI", raising=False)

    response = client.get("/auth/pinterest/login")

    assert response.status_code == 503
    assert "PINTEREST_CLIENT_ID" in response.json()["detail"]


def test_canva_sync_replaces_linked_card_image(monkeypatch, tmp_path) -> None:
    import nufold.api as api
    from nufold.app.state.app_state import AppState

    image = Image.new("RGB", (4, 4), "#7C3AED")
    output = io.BytesIO()
    image.save(output, format="PNG")

    class FakeIntegrationEngine:
        async def import_image(self, provider, design_id, token):
            assert (provider, design_id, token) == ("canva", "design_123", "token")
            return output.getvalue(), "design.png", "Updated Canva design"

    state = AppState(tmp_path / "canva-state.json", use_environment=False)
    card = state.add_board_element(
        caption="Original", canva_design_id="design_123"
    )
    state.store_oauth_account("canva", {"access_token": "token"})
    monkeypatch.setattr(api, "app_state", state)
    monkeypatch.setattr(api, "integration_engine", FakeIntegrationEngine())

    response = client.post("/integrations/canva/sync/design_123")

    assert response.status_code == 200
    updated = state.board_element(card["id"])
    assert updated["caption"] == "Updated Canva design"
    assert updated["image_url"].startswith("user-assets/")
