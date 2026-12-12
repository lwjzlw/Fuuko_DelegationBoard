# 同一个委托台，多个助手

这套文件在安装委托台的电脑上生成，含本机解释器及配置文件路径。给同学分享 wheel，各自在自己的环境安装并导出。别把本机目录、账号或配置发到协调仓。生成不会覆盖客户端，也不会主动同步。

## 第一次使用

1. 在装有委托台的 Python 环境运行 `ai-delegate --version`。原生 MCP 适配需要安装 `delegation-board[mcp]`，MW 本机工具包和独立 CLI 不需要 MCP 依赖。
2. 团队共用一个 Git 协调仓和同一个上游分支。已有克隆用 `ai-delegate config set --board-path "协调仓路径"`。若只想离线试用，用 `ai-delegate init "新建目录" --name "试用"`。还没选仓时可先接入，`delegation_status` 会提示未配置。
3. `ai-delegate person list --json` 查找本人，缺少时用 `ai-delegate person register "姓名" --json`。用 `ai-delegate config set --person-id per_实际ID` 绑定自己的身份。各端共用同一个本机配置。若导出时指定了 `--config`，初始化及配置时使用相同路径。
4. 每个助手先调用 `delegation_status` 核对协调仓 ID、人员 ID 和同步开关，再用 `delegation_validate` 校验。通过 `delegation_templates` 获取发布和交付格式。操作时优先使用已加载的同名工具，避免通过多个入口重复写入。

## 按宿主选择入口

| 宿主 | 接入方式 | 验证 |
|---|---|---|
| Codex CLI、桌面和 IDE | 将 `codex/config.toml` 中的服务段合并到自己的 Codex 配置。保留其他段，已有同名条目先核对。 | `codex mcp get ai-delegation --json`，新会话调用 `delegation_status`。 |
| Antigravity CLI（agy） | `agy/` 为含技能和 MCP 的本地插件目录。可在导出目录运行 `agy plugin install ./agy`，也可只把 `agy/mcp_config.json` 中的服务项合并到项目 `.agents/mcp_config.json` 或用户 `~/.gemini/config/mcp_config.json`。同一服务只登记一次。 | `agy plugin validate --strict --json agy` 校验插件，直接登记时用 `agy mcp list`。在会话用 `/mcp` 确认连接。 |
| DeepSeek Harness（DSH） | 在已有 DSH 命令上追加 `--patch "dsh/cordis.patch.yml"`，不要覆盖原有补丁。配置为 YAML 可读的 JSON 数组。 | 通过 `--dump-config` 在本机核对合成，避免把完整配置发给别人。会话中按 `delegation_status` 搜索，工具名带 MCP 前缀。 |
| 模型工作台（MW） | 当前工作台已通过本地扩展注册与其并列的 DelegationBoard 源码。在完整模式的原生工具箱搜索“委托台”。无需把 MCP 配置写入 MW。 | `mw tool search 委托台 --json` 和 `mw tool call delegation_status --json`。其他电脑的 MW 如未安装该扩展，可先用独立 CLI。 |
| 其他助手 | 接受 `mcpServers` 的客户端可使用 `generic/mcp.json` 中的服务项。支持 Agent Skills 的客户端可将 `skills/ai-delegation` 放入其技能目录。也可直接运行 `ai-delegate --help`。 | 确认工具列表和一次只读查询。技能提供操作指引，不会注册服务。 |

修改已有配置前保存原件，合并后重新加载宿主。未设置协调仓时不要把工具发现成功当作团队接入成功。

## 交接

发布、接单、交付、退回、验收先落在当前克隆。经授权后用 `sync --pull-only` 拉取、`sync` 交接。接单后确认上游同步成功且本人是接单人再开工。竞争失败时保留现场，不强推或重复接单。团队采用互信模式，人员 ID 是工作身份。

默认关闭 MCP 和 MW 工具中的 Git 同步。需要时经用户确认，用 `export-clients 新目录 --allow-sync` 生成开启同步的 MCP 配置。MW 单独看启动环境中的 `AI_DELEGATE_MW_ALLOW_SYNC=1`。每次实际同步仍需用户授权。授权后也可直接在本地使用 CLI。

参考 [Codex MCP](https://developers.openai.com/codex/mcp/)、[Antigravity MCP](https://antigravity.google/docs/mcp/)、[Antigravity 插件](https://antigravity.google/docs/build-plugins/) 和 [DeepSeek Harness](https://github.com/deepseek-ai/deepseek-harness)。
