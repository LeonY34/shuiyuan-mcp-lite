# Changelog

## 0.2.0

- 所有系统统一使用默认浏览器完成 Discourse 设备授权，无需安装额外浏览器或扩展。
- 展示一次性配对码，校验加密授权结果与身份后保存只读 API Key。
- 复用本地凭据；确认失效后重新授权，同进程并发请求共享一次授权。
- 保留手动 Cookie、文件导入和环境变量 User API Key。
- 修正浏览器启动失败、登录/退出提示及冲突 CLI 参数处理。
- 整理安装、Codex 接入、工具参数、凭据管理与平台验证说明。
- 补充三平台 CI、包元数据、许可证和构建验证。

## 0.1.0 — 上游版本

- 提供搜索、读主题、读单帖、公开用户资料、用户帖子五个只读 MCP 工具。
- 提供分类和标签资源、手动 Cookie 登录/导入，以及 User API Key 配置。
- 项目来源：[Cashrel894/shuiyuan-mcp-lite](https://github.com/Cashrel894/shuiyuan-mcp-lite)。
