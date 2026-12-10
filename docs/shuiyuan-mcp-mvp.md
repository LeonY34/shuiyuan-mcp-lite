# 设计说明

## 范围

Python 3.12+ 的只读 stdio MCP 服务，供 Codex、Claude、AstrBot 等客户端搜索和阅读水源。使用官方 MCP Python SDK、异步 httpx、Pydantic 和 cryptography。HTTP 请求设置超时与并发上限，结果按字段白名单和长度上限返回。

## 模块

| 模块 | 职责 |
| --- | --- |
| `server.py` | MCP 工具、资源、参数校验和 CLI 入口 |
| `client.py` | Discourse JSON API、分页、数据归一化、错误映射和失效恢复 |
| `browser.py` | 系统默认浏览器设备授权、配对码提示、解密与身份验证 |
| `credentials.py` | 本地 Key / Cookie 文件、域名过滤和原子保存 |
| `auth.py` | 登录、身份检查、Cookie 输入/导入和本地退出 |
| `config.py` | 环境变量及配置校验 |
| `models.py` | 上游响应模型与 HTML 纯文本提取 |

## 认证

优先级为环境变量 User API Key → 本地 API Key 文件 → 本地 Cookie 文件。默认无有效凭据或确认失效时请求设备授权：

1. 生成临时 RSA 密钥对、nonce、client ID，向 `POST /user-api-key/device.json` 请求 `read,session_info` 和 OAEP 加密。
2. 校验授权链接与配置的站点同源且路径为 `/user-api-key/activate`。
3. 所有系统使用标准库 `webbrowser`，在默认浏览器打开本地一次性配对码提示页和水源官方授权页。
4. 用户手动登录、输入配对码、确认。工具按站点指定 interval 轮询 `POST /user-api-key/device/poll.json`。
5. 解密载荷、比对 nonce，以 `/session/current.json` 验证 Key 后原子保存。私钥不落盘；提示页不含 Key，流程结束后清理。

成功后最多重试原读取一次。同一进程使用异步锁及代数合并并发授权；用户拒绝、超时和失败不覆盖旧凭据。只有确认未认证才打开浏览器；普通权限不足、网络故障和限流不触发授权。环境变量 Key 不自动切换认证方式。

Cookie 模式保留手动输入和导入，限定当前 HTTPS 站点，且仅接受适用路径和未过期的 Cookie。成功读取响应中的 Cookie 轮换会保存，避免重启后复用旧令牌。所有凭据不进入 MCP 参数或返回值。

## 工具与接口

| 工具 / 资源 | 上游接口 | 输出 |
| --- | --- | --- |
| `search` | `GET /search.json` | 标题、ID、作者、时间、摘要、链接和分页信息 |
| `read_topic` | `GET /t/{id}.json`，按需补取 `/t/{id}/posts.json` | 主题信息和选定范围的回复 |
| `read_post` | `GET /posts/{id}.json` | 原始 Markdown、回复关系、精简 retorts / polls |
| `get_user` | `GET /u/{username}.json` | 公开资料白名单，不含 email、IP 或会话字段 |
| `list_user_posts` | `GET /user_actions.json?filter=4,5` | 最近主题/回复和分页信息 |
| `shuiyuan://categories` | `GET /site.json` | 可见分类 |
| `shuiyuan://tags` | `GET /tags.json` | 可见标签 |

搜索参数包括 keyword、username、category、before、after、order、status、page、offset、limit、max_chars。日期为 YYYY-MM-DD；搜索页 1–10，先消耗页内 next_offset 再进入 next_page。主题 offset 为可见帖子流索引，不是楼层号；补取批次最多 20 帖。read_post 的 offset 为 Markdown 字符位置。

| 工具 | 默认 / 最大 limit | 默认 / 最大 max_chars |
| --- | --- | --- |
| search | 20 / 50 | 每条摘要 500 / 2000 |
| read_topic | 10 / 50 | 每条正文 2000 / 10000 |
| read_post | 不适用 | 8000 / 20000 |
| get_user | 不适用 | 简介 2000 / 10000 |
| list_user_posts | 20 / 50 | 每条摘要 500 / 2000 |

分类与标签分别最多 500 / 1000 条，插件字段也有固定边界；裁剪会标记 truncated 或 metadata_truncated。资源没有后续分页。

## 错误与验证

区分未登录、权限不足、404、429、连接/服务端故障、超时和响应格式异常。API 不跟随重定向，不向客户端返回响应正文、凭据或完整 traceback。stdout 仅写 MCP 协议，日志写 stderr。

自动 HTTP 测试只用 mock；设备授权测试模拟服务端加密并验证 nonce、拒绝/过期、浏览器启动失败、凭据保存和并发恢复。stdio 测试启动真实子进程，但不访问真实水源。构建验证须检查 wheel / sdist 的许可证、文件清单及独立安装入口。

明确不实现：发帖、回复、编辑、删除、上传、Chat、管理 API、全站抓取、多进程授权协调或通用浏览器控制。
