from types import SimpleNamespace

import flet as ft

from nufold.app.state.app_state import AppState
from nufold.app.ui import build_app


class FakePage:
    width = 800
    web = False

    def __init__(self) -> None:
        self.services = []

    def add(self, *controls) -> None:
        self.controls = controls

    def update(self) -> None:
        pass

    def run_task(self, handler, *_args, **_kwargs) -> None:
        assert callable(handler)


def test_vision_board_accepts_and_moves_dragged_cards(tmp_path) -> None:
    page = FakePage()
    state = AppState(tmp_path / "state.json", use_environment=False)
    build_app(page, state)
    root = page.controls[0]
    tabs = root.controls[3]
    assert tabs.length == 8
    assert tabs.content.controls[0].tabs[0].label == "Vision Board"

    board = tabs.content.controls[1].controls[0].controls[6]
    accept_drop = board.on_accept

    accept_drop(
        SimpleNamespace(
            src=SimpleNamespace(data="palette:affirmation"),
            local_position=ft.Offset(120, 80),
        )
    )
    card = state.snapshot()["boards"][0]["canvas_json"]["elements"][0]
    assert (card["x"], card["y"]) == (40, 0)

    accept_drop(
        SimpleNamespace(
            src=SimpleNamespace(data=f"canvas:{card['id']}"),
            local_position=ft.Offset(240, 150),
        )
    )
    moved = state.snapshot()["boards"][0]["canvas_json"]["elements"][0]
    assert (moved["x"], moved["y"]) == (160, 70)


def test_tracker_tabs_render_with_goals_habits_and_heatmap_data(tmp_path) -> None:
    page = FakePage()
    state = AppState(tmp_path / "tracker-state.json", use_environment=False)
    goal = state.create_goal("Read 12 books", aspect_id=5)
    linked_goal = state.create_goal("Exercise 20 times", aspect_id=3, target_count=20)
    state.add_milestone(goal["id"], "Finish the first book")
    state.create_habit("Exercise", aspect_id=3, goal_id=linked_goal["id"])

    build_app(page, state)

    tabs = page.controls[0].controls[3]
    assert tabs.length == 8
    goals_tab = tabs.content.controls[1].controls[1]
    habits_tab = tabs.content.controls[1].controls[3]
    calendar_tab = tabs.content.controls[1].controls[4]
    assert goals_tab.controls[4].controls
    assert len(habits_tab.controls[2].controls) == 8
    assert calendar_tab.controls[3].content.controls[1].controls
