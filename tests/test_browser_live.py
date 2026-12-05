"""Opt-in local Chrome checks; no external accounts or model calls."""

import asyncio
import base64
import contextlib
import io
import itertools
import json
import os
import re
import selectors
import subprocess
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

import pytest
import pytest_asyncio
from PIL import Image

from agent.modules.browser.driver import CDPViewer, StagehandDriver, terminate_profile_processes
from agent.modules.browser.service import BrowserError, BrowserService, BrowserSession
from agent.modules.browser.snapshot import NO_CHANGES
from agent.shared.infrastructure.browser import find_browser
from agent.shared.infrastructure.db.engine import close_async_engine, initialize_async_engine
from test_browser_sessions import add_project_thread, make_browser_metadata

pytestmark = [
    pytest.mark.live,
    pytest.mark.timeout(900),
    pytest.mark.skipif(os.getenv("K41_TEST_BROWSER") != "1", reason="Set K41_TEST_BROWSER=1 to test installed Chrome"),
]


def frame_image(frame):
    data = frame["data"]
    return Image.open(io.BytesIO(data if isinstance(data, bytes) else base64.b64decode(data, validate=True)))


class PageHandler(BaseHTTPRequestHandler):
    requested: list[str] = []

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.requested.append(self.path)
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        if self.path == "/login":
            self.send_header("Set-Cookie", "server_session=yes; Path=/; HttpOnly")
        self.end_headers()
        self.wfile.write(b'''<!doctype html><title>Browser fixture</title>
        <label>Name<input id="name" autocomplete="off"></label>
        <button onclick="localStorage.setItem('login','yes');document.cookie='login=yes;max-age=3600;path=/';document.title='Signed in'">Login</button>
        <script>document.body.dataset.ready='yes';</script>''')


@pytest.mark.asyncio
async def test_local_chrome_snapshot_actions_viewer_and_persistent_login(tmp_path):
    server = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    profile = tmp_path / "profile"
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    driver = None
    url = f"http://127.0.0.1:{server.server_port}"
    try:
        driver = await StagehandDriver.launch(profile, artifacts)
        assert await driver.facade.run(code=f"await page.goto('{url}'); return await page.title();") == "Browser fixture"
        snapshot = await driver.facade.snapshot(include_iframes=True)
        assert "Login" in snapshot and "Name" in snapshot
        await driver.facade.run(code="await page.locator('#name').focus();")
        tabs = await driver.tabs()
        async with CDPViewer(driver, tabs[0]["id"]) as viewer:
            frame = await asyncio.wait_for(viewer.frames.get(), 10)
            assert frame["data"]
            await viewer.input({"type": "text", "text": "Unicode \u03bb \u65e5\u672c\u8a9e"})
        assert await driver.facade.run(code="return await page.locator('#name').inputValue();") == "Unicode \u03bb \u65e5\u672c\u8a9e"
        await driver.facade.run(code="await page.getByRole('button', {name:'Login'}).click();")
        image = await driver.facade.screenshot(type="jpeg", quality=40)
        assert image["mimeType"] == "image/jpeg"
        await driver.close()
        driver = await StagehandDriver.launch(profile, artifacts)
        assert await driver.facade.run(code=f"await page.goto('{url}'); return await page.evaluate(() => localStorage.getItem('login'));") == "yes"
        assert "login=yes" in await driver.facade.run(code="return await page.evaluate(() => document.cookie);")
        await driver.facade.run(code=f"const other = await context.newPage(); await other.goto('{url}/second');")
        tabs = await driver.tabs()
        second = next(tab for tab in tabs if tab["url"].endswith("/second"))
        await driver.reset_facade(artifacts, second["id"])
        assert await driver.active_tab_id() == second["id"]
        assert await driver.facade.run(code="return await page.url();") == f"{url}/second"
        await driver.facade.run(code="await browser.close();")
        assert "Login" in await driver.facade.snapshot()
    finally:
        if driver:
            await driver.close()
        server.shutdown()
        server.server_close()
        worker.join(timeout=5)


