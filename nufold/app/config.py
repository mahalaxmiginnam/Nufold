"""Load ignored local Supabase credentials before constructing AppState."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


def load_local_config(path: str | Path | None = None) -> None:
    config_path = Path(
        path
        or os.getenv("NUFOLD_SUPABASE_CONFIG")
        or Path(__file__).resolve().parents[3] / "supabase.local.yaml"
    ).expanduser()
    if not config_path.is_file():
        return

    import yaml

    try:
        contents: Any = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError) as error:
        raise ValueError(f"Could not read Supabase config {config_path}: {error}") from error
    if not isinstance(contents, dict):
        raise ValueError(f"Supabase config {config_path} must contain a YAML mapping.")

    supabase = contents.get("supabase", {})
    if not isinstance(supabase, dict):
        raise ValueError("The 'supabase' YAML value must be a mapping.")
    if supabase.get("database_password") or supabase.get("password"):
        raise ValueError(
            "Nufold does not use a PostgreSQL database password. "
            "Use a Supabase Auth access token so row-level security remains active."
        )

    mapping = {
        "url": "SUPABASE_URL",
        "anon_key": "SUPABASE_ANON_KEY",
        "access_token": "SUPABASE_ACCESS_TOKEN",
        "user_id": "NUFOLD_USER_ID",
    }
    for config_key, env_key in mapping.items():
        value = supabase.get(config_key)
        if value is not None and not isinstance(value, str):
            raise ValueError(f"Supabase config '{config_key}' must be a string.")
        if value and env_key not in os.environ:
            os.environ[env_key] = value

    api = contents.get("api", {})
    if not isinstance(api, dict):
        raise ValueError("The 'api' YAML value must be a mapping.")
    api_url = api.get("base_url")
    if api_url is not None and not isinstance(api_url, str):
        raise ValueError("API config 'base_url' must be a string.")
    if api_url and "NUFOLD_API_URL" not in os.environ:
        os.environ["NUFOLD_API_URL"] = api_url
