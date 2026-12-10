import asyncio
import base64
import json
import os
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import urlsplit
from urllib.request import url2pathname

import httpx
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

from shuiyuan_mcp import auth, browser
from shuiyuan_mcp.client import ShuiyuanError
from shuiyuan_mcp.config import Config
from shuiyuan_mcp.credentials import (
    ApiCredentials,
    AuthError,
    load_api_credentials,
    save_api_credentials,
)

SITE = "https://shuiyuan.invalid"


@pytest.fixture
def device_flow(tmp_path, monkeypatch):
    config = Config(base_url=SITE, cookie_file=tmp_path / "private" / "cookies.json")
    state = SimpleNamespace(
        requests=[],
        status=200,
        poll=["authorization_pending", "authorized"],
        nonce=None,
        key="API-SECRET",
        url=SITE + "/user-api-key/activate?request=REQUEST-SECRET",
        opened=[],
        code_paths=[],
        response=None,
        poll_error=None,
    )
    request_data = {}

    def handler(request):
        state.requests.append(request)
        assert request.method == "POST"
        assert request.headers["content-type"] == "application/json"
        if state.status != 200:
            return httpx.Response(state.status, text="BODY-SECRET")
        if request.url.path == "/user-api-key/device.json":
            request_data.update(json.loads(request.content))
            assert request_data["scopes"] == "read,session_info"
            assert request_data["padding"] == "oaep"
            return httpx.Response(
                200,
                json=state.response
                if state.response is not None
                else {
                    "device_code": "DEVICE-SECRET",
                    "user_code": "TEST-CODE",
                    "verification_uri_with_request": state.url,
                    "expires_in": 300,
                    "interval": 1,
                },
            )
        assert request.url.path == "/user-api-key/device/poll.json"
        assert json.loads(request.content) == {"device_code": "DEVICE-SECRET"}
        if state.poll_error:
            raise state.poll_error("NETWORK-SECRET", request=request)
        status = state.poll.pop(0) if len(state.poll) > 1 else state.poll[0]
        result = {"status": status}
        if status == "authorized":
            public_key = serialization.load_pem_public_key(request_data["public_key"].encode())
            plaintext = json.dumps(
                {
                    "key": state.key,
                    "nonce": state.nonce or request_data["nonce"],
                    "api": 4,
                }
            ).encode()
            ciphertext = public_key.encrypt(
                plaintext,
                padding.OAEP(
                    mgf=padding.MGF1(hashes.SHA1()),
                    algorithm=hashes.SHA1(),
                    label=None,
                ),
            )
            result["payload"] = base64.encodebytes(ciphertext).decode()
        return httpx.Response(200, json=result)

    client_class = httpx.AsyncClient
    monkeypatch.setattr(
        browser.httpx,
        "AsyncClient",
        lambda **kw: client_class(**kw, transport=httpx.MockTransport(handler)),
    )

    def opened(url, code_page):
        state.opened.append(url)
        path = Path(url2pathname(urlsplit(code_page).path))
        state.code_paths.append(path)
        assert "TEST-CODE" in path.read_text()
        assert "SECRET" not in path.read_text()
        if os.name == "posix":
            assert path.stat().st_mode & 0o777 == 0o600
        return True

    state.opener = Mock(side_effect=opened)
    monkeypatch.setattr(browser, "open_browser", state.opener)
    monkeypatch.setattr(browser.asyncio, "sleep", AsyncMock())

    async def verify(config, cookies=None):
        assert not config.browser_login
        assert config.user_api_key == "API-SECRET"
        assert config.user_api_client_id == request_data["client_id"]
        assert (
            not state.config.cookie_file.exists() or state.config.cookie_file.read_text() == "OLD"
        )
        return {"authenticated": True, "username": "alice", "method": "user_api_key"}

    state.verifier = AsyncMock(side_effect=verify)
    monkeypatch.setattr(auth, "verify", state.verifier)
    state.config = config
    return state


async def test_device_authorization_opens_browser_and_saves_verified_key(device_flow, capsys):
    state = device_flow
    result = await browser.browser_login(state.config)
    assert result["username"] == "alice"
    credentials = load_api_credentials(state.config.cookie_file, SITE)
    assert credentials.key == "API-SECRET"
    assert "SECRET" not in repr(credentials)
    assert credentials.client_id
    if os.name == "posix":
        assert state.config.cookie_file.stat().st_mode & 0o777 == 0o600
    assert state.opened == [state.url]
    assert all(not path.exists() for path in state.code_paths)
    assert len(state.requests) == 3
    state.verifier.assert_awaited_once()
    output = capsys.readouterr()
    assert not output.out and "SECRET" not in output.err
    assert "TEST-CODE" in output.err