@pytest.fixture
def fixture_url():
    server = ThreadingHTTPServer(("127.0.0.1", 0), PageHandler)
    worker = Thread(target=server.serve_forever, daemon=True)
    worker.start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()
    server.server_close()
    worker.join(timeout=5)


async def cookie_names(driver, url):
    return json.loads(await driver.facade.run(code=(
        f"await page.goto('{url}/check'); return JSON.stringify((await context.cookies()).map(c => c.name));")))


@pytest_asyncio.fixture
async def live_browser(isolated_container, tmp_path):
    await initialize_async_engine(metadata=make_browser_metadata(), container=isolated_container)
    browser = BrowserService(isolated_container, root=tmp_path / "browser")
    isolated_container._browser_service = browser
    yield browser
    await browser.shutdown()
    await close_async_engine(container=isolated_container)


@pytest.mark.asyncio
async def test_default_profile_recovers_from_stagehand_init_timeout(live_browser, fixture_url, monkeypatch):
    from stagehand.rpc_client import RPCClient

    await live_browser.execute("chat", "admin:1", "login", "browser_run", {
        "code": f"await page.goto('{fixture_url}/login');",
    })
    profile_id = live_browser.sessions["chat"].profile_key
    await live_browser.close("chat", "admin:1")

    send = RPCClient.send
    attempts = 0

    async def fail_first_init(client, method, *args, **kwargs):
        nonlocal attempts
        if method == "stagehand.init":
            attempts += 1
            if attempts == 1:
                raise TimeoutError("Stagehand initialization timed out")
        return await send(client, method, *args, **kwargs)

    monkeypatch.setattr(RPCClient, "send", fail_first_init)
    result = await live_browser.execute("chat", "admin:1", "check-cookie", "browser_run", {
        "code": f"await page.goto('{fixture_url}/check'); return (await context.cookies()).map(cookie => cookie.name);",
    })
    assert attempts == 2
    assert live_browser.sessions["chat"].profile_key == profile_id
    assert "server_session" in result["content"]


@pytest.mark.asyncio
async def test_run_failures_explain_themselves_and_snapshots_track_changes(live_browser, fixture_url):
    calls = itertools.count()

    async def execute(name, **values):
        return (await live_browser.execute("chat", "admin:1", f"call-{next(calls)}", name, values))["content"]

    async def failure(**values):
        with pytest.raises(BrowserError) as caught:
            await execute("browser_run", **values)
        return caught.value

    await execute("browser_run", code=f"await page.goto('{fixture_url}/login');")

    invalid = await failure(code="const = 1;")
    assert invalid.code == "invalid_input" and "Nothing was executed" in str(invalid)
    no_snapshot = await failure(actions=[{"op": "click", "id": "0-1"}])
    assert no_snapshot.code == "invalid_input" and "call browser_snapshot first" in str(no_snapshot)
    # The failure comes after the mark is set, so only the real cause explains the page state.
    outside_page = await failure(code="await page.evaluate(() => { window.mark = 1; }); return document.title;")
    assert outside_page.code == "unknown_outcome" and "document is not defined" in str(outside_page)
    assert await execute("browser_run", code="return await page.evaluate(() => window.mark);") == "1"
    unsupported = await failure(code="await page.waitForFunction(() => true);")
    assert "does not implement page.waitForFunction" in str(unsupported)

    tree = await execute("browser_snapshot")
    login = re.search(r"\[([^\]]+)\] button: Login", tree)[1]
    stale = await failure(actions=[{"op": "click", "id": "9-9999"}])
    assert stale.code == "invalid_input" and 'Snapshot ID "9-9999"' in str(stale)

    assert await execute("browser_snapshot") == NO_CHANGES
    changes = await execute("browser_run", actions=[{"op": "click", "id": login}])
    assert '"completed": 1' in changes and "Signed in" in changes
    assert await execute("browser_snapshot") == NO_CHANGES
    assert "Signed in" in await execute("browser_snapshot", full=True)

    await execute("browser_run", code="await page.evaluate(() => history.pushState({}, '', '/moved'));")
    navigated = await failure(actions=[{"op": "click", "id": login}])
    assert navigated.code == "invalid_input" and "call browser_snapshot again" in str(navigated)

    await execute("browser_snapshot")
    await execute("browser_run", code="await page.evaluate(() => document.querySelector('button').remove());")
    missing = await failure(actions=[{"op": "click", "id": login}])
    assert missing.code == "unknown_outcome" and "Cause:" in str(missing)

    dump = await execute("browser_run", code="return await page.evaluate(() => 'x'.repeat(20000));")
    assert "20000 bytes" in dump and len(dump) < 2000


