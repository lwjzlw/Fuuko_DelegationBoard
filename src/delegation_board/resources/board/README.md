# AI 协作委托台共享仓

这个仓库只保存人员、业务仓库登记、委托与交付记录，不保存业务成果、账号、AI 密钥或聊天记录。

## 最短流程

1. 每位协作者安装 `delegation-board`，用 `ai-delegate person register` 登记自己，再用 `ai-delegate config set --person-id` 绑定本机身份。
2. 发布者用 `ai-delegate repo register` 登记业务仓库，用 `ai-delegate publish` 发布开放或定向委托。
3. 发布人同步后，接单人用 `ai-delegate sync --pull-only` 获取最新委托，再用 `claim` 本地接单。立即运行 `ai-delegate sync`，确认团队上游已同步且 `assignee_id` 是自己再开工。完成后用 `submit` 交付并同步。
4. 发布者用 `return` 退回或用 `approve` 按交付 ID 验收。`inbox` 只显示当前需要本人处理的变化。
5. 业务成果留在业务仓库或原本获准的位置；交付记录只填写路径、URL、提交和验证结果。

## 协作约定

- 命令中的对象一律使用稳定 ID，不用昵称、仓库名或标题代替。
- 邀请不是接单，提交不是验收；同一委托只有一个当前接单人。
- 团队使用同一上游分支。每次同步都须先获授权。`sync --pull-only` 只快进拉取并校验，`sync` 还会按需提交、普通推送。工具会核对提交历史和旧交付。不会强推或自动解决冲突。
- 共享 Git 不提供实时全局事务。接单前先同步，接单后立即再同步；后推送失败的人必须重读状态。
- 协调仓应是专用干净克隆。存在无关改动、分叉或冲突时，`sync` 会停止并保留现场。
- 不在委托、进展、路径说明或验证结果中写入凭据和私人聊天内容。

使用 `ai-delegate --help`、`ai-delegate list --help` 和模板目录查看具体字段。