@pytest.mark.parametrize(
    "failure",
    [
        "denied",
        "expired",
        "nonce",
        "unknown",
        "url",
        "schema",
        "open",
        "verify",
        "timeout",
        "limited",
        "server",
        "forbidden",
        "network",
    ],
)
async def test_device_failure_preserves_credentials(device_flow, monkeypatch, failure, capsys):
    state = device_flow
    state.config.cookie_file.parent.mkdir()
    state.config.cookie_file.write_text("OLD")
    if failure == "denied":
        state.poll = ["access_denied"]
    elif failure == "expired":
        state.poll = ["expired_token"]
    elif failure == "nonce":
        state.nonce = "WRONG"
    elif failure == "unknown":
        state.poll = ["not-a-status"]
    elif failure == "url":
        state.url = "https://other.invalid/user-api-key/activate"
    elif failure == "schema":
        state.response = {"device_code": "SECRET"}
    elif failure == "open":
        state.opener.side_effect = None
        state.opener.return_value = False
    elif failure == "verify":
        state.verifier.side_effect = ShuiyuanError("Authentication Required", "invalid")
    elif failure == "limited":
        state.status = 429
    elif failure == "server":
        state.status = 503
    elif failure == "forbidden":
        state.status = 403
    elif failure == "network":
        state.poll_error = httpx.ConnectError
    elif failure == "timeout":
        real_timeout = asyncio.timeout
        monkeypatch.setattr(browser.asyncio, "timeout", lambda _: real_timeout(0.01))
        waiting = asyncio.Event()
        monkeypatch.setattr(browser.asyncio, "sleep", lambda _: waiting.wait())
    with pytest.raises((AuthError, ShuiyuanError)) as exc:
        await browser.browser_login(state.config)
    assert "SECRET" not in str(exc.value)
    assert state.config.cookie_file.read_text() == "OLD"
    assert all(not path.exists() for path in state.code_paths)
    if failure in {"url", "schema", "limited", "server", "forbidden"}:
        state.opener.assert_not_called()
    assert not capsys.readouterr().out


async def test_http_site_never_opens_browser(device_flow):
    with pytest.raises(AuthError, match="HTTPS"):
        await browser.browser_login(replace(device_flow.config, base_url="http://shuiyuan.invalid"))
    device_flow.opener.assert_not_called()


@pytest.mark.parametrize("platform", ["darwin", "win32", "linux"])
def test_every_platform_uses_default_browser(monkeypatch, platform):
    monkeypatch.setattr(browser.sys, "platform", platform)
    opened = Mock(return_value=True)
    monkeypatch.setattr(browser.webbrowser, "open", opened)
    assert browser.open_browser(SITE, "file:///tmp/code.html")
    assert [call.args[0] for call in opened.call_args_list] == ["file:///tmp/code.html", SITE]
    assert all(call.kwargs == {"new": 2} for call in opened.call_args_list)


@pytest.mark.parametrize("results", [(False, True), (True, False)])
def test_failed_browser_page_is_reported(monkeypatch, results):
    monkeypatch.setattr(browser.webbrowser, "open", Mock(side_effect=results))
    assert not browser.open_browser(SITE, "file:///tmp/code.html")


@pytest.mark.parametrize("error", [OSError("SECRET"), browser.webbrowser.Error("SECRET")])
def test_browser_launch_error_does_not_escape(monkeypatch, error):
    monkeypatch.setattr(browser.webbrowser, "open", Mock(side_effect=error))
    assert not browser.open_browser(SITE)


def test_saved_key_scope_and_invalid_file(tmp_path):
    path = tmp_path / "cookies.json"
    assert load_api_credentials(path, SITE) is None
    save_api_credentials(path, SITE, ApiCredentials(key="API-SECRET", client_id="client"))
    with pytest.raises(AuthError, match="站点"):
        load_api_credentials(path, "https://other.invalid")
    path.write_text(json.dumps({"site": SITE, "user_api_key": "API-SECRET\n"}))
    with pytest.raises(AuthError) as exc:
        load_api_credentials(path, SITE)
    assert "SECRET" not in str(exc.value)


async def test_saved_api_key_survives_client_restart(tmp_path, client_factory, post, monkeypatch):
    config = Config(base_url=SITE, cookie_file=tmp_path / "cookies.json")
    save_api_credentials(
        config.cookie_file, SITE, ApiCredentials(key="API-SECRET", client_id="client")
    )
    popup = AsyncMock()
    monkeypatch.setattr(browser, "browser_login", popup)

    def handler(request):
        assert request.headers["User-Api-Key"] == "API-SECRET"
        assert request.headers["User-Api-Client-Id"] == "client"
        assert "Cookie" not in request.headers
        if request.url.path == "/session/current.json":
            return httpx.Response(200, json={"current_user": {"id": 1, "username": "alice"}})
        return httpx.Response(200, json=post)

    first = client_factory(handler, config, browser_login=True)
    assert (await first.auth_status())["method"] == "user_api_key"
    await client_factory(handler, config, browser_login=True).read_post(101)
    popup.assert_not_awaited()


async def test_revoked_saved_key_requests_new_browser_authorization(
    tmp_path, client_factory, post, monkeypatch
):
    config = Config(base_url=SITE, cookie_file=tmp_path / "cookies.json")
    save_api_credentials(config.cookie_file, SITE, ApiCredentials(key="OLD", client_id="client"))

    async def login(config):
        save_api_credentials(
            config.cookie_file, SITE, ApiCredentials(key="NEW", client_id="client")
        )

    popup = AsyncMock(side_effect=login)
    monkeypatch.setattr(browser, "browser_login", popup)

    def handler(request):
        if request.headers["User-Api-Key"] == "OLD":
            return httpx.Response(403, json={"extras": {"authentication_failed": True}})
        return httpx.Response(200, json=post)

    await client_factory(handler, config, browser_login=True).read_post(101)
    popup.assert_awaited_once()
