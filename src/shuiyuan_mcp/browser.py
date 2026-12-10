"""An isolated browser for user-operated SSO; persist only verified forum cookies."""

import asyncio
import sys
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import TimeoutError as PlaywrightTimeout
from playwright.async_api import async_playwright

from .config import Config
from .credentials import AuthError, save_cookies, select_cookies
from .models import CurrentSession


async def browser_login(config: Config) -> dict:
    from .client import ShuiyuanError

    if urlsplit(config.base_url).scheme != "https":
        raise AuthError("浏览器登录只支持 HTTPS 地址。")
    print("正在打开水源登录窗口，请手动完成 jAccount 登录；成功后窗口自动关闭。", file=sys.stderr)
    try:
        async with asyncio.timeout(config.login_timeout), async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=False)
            try:
                # No default browser profile, persistent SSO state, password input or storage_state.
                context = await browser.new_context()
                page = await context.new_page()
                session_url = f"{config.base_url}/session/current.json"
                try:
                    await page.goto(config.base_url, wait_until="domcontentloaded", timeout=30000)
                except PlaywrightTimeout:
                    pass  # A slow SSO redirect can finish while we wait for the user's login.
                while browser.is_connected():
                    try:
                        cookies = select_cookies(
                            {"cookies": await context.cookies(session_url)},
                            config.base_url,
                        )
                    except AuthError:
                        cookies = []
                    if cookies:
                        # This request shares the isolated context's cookie jar, including rotation.
                        response = await context.request.get(
                            session_url,
                            headers={"Accept": "application/json"},
                            max_redirects=0,
                            timeout=10000,
                        )
                        try:
                            if response.status == 429:
                                raise ShuiyuanError(
                                    "Rate Limited", "登录验证受到限流，请稍后重试。"
                                )
                            if response.status >= 500:
                                raise ShuiyuanError(
                                    "Shuiyuan Unreachable", "水源暂时无法验证登录。"
                                )
                            session = None
                            if response.status == 200:
                                try:
                                    session = CurrentSession.model_validate(await response.json())
                                except ValueError:
                                    raise ShuiyuanError(
                                        "Unexpected API Response", "水源登录验证响应格式异常。"
                                    ) from None
                        finally:
                            await response.dispose()
                        if session is not None and session.current_user is not None:
                            # Re-read after verification, since the forum may rotate the token.
                            cookies = select_cookies(
                                {"cookies": await context.cookies(session_url)}, config.base_url
                            )
                            await asyncio.to_thread(
                                save_cookies, config.cookie_file, config.base_url, cookies
                            )
                            print("水源登录成功，已保存登录态。", file=sys.stderr)
                            return {
                                "authenticated": True,
                                "username": session.current_user.username,
                                "method": "cookie",
                            }
                    await asyncio.sleep(1)
                raise AuthError("登录窗口已关闭，未保存新的登录态；下次请求可重新登录。")
            finally:
                if browser.is_connected():
                    await browser.close()
    except TimeoutError:
        raise AuthError("等待手动登录超时，未保存新的登录态；请重试。") from None
    except PlaywrightError:
        raise AuthError(
            "浏览器未能启动或登录窗口已关闭。请确认桌面可用，"
            "并运行 uv run playwright install chromium；然后重试。"
        ) from None
