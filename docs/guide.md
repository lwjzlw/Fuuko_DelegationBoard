# AI 协作委托台使用手册

**[团队安装包、wheel 和校验值](https://github.com/lwjzlw/Fuuko_DelegationBoard/releases/latest)**　[各端接入指南](../src/delegation_board/resources/CLIENTS.md)

一个可独立使用、由 Git/JSON 支撑的跨仓库 AI 协作委托工具。发布人把边界清晰的任务委托给有余量的同学；接单人使用自己的账号和任意 AI 工具完成，发布人按具体交付版本验收。

**支持 Codex、Antigravity CLI（agy）、DeepSeek Harness（DSH）、模型工作台（MW）和通用 MCP 客户端。** 每位成员可使用不同的助手，沿用 v1 数据格式。接单前用 `sync --pull-only` 获取最新任务，接单后立即 `sync`，确认团队上游已同步且接单人是自己再开工。

它不共享账号、密钥或聊天记录，不要求统一模型、客户端或模型工作台，也不替代业务代码仓。协调仓只保存登记、需求、状态、交付链接和验证记录。

## 核心保证

- 开放或定向发布、拒绝与改派、唯一接单、进展、交付、退回、重交、验收和取消。
- 人员、仓库、委托、交付和事件均使用稳定 ID。基准锁定到完整 Git 哈希。成果可以只提供链接，需要可复核的 Git 版本时填写 `result_revision`。
- 每次交付追加为不可变版本，旧版本保留，只有当前版本可退回或验收。
- `open`、`invitations`、`mine`、`published`、`review`、`attention`、`all` 视图，以及跨仓库搜索和 Markdown 看板。
- 只提醒当前需要本人处理的邀请、验收、返工、改派、取消和时效问题。已读状态仅存本机。
- 同一克隆内的文件锁、原子 JSON 写入和完整引用校验。
- 可选官方 MCP stdio 服务与结构化 CLI 共用同一个 `BoardService`，没有另一套状态规则。

## 环境与安装

需要 Python 3.11 或更高版本。核心 CLI 只使用标准库。Git 用于克隆、初始化、解析本机引用和显式同步。

### 从团队安装包开始

解压 ZIP，在解压目录中使用独立 Python 环境执行下面的命令。只使用命令行时去掉文件名后的 `[mcp]`，可跳过导出步骤。

```sh
python -m pip install "./delegation_board-0.4.0-py3-none-any.whl[mcp]"
ai-delegate --version
ai-delegate export-clients ./my-clients
```

按 [各端接入指南](../src/delegation_board/resources/CLIENTS.md) 选择自己的助手。`my-clients` 包含本机路径，请留在本机。每台电脑自行生成。MW 原生接入还需要工作台侧扩展。

已有团队时，请向负责人获取私有协调仓地址，克隆后绑定路径。**本公开仓只发布工具源码和安装包，请不要在这里登记成员或提交团队任务。**

### 从源码安装

克隆本项目后，在项目根目录选择以下一条命令。

```bash
python -m pip install .
# 需要 MCP 时：
python -m pip install ".[mcp]"
```

安装后可用：

```text
ai-delegate       结构化 CLI
ai-delegate-mcp   stdio MCP 服务
```

也可使用 `python -m delegation_board` 和 `python -m delegation_board.mcp_server`。

## 快速开始

### 1. 准备协调仓

```bash
ai-delegate init "D:/Team/delegation-board" --name "团队协调仓"
```

这会创建普通目录并把路径写入本机配置。需要 Git 时追加 `--git`；该命令只执行 `git init`，不自动提交或推送。加入现有协调仓时，先用用户提供的地址 `git clone`，再设置路径：

```bash
ai-delegate config set --board-path "D:/Team/delegation-board"
```

### 2. 登记人员和业务仓库

加入已有团队时先用 `ai-delegate person list --json` 和 `ai-delegate repo list --json` 核对已有记录，只登记缺少的对象。示例中的 `per_实际ID` 和 `repo_实际ID` 要整体替换为返回的完整 ID。

```bash
ai-delegate person register "发布人" --json
ai-delegate config set --person-id "per_实际ID"

ai-delegate repo register "业务仓库" --url "<可选仓库地址>" --json
ai-delegate config set --repository "repo_实际ID=业务仓库本机路径"
```

新增登记后经授权执行 `ai-delegate sync --json`，确认已推送到团队上游。

人员显示名称不是身份依据。业务仓库本机路径只写本机配置，不进入共享仓。解析 `HEAD` 等基准或成果引用前必须配置此路径。完整 40/64 位提交哈希可直接使用。

### 3. 发布、接单和交付

把 `templates/commission.json` 复制到协调仓外，填写目标、范围、交付物和验收标准。以下是多人使用同一上游时的顺序，示例中的 ID 用命令返回的真实值替换。每次同步须事先获准。纯离线试用可跳过同步。

```bash
# 发布人
ai-delegate publish commission.json --json
ai-delegate sync --json

# 接单人，在自己的克隆执行
ai-delegate sync --pull-only --json
ai-delegate list invitations --json
ai-delegate show "com_实际ID" --json
ai-delegate claim "com_实际ID" --json
ai-delegate sync --json
ai-delegate show "com_实际ID" --json
# 确认同步成功且 assignee_id 是自己后再工作
ai-delegate progress "com_实际ID" "已复现，正在修复" --json
```

在仓外填写 `templates/delivery.json` 的副本。检查项默认 `not_run`，按实际结果填写，删除不适用的占位项。接单人完成后提交并同步。

```bash
ai-delegate submit "com_实际ID" delivery.json --json
ai-delegate sync --json
```

发布人按交付 ID 逐版验收。退回和通过二选一，退回后需等接单人重新交付，使用新的 ID 验收。

```bash
ai-delegate sync --pull-only --json
ai-delegate list review --json
ai-delegate show "com_实际ID" --json
ai-delegate return "com_实际ID" "dlv_当前交付ID" --note "需要补充回归用例" --json
# 或
ai-delegate approve "com_实际ID" "dlv_当前交付ID" --note "验收通过" --json
ai-delegate sync --json
```

复杂发布和交付均可从 UTF-8 文件或 stdin 读取；stdin 使用 `-`：

```bash
ai-delegate publish - --json < commission.json
```

### 4. 接单有效期、交付期限与停滞

从 0.4.0 开始，可在委托的 `spec` 中加入 `timing`。三个字段均可省略，未指定的期限不生效。既有委托不自动补期限。下面只展示 `spec` 的可选部分。

```json
{
  "timing": {
    "claim_by": "2030-03-01T18:00:00+08:00",
    "due_at": "2030-03-05T18:00:00+08:00",
    "idle_days": 2
  }
}
```

| 约定 | 到达时刻后的处理 |
|---|---|
| `claim_by` 接单截止 | 暂停新接单和补发邀请，从可接列表隐藏，提醒发布人。可从发布记录或详情查到原委托。已接任务继续。 |
| `due_at` 交付期限 | 若只设交付期限，未接单时提醒发布人，仍可接单。进行中或待返工时提醒双方，仍可提交。等待验收时不再催交。 |
| `idle_days` 停滞天数 | 满指定的连续 24 小时数后提醒。待接单或待验收时提醒发布人，进行中或待返工时提醒双方。 |

待接单从发布、最近补发邀请或接单续期起算。开工后从接单、退回或接单人最近一次进展起算。催问和交付续期不重置工作进度。验收从最近提交起算。已完成和已取消的委托不再产生时效提醒。

时间须带 `Z` 或 `±HH:MM` 时区，精确到分钟或秒，统一存为 UTC。接单截止不能晚于交付期限。发布人可用下列命令设置或延长期限，替换日期和 ID，省略不改的参数。接单后只能延长交付期限。

```bash
ai-delegate extend "com_实际ID" --claim-by 2030-03-03T18:00+08:00 --due-at 2030-03-08T18:00+08:00 --json
ai-delegate show "com_实际ID" --json
ai-delegate list attention --json
```

续期在历史中追加记录，仍需经授权同步。以 `show` 或 `delegation_get` 返回的 `data.timing` 为准，原始 `spec` 保持不变。MCP 和 MW 的续期工具为 `delegation_extend`。

提醒在查询时按本机时钟生成，无后台推送。`inbox` 只列未读，`list attention` 保留已读但仍需本人处理的时效问题。旧版 0.3 客户端能读取这些委托，但不会阻止过期接单。团队启用期限前请核对各接单端版本和系统时间。

### 5. 查看提醒与看板

```bash
ai-delegate inbox --json
ai-delegate mark-read --all --json
ai-delegate render --output BOARD.md
ai-delegate validate --json
```

`BOARD.md` 可随时重建，默认被协调仓忽略。协调仓内只能导出到根目录 `BOARD.md`。也可导出到仓外独立文件。

## 本机配置

默认位置：

- Windows：`%APPDATA%/DelegationBoard/config.json` 和同目录 `seen.json`。
- 其他平台：`$XDG_CONFIG_HOME/delegation-board/`，未设置时为 `~/.config/delegation-board/`。

配置优先级：命令行 `--board` / `--person` > 环境变量 > 配置文件。`--config` 可重定向整个本机配置。

| 环境变量 | 含义 |
|---|---|
| `AI_DELEGATE_CONFIG` | 本机配置文件 |
| `AI_DELEGATE_BOARD` | 协调仓路径覆盖 |
| `AI_DELEGATE_PERSON` | 当前人员 ID 覆盖 |

所有子命令支持 `--json`。成功输出 `{ok, command, data}`，失败输出 `{ok, error:{code,message}}`；业务错误通常退出 1，用法错误退出 2。

## 显式 Git 同步

```bash
ai-delegate sync --json
```

| 命令 | 行为 |
|---|---|
| `validate` | 校验本机共享记录、事件顺序、角色和引用，不联网。 |
| `sync --pull-only` | 获取已设置的上游，校验后仅快进，不暂存、提交或推送。若 `pending_local_changes=true`，本机仍有未同步内容。 |
| `sync` | 获取并校验上游，按需快进、暂存和提交。有新提交才普通推送。没有远端时只提交本机，`upstream=null`。 |

同步要求独立的协调仓克隆。首次推送只在远端尚无分支时自动建立上游。已有团队分支时请核实跟踪关系。拉取和推送地址须相同且唯一。只允许 `.gitignore`、`README.md`、两份约定模板和规定的 `data` 记录。工具按提交检查变更，即使先添加再删除也会检查。已发布的目标、旧事件和旧交付不能改写，撤销任务请使用 `cancel`。快进前和推送前均检查目标版本的跨对象引用。

**两人可能同时在各自本地接单。** 如果同步失败，先停工并保留本机改动或提交。不要强推、重试接单、重置或自动合并。由发布人在另一份干净克隆获取最新分支，核对 `show` 中的接单人，再决定如何保留或转交本地工作。

| 返回码 | 处理方式 |
|---|---|
| `ignored_records` / `unsafe_index` | 检查忽略规则、跳过跟踪标记、链接和文件类型。 |
| `unrelated_changes` / `partial_stage` | 核对工作区、暂存区和未推送提交。不要把私人文件或其他项目历史带入团队仓。 |
| `history_rewritten` / `record_deleted` | 对照已有版本检查记录，保留原有事件与各次交付。 |
| `no_upstream` / `unsafe_remote` | 核对当前分支跟踪的团队分支及远端地址。 |
| `pull_failed` / `push_failed` / `upstream_rewritten` | 核对快进条件、远端是否更新或回退。推送失败时本地可能已有新提交。 |

## MCP 接入

在本机安装带 MCP 依赖的版本后，可一次导出适配文件。目标须是新目录。默认跟随同一个本机配置文件，无需把人员 ID 或协调仓目录写死在各个客户端。也可为单个客户端生成片段。

```bash
ai-delegate export-clients ./my-delegation-clients
ai-delegate mcp-config --client codex
ai-delegate mcp-config --client agy
ai-delegate mcp-config --client dsh
ai-delegate mcp-config --client generic
```

[多端接入指南](../src/delegation_board/resources/CLIENTS.md) 包含每个客户端的配置位置和验证方法。单端 `mcp-config` 会写入当前有效的协调仓和身份参数，追加 `--follow-config` 可改为每次读取。未绑定协调仓时可先接入，用 `delegation_status` 检查初始状态。所有 MCP 工具和 MW 原生工具复用相同的业务处理函数。用 `delegation_templates` 获取委托和交付数据示例。

本机 MW 还可在完整模式下直接搜索“委托台”，或执行 `mw tool call delegation_status --json`。其可选工具包从相邻的本项目源码加载，不依赖安装版 MCP。仅在单独开启 `AI_DELEGATE_MW_ALLOW_SYNC=1` 时允许 MW 工具执行同步。跨机器分享时请发送安装包和指南，接收方在自己的电脑重新生成含本机路径的配置。

### 通用格式

```bash
ai-delegate mcp-config
```

输出通用 stdio `mcpServers` JSON 片段，包含当前 Python 绝对路径、本机配置和所选 board/person。`--json` 时片段位于 `data.config`。

MCP 可用 `delegation_list_people` 和 `delegation_list_repositories` 查询登记 ID。默认情况下 `delegation_sync` 返回 `sync_disabled`，其他本机写操作仍可用。经用户确认需要同步时，用 `ai-delegate mcp-config --allow-sync` 生成带启动开关的配置，核对并重新加载服务。每次同步仍需用户明确授权。仅拉取时传入 `{"pull_only": true}`。

不同 AI 应用的配置键和位置并不统一。工具不会自动修改客户端；合并前应查阅目标客户端文档、取得用户确认并备份现有配置。配置生成成功不等于宿主已加载，应通过目标客户端或官方 MCP 客户端验证初始化、`tools/list` 和一次只读调用。

[操作技能](../src/delegation_board/resources/skill/SKILL.md) 随安装包分发。旧版配置技能保留了 0.2.0 的说明，使用当前版本时以本手册和多端接入指南为准。

```text
.agents/skills/configure-ai-delegation/SKILL.md
```

它包含安装、登记、MCP 合并、验证和授权边界；详细参数在按需加载的 `references/configuration.md`。

## 测试

```bash
python -m unittest discover -s tests -p "test_*.py" -v
```

安装 `.[mcp]` 后会额外运行官方客户端与真实 stdio 子进程，验证工具发现、委托写入和 CLI/MCP 一致性。Git 测试仅使用本机临时仓。MCP、用户技能副本、系统链接权限相关测试会按环境报告跳过。

## 数据与安全边界

- 协调仓不保存业务成果本体，只保存成果所在业务仓库、路径或 URL、提交和检查结果。
- 不在委托、进展、交付或配置中写入账号、密钥、令牌或私人聊天内容。
- 本机配置和已读状态不进入共享仓。
- MCP 不提供任意 shell 命令；所有操作仍受人员、状态和 ID 校验。
- 人员 ID 由本机指定，只适合相互信任的协作者。记录校验不能证明实际操作者身份，也不能约束绕开工具直接写远端的人。团队应限制协调仓写权限并保护主分支。工具不会检查自由文本、提交消息或允许文件里是否含敏感内容。
- 对外 clone、提交、推送和客户端配置修改均需要用户明确授权。
