"""Reactive Flet UI wired to the shared Nufold business state."""

from __future__ import annotations

import asyncio
import calendar as calendar_module
import io
import logging
import math
import os
import wave
from datetime import date
from pathlib import Path
from typing import Any
from urllib.parse import quote

import flet as ft
import flet_audio
import httpx
from flet_audio_recorder import AudioEncoder, AudioRecorder, AudioRecorderConfiguration
from flet_camera import Camera, CameraLensDirection, ResolutionPreset
from flet_permission_handler import PermissionHandler

from nufold.app.calendar import build_calendar_ics
from nufold.app.permissions import PermissionManager
from nufold.app.rendering import render_board, render_wheel
from nufold.app.state.app_state import ASPECTS, AppState, app_state

LOGGER = logging.getLogger(__name__)
API_URL = os.getenv("NUFOLD_API_URL", "http://127.0.0.1:8000").rstrip("/")


def _api_headers() -> dict[str, str]:
    token = os.getenv("SUPABASE_ACCESS_TOKEN")
    return {"Authorization": f"Bearer {token}"} if token else {}


def _tab_group(tabs: list[tuple[str, ft.Control]]) -> ft.Tabs:
    return ft.Tabs(
        length=len(tabs),
        expand=True,
        content=ft.Column(
            [
                ft.TabBar(tabs=[ft.Tab(label=label) for label, _ in tabs]),
                ft.TabBarView(controls=[content for _, content in tabs], expand=True),
            ],
            expand=True,
        ),
    )


