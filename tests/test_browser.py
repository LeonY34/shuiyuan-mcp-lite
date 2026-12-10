import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from playwright.async_api import Error as PlaywrightError

from shuiyuan_mcp import auth, browser
from shuiyuan_mcp.client import ShuiyuanError
from shuiyuan_mcp.config import Config
from shuiyuan_mcp.credentials import AuthError, load_cookies, save_cookies, select_cookies

SITE = "https://shuiyuan.invalid"


@pytest.fixture
def login_config(tmp_path):
    return Config(base_url=SITE, cookie_file=tmp_path / "auth" / "cookies.json")


def forum_cookies(value="FORUM-SECRET"):
    return [{"name": "_t", "value": value, "domain": "shuiyuan.invalid"}]


@pytest.fixture
def fake_browser(monkeypatch):
    response = SimpleNamespace(
        status=200,
        json=AsyncMock(return_value={"current_user": {"id": 1, "username": "alice"}}),
        dispose=AsyncMock(),
    )
    page = SimpleNamespace(goto=AsyncMock())
    context = SimpleNamespace(
        new_page=AsyncMock(return_value=page),
        cookies=AsyncMock(return_value=forum_cookies()),
        request=SimpleNamespace(get=AsyncMock(return_value=response)),
    )
    window = SimpleNamespace(
        new_context=AsyncMock(return_value=context),
        is_connected=MagicMock(return_value=True),
        close=AsyncMock(),
    )
    chromium = SimpleNamespace(launch=AsyncMock(return_value=window))
    manager = MagicMock()
    manager.__aenter__ = AsyncMock(return_value=SimpleNamespace(chromium=chromium))
    manager.__aexit__ = AsyncMock(return_value=False)
    monkeypatch.setattr(browser, "async_playwright", lambda: manager)
    return SimpleNamespace(
        response=response, page=page, context=context, window=window, chromium=chromium
    )


async def test_browser_verifies_then_saves_rotated_forum_only(login_config, fake_browser, capsys):
    f = fake_browser
    f.context.cookies.side_effect = [
        forum_cookies(),
        forum_cookies("ROTATED-SECRET")
        + [{"name": "sso", "value": "SSO-SECRET", "domain": "jaccount.sjtu.edu.cn"}],
    ]
    result = await browser.browser_login(login_config)
    assert result == {"authenticated": True, "username": "alice", "method": "cookie"}
    assert load_cookies(login_config.cookie_file, SITE)[0].value == "ROTATED-SECRET"
    assert "SSO-SECRET" not in login_config.cookie_file.read_text()
    f.chromium.launch.assert_awaited_once_with(headless=False)
    f.context.request.get.assert_awaited_once_with(
        SITE + "/session/current.json",
        headers={"Accept": "application/json"},
        max_redirects=0,
        timeout=10000,
    )
    f.window.close.assert_awaited_once()
    f.response.dispose.assert_awaited_once()
    assert login_config.cookie_file.stat().st_mode & 0o777 == 0o600
    output = capsys.readouterr()
    assert not output.out and "SECRET" not in output.err


async def test_browser_waits_for_verified_login(login_config, fake_browser, monkeypatch):
    fake_browser.context.cookies.side_effect = [
        [],
        forum_cookies(),
        forum_cookies(),
        forum_cookies(),
    ]
    fake_browser.response.json.side_effect = [
        {"current_user": None},
        {"current_user": {"id": 1, "username": "alice"}},
    ]
    monkeypatch.setattr(browser.asyncio, "sleep", AsyncMock())
    assert (await browser.browser_login(login_config))["username"] == "alice"
    assert fake_browser.context.request.get.await_count == 2


@pytest.mark.parametrize("failure", ["closed", "launch", "schema", "limited", "server", "timeout"])
async def test_browser_failure_preserves_old_credentials(
    login_config, fake_browser, monkeypatch, failure, capsys
):
    save_cookies(login_config.cookie_file, SITE, select_cookies({"cookies": forum_cookies()}, SITE))
    original = login_config.cookie_file.read_bytes()
    if failure == "closed":
        fake_browser.window.is_connected.return_value = False
    elif failure == "launch":
        fake_browser.chromium.launch.side_effect = PlaywrightError("SECRET browser error")
    elif failure == "schema":
        fake_browser.response.json.return_value = {"current_user": {"username": "SECRET"}}
    elif failure == "limited":
        fake_browser.response.status = 429
    elif failure == "server":
        fake_browser.response.status = 503
    elif failure == "timeout":
        fake_browser.context.cookies.return_value = []
        real_timeout = asyncio.timeout
        monkeypatch.setattr(browser.asyncio, "timeout", lambda _: real_timeout(0.01))
    with pytest.raises((AuthError, ShuiyuanError)) as exc:
        await browser.browser_login(login_config)
    assert "SECRET" not in str(exc.value)
    assert login_config.cookie_file.read_bytes() == original
    if failure not in {"launch", "closed"}:
        fake_browser.window.close.assert_awaited_once()
    assert not capsys.readouterr().out


