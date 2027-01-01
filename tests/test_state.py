from datetime import date, datetime, timedelta
import io

from PIL import Image

from nufold.app.state.app_state import AppState


def new_state(tmp_path) -> AppState:
    return AppState(
        tmp_path / "state.json",
        use_environment=False,
        debounce_seconds=0,
    )


def test_state_notifies_and_persists_offline(tmp_path) -> None:
    state = new_state(tmp_path)
    observed = []
    unsubscribe = state.subscribe(observed.append)

    state.set_selected_aspect(3)

    assert observed[-1]["selected_aspect_id"] == 3
    assert (tmp_path / "state.json").exists()
    assert (
        AppState(tmp_path / "state.json", use_environment=False)
        .snapshot()["selected_aspect_id"]
        == 3
    )
    unsubscribe()


def test_goal_milestones_progress_and_stamp_linked_card(tmp_path) -> None:
    state = new_state(tmp_path)
    card = state.add_board_element(caption="Run a half marathon", aspect_id=3)
    goal = state.create_goal_from_element(card["id"])
    first = state.add_milestone(goal["id"], "Start training")
    second = state.add_milestone(goal["id"], "Finish the race")

    state.toggle_milestone(first["id"])
    assert state.snapshot()["goals"][0]["progress_pct"] == 50
    assert state.snapshot()["boards"][0]["canvas_json"]["elements"][0]["is_manifested"] is False

    state.toggle_milestone(second["id"])
    assert state.snapshot()["goals"][0]["status"] == "manifested"
    assert state.snapshot()["boards"][0]["canvas_json"]["elements"][0]["is_manifested"] is True

    state.toggle_milestone(first["id"])
    assert state.snapshot()["goals"][0]["progress_pct"] == 50
    assert state.snapshot()["boards"][0]["canvas_json"]["elements"][0]["is_manifested"] is False


def test_deleting_goal_removes_milestones_and_unlinks_habits(tmp_path) -> None:
    state = new_state(tmp_path)
    goal = state.create_goal("Learn Spanish", aspect_id=5)
    milestone = state.add_milestone(goal["id"], "Finish lesson one")
    habit = state.create_habit("Study", aspect_id=5, goal_id=goal["id"])

    state.delete_goal(goal["id"])

    assert state.snapshot()["goals"] == []
    assert state.snapshot()["milestones"] == []
    assert state.snapshot()["habits"][0]["goal_id"] is None


def test_bucket_completion_stamps_pinned_card_and_can_be_reversed(tmp_path) -> None:
    state = new_state(tmp_path)
    item = state.create_bucket_item(
        "See the Northern Lights", aspect_id=7, target_year=date.today().year
    )
    card = state.pin_bucket_item(item["id"])

    state.complete_bucket_item(item["id"])
    assert state.snapshot()["bucket_items"][0]["manifested_date"] == date.today().isoformat()
    assert state.snapshot()["boards"][0]["canvas_json"]["elements"][0]["id"] == card["id"]
    assert state.snapshot()["boards"][0]["canvas_json"]["elements"][0]["is_manifested"] is True

    state.complete_bucket_item(item["id"], manifested=False)
    assert state.snapshot()["boards"][0]["canvas_json"]["elements"][0]["is_manifested"] is False


def test_habit_checkins_compute_streak_and_calendar_views(tmp_path) -> None:
    state = new_state(tmp_path)
    today = date.today()
    yesterday = today - timedelta(days=1)
    habit = state.create_habit(
        "Walk",
        aspect_id=3,
        frequency_type="specific_days",
        days_of_week=[yesterday.weekday(), today.weekday()],
        starts_on=yesterday,
        grace_days=0,
    )

    state.toggle_habit_log(habit["id"], yesterday)
    state.toggle_habit_log(habit["id"], today)

    saved_habit = state.snapshot()["habits"][0]
    assert saved_habit["current_streak"] == 2
    daily = state.daily_view(today)
    assert daily["habits"][0]["completed"] is True
    weekly = state.weekly_view(today)
    assert weekly["scheduled_count"] >= 2
    assert weekly["completed_count"] == 2
    monthly = state.monthly_view(today.year, today.month)
    assert len(monthly["days"]) in (28, 29, 30, 31)
    yearly = state.yearly_view(today.year)
    assert (yearly["columns"], yearly["rows"], len(yearly["cells"])) == (53, 7, 371)


def test_linked_habit_goal_progress_reverses_when_checkin_is_undone(tmp_path) -> None:
    state = new_state(tmp_path)
    goal = state.create_goal("Practice piano", aspect_id=5, target_count=2)
    habit = state.create_habit("Practice", aspect_id=5, goal_id=goal["id"])

    state.toggle_habit_log(habit["id"], date.today())
    assert state.snapshot()["goals"][0]["progress_pct"] == 50

    state.toggle_habit_log(habit["id"], date.today())
    assert state.snapshot()["goals"][0]["progress_pct"] == 0
    assert state.snapshot()["goals"][0]["status"] == "not_started"


def test_due_notifications_are_deduplicated_after_success(tmp_path) -> None:
    state = new_state(tmp_path)
    when = datetime(2026, 5, 12, 8, 30)
    state.register_device_token("device-token")
    habit = state.create_habit(
        "Stretch",
        aspect_id=3,
        reminder_time="08:30",
        starts_on=when.date(),
    )

    events = state.due_notifications(when)
    assert [event["key"] for event in events] == [
        f"habit:{habit['id']}:{when.date().isoformat()}"
    ]

    state.mark_notification_sent(events[0]["key"])
    assert state.due_notifications(when) == []


def test_wheel_score_uses_documented_weights(tmp_path) -> None:
    state = new_state(tmp_path)
    goal = state.create_goal("Build endurance", aspect_id=3)
    state.set_goal_progress(goal["id"], 50)
    state.add_board_element(caption="Run", aspect_id=3)
    habit = state.create_habit("Run", aspect_id=3, starts_on=date.today())
    state.toggle_habit_log(habit["id"], date.today())

    score = next(item for item in state.aspect_scores() if item["id"] == 3)

    assert score["goal_progress"] == 50
    assert score["habit_consistency_30d"] == 100
    assert score["manifestation_ratio"] == 0
    assert score["score"] == 60


def test_image_assets_are_resized_and_recoverable_offline(tmp_path) -> None:
    state = new_state(tmp_path)
    image = Image.new("RGB", (2000, 1000), "#EF4444")
    source = io.BytesIO()
    image.save(source, format="PNG")

    key, local_path = state.store_image(source.getvalue(), "../inspiration.png")

    with Image.open(local_path) as saved:
        assert saved.size == (1600, 800)
    with open(local_path, "rb") as saved:
        assert state.load_asset(key) == saved.read()