def build_app(page: ft.Page, state: AppState = app_state) -> None:
    page.title = "Nufold"
    page.theme_mode = ft.ThemeMode.LIGHT
    page.padding = 20
    page.scroll = ft.ScrollMode.AUTO

    permission_handler = PermissionHandler()
    permissions = PermissionManager(permission_handler, web=page.web)
    file_picker = ft.FilePicker()
    share = ft.Share()
    audio_chunks: list[bytes] = []
    audio_config = AudioRecorderConfiguration(
        encoder=AudioEncoder.PCM16BITS,
        channels=1,
        sample_rate=44100,
    )
    recorder = AudioRecorder(
        configuration=audio_config,
        on_stream=lambda event: audio_chunks.append(event.chunk),
    )
    audio_player = flet_audio.Audio()
    page.services.extend([permission_handler, file_picker, share, recorder, audio_player])

    selected_element_id: str | None = None
    selected_aspect_id: int | None = state.snapshot()["selected_aspect_id"]
    calendar_selected_date = date.today()
    display_scale = 1.0
    recording_element_id: str | None = None
    recording_limit: asyncio.TimerHandle | None = None

    permission_notice = ft.Text(color="#A61B1B", visible=False)
    settings_button = ft.TextButton(
        "Open app settings",
        visible=False,
        on_click=lambda _: page.run_task(open_settings),
    )
    status_text = ft.Text(state.sync_status)

    def show_message(message: str, *, permission_denied: bool = False) -> None:
        permission_notice.value = message
        permission_notice.visible = True
        settings_button.visible = permission_denied
        page.update()

    async def open_settings(_: Any = None) -> None:
        opened = await permissions.open_settings()
        if not opened:
            show_message("Open this app's device settings to manage permissions.")

    async def request_permission(name: str) -> bool:
        try:
            allowed = await permissions.request(name)
        except Exception as error:
            LOGGER.exception("Could not request the %s permission.", name)
            show_message(f"{name.title()} permission could not be requested: {error}")
            return False
        if not allowed:
            show_message(
                f"{name.title()} access was denied. Other Nufold features remain available.",
                permission_denied=True,
            )
        return allowed

    def aspect_options(include_master: bool = False) -> list[ft.dropdown.Option]:
        options = [ft.dropdown.Option(str(item["id"]), item["name"]) for item in ASPECTS]
        if include_master:
            options.insert(0, ft.dropdown.Option("all", "All (Master Board)"))
        return options

    aspect_filter = ft.Dropdown(
        label="Life aspect",
        options=aspect_options(include_master=True),
        value="all" if selected_aspect_id is None else str(selected_aspect_id),
        width=280,
    )

    def on_aspect_filter(event: ft.ControlEvent) -> None:
        nonlocal selected_aspect_id
        selected_aspect_id = (
            None if event.control.value == "all" else int(event.control.value)
        )
        state.set_selected_aspect(selected_aspect_id)

    aspect_filter.on_change = on_aspect_filter

    canvas_width = min(360.0, max(180.0, (page.width or 400) - 48))
    display_scale = canvas_width / 360.0
    canvas_stack = ft.Stack(
        controls=[],
        width=canvas_width,
        height=640 * display_scale,
        clip_behavior=ft.ClipBehavior.HARD_EDGE,
    )
    board_target = ft.DragTarget(
        group="vision-board",
        content=ft.Container(
            content=canvas_stack,
            width=canvas_width,
            height=640 * display_scale,
            bgcolor="#F4F1FA",
            border=ft.Border.all(1, "#DDD6E8"),
            border_radius=16,
            clip_behavior=ft.ClipBehavior.HARD_EDGE,
        ),
    )
    board_target.on_accept = lambda event: handle_drop(event)
    inspector = ft.Column(spacing=8)
    board_status = ft.Text()

    async def save_image(data: bytes, filename: str, *, caption: str = "") -> None:
        key, _ = state.store_image(data, filename)
        state.add_board_element(
            caption=caption or Path(filename).stem,
            image_url=key,
            aspect_id=selected_aspect_id or 1,
            element_type="image",
        )
        show_message(f"Added {Path(filename).name} to the vision board.")

    async def pick_gallery(_: Any = None) -> None:
        if not await request_permission("gallery"):
            return
        try:
            files = await file_picker.pick_files(
                dialog_title="Choose an inspiration image",
                file_type=ft.FilePickerFileType.IMAGE,
                allow_multiple=False,
                with_data=True,
                compression_quality=90,
            )
            if not files:
                return
            picked = files[0]
            content = picked.bytes
            if content is None and picked.path:
                content = await asyncio.to_thread(Path(picked.path).read_bytes)
            if not content:
                raise OSError("The selected image could not be read.")
            permissions.mark_granted("gallery")
            await save_image(content, picked.name)
        except (OSError, ValueError) as error:
            LOGGER.exception("Could not import the selected gallery image.")
            show_message(f"Image import failed: {error}")

    camera = Camera(preview_enabled=True)

    async def capture_photo(_: Any = None) -> None:
        try:
            content = await camera.take_picture()
            page.pop_dialog()
            await save_image(content, "camera-photo.png", caption="Camera photo")
        except Exception as error:
            LOGGER.exception("Camera capture failed.")
            show_message(f"Camera capture failed: {error}")

    camera_dialog = ft.AlertDialog(
        modal=True,
        title=ft.Text("Take a photo"),
        content=ft.Container(content=camera, width=360, height=420),
        actions=[
            ft.TextButton("Capture", on_click=capture_photo),
            ft.TextButton("Cancel", on_click=lambda _: page.pop_dialog()),
        ],
    )

    async def open_camera(_: Any = None) -> None:
        if not await request_permission("camera"):
            return
        page.show_dialog(camera_dialog)
        try:
            devices = await camera.get_available_cameras()
            if not devices:
                page.pop_dialog()
                show_message("No camera is available on this device.")
                return
            selected_camera = next(
                (
                    item
                    for item in devices
                    if item.lens_direction == CameraLensDirection.BACK
                ),
                devices[0],
            )
            await camera.initialize(
                selected_camera,
                ResolutionPreset.MEDIUM,
                enable_audio=False,
            )
        except Exception as error:
            LOGGER.exception("Could not initialize the camera.")
            page.pop_dialog()
            show_message(f"Camera is unavailable: {error}")

    async def add_affirmation(_: Any = None) -> None:
        caption = affirmation_field.value.strip()
        if not caption:
            show_message("Enter an affirmation before adding it to your board.")
            return
        state.add_board_element(
            caption=caption,
            aspect_id=selected_aspect_id or 1,
            element_type="text",
        )
        affirmation_field.value = ""

    affirmation_field = ft.TextField(
        label="Affirmation",
        hint_text="Write a thought you want to keep close",
        expand=True,
        on_submit=add_affirmation,
    )

    palette = ft.Row(
        [
            ft.Draggable(
                group="vision-board",
                data=f"palette:{kind}",
                content=ft.Container(
                    content=ft.Row(
                        [ft.Icon(icon), ft.Text(label)],
                        spacing=8,
                    ),
                    bgcolor="#EDE7F6",
                    border_radius=10,
                    padding=10,
                ),
                content_feedback=ft.Chip(label=ft.Text(label)),
            )
            for kind, label, icon in (
                ("affirmation", "Affirmation", ft.Icons.FAVORITE_BORDER),
                ("goal", "Goal card", ft.Icons.FLAG_OUTLINED),
            )
        ],
        wrap=True,
        spacing=10,
    )

    async def start_recording(element_id: str) -> None:
        nonlocal recording_element_id, recording_limit
        if not await request_permission("microphone"):
            return
        try:
            audio_chunks.clear()
            started = await recorder.start_recording(configuration=audio_config)
            if not started:
                show_message("Voice recording did not start.")
                return
            recording_element_id = element_id
            show_message("Recording affirmation — it will stop after 60 seconds.")
            recording_limit = asyncio.get_running_loop().call_later(
                60, lambda: page.run_task(stop_recording)
            )
        except Exception as error:
            LOGGER.exception("Could not start microphone recording.")
            recording_element_id = None
            show_message(f"Recording could not start: {error}")

    async def stop_recording(_: Any = None) -> None:
        nonlocal recording_element_id, recording_limit
        if recording_element_id is None:
            return
        element_id = recording_element_id
        recording_element_id = None
        if recording_limit:
            recording_limit.cancel()
            recording_limit = None
        try:
            await recorder.stop_recording()
            stream = io.BytesIO()
            with wave.open(stream, "wb") as writer:
                writer.setnchannels(1)
                writer.setsampwidth(2)
                writer.setframerate(44100)
                writer.writeframes(b"".join(audio_chunks))
            state.attach_voice_note(element_id, stream.getvalue())
            audio_chunks.clear()
            show_message("Voice affirmation saved to this card.")
        except Exception as error:
            LOGGER.exception("Could not save microphone recording.")
            show_message(f"Voice recording could not be saved: {error}")

    async def play_voice_note(element: dict[str, Any]) -> None:
        voice_key = element.get("voice_note_url")
        if not voice_key:
            return
        try:
            await audio_player.release()
            audio_player.src = state.load_asset(voice_key)
            await audio_player.play()
        except Exception as error:
            LOGGER.exception("Could not play the voice affirmation.")
            show_message(f"Voice affirmation could not be played: {error}")

    async def select_element(element_id: str) -> None:
        nonlocal selected_element_id
        selected_element_id = element_id
        state.update_board_element(element_id)

    def handle_drop(event: ft.DragTargetEvent) -> None:
        nonlocal selected_element_id
        source = event.src.data
        point_x = event.local_position.x / display_scale
        point_y = event.local_position.y / display_scale
        if isinstance(source, str) and source.startswith("canvas:"):
            element_id = source.removeprefix("canvas:")
            element = state.board_element(element_id)
            state.update_board_element(
                element_id,
                x=point_x - element["width"] * element["scale"] / 2,
                y=point_y - element["height"] * element["scale"] / 2,
            )
            selected_element_id = element_id
        elif source == "palette:affirmation":
            state.add_board_element(
                caption="New affirmation",
                aspect_id=selected_aspect_id or 1,
                element_type="text",
                x=point_x - 80,
                y=point_y - 80,
            )
        elif source == "palette:goal":
            element = state.add_board_element(
                caption="New goal",
                aspect_id=selected_aspect_id or 1,
                element_type="goal",
                x=point_x - 80,
                y=point_y - 80,
            )
            state.create_goal_from_element(element["id"])

    async def convert_selected_to_goal(_: Any = None) -> None:
        if not selected_element_id:
            return
        element = state.board_element(selected_element_id)
        state.create_goal_from_element(selected_element_id, title=element["caption"])
        show_message("Vision card converted to an actionable goal.")

    def render_inspector(snapshot: dict[str, Any]) -> None:
        inspector.controls.clear()
        if not selected_element_id:
            return
        element = next(
            (
                item
                for board in snapshot["boards"]
                for item in board["canvas_json"]["elements"]
                if item["id"] == selected_element_id
            ),
            None,
        )
        if not element:
            return

        def set_scale(event: ft.ControlEvent) -> None:
            state.update_board_element(selected_element_id, scale=event.control.value)

        def set_rotation(event: ft.ControlEvent) -> None:
            state.update_board_element(
                selected_element_id, rotation=event.control.value
            )

        def set_aspect(event: ft.ControlEvent) -> None:
            state.update_board_element(
                selected_element_id, aspect_id=int(event.control.value)
            )

        card_actions: list[ft.Control] = [
            ft.OutlinedButton(
                "Record voice affirmation",
                icon=ft.Icons.MIC,
                on_click=lambda _: (
                    page.run_task(stop_recording)
                    if recording_element_id == selected_element_id
                    else page.run_task(start_recording, selected_element_id)
                ),
            ),
            ft.OutlinedButton(
                "Play voice pin",
                icon=ft.Icons.PLAY_ARROW,
                disabled=not element.get("voice_note_url"),
                on_click=lambda _: page.run_task(play_voice_note, element),
            ),
            ft.OutlinedButton(
                "Turn into goal",
                icon=ft.Icons.FLAG_OUTLINED,
                on_click=convert_selected_to_goal,
            ),
            ft.TextButton(
                "Delete card",
                icon=ft.Icons.DELETE_OUTLINE,
                on_click=lambda _: delete_selected(),
            ),
        ]
        if element.get("canva_design_id"):
            design_id = element["canva_design_id"]
            card_actions.extend(
                [
                    ft.OutlinedButton(
                        "Edit in Canva",
                        icon=ft.Icons.OPEN_IN_NEW,
                        on_click=lambda _: page.launch_url(
                            f"https://www.canva.com/design/{quote(design_id)}/edit"
                        ),
                    ),
                    ft.OutlinedButton(
                        "Refresh from Canva",
                        icon=ft.Icons.REFRESH,
                        on_click=lambda _: page.run_task(
                            sync_canva_design, selected_element_id
                        ),
                    ),
                ]
            )

        inspector.controls.extend(
            [
                ft.Text(
                    f"Card inspector — {element['caption']}",
                    size=18,
                    weight=ft.FontWeight.BOLD,
                ),
                ft.Text("Scale"),
                ft.Slider(
                    min=0.5,
                    max=2.5,
                    divisions=20,
                    value=element["scale"],
                    on_change=set_scale,
                ),
                ft.Text("Rotation"),
                ft.Slider(
                    min=-45,
                    max=45,
                    divisions=90,
                    value=element["rotation"],
                    on_change=set_rotation,
                ),
                ft.Dropdown(
                    label="Card aspect",
                    options=aspect_options(),
                    value=str(element["aspect_id"]),
                    on_change=set_aspect,
                ),
                ft.Row(card_actions, wrap=True),
            ]
        )

    def delete_selected() -> None:
        nonlocal selected_element_id
        if selected_element_id:
            state.delete_board_element(selected_element_id)
            selected_element_id = None

    def render_board(snapshot: dict[str, Any]) -> None:
        nonlocal display_scale
        display_scale = min(360.0, max(180.0, (page.width or 400) - 48)) / 360.0
        canvas_width = 360 * display_scale
        canvas_height = 640 * display_scale
        canvas_stack.width = canvas_width
        canvas_stack.height = canvas_height
        board_target.content.width = canvas_width
        board_target.content.height = canvas_height
        board = snapshot["boards"][0]
        elements = board["canvas_json"]["elements"]
        if selected_aspect_id is not None:
            elements = [
                item for item in elements if item["aspect_id"] == selected_aspect_id
            ]
        controls = []
        for element in sorted(elements, key=lambda item: item["z_index"]):
            preview: ft.Control
            if element.get("image_url"):
                try:
                    preview = ft.Image(
                        src=state.load_asset(element["image_url"]),
                        width=144 * display_scale * element["scale"],
                        height=112 * display_scale * element["scale"],
                        fit=ft.BoxFit.CONTAIN,
                    )
                except (FileNotFoundError, OSError):
                    preview = ft.Icon(ft.Icons.BROKEN_IMAGE_OUTLINED, size=48)
            else:
                preview = ft.Icon(
                    ft.Icons.FAVORITE
                    if element["type"] == "text"
                    else ft.Icons.FLAG_OUTLINED,
                    size=40 * element["scale"],
                )
            aspect = ASPECTS[element["aspect_id"] - 1]
            card_content = ft.Container(
                content=ft.Column(
                    [
                        preview,
                        ft.Text(
                            element["caption"],
                            max_lines=2,
                            overflow=ft.TextOverflow.ELLIPSIS,
                            text_align=ft.TextAlign.CENTER,
                        ),
                        ft.Row(
                            [
                                ft.IconButton(
                                    icon=ft.Icons.MIC,
                                    icon_size=16,
                                    visible=bool(element.get("voice_note_url")),
                                    on_click=lambda _, value=element: page.run_task(
                                        play_voice_note, value
                                    ),
                                ),
                                ft.Text(
                                    "✨ MANIFESTED" if element["is_manifested"] else "",
                                    color="#9B7412",
                                    size=11,
                                    weight=ft.FontWeight.BOLD,
                                ),
                            ],
                            alignment=ft.MainAxisAlignment.CENTER,
                        ),
                    ],
                    horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                    alignment=ft.MainAxisAlignment.CENTER,
                    spacing=4,
                ),
                width=160 * display_scale * element["scale"],
                height=160 * display_scale * element["scale"],
                padding=6,
                bgcolor="#FFFDF8",
                border=ft.Border.all(2, aspect["color_hex"]),
                border_radius=12,
            )
            controls.append(
                ft.Container(
                    content=ft.Draggable(
                        group="vision-board",
                        data=f"canvas:{element['id']}",
                        content=ft.GestureDetector(
                            content=card_content,
                            on_tap=lambda _, ident=element["id"]: page.run_task(
                                select_element, ident
                            ),
                        ),
                        content_feedback=ft.Chip(
                            label=ft.Text(element["caption"])
                        ),
                    ),
                    left=element["x"] * display_scale,
                    top=element["y"] * display_scale,
                    rotate=ft.Rotate(
                        angle=math.radians(element["rotation"])
                    ),
                )
            )
        if not controls:
            controls.append(
                ft.Container(
                    content=ft.Text(
                        "Drop a card here to start your vision board",
                        text_align=ft.TextAlign.CENTER,
                    ),
                    width=canvas_width,
                    height=canvas_height,
                    alignment=ft.Alignment.CENTER,
                )
            )
        canvas_stack.controls = controls
        board_status.value = (
            f"{len(elements)} card(s) · drag to arrange · "
            f"{state.sync_status}"
        )

    def render_goals(snapshot: dict[str, Any]) -> None:
        goals_list.controls.clear()
        habit_goal.options = [
            ft.dropdown.Option(goal["id"], goal["title"])
            for goal in snapshot["goals"]
        ]
        valid_goal_ids = {goal["id"] for goal in snapshot["goals"]}
        if habit_goal.value not in valid_goal_ids:
            habit_goal.value = None
        for goal in snapshot["goals"]:
            milestones = [
                item
                for item in snapshot["milestones"]
                if item["goal_id"] == goal["id"]
            ]
            milestone_field = ft.TextField(
                label="Add a milestone",
                expand=True,
                height=50,
            )
            due_field = ft.TextField(
                label="Due date (YYYY-MM-DD)",
                width=190,
                height=50,
            )

            def add_goal_milestone(
                _, current_goal=goal, title_field=milestone_field, date_field=due_field
            ) -> None:
                try:
                    state.add_milestone(
                        current_goal["id"],
                        title_field.value,
                        due_date=date_field.value or None,
                    )
                    title_field.value = ""
                    date_field.value = ""
                except (ValueError, KeyError) as error:
                    show_message(f"Milestone not added: {error}")

            goal_children: list[ft.Control] = [
                ft.Row(
                    [
                        ft.Text(goal["title"], expand=True, weight=ft.FontWeight.BOLD),
                        ft.Text(f"{goal['progress_pct']}% · {goal['status']}"),
                        ft.IconButton(
                            icon=ft.Icons.DELETE_OUTLINE,
                            tooltip="Delete goal",
                            on_click=lambda _, goal_id=goal["id"]: delete_goal(goal_id),
                        ),
                    ]
                ),
                ft.Text(
                    f"{ASPECTS[goal['aspect_id'] - 1]['name']} · "
                    f"Target {goal.get('target_date') or 'not set'}"
                    + (
                        f" · {goal['target_count']} habit check-ins"
                        if goal.get("target_count")
                        else ""
                    )
                ),
                ft.ProgressBar(value=goal["progress_pct"] / 100),
            ]
            goal_children.extend(
                ft.Checkbox(
                    label=item["title"],
                    value=item["is_completed"],
                    on_change=lambda _, milestone_id=item["id"]: state.toggle_milestone(
                        milestone_id
                    ),
                )
                for item in milestones
            )
            goal_children.append(
                ft.Row(
                    [
                        milestone_field,
                        due_field,
                        ft.IconButton(
                            icon=ft.Icons.ADD,
                            tooltip="Add milestone",
                            on_click=add_goal_milestone,
                        ),
                    ],
                    wrap=True,
                )
            )
            if not milestones and not goal.get("target_count"):
                progress_field = ft.TextField(
                    label="Progress %",
                    value=str(goal["progress_pct"]),
                    width=130,
                    keyboard_type=ft.KeyboardType.NUMBER,
                )

                def save_manual_progress(
                    _, current_goal=goal, field=progress_field
                ) -> None:
                    try:
                        state.set_goal_progress(
                            current_goal["id"], int(field.value.strip())
                        )
                    except (ValueError, KeyError) as error:
                        show_message(f"Progress not saved: {error}")

                goal_children.append(
                    ft.Row(
                        [
                            progress_field,
                            ft.OutlinedButton(
                                "Save progress",
                                on_click=save_manual_progress,
                            ),
                        ]
                    )
                )
            goals_list.controls.append(
                ft.Card(content=ft.Container(content=ft.Column(goal_children), padding=14))
            )

    def delete_goal(goal_id: str) -> None:
        try:
            state.delete_goal(goal_id)
        except KeyError as error:
            show_message(f"Goal could not be deleted: {error}")

    def render_bucket_items(snapshot: dict[str, Any]) -> None:
        bucket_items_list.controls = [
            ft.Card(
                content=ft.Container(
                    content=ft.Row(
                        [
                            ft.Column(
                                [
                                    ft.Text(item["title"], weight=ft.FontWeight.BOLD),
                                    ft.Text(
                                        f"Aspect {item['aspect_id']} · "
                                        f"Target {item['target_year'] or '—'} · "
                                        f"{'✨ Manifested' if item['is_manifested'] else 'On your list'}"
                                    ),
                                ],
                                expand=True,
                            ),
                            ft.IconButton(
                                icon=ft.Icons.PUSH_PIN_OUTLINED,
                                tooltip="Pin to vision board",
                                on_click=lambda _, item_id=item["id"]: state.pin_bucket_item(
                                    item_id
                                ),
                            ),
                            ft.IconButton(
                                icon=ft.Icons.CHECK_CIRCLE_OUTLINE,
                                tooltip="Mark manifested",
                                on_click=lambda _, item_id=item["id"], was_manifested=item[
                                    "is_manifested"
                                ]: state.complete_bucket_item(
                                    item_id, not was_manifested
                                ),
                            ),
                        ]
                    ),
                    padding=12,
                )
            )
            for item in snapshot["bucket_items"]
        ]

    def render_habits(snapshot: dict[str, Any]) -> None:
        habit_aspect_summary.controls.clear()
        scores_by_aspect = {
            item["id"]: item for item in state.aspect_scores()
        }
        for aspect in ASPECTS:
            aspect_habits = [
                habit
                for habit in snapshot["habits"]
                if habit["is_active"] and habit["aspect_id"] == aspect["id"]
            ]
            score = scores_by_aspect[aspect["id"]]["habit_consistency_30d"]
            best_streak = max(
                (habit["current_streak"] for habit in aspect_habits), default=0
            )
            habit_aspect_summary.controls.append(
                ft.Row(
                    [
                        ft.Text(aspect["name"], width=255),
                        ft.ProgressBar(
                            value=score / 100,
                            color=aspect["color_hex"],
                            expand=True,
                        ),
                        ft.Text(f"{score}% · {best_streak}d streak", width=120),
                    ],
                    spacing=10,
                )
            )

        habits_list.controls = [
            ft.Card(
                content=ft.Container(
                    content=ft.Row(
                        [
                            ft.Column(
                                [
                                    ft.Text(habit["title"], weight=ft.FontWeight.BOLD),
                                    ft.Text(
                                        f"{ASPECTS[habit['aspect_id'] - 1]['name']} · "
                                        f"{habit['frequency_type']} · "
                                        f"streak {habit['current_streak']} · "
                                        f"{habit.get('reminder_time') or 'No reminder'}"
                                    ),
                                ],
                                expand=True,
                            ),
                            ft.OutlinedButton(
                                (
                                    "Undo today's check-in"
                                    if any(
                                        log["habit_id"] == habit["id"]
                                        and log["log_date"] == date.today().isoformat()
                                        and log["completed"]
                                        for log in snapshot["habit_logs"]
                                    )
                                    else "Check in today"
                                ),
                                icon=ft.Icons.CHECK_CIRCLE_OUTLINE,
                                on_click=lambda _, habit_id=habit["id"]: state.toggle_habit_log(
                                    habit_id
                                ),
                            ),
                            ft.TextButton(
                                "Archive",
                                on_click=lambda _, habit_id=habit["id"]: archive_habit(
                                    habit_id
                                ),
                            ),
                        ]
                    ),
                    padding=12,
                )
            )
            for habit in snapshot["habits"]
            if habit["is_active"]
        ]

    def render_calendar(snapshot: dict[str, Any]) -> None:
        selected_date = calendar_selected_date
        calendar_date_label.value = selected_date.strftime("%B %d, %Y")
        daily = state.daily_view(selected_date)
        daily_view.controls = [
            ft.OutlinedButton(
                "Play morning affirmations",
                icon=ft.Icons.PLAY_CIRCLE_OUTLINE,
                on_click=lambda _: page.run_task(play_first_affirmation),
            ),
            *[
                ft.Row(
                    [
                        ft.Checkbox(
                            label=habit["title"],
                            value=habit["completed"],
                            on_change=lambda _, habit_id=habit["id"]: state.toggle_habit_log(
                                habit_id, selected_date
                            ),
                            disabled=selected_date > date.today(),
                        ),
                        ft.Text(f"streak {habit['current_streak']}"),
                    ]
                )
                for habit in daily["habits"]
            ],
            *[
                ft.Text(
                    f"{milestone['due_date']}: {milestone['goal_title']} — "
                    f"{milestone['title']}"
                )
                for milestone in daily["milestones"]
            ],
        ]
        if not daily["habits"]:
            daily_view.controls.append(ft.Text("No habits are scheduled for this date."))
        if not daily["milestones"]:
            daily_view.controls.append(ft.Text("No goal milestones are due today."))

        week = state.weekly_view(selected_date)
        weekly_view.controls = [
            ft.Text(
                f"{week['completion_pct']}% scheduled habits completed this week"
            ),
            *[
                ft.Row(
                    [
                        ft.Text(row["habit"]["title"], width=130),
                        *[
                            ft.Container(
                                width=28,
                                height=28,
                                bgcolor=(
                                    "#22C55E"
                                    if cell["completed"]
                                    else "#E9E4EF"
                                    if cell["scheduled"]
                                    else "#FFFFFF"
                                ),
                                border=ft.Border.all(1, "#D9D3E2"),
                                tooltip=cell["date"],
                            )
                            for cell in row["days"]
                        ],
                    ],
                    scroll=ft.ScrollMode.AUTO,
                )
                for row in week["habits"]
            ],
        ]

        month = state.monthly_view(selected_date.year, selected_date.month)
        first_day = date(selected_date.year, selected_date.month, 1)
        month_cells: list[dict[str, Any] | None] = [None] * first_day.weekday()
        month_cells.extend(month["days"])
        month_cells.extend([None] * ((-len(month_cells)) % 7))
        month_rows = [
            month_cells[index : index + 7]
            for index in range(0, len(month_cells), 7)
        ]
        month_view.controls = [
            ft.Text(selected_date.strftime("%B %Y"), size=18, weight=ft.FontWeight.BOLD),
            ft.Text("Color shows scheduled-habit completion; a gold dot marks a goal or bucket-list event."),
            ft.Row(
                [
                    ft.Container(
                        content=ft.Text(day_name, text_align=ft.TextAlign.CENTER),
                        width=38,
                    )
                    for day_name in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
                ],
                spacing=4,
            ),
            *[
                ft.Row(
                    [
                        ft.Container(width=38, height=38)
                        if day is None
                        else ft.Container(
                            content=ft.Stack(
                                width=38,
                                height=38,
                                controls=[
                                    ft.Container(
                                        content=ft.Text(
                                            str(date.fromisoformat(day["date"]).day),
                                            text_align=ft.TextAlign.CENTER,
                                        ),
                                        alignment=ft.Alignment.CENTER,
                                        width=38,
                                        height=38,
                                        border_radius=6,
                                        bgcolor=(
                                            "#E9E4EF"
                                            if day["score"] == 0
                                            else "#DDD6FE"
                                            if day["score"] < 0.5
                                            else "#A78BFA"
                                            if day["score"] < 1
                                            else "#4C1D95"
                                        ),
                                    ),
                                    ft.Container(
                                        right=3,
                                        bottom=3,
                                        width=6,
                                        height=6,
                                        border_radius=3,
                                        bgcolor="#D4AF37",
                                        visible=day["has_milestone"],
                                    ),
                                ],
                            ),
                            width=38,
                            height=38,
                            tooltip=(
                                f"{day['date']}: {day['completed']}/{day['scheduled']} "
                                f"scheduled ({round(day['score'] * 100)}%)"
                            ),
                        )
                        for day in week_cells
                    ],
                    spacing=4,
                )
                for week_cells in month_rows
            ],
        ]

        year = state.yearly_view(selected_date.year)
        year_view.controls = [
            ft.Text(
                f"{selected_date.year} · Year in Pixels",
                size=18,
                weight=ft.FontWeight.BOLD,
            ),
            ft.Row(
                [
                    ft.Column(
                        [
                            ft.Container(
                                width=10,
                                height=10,
                                bgcolor=(
                                    ASPECTS[cell["aspect_id"] - 1]["color_hex"]
                                    if cell and cell["aspect_id"]
                                    else "#E9E4EF"
                                    if cell
                                    else "#FFFFFF"
                                ),
                                opacity=cell["score"] if cell else 0,
                                tooltip=cell["date"] if cell else "",
                            )
                            for cell in year["cells"][column * 7 : (column + 1) * 7]
                        ],
                        spacing=2,
                    )
                    for column in range(53)
                ],
                scroll=ft.ScrollMode.AUTO,
                spacing=2,
            ),
        ]

    def change_calendar_month(month_delta: int) -> None:
        nonlocal calendar_selected_date
        month_index = (
            calendar_selected_date.year * 12
            + calendar_selected_date.month
            - 1
            + month_delta
        )
        year, month = divmod(month_index, 12)
        month += 1
        day = min(
            calendar_selected_date.day,
            calendar_module.monthrange(year, month)[1],
        )
        calendar_selected_date = date(year, month, day)
        render_calendar(state.snapshot())
        page.update()

    def show_calendar_today(_: Any = None) -> None:
        nonlocal calendar_selected_date
        calendar_selected_date = date.today()
        render_calendar(state.snapshot())
        page.update()

    def render_wheel_view(snapshot: dict[str, Any]) -> None:
        scores = state.aspect_scores()
        wheel_image.src = render_wheel(scores)
        wheel_rows.controls = [
            ft.Row(
                [
                    ft.Text(f"{item['name']} · {item['score']}", width=260),
                    ft.ProgressBar(value=item["score"] / 100, expand=True),
                ]
            )
            for item in scores
        ]

    def render_all(snapshot: dict[str, Any] | None = None) -> None:
        snapshot = snapshot or state.snapshot()
        render_board(snapshot)
        render_inspector(snapshot)
        render_goals(snapshot)
        render_bucket_items(snapshot)
        render_habits(snapshot)
        render_calendar(snapshot)
        render_wheel_view(snapshot)
        status_text.value = state.sync_status
        if state.last_sync_error:
            status_text.value = f"{state.sync_status} {state.last_sync_error}"
        page.update()

    async def refresh_from_state(snapshot: dict[str, Any]) -> None:
        render_all(snapshot)

    def on_state_change(snapshot: dict[str, Any]) -> None:
        page.run_task(refresh_from_state, snapshot)

    state.subscribe(on_state_change)

    async def create_goal(_: Any = None) -> None:
        try:
            target = goal_target_date.value.strip() or None
            target_count = (
                int(goal_target_count.value.strip())
                if goal_target_count.value.strip()
                else None
            )
            if target:
                await request_permission("notifications")
            state.create_goal(
                goal_title.value,
                int(goal_aspect.value),
                target_date=target,
                target_count=target_count,
            )
            goal_title.value = ""
            goal_target_date.value = ""
            goal_target_count.value = ""
        except (ValueError, KeyError) as error:
            show_message(f"Goal not saved: {error}")

    goal_title = ft.TextField(label="Goal title", expand=True)
    goal_target_date = ft.TextField(
        label="Target date (YYYY-MM-DD)", width=210, hint_text="YYYY-MM-DD"
    )
    goal_target_count = ft.TextField(
        label="Habit target count (optional)", width=210, hint_text="e.g. 30"
    )
    goal_aspect = ft.Dropdown(
        label="Life aspect",
        options=aspect_options(),
        value="1",
        width=280,
    )
    goals_list = ft.Column(spacing=8)
    goals_tab = ft.Column(
        [
            ft.Text("Goals", size=24, weight=ft.FontWeight.BOLD),
            ft.Text("Milestone completion updates goal progress and linked board cards."),
            ft.Row(
                [goal_title, goal_aspect, goal_target_date, goal_target_count],
                wrap=True,
            ),
            ft.OutlinedButton("Add goal", icon=ft.Icons.ADD, on_click=create_goal),
            goals_list,
        ],
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
    )

    async def create_bucket_item(_: Any = None) -> None:
        try:
            year = int(bucket_year.value) if bucket_year.value.strip() else None
            budget = float(bucket_budget.value) if bucket_budget.value.strip() else None
            state.create_bucket_item(
                bucket_title.value,
                int(bucket_aspect.value),
                target_year=year,
                estimated_budget=budget,
            )
            bucket_title.value = ""
            bucket_year.value = ""
            bucket_budget.value = ""
        except (ValueError, KeyError) as error:
            show_message(f"Bucket-list item not saved: {error}")

    bucket_title = ft.TextField(label="A life experience", expand=True)
    bucket_aspect = ft.Dropdown(
        label="Life aspect",
        options=aspect_options(),
        value="7",
        width=280,
    )
    bucket_year = ft.TextField(label="Target year", width=140)
    bucket_budget = ft.TextField(label="Estimated budget", width=180)
    bucket_items_list = ft.Column(spacing=8)
    bucket_tab = ft.Column(
        [
            ft.Text("Bucket List", size=24, weight=ft.FontWeight.BOLD),
            ft.Row([bucket_title, bucket_aspect, bucket_year, bucket_budget], wrap=True),
            ft.OutlinedButton(
                "Add experience", icon=ft.Icons.ADD, on_click=create_bucket_item
            ),
            bucket_items_list,
        ],
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
    )

    async def create_habit(_: Any = None) -> None:
        try:
            reminder = habit_reminder.value.strip() or None
            if reminder:
                await request_permission("notifications")
            selected_days = (
                [int(day.strip()) for day in habit_days.value.split(",") if day.strip()]
                if habit_days.value.strip()
                else None
            )
            state.create_habit(
                habit_title.value,
                int(habit_aspect.value),
                goal_id=habit_goal.value or None,
                frequency_type=habit_frequency.value,
                target_per_week=int(habit_target.value or "3"),
                days_of_week=selected_days,
                reminder_time=reminder,
            )
            habit_title.value = ""
            habit_reminder.value = ""
        except (ValueError, KeyError) as error:
            show_message(f"Habit not saved: {error}")

    habit_title = ft.TextField(label="Habit", expand=True)
    habit_aspect = ft.Dropdown(
        label="Life aspect", options=aspect_options(), value="3", width=260
    )
    habit_frequency = ft.Dropdown(
        label="Schedule",
        options=[
            ft.dropdown.Option("daily", "Daily"),
            ft.dropdown.Option("weekly_target", "Weekly target"),
            ft.dropdown.Option("specific_days", "Specific weekdays"),
        ],
        value="daily",
        width=220,
    )
    habit_target = ft.TextField(label="Weekly target", value="3", width=150)
    habit_days = ft.TextField(
        label="Weekdays (0 Mon–6 Sun)", hint_text="0,2,4", width=220
    )
    habit_reminder = ft.TextField(label="Reminder (HH:MM)", width=180)
    habit_goal = ft.Dropdown(label="Linked goal", options=[], width=260)
    habit_aspect_summary = ft.Column(spacing=6)
    habits_list = ft.Column(spacing=8)

    def archive_habit(habit_id: str) -> None:
        try:
            state.archive_habit(habit_id)
        except KeyError as error:
            show_message(f"Habit could not be archived: {error}")

    habit_tab = ft.Column(
        [
            ft.Text("Habit Tracker", size=24, weight=ft.FontWeight.BOLD),
            ft.Text(
                "Trailing 30-day completion and current streak by life aspect",
                weight=ft.FontWeight.BOLD,
            ),
            habit_aspect_summary,
            ft.Row(
                [
                    habit_title,
                    habit_aspect,
                    habit_frequency,
                    habit_target,
                    habit_days,
                    habit_reminder,
                    habit_goal,
                ],
                wrap=True,
            ),
            ft.OutlinedButton("Add habit", icon=ft.Icons.ADD, on_click=create_habit),
            habits_list,
        ],
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
    )

    daily_view = ft.Column(spacing=8)
    weekly_view = ft.Column(spacing=8)
    month_view = ft.Column(spacing=8)
    year_view = ft.Column(spacing=8)
    calendar_date_label = ft.Text()
    calendar_tab = ft.Column(
        [
            ft.Text("Calendar", size=24, weight=ft.FontWeight.BOLD),
            ft.Text("Daily check-ins, weekly consistency, monthly heatmap, and year in pixels."),
            ft.Row(
                [
                    ft.IconButton(
                        icon=ft.Icons.CHEVRON_LEFT,
                        tooltip="Previous month",
                        on_click=lambda _: change_calendar_month(-1),
                    ),
                    ft.TextButton("Today", on_click=show_calendar_today),
                    calendar_date_label,
                    ft.IconButton(
                        icon=ft.Icons.CHEVRON_RIGHT,
                        tooltip="Next month",
                        on_click=lambda _: change_calendar_month(1),
                    ),
                ],
                alignment=ft.MainAxisAlignment.CENTER,
            ),
            _tab_group(
                [
                    ("Daily", daily_view),
                    ("Weekly", weekly_view),
                    ("Monthly", month_view),
                    ("Yearly", year_view),
                ]
            ),
            ft.OutlinedButton(
                "Sync / export .ics",
                icon=ft.Icons.CALENDAR_MONTH,
                on_click=lambda _: page.run_task(export_calendar_file),
            ),
        ],
        spacing=12,
        expand=True,
    )

    async def export_calendar_file(_: Any = None) -> None:
        if not await request_permission("calendar"):
            return
        ics = build_calendar_ics(state.all_calendar_events())
        await file_picker.save_file(
            dialog_title="Export Nufold calendar",
            file_name="nufold.ics",
            src_bytes=ics,
        )
        permissions.mark_granted("calendar")
        show_message("Calendar export is ready to import into your device calendar.")

    async def play_first_affirmation(_: Any = None) -> None:
        affirmations = state.daily_view()["affirmations"]
        if affirmations:
            await play_voice_note(affirmations[0])
        else:
            show_message("Record a voice affirmation on a board card first.")

    wheel_image = ft.Image(src=render_wheel(state.aspect_scores()), width=520, height=520)
    wheel_rows = ft.Column(spacing=8)
    wheel_tab = ft.Column(
        [
            ft.Text("Wheel of Life", size=24, weight=ft.FontWeight.BOLD),
            ft.Text("40% goals · 40% trailing 30-day habit consistency · 20% manifestations"),
            ft.Row([wheel_image], alignment=ft.MainAxisAlignment.CENTER),
            wheel_rows,
        ],
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
    )

    async def connect_provider(provider: str) -> None:
        try:
            async with httpx.AsyncClient(timeout=10) as client:
                response = await client.get(f"{API_URL}/auth/{provider}/login")
                response.raise_for_status()
            await page.launch_url(response.json()["authorize_url"])
        except (httpx.HTTPError, KeyError, ValueError) as error:
            LOGGER.exception("Could not start %s OAuth.", provider)
            show_message(f"{provider.title()} could not connect: {error}")

    async def import_provider_item(
        provider: str, item: dict[str, Any], dialog: ft.AlertDialog
    ) -> None:
        external_id = item.get("id")
        if not external_id:
            show_message("This provider item has no importable ID.")
            return
        try:
            async with httpx.AsyncClient(timeout=30) as client:
                response = await client.post(
                    f"{API_URL}/integrations/{provider}/import",
                    headers=_api_headers(),
                    json={
                        "external_id": external_id,
                        "aspect_id": selected_aspect_id or 1,
                    },
                )
                response.raise_for_status()
            state.refresh_from_disk()
            render_all()
            page.pop_dialog()
            show_message(f"Imported from {provider.title()}.")
        except (httpx.HTTPError, OSError, ValueError) as error:
            LOGGER.exception("Could not import %s item.", provider)
            show_message(f"{provider.title()} import failed: {error}")

    async def sync_canva_design(element_id: str) -> None:
        element = state.board_element(element_id)
        design_id = element.get("canva_design_id")
        if not design_id:
            return
        try:
            async with httpx.AsyncClient(timeout=45) as client:
                response = await client.post(
                    f"{API_URL}/integrations/canva/sync/{quote(design_id)}",
                    headers=_api_headers(),
                )
                response.raise_for_status()
            state.refresh_from_disk()
            render_all()
            show_message("The Canva design has been refreshed on this card.")
        except (httpx.HTTPError, OSError, ValueError, KeyError) as error:
            LOGGER.exception("Could not refresh the Canva design.")
            show_message(f"Canva refresh failed: {error}")

    async def browse_provider(provider: str) -> None:
        endpoints = {
            "pinterest": "pins",
            "instagram": "media",
            "canva": "designs",
        }
        try:
            async with httpx.AsyncClient(timeout=15) as client:
                response = await client.get(
                    f"{API_URL}/integrations/{provider}/{endpoints[provider]}",
                    headers=_api_headers(),
                )
                response.raise_for_status()
            items = response.json()
            choices = []
            for item in items:
                title = (
                    item.get("title")
                    or item.get("caption")
                    or item.get("name")
                    or item.get("id")
                )
                choices.append(
                    ft.ListTile(
                        leading=ft.Icon(ft.Icons.IMAGE_OUTLINED),
                        title=ft.Text(str(title)[:100]),
                        subtitle=ft.Text(str(item.get("id", ""))),
                        on_click=lambda _, candidate=item: page.run_task(
                            import_provider_item, provider, candidate, dialog
                        ),
                    )
                )
            if not choices:
                choices.append(ft.Text("No importable items were found."))
            dialog = ft.AlertDialog(
                modal=True,
                title=ft.Text(f"{provider.title()} inspiration"),
                content=ft.Container(
                    content=ft.Column(choices, scroll=ft.ScrollMode.AUTO),
                    width=500,
                    height=480,
                ),
                actions=[ft.TextButton("Close", on_click=lambda _: page.pop_dialog())],
            )
            page.show_dialog(dialog)
        except (httpx.HTTPError, KeyError, ValueError) as error:
            LOGGER.exception("Could not load %s items.", provider)
            show_message(f"{provider.title()} items unavailable: {error}")

    integration_tab = ft.Column(
        [
            ft.Text("Inspiration imports", size=24, weight=ft.FontWeight.BOLD),
            ft.Text("Connect an account to browse and import saved inspiration."),
            *[
                ft.Card(
                    content=ft.Container(
                        content=ft.Row(
                            [
                                ft.Text(provider.title(), weight=ft.FontWeight.BOLD),
                                ft.OutlinedButton(
                                    "Connect",
                                    on_click=lambda _, name=provider: page.run_task(
                                        connect_provider, name
                                    ),
                                ),
                                ft.OutlinedButton(
                                    "Browse",
                                    on_click=lambda _, name=provider: page.run_task(
                                        browse_provider, name
                                    ),
                                ),
                            ],
                            wrap=True,
                            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        ),
                        padding=12,
                    )
                )
                for provider in ("pinterest", "instagram", "canva")
            ],
        ],
        spacing=12,
    )

    async def export_wallpaper(_: Any = None, *, story: bool = False) -> None:
        if not await request_permission("storage"):
            return
        board = state.snapshot()["boards"][0]
        preset = "ig_story" if story else "lockscreen_9_16"
        try:
            content = render_board(
                board,
                preset,
                state.load_asset,
                show_manifested_badges=True,
                watermark=True,
            )
            filename = "nufold-story.png" if story else "nufold-4k-wallpaper.png"
            if story:
                await share.share_files(
                    [
                        ft.ShareFile.from_bytes(
                            content, name=filename, mime_type="image/png"
                        )
                    ],
                    title="Share Nufold Story",
                    text="My vision. My reality. Unfolding.",
                )
            else:
                await file_picker.save_file(
                    dialog_title="Save 4K wallpaper",
                    file_name=filename,
                    src_bytes=content,
                )
            permissions.mark_granted("storage")
            show_message("Your export is ready.")
        except (OSError, ValueError) as error:
            LOGGER.exception("Wallpaper export failed.")
            show_message(f"Export failed: {error}")

    async def export_story(_: Any = None) -> None:
        await export_wallpaper(story=True)

    vision_tab = ft.Column(
        [
            ft.Text("Your vision, made tangible.", size=24, weight=ft.FontWeight.BOLD),
            ft.Text("Select an aspect, add inspiration, and drag cards to arrange them."),
            aspect_filter,
            ft.Row(
                [
                    ft.OutlinedButton(
                        "Take photo", icon=ft.Icons.CAMERA_ALT, on_click=open_camera
                    ),
                    ft.OutlinedButton(
                        "Choose from gallery",
                        icon=ft.Icons.PHOTO_LIBRARY_OUTLINED,
                        on_click=pick_gallery,
                    ),
                    ft.OutlinedButton(
                        "Save 4K wallpaper",
                        icon=ft.Icons.WALLPAPER,
                        on_click=export_wallpaper,
                    ),
                    ft.OutlinedButton(
                        "Share Story",
                        icon=ft.Icons.SHARE,
                        on_click=lambda _: page.run_task(export_story),
                    ),
                ],
                wrap=True,
            ),
            ft.Row([affirmation_field, ft.IconButton(icon=ft.Icons.ADD, on_click=add_affirmation)]),
            palette,
            board_target,
            board_status,
            inspector,
        ],
        spacing=12,
        scroll=ft.ScrollMode.AUTO,
    )

    fcm_token = ft.TextField(
        label="Firebase device token (optional)",
        hint_text="Register a token from your app's Firebase messaging setup",
        expand=True,
    )

    def save_fcm_token(_: Any = None) -> None:
        try:
            state.register_device_token(fcm_token.value.strip())
            show_message("This device is registered for configured push reminders.")
        except ValueError as error:
            show_message(str(error))

    preferences_tab = ft.Column(
        [
            ft.Text("Device reminders", size=24, weight=ft.FontWeight.BOLD),
            ft.Text("Notification permission is requested only when saving a habit reminder."),
            fcm_token,
            ft.OutlinedButton(
                "Register push token",
                icon=ft.Icons.NOTIFICATIONS_ACTIVE_OUTLINED,
                on_click=save_fcm_token,
            ),
            ft.Text("For server push, install the notifications extra and configure Firebase credentials."),
        ],
        spacing=12,
    )

    page.appbar = ft.AppBar(
        title=ft.Column(
            [
                ft.Text("Nufold"),
                ft.Text("Your vision. Your reality. Unfolding.", size=12),
            ],
            spacing=0,
        ),
        bgcolor="#F4F1FA",
    )
    page.add(
        ft.Column(
            [
                permission_notice,
                settings_button,
                status_text,
                _tab_group(
                    [
                        ("Vision Board", vision_tab),
                        ("Goals", goals_tab),
                        ("Bucket List", bucket_tab),
                        ("Habits", habit_tab),
                        ("Calendar", calendar_tab),
                        ("Wheel of Life", wheel_tab),
                        ("Imports", integration_tab),
                        ("Reminders", preferences_tab),
                    ]
                ),
            ],
            expand=True,
        )
    )

    for goal in state.snapshot()["goals"]:
        habit_goal.options.append(ft.dropdown.Option(goal["id"], goal["title"]))
    render_all()
