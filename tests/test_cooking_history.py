"""get_cooking_history: events, date range, paging, and what is missing or unreadable."""

import time
from unittest.mock import AsyncMock

import pytest
from cookidoo_api import CookidooRequestException
from fastmcp import Client
from fastmcp.exceptions import ToolError

import server


def entry(recipe_id="r100001", at="2026-12-23T00:18:08.699Z", kind="VORWERK", title="Mash"):
    return {
        "details": {"timestamp": at},
        "recipe": {"id": recipe_id, "title": title, "type": kind, "portion": None},
    }


@pytest.fixture(autouse=True)
def new_zealand(monkeypatch):
    monkeypatch.setenv("TZ", "NZST-12NZDT,M9.5.0,M4.1.0/3")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


async def history(fake, monkeypatch, entries, **args):
    answer = AsyncMock(return_value=({"entries": entries}, None))
    monkeypatch.setattr(server._cookidoo_service, "_get_json", answer)
    async with Client(server.mcp) as client:
        result = await client.call_tool("get_cooking_history", args)
    url = str(answer.await_args.args[0])
    assert url == "https://cookidoo.example/organize/en-GB/api/cooking-history"
    return result.content[0].text


async def test_events_newest_first_with_type_and_stable_id(fake, monkeypatch):
    custom = "01TESTRECIPE00000000000001"
    text = await history(
        fake,
        monkeypatch,
        [entry(at="2026-12-20T05:00:00.000Z", title="A\nB"), entry(custom, kind="CUSTOMER")],
    )
    assert text.index(custom) < text.index("r100001")
    assert f"custom recipe ID: {custom} | 2026-12-23T13:18+13:00" in text
    assert f"Event ID: {custom}@2026-12-23T00:18:08.699000Z" in text
    assert "A B | recipe ID: r100001" in text
    assert "servings are not recorded" in text


async def test_same_recipe_twice_is_two_events(fake, monkeypatch):
    text = await history(fake, monkeypatch, [entry(), entry(at="2026-12-22T00:00:00Z")])
    assert text.count("Event ID: r100001@") == 2 and text.startswith("2 recorded")


async def test_days_are_local(fake, monkeypatch):
    # 22 December 23:55 UTC is 23 December in New Zealand
    entries = [entry(at="2026-12-22T23:55:57.883Z")]
    assert "1 recorded" in await history(fake, monkeypatch, entries, from_day="2026-12-23")
    text = await history(fake, monkeypatch, entries, to_day="2026-12-22")
    assert text.startswith("Nothing recorded in that period. The history has 1 events")


async def test_paging(fake, monkeypatch):
    entries = [entry(f"r{i}") for i in range(5)]
    text = await history(fake, monkeypatch, entries, page=1, page_size=2)
    assert text.count("Event ID") == 2 and "Page 2 of 3" in text
    with pytest.raises(ToolError, match="No page 3"):
        await history(fake, monkeypatch, entries, page=3, page_size=2)


async def test_unknown_type_is_shown_as_such(fake, monkeypatch):
    assert "unknown type NEW ID: r100001" in await history(fake, monkeypatch, [entry(kind="NEW")])


async def test_empty_history(fake, monkeypatch):
    assert await history(fake, monkeypatch, []) == "Cookidoo's cooking history is empty."


async def test_unreadable_entries_are_reported(fake, monkeypatch):
    bad = [None, {}, entry(at="soon"), entry(at="2026-12-22T00:00:00"), entry("../x")]
    text = await history(fake, monkeypatch, [entry(), *bad])
    assert text.startswith("1 recorded") and "Warning: 5 more entries" in text
    with pytest.raises(ToolError, match="5 history entries in a format"):
        await history(fake, monkeypatch, bad)


@pytest.mark.parametrize("answer", [None, [], {}, {"entries": None}])
async def test_other_answers_are_errors_not_an_empty_history(fake, monkeypatch, answer):
    get = AsyncMock(return_value=(answer, None))
    monkeypatch.setattr(server._cookidoo_service, "_get_json", get)
    async with Client(server.mcp) as client:
        with pytest.raises(ToolError, match="unexpected cooking history format"):
            await client.call_tool("get_cooking_history", {})


async def test_failed_request_and_wrong_range(fake, monkeypatch):
    get = AsyncMock(side_effect=CookidooRequestException("Cookidoo returned 503"))
    monkeypatch.setattr(server._cookidoo_service, "_get_json", get)
    async with Client(server.mcp) as client:
        with pytest.raises(ToolError, match="Failed to get the cooking history: .*503"):
            await client.call_tool("get_cooking_history", {})
        with pytest.raises(ToolError, match="from_day is after to_day"):
            await client.call_tool(
                "get_cooking_history", {"from_day": "2026-12-23", "to_day": "2026-12-22"}
            )