@pytest.mark.asyncio
async def test_run_past_its_deadline_fails_without_closing_the_browser(live_browser, fixture_url):
    first, second = await asyncio.gather(*(live_browser.ensure(thread, "admin:1") for thread in ("first", "second")))
    await live_browser.execute("second", "admin:1", "open", "browser_run", {"code": f"await page.goto('{fixture_url}/login');"})
    with pytest.raises(BrowserError, match="timed out") as caught:
        await live_browser.execute("first", "admin:1", "slow", "browser_run", {"code": "await new Promise(done => setTimeout(done, 90000));"})
    assert caught.value.code == "unknown_outcome"
    assert not first.closed and not second.closed
    title = await live_browser.execute("first", "admin:1", "after", "browser_run", {"code": "return await page.title();"})
    assert title["content"] == ""
    other = await live_browser.execute("second", "admin:1", "other", "browser_run", {"code": "return await page.title();"})
    assert other["content"] == "Browser fixture"


@pytest.mark.asyncio
async def test_shared_profile_scopes_tabs_and_logins(isolated_container, tmp_path, fixture_url):
    await initialize_async_engine(metadata=make_browser_metadata(), container=isolated_container)
    browser = BrowserService(isolated_container, root=tmp_path / "browser")
    isolated_container._browser_service = browser
    try:
        first, second = await asyncio.gather(*(browser.ensure(thread, "admin:1") for thread in ("first", "second")))
        assert first.profile_key == second.profile_key
        assert first.driver.port == second.driver.port
        assert len(browser.browsers) == 1
        first_tab = (await first.driver.tabs())[0]["id"]
        second_tab = (await second.driver.tabs())[0]["id"]
        assert first_tab != second_tab
        with pytest.raises(PermissionError):
            await second.driver.target_url(first_tab)
        await first.driver.facade.run(code=f"await page.goto('{fixture_url}/login');")
        assert "server_session" in await cookie_names(second.driver, fixture_url)
        assert await second.driver.facade.run(code="return context.pages().map(p => p.pageId);") == [second_tab]
        assert await second.driver.facade.run(code="return typeof raw;") == "undefined"
        await asyncio.gather(*(
            session.driver.facade.run(code=f"await page.evaluate(() => {{ document.body.insertAdjacentHTML('afterbegin', '<h1>{title}</h1>'); }});")
            for session, title in ((first, "First conversation"), (second, "Second conversation"))
        ))
        first_snapshot, second_snapshot = await asyncio.gather(first.driver.facade.snapshot(), second.driver.facade.snapshot())
        assert "First conversation" in first_snapshot and "Second conversation" not in first_snapshot
        assert "Second conversation" in second_snapshot and "First conversation" not in second_snapshot
        await first.driver.facade.run(code=f"const other = await context.newPage(); await other.goto('{fixture_url}/first-extra');")
        assert len(await first.driver.tabs()) == 2
        await first.driver.set_tab_limit(2)
        with pytest.raises(Exception, match="tab limit"):
            await first.driver.facade.run(code="await context.newPage();")
        assert len(await first.driver.tabs()) == 2
        assert len(await second.driver.tabs()) == 1
        assert await second.driver.facade.run(code="return context.pages().length;") == 1
        await first.driver.facade.run(code=f"""await page.evaluate(() => {{
            const button = document.createElement('button'); button.id = 'popup';
            button.textContent = 'Open popup'; button.onclick = () => window.open('{fixture_url}/popup');
            document.body.append(button);
        }}); await page.locator('#popup').click();""")
        await asyncio.sleep(0.3)
        assert len(await first.driver.tabs()) == 2
        assert len(await second.driver.tabs()) == 1
        await first.driver.facade.run(code="await browser.close();")
        assert len(await first.driver.tabs()) == 1
        assert (await second.driver.tabs())[0]["id"] == second_tab
        await browser.close("first", "admin:1")
        assert not second.closed and len(browser.browsers) == 1
        assert "server_session" in await cookie_names(second.driver, fixture_url)
        await browser.close("second", "admin:1")
        assert not browser.browsers
        reopened = await browser.ensure("second", "admin:1")
        assert "server_session" in await cookie_names(reopened.driver, fixture_url)
    finally:
        await browser.shutdown()
        await close_async_engine(container=isolated_container)


