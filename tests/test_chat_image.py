"""set_custom_recipe_image: an image from the chat or a web address."""

from io import BytesIO
from unittest.mock import AsyncMock

import aiohttp
import pytest
from aiohttp import web
from fastmcp import Client
from fastmcp.exceptions import ToolError
from PIL import Image

import recipe_images
import server
from recipe_images import ImageRejected, check_image_url, download_image

CUSTOM = "01TESTRECIPE00000000000001"
URL = "https://files.example.com/a?sig=private"


def picture(fmt="PNG"):
    out = BytesIO()
    Image.new("RGB", (160, 120), "red").save(out, format=fmt)
    return out.getvalue()


def image(url=URL):
    return {"download_url": url, "file_id": "file_1", "mime_type": "image/png", "file_name": "a"}


async def test_chatgpt_file_input_contract():
    async with Client(server.mcp) as client:
        [tool] = [t for t in await client.list_tools() if t.name == "set_custom_recipe_image"]
    assert (tool.meta or {})["openai/fileParams"] == ["image"]
    schema = tool.input_schema["properties"]["image"]
    assert set(schema["properties"]) == {"download_url", "file_id", "mime_type", "file_name"}
    assert set(schema["required"]) == {"download_url", "file_id"}
    assert all(p["type"] == "string" for p in schema["properties"].values())


async def test_image_is_downloaded_and_set(fake, monkeypatch):
    sent = []

    async def download(url):
        assert url == URL
        return b"jpeg"

    async def upload(api, session, recipe_id, jpeg, filename):
        sent.append((recipe_id, jpeg, filename))

    monkeypatch.setattr(recipe_images, "download_image", download)
    monkeypatch.setattr(recipe_images, "upload_recipe_image", upload)
    monkeypatch.setattr(server._cookidoo_service, "_session", AsyncMock())
    async with Client(server.mcp) as client:
        await client.call_tool("set_custom_recipe_image", {"recipe_id": CUSTOM, "image": image()})
    assert sent == [(CUSTOM, b"jpeg", "recipe.jpg")]


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/a.png",
        "file:///etc/passwd",
        "https://127.0.0.1/a",
        "https://[::1]/a",
        "https://2130706433/a",
        "https://0x7f.0.0.0x1/a",
        "https://localhost/a",
        "https://[bad/a",
        "",
    ],
)
def test_only_public_https_names(url):
    with pytest.raises(ImageRejected, match="public https"):
        check_image_url(url)


@pytest.fixture
async def site(monkeypatch):
    """A local web server that download_image reaches under any https host name."""
    routes: dict[str, web.Response] = {}

    async def handle(request):
        made = routes[request.path]
        # A fresh response each time: aiohttp can't send one twice
        return web.Response(status=made.status, body=made.body, headers=made.headers)

    runner = web.AppRunner(web.Application())
    runner.app.router.add_get("/{path:.*}", handle)
    await runner.setup()
    tcp = web.TCPSite(runner, "127.0.0.1", 0)
    await tcp.start()
    port = runner.addresses[0][1]

    class LocalSession(aiohttp.ClientSession):
        def get(self, url, **kwargs):
            path = url.split("/", 3)[3].split("?")[0]
            return super().get(f"http://127.0.0.1:{port}/{path}", **kwargs)

    monkeypatch.setattr(recipe_images, "ClientSession", LocalSession)
    yield routes
    await runner.cleanup()


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "WEBP"])
async def test_download_reencodes_to_jpeg(site, fmt):
    site["/a"] = web.Response(status=302, headers={"Location": "/b"})
    site["/b"] = web.Response(body=picture(fmt))
    assert (await download_image(URL)).startswith(b"\xff\xd8")


@pytest.mark.parametrize(
    ("response", "message"),
    [
        (web.Response(status=404), "HTTP 404"),
        (web.Response(text="<html>"), "Not a valid image"),
        (web.Response(body=b"0" * (recipe_images.MAX_IMAGE_BYTES + 1)), "10 MB"),
        (web.Response(status=302, headers={"Location": "/a"}), "too many times"),
        (web.Response(status=302, headers={"Location": "https://10.0.0.1/a"}), "public https"),
    ],
)
async def test_bad_downloads(site, response, message):
    site["/a"] = response
    with pytest.raises(ImageRejected, match=message) as error:
        await download_image(URL)
    assert "private" not in str(error.value)


async def test_names_of_private_addresses_are_refused(monkeypatch):
    async def resolve(self, host, port=0, family=0):
        return [{"hostname": host, "host": "10.0.0.5", "port": port}]

    monkeypatch.setattr(aiohttp.ThreadedResolver, "resolve", resolve)
    with pytest.raises(ImageRejected, match="could not be downloaded"):
        await download_image("https://intranet.example.com/a.png")


async def test_errors_do_not_repeat_the_address(fake):
    async with Client(server.mcp) as client:
        with pytest.raises(ToolError, match="Image not set") as error:
            await client.call_tool(
                "set_custom_recipe_image",
                {"recipe_id": CUSTOM, "image": image("http://x.example/?sig=private")},
            )
    assert "private" not in str(error.value)
