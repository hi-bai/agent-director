# Agent Director 使用说明

适用于 macOS，使用 Python 3.9 以上标准库和系统 Git。各主控使用同一份 Skill 和同一个本机账户。工具由各自 CLI 登录，`show` 只查命令是否可见，不能证明模型可用。主控在 App 内使用时只需能运行脚本。仅在把任务派给 Antigravity 时才会调用 `agy`。

## 从一件任务开始

下面假设终端当前目录是项目目录，`D` 指向此 Skill 中的 `scripts/director.py`。在别的目录执行时，给任务命令补上 `--cwd "/项目绝对路径"`。以 Git 仓库根目录或普通文件夹的真实路径区分项目。

```sh
python3 -B "$D" show --me antigravity
python3 -B "$D" run ask "这个设计的最大风险是什么" --to claude
python3 -B "$D" run check "核实搜索方案中的数据假设" --task 搜索 --part 方案 --to codex
python3 -B "$D" run work "仅修复搜索空值处理，执行相关测试" --task 搜索 --part 实现 --to codex --allow src --allow tests
python3 -B "$D" status 搜索
python3 -B "$D" resume 搜索 "再补空数组的回归测试" --part 实现
python3 -B "$D" handoff 搜索 "核对当前实现，继续完成测试" --to antigravity --part 实现
python3 -B "$D" diff 搜索 --part 实现
```

只放在 Brain 时，给新主控指明这份 [SKILL.md](../SKILL.md)。平时说“让 Codex 修搜索空值，找 Claude 复查”即可。主控在原项目用 `status --find 搜索` 查任务名、分工、目标、最近摘要、变更文件和执行者。空格分隔的关键词必须全部命中。没有匹配时看 `status`，有歧义时核对目标，不按最新时间猜测。搜索本身不派发。

分工名默认 `main`。要两份独立意见，主控用不同的 `--part` 分别调用，不能互传答案。写任务各用自己的隔离目录。只读任务共享指定目录，审查隔离中的改动请将 `--cwd` 指向该工作树。`review` 自动附加未提交的改动，按文件名排除常见凭据文件，如 `.env*` 和 `*.pem`。它无法识别普通源码中的密钥，也不限制执行者自行读文件。涉及私密资料时仅提供已筛选的副本。

## 会话规则

- 临时只读不加 `--task`，不写任务簿。Codex 和 Claude 会分别收到 `--ephemeral` 和 `--no-session-persistence`。其他执行者可能留存原生对话。
- 只想保留进度可用 `run work "修复搜索空值" --task 搜索 --to codex --ephemeral`。该任务始终要求执行器关闭原生会话保存，`resume` 凭目标、上轮短摘要和变更文件重新开始。仅接入 Codex 和 Claude，转给不支持的成员会停止。涉及长期推理、详细讨论时保留默认原生续接。
- `resume` 用台账中的成员、原生会话号和上次的显式模型设置。用默认模型时保留该工具自己的默认行为。执行器的命令或环境文件路径改变时停止续接。对话失效或不支持续接时，核对原目录后改用 `rotate`。
- `rotate 搜索 "保留已经通过的用例，接着查排序问题" --part 实现` 让同一成员另开会话。`handoff` 为指定成员开新会话。两者只带任务目标、上轮短摘要、改动文件名和本轮要求，保留原工作目录。请先用 `status 搜索` 核对摘要。新一轮失败时保留上次有效的会话关联。原生工具内部产生的修改不会自动撤销。
- `check`、`review` 和 `editorial` 同一分工最多两轮。写任务连续三轮会提示换上下文。执行器明确返回当前用量和窗口容量时，达到 75% 会提示换会话。累计 token 数不表示上下文占比。
- 多行要求可用 `--file 路径` 替代文字，或在文字位置写 `-` 从标准输入读取。加 `--json` 可查看结构化回执，里面可能有会话号，不要原样外发。`--timeout 30` 按分钟设置时限，默认 60 分钟。前台用 Ctrl-C 中断，先检查文件再续接。异常中断时查看 `status`，核对工作目录。第一轮未得到会话号时用 `rotate` 重新接手。

