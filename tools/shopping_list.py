"""Shopping list tools."""

import re
from collections import defaultdict
from typing import Annotated

from fastmcp.exceptions import ToolError
from pydantic import BaseModel, Field

from schemas import MAX_SERVINGS
from security import MAX_IDS, tool_error, validate_id, validate_ids
from tools.common import (
    DESTRUCTIVE,
    DESTRUCTIVE_IDEMPOTENT,
    MAX_NAME_LENGTH,
    READ_ONLY,
    WRITE,
    WRITE_IDEMPOTENT,
    IdList,
    item_names,
    one_line,
    require_confirm,
    service,
    tool,
    validate_recipe_ids,
)
from tools.servings import recipes_for_servings


class ItemRename(BaseModel):
    id: str = Field(description="Item ID from get_shopping_list")
    name: str = Field(description="New name", min_length=1, max_length=MAX_NAME_LENGTH)


def _tick(owned: bool) -> str:
    return "[x]" if owned else "[ ]"


_AMOUNT = re.compile(r"^(\d+(?:[.,]\d+)?)(?:\s*-\s*(\d+(?:[.,]\d+)?))?\s*(.*)$")


def _number(text: str) -> float:
    return float(text.replace(",", "."))


def _fmt(value: float) -> str:
    return f"{value:g}"


def consolidate(ingredients: list, additional: list) -> list[str]:
    """
    One line per ingredient across all recipes, for shopping: amounts with the same unit
    are added up ("2 - 3 EL" counts as a range), other units are listed side by side,
    and items already ticked off are left out. Grouping is by the ingredient's name as
    Cookidoo writes it, ignoring case.
    """
    groups: dict[str, dict] = {}
    for item in ingredients:
        if item.is_owned:
            continue
        name = one_line(item.name)
        group = groups.setdefault(
            name.casefold(),
            {"name": name, "sums": defaultdict(lambda: [0.0, 0.0]), "other": [], "count": 0},
        )
        group["count"] += 1
        amount = one_line(item.description or "")
        match = _AMOUNT.match(amount)
        if match:
            low = _number(match.group(1))
            high = _number(match.group(2)) if match.group(2) else low
            total = group["sums"][match.group(3).strip()]
            total[0] += low
            total[1] += high
        else:
            group["other"].append(amount or "no amount")

    lines = []
    for group in sorted(groups.values(), key=lambda g: g["name"].casefold()):
        parts = []
        for unit, (low, high) in group["sums"].items():
            amount = _fmt(low) if low == high else f"{_fmt(low)} - {_fmt(high)}"
            parts.append(f"{amount} {unit}".strip())
        parts += group["other"]
        times = f" (in {group['count']} recipes)" if group["count"] > 1 else ""
        lines.append(f"  - {group['name']}: {' + '.join(parts)}{times}")
    lines += [f"  - {one_line(i.name)} (added by hand)" for i in additional if not i.is_owned]
    return lines


@tool(READ_ONLY)
async def get_shopping_list(consolidated: bool = False) -> str:
    """
    Show the shopping list: the recipes on it, their ingredients, and items added by hand.

    [x] marks items already ticked off (owned). IDs are for mark_shopping_list_items,
    edit_shopping_list_items and remove_shopping_list_items.

    Args:
        consolidated: true for a list to shop with: one line per ingredient across all
            recipes, amounts with the same unit added up, ticked-off items left out, no IDs.
            Units Cookidoo writes differently (g and kg) are not converted.
    """
    try:
        recipes, ingredients, additional = await service().get_shopping_list()
    except Exception as e:
        raise tool_error("Failed to get the shopping list", e) from e

    if not (recipes or ingredients or additional):
        return "The shopping list is empty."
    if consolidated:
        lines = consolidate(ingredients, additional)
        if not lines:
            return "Everything on the shopping list is ticked off."
        header = (
            f"To buy, from {len(recipes)} recipe(s) and items added by hand ({len(lines)} lines):"
        )
        return "\n".join([header, *lines])
    lines = [f"Recipes ({len(recipes)}):"]
    lines += [f"  - {one_line(r.name)} | ID: {r.id}" for r in recipes] or ["  (none)"]
    lines += ["", f"Ingredients ({len(ingredients)}):"]
    for item in ingredients:
        text = " ".join(p for p in (one_line(item.description), one_line(item.name)) if p)
        lines.append(f"  {_tick(item.is_owned)} {text} | ID: {item.id}")
    if not ingredients:
        lines.append("  (none)")
    lines += ["", f"Other items ({len(additional)}):"]
    lines += [f"  {_tick(i.is_owned)} {one_line(i.name)} | ID: {i.id}" for i in additional] or [
        "  (none)"
    ]
    return "\n".join(lines)


@tool(WRITE)
async def add_recipes_to_shopping_list(
    recipe_ids: IdList | None = None,
    custom_recipe_ids: IdList | None = None,
    servings: Annotated[int | None, Field(ge=1, le=MAX_SERVINGS)] = None,
) -> str:
    """
    Add the ingredients of recipes to the shopping list.

    Args:
        recipe_ids: Cookidoo catalogue recipe IDs (e.g. "r59322")
        custom_recipe_ids: IDs of the user's own custom recipes
        servings: Number of servings for the catalogue recipes. Many Vorwerk recipes come in
            several sizes, each its own recipe with the right amounts (get_recipe_details lists
            them); the matching one is used. If a recipe has no Vorwerk version of that size,
            nothing is added and the error names the sizes there are. Amounts can't be changed
            once a recipe is on the list. Default: each recipe's own size
    """
    official, custom = validate_recipe_ids(recipe_ids, custom_recipe_ids)
    official, notes = await recipes_for_servings(official, servings)
    try:
        items = await service().add_recipes_to_shopping_list(official, custom)
    except Exception as e:
        raise tool_error("Failed to add recipes to the shopping list", e) from e
    return (
        f"Added {len(official) + len(custom)} recipe(s) to the shopping list "
        f"({len(items)} ingredient items)." + "".join(f"\n  {n}" for n in notes)
    )


