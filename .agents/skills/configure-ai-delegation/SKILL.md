---
name: configure-ai-delegation
description: 安装、初始化和配置跨仓库 AI 协作委托台，登记人员与业务仓库，生成或合并 MCP stdio 配置并验证。用户提到 AI 委托、同学接单、协调仓、ai-delegate、ai-delegate-mcp、mcp-config，或要求把委托台接入 Qoder、Claude、Codex 等 CLI/AI 应用时使用。
---

# 配置 AI 协作委托台

## 守住边界

- 不索取或写入账号、密钥、令牌、私人聊天记录；人员 ID 不绑定模型品牌。
- 不假设各客户端存在统一注册命令或相同配置键。优先查阅目标客户端自己的可靠文档；无法确认时只生成片段，不猜路径。
- 修改现有客户端配置、全局安装、clone 外部仓库或执行 `sync` 前，逐项取得用户明确同意。`sync` 可能提交并推送。
- 合并前按用户规则备份现有文件，保留其他 MCP 服务器和无关设置；不修改登录、PATH、权限或其他助手记录。

## 配置流程

1. 用 `ai-delegate --version` 或 `python -m delegation_board --version` 检查安装。以下流程按 0.2.0 编写。若当前环境是旧版，先说明版本差异。未安装时优先使用用户认可的虚拟环境。核心 CLI 无需 MCP extra。
2. 用 `config show --json` 读取本机状态。新协调仓使用 `init`；加入现有协调仓时，经确认后按用户提供的地址 clone，再执行 `config set --board-path`。不要覆盖非空目录。
3. 用 `person list --json` 核对稳定人员 ID。没有身份时才 `person register`，随后把返回的 `per_...` 写入本机配置；不要用显示名称代替 ID。
4. 用 `repo list --json` 核对业务仓库。缺少时登记仓库，再把返回的 `repo_...=本机路径` 写入本机配置；共享仓不保存各人的本地路径。
5. 运行 `validate --json`，确认人员、仓库、委托和引用有效。需要 `HEAD` 等 Git 引用时，先配置对应业务仓库本机路径。
6. 仅使用 CLI 时到此结束。需要 MCP 时安装可选依赖，运行 `mcp-config` 获取通用 stdio JSON 片段。MCP 默认禁用 Git 同步，用户明确需要时才用 `mcp-config --allow-sync`。该开关不会授予后续调用的用户许可。
7. 经用户确认后，按目标客户端自己的格式合并片段。保留现有条目；Qoder 副本的存在不代表宿主已加载。
8. 验证 JSON 可解析、CLI 可查询，并用目标客户端或官方 MCP 客户端完成初始化、`tools/list` 和一次只读查询。未实际验证的宿主明确标为“未验证”，并说明其重启或重新加载方式。

## 使用时的关键区别

- `claim` 只在当前克隆登记接单。多人共用同一上游分支时，先经授权执行 `sync --pull-only`，查看最新委托。接单后立即经授权执行 `sync`，确认上游同步成功且 `show` 显示本人为接单人再开工。无上游的本地提交不能确认团队接单。
- 提交不等于验收；`approve` 必须指向当前 `dlv_...` 交付版本。
- `inbox` 只显示需要当前人员处理的提醒，`mark-read` 才改变本机已读状态。
- 发现分叉、冲突、上游历史回退或推送拒绝时停止，保留现场。用另一份干净克隆核对接单人，不强推、不自动合并或重试接单。人员 ID 可由本机指定，只适合可信团队。

按需阅读 [references/configuration.md](references/configuration.md) 获取命令、环境变量、JSON 输入和客户端合并细节。
