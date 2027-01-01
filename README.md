# Nufold

**Your vision. Your reality. Unfolding.**

Nufold is a Python-first life-planning app for Android, iOS, and Web. Flet provides the client UI, FastAPI serves exports and provider integrations, Pillow renders board images, and Supabase is the optional cloud database and private media store.

## Run locally

Requires Python 3.10 or later. Install the project and development dependencies:

```bash
python -m venv .venv
source .venv/bin/activate  # Windows: .venv\Scripts\activate
python -m pip install -e ".[dev]"
```

Run the API and app in separate terminals:

```bash
uvicorn nufold.api:app --host 127.0.0.1 --port 8000
flet run --web --host 0.0.0.0 --port 8550 .
```

The API health check is `http://127.0.0.1:8000/health`; interactive API documentation is at `/docs`. The Flet client defaults to that local API address. Set `NUFOLD_API_URL` when the client needs to reach an API at another address.

State is saved atomically to `~/.nufold/state.json` with media in a sibling `media/` directory. Set `NUFOLD_STATE_PATH` to choose another state file. Without Supabase configuration, the app works offline using that local state.

## Features

- Reactive shared state for the eight canonical life aspects, vision cards, goals and milestones, bucket-list items, habits, and check-ins.
- Drag-and-drop vision board with per-card aspect, size, rotation, affirmation audio, manifestation status, and image import.
- Daily, weekly, monthly, and yearly habit/calendar views; RFC-5545 `.ics` export.
- Wheel of Life score: 40% active-goal progress, 40% trailing 30-day habit consistency, and 20% manifestation ratio.
- Pillow exports at 2160 × 3840 (4K lockscreen), 1080 × 1920 (Story), and 3840 × 2160 (desktop). `POST /export/render` renders a saved board. The simpler `POST /exports/wallpaper` endpoint accepts text-only wallpaper input.
- Pinterest, Instagram, and Canva OAuth/catalogue import flows when provider credentials are configured. Canva cards have edit/refresh actions. Native inbound share intents and provider share destinations remain platform-specific follow-up work.
- Just-in-time permission prompts for camera, gallery, storage, microphone, calendar, and notifications.

## Supabase cloud sync

Create a Supabase project and run [`supabase/schema.sql`](supabase/schema.sql) in its SQL editor. It creates the profile trigger, eight life aspects, app tables, row-level security policies, and private image/audio buckets.

For server-side cloud sync, configure these environment variables in the trusted app/API environment:

```text
SUPABASE_URL
SUPABASE_ANON_KEY
SUPABASE_ACCESS_TOKEN
NUFOLD_USER_ID
```

Copy [`supabase.local.yaml.example`](supabase.local.yaml.example) to `supabase.local.yaml` and fill in the project URL, anon key, a Supabase Auth access token, and that token's user UUID. The local YAML file is ignored by Git and loaded automatically; matching environment variables override its values. Nufold uses Supabase Auth/PostgREST and Storage, **not** the PostgreSQL connection password. Do not put that database password in the YAML file. The UI currently has no interactive Supabase sign-in screen, so obtain the user access token through a trusted Supabase Auth flow before enabling remote sync.

Data changes remain locally persisted if cloud sync fails. Never place service-role keys or user access tokens in source control or a distributable client.

## Provider OAuth and push reminders

Each OAuth provider needs a registered application and its own callback URI. Configure `PINTEREST_CLIENT_ID`, `PINTEREST_CLIENT_SECRET`, `PINTEREST_REDIRECT_URI` (and the corresponding `INSTAGRAM_*` or `CANVA_*` variables). The API exposes `/auth/{provider}/login`, `/auth/{provider}/callback`, and provider list/import routes. The separate `/integrations/{provider}/share` routes are still stubs.

Push delivery is optional. Install `python -m pip install -e ".[notifications]"`, set `FIREBASE_CREDENTIALS` to a Firebase Admin service-account file available only to the API, and run a single API worker for the local persistent reminder deduplication. The device token field is currently a manual registration stub; native FCM token acquisition needs platform setup.

## Permissions and tests

Android and iOS permission declarations are in `pyproject.toml`. Sensitive permissions are requested when a feature is used; Web uses browser prompts and file downloads instead. Building native packages requires the relevant Flet build tools and platform SDKs.

Run checks with:

```bash
pytest
```

Apply the SQL schema only to the Supabase project you intend to use. Do not configure cloud access with a PostgreSQL connection password; the app uses Supabase Auth/PostgREST and Storage.
