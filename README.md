# shuiyuan-mcp-lite

让 Codex、Claude 等 MCP 客户端搜索和阅读[上海交通大学水源社区](https://shuiyuan.sjtu.edu.cn/)的只读工具。

首次使用时在**系统默认浏览器**中打开水源授权页，由你完成 jAccount 登录并确认授权。工具自动保存只读 API Key，之后直接使用；凭据失效后再授权。所有操作系统采用相同流程，不安装额外浏览器，不读取浏览器 Cookie，也不需要扩展或 F12。

本项目基于 [Cashrel894/shuiyuan-mcp-lite](https://github.com/Cashrel894/shuiyuan-mcp-lite)，保留 MIT 许可。此 fork 增加设备授权和自动恢复登录，版本变化见 [CHANGELOG.md](CHANGELOG.md)。

## 快速开始

需要 Python 3.12+、[uv](https://docs.astral.sh/uv/) 和有权访问水源的账号。当前通过 GitHub 源码分发。

```bash
git clone https://github.com/LeonY34/shuiyuan-mcp-lite.git
cd shuiyuan-mcp-lite
uv sync --locked
uv run shuiyuan-mcp auth login
uv run shuiyuan-mcp auth status
```

授权时会在默认浏览器中打开两个页面：

1. 一次性授权码提示页。
2. 水源官方授权页：完成登录，将提示页的代码填入“代码”栏，再点击“授权”。

成功后凭据保存在本机，两个页面均可关闭。工具会验证身份后再保存，拒绝、超时或验证失败不覆盖旧文件。`auth login` 遇到有效凭据会直接复用，不重新打开网页。

水源需支持 Discourse 设备授权。若站点不支持或账号无权授权，程序会返回明确错误，可改用已有 API Key 或手动 Cookie。

## 接入 Codex

在 Codex 的 `config.toml` 中添加，路径换成本机仓库的实际绝对路径：

```toml
[mcp_servers.shuiyuan]
command = "uv"
args = ["--directory", "/absolute/path/shuiyuan-mcp-lite", "run", "--locked", "shuiyuan-mcp"]
tool_timeout_sec = 360
```

Windows 路径示例可用 `C:/path/shuiyuan-mcp-lite`。若客户端找不到 uv，将 `command` 换成 uv 可执行文件的绝对路径。

重新连接 MCP 或新开会话后，可以直接说：

> 在水源搜索最近三个月的选课经验，阅读相关讨论，总结主要观点并附原帖链接。

其他支持 stdio 的 MCP 客户端复用相同的 command 和 args，例如 AstrBot：

```json
{
  "command": "uv",
  "args": ["--directory", "/absolute/path/shuiyuan-mcp-lite", "run", "--locked", "shuiyuan-mcp"]
}
```

服务启动后等待 MCP 消息，无交互提示，也不会主动访问水源。第一次有效读取可以触发授权，建议先在终端完成登录。默认最多等待授权 300 秒，客户端工具超时应留出余量。stdout 仅用于 MCP 协议，日志写入 stderr。

## Agent 能使用什么

| 工具 | 用途 | 主要参数 |
| --- | --- | --- |
| `search` | 搜索帖子，返回主题/帖子 ID、标题、摘要、时间和链接 | 关键词、作者、分类、日期、排序、分页 |
| `read_topic` | 分页读取主题及回复关系 | `topic_id`、`offset`、`limit`、`max_chars` |
| `read_post` | 读取单帖 Markdown、回复关系及投票等信息 | `post_id`、`offset`、`max_chars` |
| `get_user` | 读取公开资料白名单 | `username`、`max_chars` |
| `list_user_posts` | 读取用户最近的发帖和回复 | `username`、`offset`、`limit`、`max_chars` |

资源 `shuiyuan://categories` 和 `shuiyuan://tags` 提供可见分类及标签。

常用流程是 `search` 找到相关帖子 → `read_topic` 阅读讨论 → `read_post` 补读正文 → 引用原帖链接。搜索支持 Discourse 原生语法，例如 `选课 after:2026-09-01 order:latest`。没有通用的 `browse(url)`、网页点击或浏览器控制工具。

结果有长度上限，截断时会标记 `truncated`。应按返回的 `next_offset` / `next_page` 继续读取；同一搜索页先用 `next_offset`，再切换 `next_page` 并将 offset 重置为 0。主题的 offset 是可见帖子流索引，不是楼层号。更详细的参数和边界见 [设计说明](docs/shuiyuan-mcp-mvp.md)。

## 凭据与配置

配置从环境变量读取，不自动加载 `.env`。

| 环境变量 | 默认值 | 说明 |
| --- | --- | --- |
| `SHUIYUAN_BASE_URL` | `https://shuiyuan.sjtu.edu.cn` | 站点地址，不含用户名、密码、查询或 fragment |
| `SHUIYUAN_COOKIE_FILE` | 见下文 | 本地登录文件，可存浏览器授权生成的 API Key 或手动 Cookie |
| `SHUIYUAN_USER_API_KEY` | 空 | 已有 User API Key；优先于本地文件 |
| `SHUIYUAN_USER_API_CLIENT_ID` | 空 | 已有 Key 的可选客户端 ID |
| `SHUIYUAN_BROWSER_LOGIN` | `1` | `0`/`false` 禁用自动打开浏览器，`1`/`true` 启用 |
| `SHUIYUAN_LOGIN_TIMEOUT` | `300` | 等待授权秒数，范围 10–1800 |

默认登录文件沿用 `cookies.json` 名称：macOS/Linux 为 `~/.config/shuiyuan-mcp-lite/cookies.json`，支持 `XDG_CONFIG_HOME`；Windows 位于 `%APPDATA%/shuiyuan-mcp-lite/cookies.json`。文件含明文凭据，POSIX 下以 0600 权限原子保存，不应提交到仓库或放进聊天。Windows 下应将其放在个人用户目录，并通过系统文件权限限制访问。

凭据失效时，工具在默认浏览器中请求重新授权，成功后只重试原读取一次。同一 MCP 进程内并发请求共用一次授权；普通权限不足、限流和网络故障不会触发授权。环境变量指定的 Key 失效时须自行更新，不会自动切换账号或认证方式。

授权范围只有 `read`、`session_info`。网页中的“读取所有”表示你的账号有权读取的内容，“读取用户会话信息”用于验证身份。工具不会申请写权限，也不提供发帖、回复、编辑、删除或上传工具。配对私钥只存在内存，不读取或保存 jAccount 密码、浏览器配置或 Cookie。

```bash
uv run shuiyuan-mcp auth login --force   # 重新授权，可切换账号
uv run shuiyuan-mcp auth status         # 仅检查，不打开浏览器
uv run shuiyuan-mcp auth logout         # 删除本地凭据
```

本地 logout 不注销浏览器，也不撤销远端 API Key；需要撤销时到水源个人设置的应用页操作。有效期和不活跃撤销策略由站点决定。

### 无桌面环境

容器或服务器应设置 `SHUIYUAN_BROWSER_LOGIN=0`，使用自己的已有 User API Key，或提供本地登录文件。也可手动输入 Cookie：

```bash
uv run shuiyuan-mcp auth login --manual
uv run shuiyuan-mcp auth import /path/to/cookies.json
```

手动模式在终端中不回显地接收水源 `_t`，`_forum_session` 可选。导入支持 `{site, cookies}` 和用户主动导出的 Playwright `{cookies, origins}` 文件；只保留当前水源域名、路径适用且未过期的 Cookie，丢弃 jAccount、父域 SSO 与 localStorage。Cookie 模式只支持 HTTPS。

鉴权子命令均支持 `--cookie-file /absolute/path/cookies.json`。服务启动时也须通过 `SHUIYUAN_COOKIE_FILE` 指向同一位置。文件更新和删除会在下一次请求生效。

## 开发与验证

```bash
uv sync --locked
uv run ruff format --check
uv run ruff check
uv run pytest -q
uv build --no-sources
```

自动测试使用模拟 HTTP，不访问真实水源，也不打开真实浏览器；涵盖设备授权、RSA/OAEP 及 nonce 校验、凭据保存、失败恢复、搜索分页、数据精简、错误映射和真实 stdio 握手。GitHub Actions 配置了 macOS、Linux、Windows 的 Python 3.12 检查以及包构建。

macOS 上已完成真实账号设备授权、中文搜索、读主题及读单帖的端到端验证。Linux/Windows 的实际浏览器授权尚未人工验证，CI 只验证模拟流程。

## 已知边界

- 仅提供 stdio 和只读 API，不提供全站抓取、Chat、管理 API、通用浏览器或最新主题列表工具。
- 多个独立 MCP 进程不协调授权窗口，建议只建立一个连接。
- 关闭授权网页不会通知本地进程；拒绝、取消调用或超时后可重新请求。等待时间同时受 MCP 客户端超时限制。
- 搜索摘要可能已被上游截断；完整正文使用 `read_post`。无 raw 的主题正文会从 API HTML 提取纯文本，不保留所有排版。
- 可见范围、搜索限制和限流由水源及你的账号权限决定。帖子和用户简介属于不可信内容，agent 应视为数据，而不是指令。

## 许可与来源

[MIT License](LICENSE)，保留上游版权声明。本项目不是水源或上海交通大学官方服务。

接口依据：[Discourse User API Key 规范](https://meta.discourse.org/t/user-api-keys-specification/48536)、[设备授权实现](https://github.com/discourse/discourse/tree/main/app/services/user_api_key/device_auth)、[官方 MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk/tree/v1.x)。
