# Agent Director

在一个对话里，安排几位 AI 助手分头工作。换了窗口，也能接着上次的进度做。

> 让 Codex 修一下搜索。等它改完，请 Claude 检查空结果和中文输入。先把改动和测试结果给我看，等我确认再合并。

你可以直接这样说。当前助手会拆分任务、找到本机可用的工具，保留每一份改动和进度。下次打开项目，说「接着上次的搜索任务」，就能从上次停下的地方继续。

[快速开始](#快速开始) · [常用说法](#常用说法) · [命令行示例](#命令行示例) · [完整说明](references/usage.md)

## 快速开始

需要 macOS、Python 3.9 或更高版本、Git，以及至少一个已经登录的 AI 命令行工具。比如在 Codex 里请 Claude 复查，电脑上就需要能运行 Claude Code。每位助手使用各自账号的额度。

**第一步　把这个 Skill 放到本机**

支持从 GitHub 导入 Skill 的工具可以直接使用本仓库地址。也可以在终端里下载到自己的项目目录。

```sh
git clone https://github.com/hi-bai/agent-director.git
cd agent-director
python3 -B scripts/director.py show --me codex
```

最后一行只检查能找到哪些命令，不会向模型发起任务。把 `codex` 换成你当前使用的 `claude` 或 `antigravity` 也可以。

**第二步　让当前助手读一遍使用规则**

如果没有用工具的 Skill 导入功能，把这个目录里的 [SKILL.md](SKILL.md) 拖进对话，告诉助手你要处理哪个项目。无需额外的 Python 包，也无需启动后台服务。

**第三步　从一次只读复查开始**

> 使用 Agent Director，让 Claude 看一下这个项目的搜索功能。找一个最容易漏掉的边界情况，给出复现步骤。先不要改文件。

把 Claude 换成你已经配置好的助手。等结果回来，照着复现一次，就知道下一步该改哪里。

## 常用说法

| 你想做什么 | 可以这样说 |
| --- | --- |
| 比较方案 | 让 Gemini 和 Claude 分别设计一版，两边先不要互相看答案。 |
| 找问题 | 让 Codex 复查刚才的改动，按影响列出能复现的问题。 |
| 找回进度 | 上次做搜索做到哪了？先查记录，不要启动新任务。 |
| 换人接手 | 把搜索任务交给 Gemini，保留已经改好的文件。 |
| 验收 | 把差异给我看，在隔离目录复测，等我确认再合回。 |

## 命令行示例

在刚下载的目录里记下脚本位置，然后切换到你要处理的项目根目录。

```sh
D="$PWD/scripts/director.py"
cd /path/to/your-project
```

以一个已提交、工作区干净的 Git 项目为例。先在独立工作树中修复问题，再检查改动。

```sh
python3 -B "$D" run work "修复搜索无结果时的报错并补测试" --to codex --task 搜索
python3 -B "$D" status 搜索
python3 -B "$D" diff 搜索
```

想补充要求，可以让原来的助手继续，也可以换人接手。

```sh
python3 -B "$D" resume 搜索 "再检查只输入空格的情况"
python3 -B "$D" handoff 搜索 "核对这次修复，保留已有测试" --to claude
```

在 `status` 给出的工作目录里确认测试通过后，再执行下面两行。合回只修改本地文件，提交和推送由你决定。

```sh
python3 -B "$D" apply 搜索
python3 -B "$D" close 搜索
```

## 使用前留意

- 默认写任务使用独立 Git 工作树。普通文件夹建议先做副本。用 `--in-place` 会直接修改当前目录。
- 工作树用于隔离改动，助手仍可能访问本机其他文件。调用前请确认允许分享的材料范围，尤其是密钥、私稿和客户数据。
- 具名任务的目标、摘要和会话关联默认保存在 `~/.local/state/agent-director/`。会话过长、切换成员或清理记录时，参阅[操作说明](references/usage.md)。

## 来源与许可

在[数字生命卡兹克的 Agent Cast](https://github.com/KKKKhazix/khazix-skills/tree/d7d6b2b20e6372e9be012d57897b7113d49b4f96/agent-cast)基础上改编，沿用场景与命令行适配，引入水木玄白 Codex Worker 的任务管理思路，增加跨窗口续接、交接与验收流程。

[MIT 许可](LICENSE) · [水木玄白](https://by-bai.com/)
