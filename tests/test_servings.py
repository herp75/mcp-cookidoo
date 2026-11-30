"""
Serving sizes. Many Vorwerk recipes come in several sizes, each its own recipe (Bolognesesauce:
2 → r764669, 4 → r100432, 6 → r764671); only the recipe page lists them. Another size is only
possible as a scaled custom copy, which the user must be told about. Markup shaped like the
live pages of 30.11.2026.
"""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastmcp.exceptions import ToolError

import server
from cookidoo_service import parse_scalable_servings, parse_serving_variants
from tests.conftest import run

RECIPE_PAGE = """
<a href="#serving-size-section" class="recipe-scrollspy__link">Portionsgrösse</a>
<div id="serving-size-section" class="recipe-content__section">
  <rdp-serving-size dynamic-section>
    <core-toggle-button>
      <a href="/recipes/recipe/de-CH/r764669" class="core-toggle-button__item">
        <span class="core-toggle-button__content">2</span>
      </a>
      <a class="core-toggle-button__item core-toggle-button__item--checked">
        <span class="core-toggle-button__content">4</span>
      </a>
      <a href="/recipes/recipe/de-CH/r764671" class="core-toggle-button__item">
        <span class="core-toggle-button__content">6</span>
      </a>
    </core-toggle-button>
"""
SCALE_PAGE = "\n".join(
    f'<button serving-size-translation="{n} Portionen" '
    f'class="core-chip-button cr-scale-recipe__scaling-button" >{n}</button>'
    for n in (6, 7, 12)
)
VARIANTS = {"r100432": {2: "r764669", 4: "r100432", 6: "r764671"}}


def test_reads_the_serving_size_variants_from_the_recipe_page():
    assert parse_serving_variants(RECIPE_PAGE, "r100432") == {
        2: "r764669",
        4: "r100432",
        6: "r764671",
    }
    assert parse_serving_variants("<html>no section</html>", "r1") == {}
    single = (
        RECIPE_PAGE.split('<a href="/recipes/recipe/de-CH/r764669"')[0] + "</core-toggle-button>"
    )
    assert parse_serving_variants(single, "r100432") == {}


def test_reads_the_sizes_cookidoo_can_scale_to():
    assert parse_scalable_servings(SCALE_PAGE) == [6, 7, 12]
    assert parse_scalable_servings("<html></html>") == []


@pytest.fixture
def sizes(fake, monkeypatch):
    svc = server._cookidoo_service
    monkeypatch.setattr(
        svc, "serving_variants", AsyncMock(side_effect=lambda rid: VARIANTS.get(rid, {}))
    )
    monkeypatch.setattr(svc, "scalable_servings", AsyncMock(return_value=[6, 7, 12]))
    return fake


async def test_adds_the_vorwerk_version_for_the_servings(sizes):
    text = await run("add_recipes_to_shopping_list", recipe_ids=["r100432"], servings=2)
    assert sizes.called("add_ingredient_items_for_recipes") == [(["r764669"],)]
    assert "r100432 → r764669 (the 2-serving version)" in text


async def test_keeps_a_recipe_that_already_has_the_size(sizes):
    await run("add_recipes_to_shopping_list", recipe_ids=["r100432", "r555"], servings=4)
    # r555 has no variants; the fake's recipes have 4 servings
    assert sizes.called("add_ingredient_items_for_recipes") == [(["r100432", "r555"],)]


async def test_adds_nothing_and_explains_when_no_vorwerk_version_fits(sizes):
    with pytest.raises(ToolError) as info:
        await run("add_recipes_to_shopping_list", recipe_ids=["r100432", "r555"], servings=3)
    message = str(info.value)
    assert "nothing was added" in message
    assert (
        "r100432: Vorwerk recipe for 2, 4, 6 servings; scaled copy possible for 6, 7, 12" in message
    )
    assert "r555: Vorwerk recipe for 4 servings" in message
    assert "Gelinggarantie" in message and "Tell the user" in message
    assert sizes.called("add_ingredient_items_for_recipes") == []


async def test_meal_plan_uses_the_vorwerk_version_too(sizes):
    text = await run("add_to_meal_plan", day="2026-12-01", recipe_ids=["r100432"], servings=6)
    assert sizes.called("add_recipes_to_calendar")[0][1] == ["r764671"]
    assert "the 6-serving version" in text


async def test_without_servings_nothing_is_looked_up(sizes):
    await run("add_recipes_to_shopping_list", recipe_ids=["r100432"])
    assert server._cookidoo_service.serving_variants.await_count == 0
    assert sizes.called("add_ingredient_items_for_recipes") == [(["r100432"],)]


async def test_copy_names_the_sizes_cookidoo_offers(sizes):
    sizes.failures["add_custom_recipe_from"] = RuntimeError("400")
    with pytest.raises(
        ToolError, match=r"can't scale r437697 to 4 servings\. Sizes it offers: 6, 7, 12"
    ):
        await run("copy_recipe_to_custom", recipe_id="r437697", servings=4)


async def test_recipe_details_list_the_other_sizes(sizes, monkeypatch):
    svc = server._cookidoo_service
    monkeypatch.setattr(
        svc,
        "get_recipe_details",
        AsyncMock(
            return_value=SimpleNamespace(
                id="r100432",
                name="Bolognesesauce",
                serving_size=4,
                active_time=600,
                total_time=1800,
                difficulty="easy",
                utensils=[],
                ingredients=[],
                step_groups=[],
                notes=[],
                url="https://x/r100432",
            )
        ),
    )
    text = await run("get_recipe_details", recipe_id="r100432")
    assert "Also as a Vorwerk recipe for: 2 servings (r764669), 6 servings (r764671)" in text
