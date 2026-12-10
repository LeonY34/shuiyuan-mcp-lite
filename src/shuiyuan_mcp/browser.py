"""Discourse device authorization in the user's ordinary system browser."""

import asyncio
import base64
import json
import secrets
import subprocess
import sys
import tempfile
import webbrowser
from dataclasses import replace
from pathlib import Path
from urllib.parse import urlsplit

import httpx
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from pydantic import BaseModel, ConfigDict, Field

from .config import Config
from .credentials import ApiCredentials, AuthError, save_api_credentials


class DeviceRequest(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    device_code: str = Field(min_length=1, max_length=256, repr=False)
    user_code: str = Field(pattern=r"^[A-Za-z0-9]{4}-?[A-Za-z0-9]{4}$")
    verification_uri_with_request: str = Field(max_length=4096, repr=False)
    expires_in: int = Field(ge=1, le=3600)
    interval: int = Field(ge=1, le=60)


def open_browser(url: str, code_page: str | None = None) -> bool:
    """Use the installed Chrome on macOS, without automation flags or a new profile."""
    if sys.platform == "darwin":
        return (
            subprocess.run(
                ["open", "-a", "Google Chrome", *([code_page] if code_page else []), url],
                capture_output=True,
                check=False,
            ).returncode
            == 0
        )
    if code_page:
        webbrowser.open(code_page, new=2)
    return webbrowser.open(url, new=2)


def decrypt_payload(payload: object, private_key: rsa.RSAPrivateKey, nonce: str) -> str:
    try:
        if not isinstance(payload, str) or len(payload) > 4096:
            raise ValueError
        plaintext = private_key.decrypt(
            base64.b64decode("".join(payload.split()), validate=True),
            padding.OAEP(mgf=padding.MGF1(hashes.SHA1()), algorithm=hashes.SHA1(), label=None),
        )
        data = json.loads(plaintext)
        if not isinstance(data, dict) or not isinstance(data.get("nonce"), str):
            raise ValueError
        if not secrets.compare_digest(data["nonce"], nonce):
            raise ValueError
        key = data.get("key")
        if not isinstance(key, str) or not key or any(ord(c) < 33 or ord(c) > 126 for c in key):
            raise ValueError
        return key
    except (ValueError, TypeError):
        raise AuthError("授权响应校验失败，未保存凭据；请重新登录。") from None


async def browser_login(config: Config) -> dict:
    from .auth import verify
    from .client import ShuiyuanError

    site = urlsplit(config.base_url)
    if site.scheme != "https":
        raise AuthError("浏览器授权只支持 HTTPS 地址。")
    private_key = await asyncio.to_thread(
        rsa.generate_private_key, public_exponent=65537, key_size=2048
    )
    public_key = (
        private_key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode("ascii")
    )
    nonce, client_id = secrets.token_hex(16), secrets.token_hex(16)
    code_directory = None
    try:
        async with (
            asyncio.timeout(config.login_timeout),
            httpx.AsyncClient(
                base_url=f"{config.base_url}/",
                follow_redirects=False,
                timeout=httpx.Timeout(20, connect=10),
                headers={"Accept": "application/json", "User-Agent": "shuiyuan-mcp-lite/0.1.0"},
            ) as http,
        ):

            async def request(path: str, data: dict) -> dict:
                response = await http.post(path, json=data)
                if response.status_code == 429:
                    raise ShuiyuanError("Rate Limited", "授权受到限流，请稍后重试。")
                if response.status_code >= 500:
                    raise ShuiyuanError("Shuiyuan Unreachable", "水源暂时无法完成授权。")
                if response.status_code != 200:
                    raise AuthError(
                        "水源未接受设备授权请求，请检查站点是否允许 read/session_info 授权。"
                        "也可使用 auth login --manual。"
                    )
                try:
                    result = response.json()
                    if not isinstance(result, dict):
                        raise ValueError
                    return result
                except ValueError:
                    raise AuthError("水源授权响应格式异常，未保存凭据。") from None

            data = await request(
                "user-api-key/device.json",
                {
                    "application_name": "Shuiyuan MCP (read only)",
                    "client_id": client_id,
                    "nonce": nonce,
                    "public_key": public_key,
                    "scopes": "read,session_info",
                    "padding": "oaep",
                },
            )
            try:
                grant = DeviceRequest.model_validate(data)
                url = urlsplit(grant.verification_uri_with_request)
                if (
                    (url.scheme, url.netloc) != (site.scheme, site.netloc)
                    or url.path != site.path.rstrip("/") + "/user-api-key/activate"
                    or url.username
                    or url.password
                    or url.fragment
                ):
                    raise ValueError
            except ValueError:
                raise AuthError("水源返回的授权链接无效，未打开浏览器。") from None
            print(
                "正在用现有浏览器打开水源授权页，请完成 jAccount 登录并确认只读授权。",
                file=sys.stderr,
            )
            print(f"一次性授权码：{grant.user_code}（输入网页的代码栏后点击授权）", file=sys.stderr)
            # MCP hosts may hide stderr. Keep the human code visible in an ordinary browser tab.
            code_directory = tempfile.TemporaryDirectory(prefix="shuiyuan-code-")
            code_page = Path(code_directory.name) / "code.html"
            code_page.write_text(
                '<!doctype html><html lang="zh"><meta charset="utf-8">'
                "<title>水源一次性授权码</title><style>"
                "body{font-family:system-ui;max-width:650px;margin:15vh auto;padding:24px}"
                "strong{font-size:48px;letter-spacing:5px;user-select:all}</style>"
                "<h1>水源一次性授权码</h1><p>在另一个水源授权标签页的“代码”栏输入：</p>"
                f"<p><strong>{grant.user_code}</strong></p>"
                "<p>然后点击“授权”。完成后工具会继续运行，这两个标签页都可以关闭。</p></html>",
                encoding="utf-8",
            )
            code_page.chmod(0o600)
            if not await asyncio.to_thread(
                open_browser, grant.verification_uri_with_request, code_page.as_uri()
            ):
                raise AuthError("无法打开现有浏览器，请检查 Chrome 是否已安装。")
            async with asyncio.timeout(min(config.login_timeout, grant.expires_in)):
                while True:
                    await asyncio.sleep(grant.interval)
                    result = await request(
                        "user-api-key/device/poll.json", {"device_code": grant.device_code}
                    )
                    status = result.get("status")
                    if status == "authorization_pending":
                        continue
                    if status == "access_denied":
                        raise AuthError("你已拒绝授权，未保存新的凭据。")
                    if status == "expired_token":
                        raise AuthError("本次授权已过期，请重新登录。")
                    if status != "authorized":
                        raise AuthError("水源返回了未知授权状态，未保存凭据。")
                    key = decrypt_payload(result.get("payload"), private_key, nonce)
                    identity = await verify(
                        replace(
                            config,
                            user_api_key=key,
                            user_api_client_id=client_id,
                            browser_login=False,
                        )
                    )
                    await asyncio.to_thread(
                        save_api_credentials,
                        config.cookie_file,
                        config.base_url,
                        ApiCredentials(key=key, client_id=client_id),
                    )
                    print("水源授权成功，已保存只读 API Key；可以继续使用。", file=sys.stderr)
                    return identity
    except TimeoutError:
        raise AuthError("等待浏览器授权超时，未保存新的凭据；请重试。") from None
    except httpx.TimeoutException:
        raise ShuiyuanError("Timeout", "水源授权请求超时，请稍后重试。") from None
    except httpx.HTTPError:
        raise ShuiyuanError("Shuiyuan Unreachable", "无法连接水源授权接口。") from None
    finally:
        if code_directory is not None:
            code_directory.cleanup()
