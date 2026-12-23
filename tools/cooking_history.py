"""Cooking history: what Cookidoo recorded as cooked."""

from datetime import date, datetime
from typing import Annotated, Any

from fastmcp.exceptions import ToolError
from pydantic import Field

from security import ID_PATTERN, tool_error
from tools.common import READ_ONLY, Page, more_pages, one_line, service, tool

RECIPE_TYPES = {"VORWERK": "recipe", "CUSTOMER": "custom recipe"}


def _event(entry: Any) -> tuple[datetime, str, str, str] | None:
    """(time, recipe ID, name, type) of a history entry, or None when it can't be read."""
    try:
        recipe = entry["recipe"]
        cooked_at = datetime.fromisoformat(entry["details"]["timestamp"])
        recipe_id = recipe["id"]
        if cooked_at.tzinfo is None or not ID_PATTERN.fullmatch(recipe_id):
            return None
    except (KeyError, TypeError, ValueError):
        return None
    kind = str(recipe.get("type"))
    name = one_line(recipe.get("title") or recipe.get("asciiTitle")) or "(no name)"
    return cooked_at, recipe_id, name, RECIPE_TYPES.get(kind, f"unknown type {one_line(kind)}")


@tool(READ_ONLY)
async def get_cooking_history(
    from_day: date | None = None,
    to_day: date | None = None,
    page: Page = 0,
    page_size: Annotated[int, Field(ge=1, le=100)] = 20,
) -> str:
    """
    List the recipes Cookidoo recorded as cooked, newest first. Planned recipes are not in it
    (see get_meal_plan_week).

    What Cookidoo does not record, so never state it as fact:
    - The servings. Assume the recipe's own servings (get_recipe_details or get_custom_recipe),
      say that it is an assumption, and ask the user if they roughly followed the recipe and
      its servings before using the amounts, e.g. to update a pantry.
    - Whether the recipe was finished, or cooked on the Thermomix or only marked as cooked.
    - Possibly earlier times: Cookidoo appears to keep only the latest time per recipe.

    The event ID is made from the recipe ID and the time, as Cookidoo has none. It is the same
    on every call, so it can be used to handle each event only once. Cooking a recipe again
    gives a new event ID.

    Args:
        from_day: First day to include, as YYYY-MM-DD
        to_day: Last day to include, as YYYY-MM-DD
        page: Page number, starting at 0
        page_size: Events per page (default: 20, max: 100)
    """
    if from_day and to_day and from_day > to_day:
        raise ToolError("from_day is after to_day.")
    try:
        entries = await service().get_cooking_history()
    except Exception as e:
        raise tool_error("Failed to get the cooking history", e) from e

    events = [_event(entry) for entry in entries]
    readable = sorted((e for e in events if e), reverse=True)
    unreadable = len(events) - len(readable)
    if unreadable and not readable:
        raise ToolError(
            f"Cookidoo returned {unreadable} history entries in a format this server can't read."
        )
    # Days are in the server's time zone (TZ)
    found = [
        e
        for e in readable
        if (not from_day or e[0].astimezone().date() >= from_day)
        and (not to_day or e[0].astimezone().date() <= to_day)
    ]
    warning = [f"Warning: {unreadable} more entries could not be read."] if unreadable else []
    if not readable:
        return "Cookidoo's cooking history is empty."
    if not found:
        oldest, newest = readable[-1][0].astimezone(), readable[0][0].astimezone()
        return "\n".join(
            [
                f"Nothing recorded in that period. The history has {len(readable)} events, from "
                f"{oldest.date().isoformat()} to {newest.date().isoformat()}.",
                *warning,
            ]
        )

    shown = found[page * page_size : (page + 1) * page_size]
    if not shown:
        raise ToolError(f"No page {page}: there are {len(found)} events.")
    lines = [f"{len(found)} recorded as cooked (servings are not recorded):"]
    for cooked_at, recipe_id, name, kind in shown:
        stamp = cooked_at.isoformat().replace("+00:00", "Z")
        lines.append(
            f"- {name} | {kind} ID: {recipe_id} | "
            f"{cooked_at.astimezone().isoformat(timespec='minutes')}\n"
            f"  Event ID: {recipe_id}@{stamp}"
        )
    pages = -(-len(found) // page_size)
    return "\n".join([*lines, "", more_pages(page, pages), *warning])