@pytest.mark.asyncio
async def test_session_login_survives_restart_on_one_blank_tab(tmp_path, fixture_url):
    profile, artifacts = tmp_path / "profile", tmp_path / "artifacts"
    artifacts.mkdir()
    driver = await StagehandDriver.launch(profile, artifacts)
    try:
        await driver.facade.run(code=f"await page.goto('{fixture_url}/login'); const other = await context.newPage(); await other.goto('{fixture_url}/second');")
        for _ in range(3):
            await driver.close()
            PageHandler.requested.clear()
            driver = await StagehandDriver.launch(profile, artifacts)
            assert [tab["url"] for tab in await driver.tabs()] == ["about:blank"]
            assert PageHandler.requested == [], "a restored tab sent its request again"
            assert "server_session" in await cookie_names(driver, fixture_url)
            await driver.facade.run(code=f"const other = await context.newPage(); await other.goto('{fixture_url}/second');")
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_leftover_browser_is_found_and_stopped(tmp_path, fixture_url):
    profile, artifacts = tmp_path / "profile", tmp_path / "artifacts"
    artifacts.mkdir()
    driver = await StagehandDriver.launch(profile, artifacts)
    try:
        await driver.facade.run(code=f"await page.goto('{fixture_url}/login');")
        # Chrome writes cookies in batches, so only a clean exit guarantees they reached the disk.
        await driver.close()
        driver = await StagehandDriver.launch(profile, artifacts)
        assert terminate_profile_processes(tmp_path / "other") == 0
        with pytest.raises(RuntimeError):
            await StagehandDriver.launch(profile, artifacts)
        assert terminate_profile_processes(profile) > 0
        assert terminate_profile_processes(profile) == 0
        replacement = await StagehandDriver.launch(profile, artifacts)
        try:
            assert "server_session" in await cookie_names(replacement, fixture_url)
        finally:
            await replacement.close()
    finally:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(driver.close(), 20)