## 验收和保留

1. 写任务默认从干净 Git 仓库的当前提交创建独立工作树。普通目录先准备副本，明确允许直接修改时才用 `--in-place`。该选项直接写指定目录，没有自动回滚。`--allow` 是事后检查和合回限制。只读优先使用工具自带的限制，并核对目录变化。不同工具的隔离能力不一致，勿依赖提示词保护敏感文件。
2. 从 `status 任务名` 取得工作目录。主控查看 `diff`、重新跑验收，再 `apply 任务名`。合回前检查版本、工作树和补丁。只改本地文件，不提交或发布。回执“待验收”只表示助手已返回，仍要核对实际结果。
3. `close 任务名` 立即检查并回收安全的隔离目录，移除本地摘要及会话关联。只留任务名、分工、时间和轮数等简要回执，`status --all` 可查。加 `--forget` 可省去回执。
4. 每次具名任务成功返回后，检查本调度器管理的所有项目。合回满 24 小时的工作树尝试安全结项，结项满 14 天的回执自动移除。未验收、失败或中断的任务不按年龄删除。`status` 会提醒久未处理的任务。没有后台进程，停用期间不会定时运行。
5. `gc` 预览本项目，`gc --all-projects` 预览全部项目，加 `--apply` 执行。遇到其他委托正在用目录、Git 锁定、未合回或额外修改、隐藏标记、被忽略的文件等情况会保留现场。先检查原因再重试。工作树共享 Git 仓库，不是系统沙箱。关闭外部编辑器并保存工作后再结项。
6. 本机数据默认位于 `~/.local/state/agent-director/`，可用 `AGENT_DIRECTOR_HOME` 改到项目之外的专用目录。只记目标节选、最近摘要、会话号、路径和运行指标等，无完整聊天日志。结项和自动回收均不操作各家原生对话库，也不清理 AutoLoop 的会话。

## 更新人选和场景

- `set review --first antigravity` 让新审查优先找 Antigravity。`set review --order claude,codex` 限定候选顺序，`set review --order default` 取消该设置。没有跨场景固定主力。不同主控分别用 `--me codex`、`--me antigravity` 或 `--me claude` 排除自己。明确指定 `--to` 可以单独开同工具的新对话。
- `run ask "问题" --to claude --model 型号` 只影响本轮新任务。`set review --for claude --model 型号 --effort high` 保存到该场景。把型号或深度写为 `default` 取消对应覆盖。`models 成员` 可能会启动目标 CLI。
- 在数据目录的 `scenes/` 放一个新的 Markdown 文件，以内置的 [审查场景](../scenes/review.md) 为模板。同名文件优先读取。`prefer` 可选，空格分隔成员名。`access` 为 `read` 或 `write`。`max_rounds` 包括第一轮。
- 内置识别表在 [agents.json](../agents.json)。`member 内部名称 acp 可执行文件 -- --acp` 可登记可信工具。适配方式支持 codex、claude、agy、zcode、openclaw、acp。ACP 请求额外授权时默认不放行。遇到新协议修改 [适配层](../scripts/cast.py)，不用调整任务簿。更换代理账户或供应商后选用新成员名并显式交接。
- 本地回归用 `python3 -B -m unittest discover -s tests`，在 Skill 根目录执行。模拟程序在临时目录运行，不要求模型账号。

基于 [Agent Cast 源码](https://github.com/KKKKhazix/khazix-skills/tree/d7d6b2b20e6372e9be012d57897b7113d49b4f96/agent-cast) 的场景、成员配置和命令行适配，融合水木玄白 Codex Worker 的任务管理思路。许可见 [LICENSE](../LICENSE)。