async def test_browser_cancellation_closes_window(login_config, fake_browser):
    fake_browser.context.cookies.return_value = []
    ready = asyncio.Event()
    fake_browser.page.goto.side_effect = lambda *a, **kw: ready.set()
    task = asyncio.create_task(browser.browser_login(login_config))
    await ready.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    fake_browser.window.close.assert_awaited_once()
    assert not login_config.cookie_file.exists()


async def test_browser_rejects_http(login_config, fake_browser):
    with pytest.raises(AuthError, match="HTTPS"):
        await browser.browser_login(replace(login_config, base_url="http://shuiyuan.invalid"))
    fake_browser.chromium.launch.assert_not_awaited()


async def test_valid_session_never_opens_browser(login_config, client_factory, monkeypatch, post):
    save_cookies(login_config.cookie_file, SITE, select_cookies({"cookies": forum_cookies()}, SITE))
    popup = AsyncMock()
    monkeypatch.setattr(browser, "browser_login", popup)
    client = client_factory(
        lambda r: httpx.Response(200, json=post), login_config, browser_login=True
    )
    await client.read_post(101)
    await client.read_post(101)
    popup.assert_not_awaited()


async def test_first_use_opens_browser_once_then_reuses(
    login_config, client_factory, monkeypatch, post
):
    async def login(config):
        save_cookies(config.cookie_file, SITE, select_cookies({"cookies": forum_cookies()}, SITE))

    popup = AsyncMock(side_effect=login)
    monkeypatch.setattr(browser, "browser_login", popup)
    requests = []

    def handler(request):
        requests.append(request)
        assert request.headers["Cookie"] == "_t=FORUM-SECRET"
        return httpx.Response(200, json=post)

    client = client_factory(handler, login_config, browser_login=True)
    assert (await client.read_post(101))["id"] == 101
    await client.read_post(101)
    popup.assert_awaited_once()
    assert len(requests) == 2


@pytest.mark.parametrize("failure_status", [401, 403, 302])
async def test_expiry_reauthenticates_and_retries_once(
    login_config, client_factory, monkeypatch, post, failure_status
):
    save_cookies(
        login_config.cookie_file, SITE, select_cookies({"cookies": forum_cookies("OLD")}, SITE)
    )

    async def login(config):
        save_cookies(config.cookie_file, SITE, select_cookies({"cookies": forum_cookies()}, SITE))

    popup = AsyncMock(side_effect=login)
    monkeypatch.setattr(browser, "browser_login", popup)
    requests = []

    def handler(request):
        requests.append(request.url.path)
        if request.url.path == "/session/current.json":
            return httpx.Response(404)  # Actual Discourse anonymous session response.
        if request.headers["Cookie"] == "_t=OLD":
            return httpx.Response(failure_status, headers={"Location": "/login"})
        return httpx.Response(200, json=post)

    client = client_factory(handler, login_config, browser_login=True)
    assert (await client.read_post(101))["id"] == 101
    assert requests == ["/posts/101.json", "/session/current.json", "/posts/101.json"]
    popup.assert_awaited_once()


@pytest.mark.parametrize("cancel", [False, True])
async def test_concurrent_requests_share_one_login(
    login_config, client_factory, monkeypatch, post, cancel
):
    entered = asyncio.Event()
    release = asyncio.Event()

    async def login(config):
        entered.set()
        await release.wait()
        if cancel:
            raise AuthError("登录窗口已关闭。")
        save_cookies(config.cookie_file, SITE, select_cookies({"cookies": forum_cookies()}, SITE))

    popup = AsyncMock(side_effect=login)
    monkeypatch.setattr(browser, "browser_login", popup)
    client = client_factory(
        lambda r: httpx.Response(200, json=post), login_config, browser_login=True
    )
    all_started = asyncio.Event()
    recover = client._recover_login
    started = 0

    async def recover_together(*args):
        nonlocal started
        started += 1
        if started == 4:
            all_started.set()
        await recover(*args)

    monkeypatch.setattr(client, "_recover_login", recover_together)
    tasks = [asyncio.create_task(client.read_post(101)) for _ in range(4)]
    await entered.wait()
    await all_started.wait()
    release.set()
    results = await asyncio.gather(*tasks, return_exceptions=True)
    popup.assert_awaited_once()
    if cancel:
        assert all(isinstance(r, ShuiyuanError) for r in results)
    else:
        assert all(r["id"] == 101 for r in results)