@pytest.mark.asyncio
async def test_browser_outside_k41_keeps_running(tmp_path):
    profile = tmp_path / "profile"
    process = subprocess.Popen([find_browser(), "--headless=new", "--no-first-run", f"--user-data-dir={profile}", "about:blank"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        deadline = time.monotonic() + 20
        while not (profile / "Default").exists():
            assert time.monotonic() < deadline
            await asyncio.sleep(0.1)
        assert terminate_profile_processes(profile) == 0
        assert process.poll() is None
    finally:
        process.terminate()
        process.wait(timeout=20)


@pytest.mark.asyncio
async def test_project_conversations_share_a_login_and_leftover_browser_is_recovered(isolated_container, tmp_path, fixture_url):
    await initialize_async_engine(metadata=make_browser_metadata(), container=isolated_container)
    browser = BrowserService(isolated_container, root=tmp_path / "browser")
    isolated_container._browser_service = browser
    try:
        profile = await browser.create_profile("admin:1", "Work")
        project_id = await add_project_thread(browser, "first")
        await browser.repository.set_project_profile(project_id, "admin:1", profile["profile_id"])
        await add_project_thread(browser, "second", project_id)
        await add_project_thread(browser, "other")

        await browser.execute("first", "admin:1", "login", "browser_run", {"code": f"await page.goto('{fixture_url}/login');"})
        await browser.close("first", "admin:1")
        current = await browser.ensure("second", "admin:1")
        assert "server_session" in await cookie_names(current.driver, fixture_url)
        separate = await browser.ensure("other", "admin:1")
        assert await cookie_names(separate.driver, fixture_url) == []
        await browser.close("other", "admin:1")

        # A browser the service no longer tracks keeps the profile locked until it is stopped.
        leftover = browser.sessions.pop("second")
        untracked = browser.browsers.pop((leftover.owner_id, leftover.profile_key))
        leftover.observer.cancel()
        await asyncio.gather(leftover.observer, return_exceptions=True)
        current = await browser.ensure("second", "admin:1")
        assert "server_session" in await cookie_names(current.driver, fixture_url)
        with contextlib.suppress(Exception):
            await asyncio.wait_for(untracked.driver.close(), 20)

        await browser.close("second", "admin:1")
        await browser.delete_profile("admin:1", profile["profile_id"])
        assert not (browser.root / "profiles" / profile["profile_id"]).exists()
        assert await browser.repository.project_profile(project_id, "admin:1") is None
    finally:
        await browser.shutdown()
        await close_async_engine(container=isolated_container)


@pytest.mark.skipif(sys.platform != "win32", reason="Windows selector-loop compatibility")
def test_windows_server_selector_loop_can_drive_chrome(tmp_path):
    async def check():
        driver = await StagehandDriver.launch(tmp_path / "profile", tmp_path / "artifacts")
        try:
            assert isinstance(await driver.facade.run(code="return await page.title();"), str)
            first = await driver.create_session(tmp_path / "first")
            second = await driver.create_session(tmp_path / "second")
            assert first.port == second.port
            assert await first.tabs() != await second.tabs()
            await first.close()
            assert len(await second.tabs()) == 1
            assert await second.facade.run(code="return context.pages().length;") == 1
        finally:
            await driver.close()

    asyncio.run(check(), loop_factory=lambda: asyncio.SelectorEventLoop(selectors.SelectSelector()))


@pytest.mark.asyncio
async def test_scoped_driver_on_browser_owning_loop(tmp_path):
    # Exercise the path used on non-Windows hosts without the thread adapter.
    driver = await StagehandDriver._launch(tmp_path / "profile", tmp_path / "artifacts")
    try:
        first = await driver.create_session(tmp_path / "first")
        second = await driver.create_session(tmp_path / "second")
        first_tab = (await first.tabs())[0]["id"]
        assert await first.facade.run(code="return context.pages().map(page => page.pageId);") == [first_tab]
        with pytest.raises(PermissionError):
            await second.target_url(first_tab)
        await first.close()
        assert len(await second.tabs()) == 1
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_live_stream_keeps_latest_frames_and_final_static_paint(tmp_path):
    driver = await StagehandDriver.launch(tmp_path / "profile", tmp_path / "artifacts")
    try:
        tab = (await driver.tabs())[0]["id"]
        async with CDPViewer(driver, tab) as viewer:
            await viewer.call("Runtime.evaluate", {"expression": """
                document.body.style.margin = '0';
                document.body.innerHTML = '<canvas id="animation" width="1280" height="800"></canvas>';
                window.streamContext = document.querySelector('canvas').getContext('2d');
                window.streamAnimating = true;
                let frameIndex = 0;
                function draw() {
                    if (!window.streamAnimating) return;
                    streamContext.fillStyle = `hsl(${frameIndex++ % 360}, 60%, 50%)`;
                    streamContext.fillRect(0, 0, 1280, 800);
                    requestAnimationFrame(draw);
                }
                draw();
            """})
            start = time.monotonic()
            count = 0
            while time.monotonic() - start < 2:
                try:
                    await asyncio.wait_for(viewer.frames.get(), 0.3)
                    count += 1
                except TimeoutError:
                    pass
            assert count >= 2
            await viewer.call("Runtime.evaluate", {"expression": """
                window.streamAnimating = false;
                streamContext.fillStyle = 'rgb(0, 255, 0)';
                streamContext.fillRect(0, 0, 1280, 800);
            """})
            deadline = time.monotonic() + 3
            while True:
                frame = await asyncio.wait_for(viewer.frames.get(), max(0.01, deadline - time.monotonic()))
                pixel = frame_image(frame).convert("RGB").getpixel((100, 100))
                if pixel[0] < 10 and pixel[1] > 240 and pixel[2] < 10:
                    break
            # Capturing a final paint must not turn a static page into polling.
            await asyncio.sleep(0.5)
            while not viewer.frames.empty():
                viewer.frames.get_nowait()
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(viewer.frames.get(), 0.5)
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_live_capture_pause_resume_scaling_and_target_notifications(tmp_path):
    driver = await StagehandDriver.launch(tmp_path / "profile", tmp_path / "artifacts")
    changed = asyncio.Event()
    observer = asyncio.create_task(driver.watch_tabs(changed.set))
    try:
        await asyncio.wait_for(changed.wait(), 5)
        changed.clear()
        tab = (await driver.tabs())[0]["id"]
        async with CDPViewer(driver, tab) as viewer:
            await asyncio.wait_for(viewer.frames.get(), 5)
            await viewer.call("Runtime.evaluate", {"expression": "document.title = 'Target notification'"})
            await asyncio.wait_for(changed.wait(), 5)
            await viewer.configure(visible=False, width=640, quality=45, every_nth_frame=2)
            await viewer.call("Runtime.evaluate", {"expression": """
                document.body.style.background = 'rgb(0,255,0)';
                document.body.innerHTML = '<button style="position:absolute;left:1000px;top:100px;width:100px;height:100px" onclick="document.body.dataset.clicked=1">Click</button>';
            """})
            with pytest.raises(TimeoutError):
                await asyncio.wait_for(viewer.frames.get(), 0.3)
            await viewer.configure(visible=True, width=640, quality=45, every_nth_frame=2)
            frame = await asyncio.wait_for(viewer.frames.get(), 5)
            image = frame_image(frame).convert("RGB")
            viewport = await viewer.call("Runtime.evaluate", {
                "expression": "({width: innerWidth, height: innerHeight})", "returnByValue": True})
            dimensions = viewport["result"]["value"]
            assert image.width == 640
            assert abs(image.height - dimensions["height"] * 640 / dimensions["width"]) <= 1
            pixel = image.getpixel((50, 50))
            assert pixel[0] < 15 and pixel[1] > 240 and pixel[2] < 15
            assert frame["metadata"]["deviceWidth"] == dimensions["width"]
            for kind in ["mousePressed", "mouseReleased"]:
                await viewer.input({"type": kind, "x": 1050, "y": 150, "button": "left", "clickCount": 1})
            result = await viewer.call("Runtime.evaluate", {"expression": "document.body.dataset.clicked"})
            assert result["result"]["value"] == "1"
            viewport = await viewer.call("Runtime.evaluate", {"expression": "window.innerWidth"})
            assert viewport["result"]["value"] == dimensions["width"]
            await viewer.configure(visible=False, width=640)
            await viewer.call("Runtime.evaluate", {"expression": """
                document.body.innerHTML = '';
                document.body.style.height = '2400px';
                document.body.style.background = 'linear-gradient(to bottom, red 0px, red 1000px, lime 1000px, lime 2400px)';
                window.scrollTo(0,1200);
            """})
            await viewer.configure(visible=True, width=640)
            frame = await asyncio.wait_for(viewer.frames.get(), 5)
            pixel = frame_image(frame).convert("RGB").getpixel((10, 10))
            assert pixel[0] < 15 and pixel[1] > 240 and pixel[2] < 15
    finally:
        observer.cancel()
        await asyncio.gather(observer, return_exceptions=True)
        await driver.close()


@pytest.mark.asyncio
async def test_live_capture_independent_limits_keep_layout_and_pointer_coordinates(tmp_path):
    driver = await StagehandDriver.launch(tmp_path / "profile", tmp_path / "artifacts")
    try:
        tab = (await driver.tabs())[0]["id"]
        async with CDPViewer(driver, tab) as viewer:
            await viewer.call("Runtime.evaluate", {"expression": """
                document.body.innerHTML = '<button style="position:absolute;left:1000px;top:100px;width:100px;height:100px" onclick="document.body.dataset.clicked=1">Click</button>';
            """})
            dimensions = (await viewer.call("Runtime.evaluate", {
                "expression": "({width: innerWidth, height: innerHeight})", "returnByValue": True}))["result"]["value"]
            assert dimensions == {"width": 1280, "height": 720}
            for width, height, quality in [(800, 600, 1), (1024, 600, 100), (1280, 720, 65),
                                           (1600, 900, 80), (1920, 1080, 90), (1000, 200, 95)]:
                await viewer.configure(width=width, height=height, quality=quality, refresh=True)
                frame = await asyncio.wait_for(viewer.frames.get(), 5)
                image = frame_image(frame)
                assert image.width <= min(width, dimensions["width"])
                assert image.height <= min(height, dimensions["height"])
                assert abs(image.width / image.height - dimensions["width"] / dimensions["height"]) < 0.02
                assert (frame["metadata"]["deviceWidth"], frame["metadata"]["deviceHeight"]) == (dimensions["width"], dimensions["height"])
            for kind in ["mousePressed", "mouseReleased"]:
                await viewer.input({"type": kind, "x": 1050, "y": 150, "button": "left", "clickCount": 1})
            assert (await viewer.call("Runtime.evaluate", {"expression": "document.body.dataset.clicked"}))["result"]["value"] == "1"
            after = (await viewer.call("Runtime.evaluate", {
                "expression": "({width: innerWidth, height: innerHeight})", "returnByValue": True}))["result"]["value"]
            assert after == dimensions
    finally:
        await driver.close()


@pytest.mark.asyncio
async def test_live_dashboard_stream_resumes_after_normal_and_rapid_visibility_changes(tmp_path):
    from agent.delivery.http.dashboard.routes.browser import view_tab

    class ViewerSocket:
        def __init__(self):
            self.events = asyncio.Queue()
            self.frames = asyncio.Queue()
            self.messages = asyncio.Queue()

        async def receive_text(self):
            return json.dumps(await self.events.get())

        async def send_json(self, value):
            self.messages.put_nowait(value)

        async def send_bytes(self, value):
            self.frames.put_nowait(value)

        async def resumed(self, revision):
            while True:
                message = await asyncio.wait_for(self.messages.get(), 5)
                if message.get("visibility_revision") == revision and message.get("paused") is False:
                    return

    driver = await StagehandDriver.launch(tmp_path / "profile", tmp_path / "artifacts")
    task = None
    try:
        tab = (await driver.tabs())[0]["id"]
        current = BrowserSession("live", "admin:1", "profile", driver)
        socket = ViewerSocket()
        task = asyncio.create_task(view_tab(socket, None, current, tab, "viewer", False))
        await asyncio.wait_for(socket.frames.get(), 5)
        socket.events.put_nowait({"type": "visibility", "visible": False, "revision": 1})
        while True:
            message = await asyncio.wait_for(socket.messages.get(), 5)
            if message.get("visibility_revision") == 1:
                break
        while not socket.frames.empty():
            socket.frames.get_nowait()
        await driver.facade.run(code="await page.evaluate(() => { document.body.style.background = 'lime'; });")
        socket.events.put_nowait({"type": "visibility", "visible": True, "revision": 2})
        await socket.resumed(2)
        payload = await asyncio.wait_for(socket.frames.get(), 5)
        pixel = Image.open(io.BytesIO(payload[12:])).convert("RGB").getpixel((10, 10))
        assert pixel[0] < 15 and pixel[1] > 240 and pixel[2] < 15
        while not socket.frames.empty():
            socket.frames.get_nowait()
        socket.events.put_nowait({"type": "visibility", "visible": False, "revision": 3})
        socket.events.put_nowait({"type": "visibility", "visible": True, "revision": 4})
        await socket.resumed(4)
        await asyncio.wait_for(socket.frames.get(), 5)
        assert not task.done()
    finally:
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        await driver.close()
