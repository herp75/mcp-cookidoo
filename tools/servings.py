"""Serving sizes: pick the Vorwerk variant of a recipe for a number of servings."""

import asyncio

from fastmcp.exceptions import ToolError

from tools.common import service

SCALED_COPY_NOTE = (
    'Another size is only possible as a scaled copy in the user\'s "Meine Kreationen" '
    "(copy_recipe_to_custom with servings, then add the copy with custom_recipe_ids). Tell "
    "the user before doing that: a scaled copy is a custom recipe, it has no Vorwerk success "
    'guarantee ("Gelinggarantie"), Cookidoo may not scale every step, and it looks different '
    "while cooking than a Vorwerk recipe."
)


async def _resolve_one(recipe_id: str, servings: int) -> tuple[str, str | None]:
    """(recipe ID to use, None) or (recipe_id, why not) for one recipe."""
    svc = service()
    variants = await svc.serving_variants(recipe_id)
    if servings in variants:
        return variants[servings], None
    if not variants:
        details = await svc.get_recipe_details(recipe_id)
        if details.serving_size == servings:
            return recipe_id, None
        sizes = [details.serving_size]
    else:
        sizes = sorted(variants)
    try:
        scaled = await svc.scalable_servings(recipe_id)
    except Exception:
        scaled = []
    why = f"{recipe_id}: Vorwerk recipe for {', '.join(map(str, sizes))} servings"
    if scaled:
        why += f"; scaled copy possible for {', '.join(map(str, scaled))}"
    return recipe_id, why


async def recipes_for_servings(
    recipe_ids: list[str], servings: int | None
) -> tuple[list[str], list[str]]:
    """
    The catalogue recipes to use for `servings`: each recipe, or its serving-size variant
    (a separate Vorwerk recipe with the amounts for that size). Raises a ToolError, before
    anything is changed, when a recipe has no Vorwerk variant of that size.
    Returns (recipe IDs, notes about swapped variants).
    """
    if servings is None or not recipe_ids:
        return recipe_ids, []
    results = await asyncio.gather(*(_resolve_one(r, servings) for r in recipe_ids))
    missing = [why for _, why in results if why]
    if missing:
        raise ToolError(
            f"No Vorwerk version for {servings} servings, so nothing was added:\n"
            + "\n".join(f"  - {m}" for m in missing)
            + "\nUse one of these sizes, or leave out servings for the recipe's own size. "
            + SCALED_COPY_NOTE
        )
    notes = [
        f"{original} → {chosen} (the {servings}-serving version)"
        for original, (chosen, _) in zip(recipe_ids, results, strict=True)
        if chosen != original
    ]
    return [chosen for chosen, _ in results], notes
