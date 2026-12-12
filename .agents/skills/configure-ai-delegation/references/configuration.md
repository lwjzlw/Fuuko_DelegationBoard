# 配置参考

## 安装与入口

在项目根目录执行，优先使用用户认可的虚拟环境：

```bash
python -m pip install .
# 需要官方 MCP stdio 服务时：
python -m pip install ".[mcp]"
```

入口等价关系：

- `ai-delegate ...` 等价于 `python -m delegation_board ...`。
- `ai-delegate-mcp ...` 等价于 `python -m delegation_board.mcp_server ...`。
- 核心 CLI 无第三方运行时依赖；MCP extra 当前要求 `mcp>=2.3,<3`。

## 新建或加入协调仓

```bash
ai-delegate init "路径/协调仓" --name "团队协调仓"
# 仅初始化 Git，不自动提交或推送：
ai-delegate init "路径/协调仓" --name "团队协调仓" --git

# 加入已有仓库时，地址必须由用户提供，clone 前先确认：
git clone <用户提供的协调仓地址> "路径/协调仓"
ai-delegate config set --board-path "路径/协调仓"
```

空远端克隆只含 `.git` 时可以初始化；已有其他内容的目录会被拒绝。协调仓和业务代码仓分离。

## 本机身份与仓库路径

```bash
ai-delegate person register "显示名称" --json
ai-delegate person list --json
ai-delegate config set --person-id per_<实际ID>

ai-delegate repo register "业务仓库" --url "<可选仓库地址>" --json
ai-delegate config set --repository repo_<实际ID>=<该仓库在本机的路径>
ai-delegate config show --json
ai-delegate validate --json
```

重复执行 `--repository` 可配置多个仓库。`--remove-repository repo_...` 只删除本机路径映射，`--clear-person` 只清除本机当前人员。

优先级为命令行 `--board/--person`、环境变量、配置文件。`--config` 指定另一个本机配置文件。

| 环境变量 | 用途 |
|---|---|
| `AI_DELEGATE_CONFIG` | 本机配置文件路径 |
| `AI_DELEGATE_BOARD` | 覆盖协调仓路径 |
| `AI_DELEGATE_PERSON` | 覆盖当前人员 ID |

Windows 默认配置位于 `%APPDATA%/DelegationBoard/config.json`，已读状态在同目录 `seen.json`。其他平台遵循 `XDG_CONFIG_HOME` 或 `~/.config/delegation-board/`。

## 发布与交付 JSON

把 UTF-8 JSON 保存为文件，或用 `-` 从 stdin 输入，避免在命令行转义中文和多行文本：

```bash
ai-delegate publish commission.json --json
ai-delegate publish - --json < commission.json
ai-delegate submit com_<实际ID> delivery.json --json
```

字段以协调仓 `templates/commission.json` 和 `templates/delivery.json` 为准。`spec.goal` 和非空 `spec.acceptance_criteria` 必填；交付至少需要完整 `result_revision` 或一项 `artifacts`。完整哈希为 40 或 64 位；`HEAD` 等引用只在已配置对应业务仓库本机路径时解析。

## 查询与闭环

```bash
ai-delegate list open --json
ai-delegate list invitations --json
ai-delegate list mine --json
ai-delegate list published --json
ai-delegate list review --json
ai-delegate show com_<实际ID> --json
ai-delegate inbox --json
ai-delegate mark-read --all --json

ai-delegate claim com_<实际ID> --json
ai-delegate progress com_<实际ID> "进展说明" --json
ai-delegate return com_<实际ID> dlv_<当前交付ID> --note "返工原因" --json
ai-delegate approve com_<实际ID> dlv_<当前交付ID> --note "验收说明" --json
ai-delegate render --output BOARD.md
```

所有写操作都通过稳定 ID。每次重交追加一个交付版本，旧版本保留但不能验收。

## MCP 配置与合并

```bash
# 适合直接复制：
ai-delegate mcp-config
# 适合程序读取：
ai-delegate mcp-config --json
```

非 JSON 输出是通用 `mcpServers` 片段，包含当前 Python 的绝对路径、`delegation_board.mcp_server` 模块、本机配置路径以及所选 board/person。`--json` 时片段位于 `data.config`。

目标客户端可能使用不同根键、文件位置或管理方式。先查其文档；获准合并前读取完整文件并备份。本机现有文件可按用户规则备份到 `D:\Backups\Config\<项目>-<yyyyMMdd>-before-ai-delegation`，回退时关闭客户端并恢复备份。不要把片段直接覆盖到未知文件，不要删除其他服务器条目。

可用 `delegation_list_people` 和 `delegation_list_repositories` 只读查询人员及仓库 ID。MCP 不提供任意 shell 工具。0.2.0 的 `delegation_sync` 默认返回 `sync_disabled`，其他本机写操作仍可用。用户明确需要时用 `ai-delegate mcp-config --allow-sync` 生成启用同步的片段，按目标宿主流程合并及重新加载。每次同步都需要授权。仅快进拉取时传 `{"pull_only": true}`，不传则可能同时提交和推送。

验证至少包括：

1. `ai-delegate validate --json` 成功。
2. 配置 JSON 能被解析，命令和参数使用绝对或预期路径。
3. 用目标客户端或官方 MCP client 实际完成初始化、`tools/list` 和 `delegation_list` 只读调用。
4. 仅当用户授权时测试写入或同步。未测试真实宿主时，不把“配置片段已生成”报告成“客户端已接入”。

## 同步失败处理

团队克隆使用同一上游分支。接单前用 `sync --pull-only` 拉取并校验，不暂存、提交或推送。若 `pending_local_changes=true`，应核对本地未发布内容。接单后用 `sync` 同步，再核对上游和接单人。无远端时仅本地提交，`upstream=null`。没有新增提交时不会推送。

`sync` 检查协议允许的文件、已忽略的共享记录及整个待交换提交范围，拒绝直接删除记录、覆盖旧交付或改写历史。远端已有分支时必须明确设置上游。收发地址不同、有多个推送地址或启用镜像时停止。

若出现冲突、分叉或 non-fast-forward：不要强推，不要删除本地提交，不要自动 merge/rebase，也不要隐式重试接单。保留现场，让用户人工协调后重新读取远端委托状态。
