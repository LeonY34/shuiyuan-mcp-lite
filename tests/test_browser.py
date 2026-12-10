import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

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