@pytest.mark.parametrize("status", [403, 404, 429, 500])
async def test_permission_network_and_rate_errors_do_not_open_browser(
    login_config, client_factory, monkeypatch, status
):
    save_cookies(login_config.cookie_file, SITE, select_cookies({"cookies": forum_cookies()}, SITE))
    popup = AsyncMock()
    monkeypatch.setattr(browser, "browser_login", popup)

    def handler(request):
        if request.url.path == "/session/current.json":
            return httpx.Response(200, json={"current_user": {"id": 1, "username": "alice"}})
        return httpx.Response(status)

    client = client_factory(handler, login_config, browser_login=True)
    with pytest.raises(ShuiyuanError):
        await client.read_post(101)
    popup.assert_not_awaited()


async def test_api_key_failure_does_not_switch_account(login_config, client_factory, monkeypatch):
    popup = AsyncMock()
    monkeypatch.setattr(browser, "browser_login", popup)
    client = client_factory(
        lambda r: httpx.Response(401), replace(login_config, user_api_key="KEY"), browser_login=True
    )
    with pytest.raises(ShuiyuanError):
        await client.read_post(101)
    popup.assert_not_awaited()


async def test_failed_retry_never_opens_a_second_browser(login_config, client_factory, monkeypatch):
    async def login(config):
        save_cookies(config.cookie_file, SITE, select_cookies({"cookies": forum_cookies()}, SITE))

    popup = AsyncMock(side_effect=login)
    monkeypatch.setattr(browser, "browser_login", popup)
    client = client_factory(lambda r: httpx.Response(401), login_config, browser_login=True)
    with pytest.raises(ShuiyuanError):
        await client.read_post(101)
    popup.assert_awaited_once()


async def test_rotated_cookie_is_reused_after_client_restart(
    login_config, client_factory, monkeypatch, post
):
    save_cookies(login_config.cookie_file, SITE, select_cookies({"cookies": forum_cookies()}, SITE))
    popup = AsyncMock()
    monkeypatch.setattr(browser, "browser_login", popup)
    first = client_factory(
        lambda r: httpx.Response(
            200, json=post, headers={"Set-Cookie": "_t=ROTATED; Path=/; Secure"}
        ),
        login_config,
        browser_login=True,
    )
    await first.read_post(101)
    assert load_cookies(login_config.cookie_file, SITE)[0].value == "ROTATED"

    def handler(request):
        assert request.headers["Cookie"] == "_t=ROTATED"
        return httpx.Response(200, json=post)

    await client_factory(handler, login_config, browser_login=True).read_post(101)
    popup.assert_not_awaited()


async def test_login_cli_reuses_valid_session(login_config, monkeypatch, capsys):
    monkeypatch.setattr(auth, "verify", AsyncMock(return_value={"username": "alice"}))
    popup = AsyncMock()
    monkeypatch.setattr(browser, "browser_login", popup)
    await auth.run_command(SimpleNamespace(action="login", manual=False, force=False), login_config)
    popup.assert_not_awaited()
    assert "无需打开浏览器" in capsys.readouterr().err


async def test_login_cli_expired_opens_browser(login_config, monkeypatch):
    monkeypatch.setattr(
        auth, "verify", AsyncMock(side_effect=ShuiyuanError("Authentication Required", "expired"))
    )
    popup = AsyncMock()
    monkeypatch.setattr(browser, "browser_login", popup)
    await auth.run_command(SimpleNamespace(action="login", manual=False, force=False), login_config)
    popup.assert_awaited_once_with(login_config)


def test_browser_environment(monkeypatch):
    monkeypatch.setenv("SHUIYUAN_BROWSER_LOGIN", "0")
    monkeypatch.setenv("SHUIYUAN_LOGIN_TIMEOUT", "600")
    config = Config.from_env()
    assert not config.browser_login and config.login_timeout == 600
    monkeypatch.setenv("SHUIYUAN_BROWSER_LOGIN", "true")
    assert Config.from_env().browser_login
    monkeypatch.setenv("SHUIYUAN_BROWSER_LOGIN", "invalid")
    with pytest.raises(ValueError):
        Config.from_env()


@pytest.mark.parametrize("timeout", [0, 9, 1801])
def test_invalid_login_timeout(timeout):
    with pytest.raises(ValueError):
        Config(login_timeout=timeout)
