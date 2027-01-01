"""Entrypoint for the reactive Nufold Flet application."""

import flet as ft

from nufold.app.ui import build_app


def main(page: ft.Page) -> None:
    build_app(page)


if __name__ == "__main__":
    ft.run(main)
