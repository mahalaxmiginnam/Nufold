import os

import pytest

from nufold.app.config import load_local_config


def test_local_yaml_supplies_supabase_environment(tmp_path) -> None:
    config = tmp_path / "supabase.yaml"
    config.write_text(
        "supabase:\n"
        "  url: https://project.supabase.co\n"
        "  anon_key: anon-placeholder\n"
        "  access_token: jwt-placeholder\n"
        "  user_id: 00000000-0000-0000-0000-000000000001\n",
        encoding="utf-8",
    )
    keys = (
        "SUPABASE_URL",
        "SUPABASE_ANON_KEY",
        "SUPABASE_ACCESS_TOKEN",
        "NUFOLD_USER_ID",
    )
    original = {key: os.environ.get(key) for key in keys}
    try:
        for key in keys:
            os.environ.pop(key, None)
        load_local_config(config)
        assert os.environ["SUPABASE_URL"] == "https://project.supabase.co"
        assert os.environ["SUPABASE_ACCESS_TOKEN"] == "jwt-placeholder"
    finally:
        for key, value in original.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


def test_local_yaml_rejects_database_password(monkeypatch, tmp_path) -> None:
    config = tmp_path / "supabase.yaml"
    config.write_text(
        "supabase:\n  database_password: not-used\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="does not use a PostgreSQL database password"):
        load_local_config(config)
