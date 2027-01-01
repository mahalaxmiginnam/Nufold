"""Calendar aggregation serialization helpers."""

from datetime import date, datetime, timedelta, timezone
from typing import Any


def _escape_ics(value: str) -> str:
    return (
        value.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold_ics_line(line: str) -> list[str]:
    result: list[str] = []
    current = ""
    current_bytes = 0
    for character in line:
        encoded_size = len(character.encode("utf-8"))
        if current_bytes + encoded_size > 75:
            result.append(current)
            current = " "
            current_bytes = 1
        current += character
        current_bytes += encoded_size
    result.append(current)
    return result


def build_calendar_ics(
    events: list[dict[str, Any]], generated_at: datetime | None = None
) -> bytes:
    stamp = (generated_at or datetime.now(timezone.utc)).astimezone(
        timezone.utc
    ).strftime("%Y%m%dT%H%M%SZ")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Nufold//Life Planner 1.0//EN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
    ]
    for event in events:
        event_day = date.fromisoformat(event["date"])
        start = event_day.strftime("%Y%m%d")
        end = (event_day + timedelta(days=1)).strftime("%Y%m%d")
        lines.extend(
            [
                "BEGIN:VEVENT",
                f"UID:{_escape_ics(event['id'])}@nufold",
                f"DTSTAMP:{stamp}",
                f"DTSTART;VALUE=DATE:{start}",
                f"DTEND;VALUE=DATE:{end}",
                f"SUMMARY:{_escape_ics(event['title'])}",
                f"CATEGORIES:{_escape_ics(event['kind'])}",
                "END:VEVENT",
            ]
        )
    lines.append("END:VCALENDAR")
    folded = [line for raw_line in lines for line in _fold_ics_line(raw_line)]
    return ("\r\n".join(folded) + "\r\n").encode("utf-8")