@tool(DESTRUCTIVE)
async def remove_recipes_from_shopping_list(
    recipe_ids: IdList | None = None,
    custom_recipe_ids: IdList | None = None,
) -> str:
    """
    Remove recipes and all their ingredient items from the shopping list, including the
    ticked state of those items. Items added by hand are kept.

    Args:
        recipe_ids: Cookidoo catalogue recipe IDs
        custom_recipe_ids: IDs of the user's own custom recipes
    """
    official, custom = validate_recipe_ids(recipe_ids, custom_recipe_ids)
    try:
        await service().remove_recipes_from_shopping_list(official, custom)
    except Exception as e:
        raise tool_error("Failed to remove recipes from the shopping list", e) from e
    return f"Removed {len(official) + len(custom)} recipe(s) from the shopping list."


@tool(WRITE)
async def add_shopping_list_items(items: list[str] | str) -> str:
    """
    Add items by hand to the shopping list (e.g. "milk", "2 lemons").

    Args:
        items: Item names, as a list (or one per line), at most 50
    """
    names = item_names(items)
    try:
        added = await service().add_shopping_list_items(names)
    except Exception as e:
        raise tool_error("Failed to add items to the shopping list", e) from e
    return "Added:\n" + "\n".join(f"  - {one_line(i.name)} | ID: {i.id}" for i in added)


@tool(DESTRUCTIVE_IDEMPOTENT)
async def edit_shopping_list_items(
    items: Annotated[list[ItemRename], Field(max_length=MAX_IDS)],
) -> str:
    """
    Rename items that were added by hand. The old name is replaced.

    Recipe ingredients are read-only: Cookidoo can't change their name or amount (the
    website can't either). To swap one, for example for an allergy, tick it off with
    mark_shopping_list_items and add the replacement with add_shopping_list_items, e.g.
    "1 Birne (statt Apfel im Brokkolisalat)".

    Args:
        items: List of {"id": ..., "name": ...} with IDs from get_shopping_list
    """
    if not items:
        raise ToolError("Provide at least one item to rename.")
    names_by_id = {validate_id(i.id, "item ID"): one_line(i.name) for i in items}
    try:
        renamed = await service().rename_shopping_list_items(names_by_id)
    except KeyError as e:
        raise ToolError(
            f"Not items added by hand: {', '.join(e.args[0])}. Recipe ingredients are read-only "
            "in Cookidoo; to substitute one, tick it off with mark_shopping_list_items and add "
            "the replacement with add_shopping_list_items."
        ) from e
    except Exception as e:
        raise tool_error("Failed to rename shopping list items", e) from e
    return "Renamed:\n" + "\n".join(f"  - {one_line(i.name)} | ID: {i.id}" for i in renamed)


@tool(WRITE_IDEMPOTENT)
async def mark_shopping_list_items(item_ids: IdList, owned: bool = True) -> str:
    """
    Tick items off the shopping list (owned=true), or untick them (owned=false).
    Works for recipe ingredients and for items added by hand. Ticking off is also the way
    to substitute a recipe ingredient, which can't be renamed or changed: tick it off and
    add the replacement by hand with add_shopping_list_items.

    Args:
        item_ids: Item IDs from get_shopping_list
        owned: true to tick off, false to put back on the list
    """
    ids = validate_ids(item_ids, "item ID")
    if not ids:
        raise ToolError("Provide at least one item ID.")
    try:
        changed = await service().mark_shopping_list_items(ids, owned)
    except KeyError as e:
        raise ToolError(
            f"Not on the shopping list: {', '.join(e.args[0])}. Check the IDs with "
            "get_shopping_list."
        ) from e
    except Exception as e:
        raise tool_error("Failed to update shopping list items", e) from e
    return f"{'Ticked off' if owned else 'Unticked'} {len(changed)} item(s)."


@tool(DESTRUCTIVE)
async def remove_shopping_list_items(item_ids: IdList) -> str:
    """
    Delete items that were added by hand from the shopping list. Recipe ingredients are
    removed with remove_recipes_from_shopping_list instead.

    Args:
        item_ids: IDs of items added by hand, from get_shopping_list
    """
    ids = validate_ids(item_ids, "item ID")
    if not ids:
        raise ToolError("Provide at least one item ID.")
    try:
        await service().remove_shopping_list_items(ids)
    except Exception as e:
        raise tool_error("Failed to remove shopping list items", e) from e
    return f"Removed {len(ids)} item(s) from the shopping list."


@tool(DESTRUCTIVE)
async def clear_shopping_list(confirm: bool = False) -> str:
    """
    Empty the whole shopping list: every recipe, ingredient and item added by hand.
    This cannot be undone. Requires confirm=true after the user explicitly agreed.

    Args:
        confirm: Must be true; refuses otherwise
    """
    require_confirm(confirm, "delete every recipe and item on the shopping list")
    try:
        await service().clear_shopping_list()
    except Exception as e:
        raise tool_error("Failed to clear the shopping list", e) from e
    return "The shopping list is now empty."
