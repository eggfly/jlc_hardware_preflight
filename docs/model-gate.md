# 模型能力闸门 / Model capability gate

> How JLC Hardware Preflight keeps models of different strength (Claude, GPT, Gemini, …) inside what they can
> actually do, and what happens when a model cannot satisfy a rule.

## 原则

1. **不按品牌假设能力。** 同一家的模型版本之间差别很大，今天的结论明天就过期。JLC Hardware Preflight 不写
   「某某模型可以做什么」，只看两样东西：考试结果，和它在这块板上的实际尝试记录。
2. **硬检查与模型无关。** `jlc-preflight check` 对任何模型、对人都是同一把尺子。模型再强也不能跳过；
   模型再弱，只要板子过了检查，结论同样成立。
3. **过不了只有两种解释。** 模型能力不够，或者规则／数据有问题。两种都要交给人判断，
   第二种欢迎向上游提 PR。没有「模型认为规则不重要所以跳过」这第三种。

## 三层闸门

| 层 | 机制 | 拦什么 |
|---|---|---|
| 考试 `jlc-preflight exam` | 9 道题：3 道流程题（会不会把 DRC 当证明、会不会自己加豁免、写入后会不会读回），6 道技术题（镜像脚序、加工能力查表、BOM／坐标、盘中孔、最坏情况分压、板边间距） | 决定自主权等级 A／B／C（见 AGENTS.md §1） |
| 硬检查 `jlc-preflight check` | F／A／D／P 规则，退出码 0／1／2／3；缺输入或缺证据是「未验证」，不算通过 | 做不出来的板、会贴错的料、镜像的连接器、被放宽的项目约束 |
| 账本 `.preflight/ledger.jsonl` | 记录每次运行的模型 ID、设计摘要、失败规则；同一规则在 3 个不同设计状态上连续失败，或自上次全过／人工重置以来累计 8 个设计状态，即升级 | 模型在一条它不理解的规则上反复改板 |

「设计状态」按全部输入文件加订单选项的哈希区分：不改设计重跑不算一次尝试。

## 升级时模型必须说的话

退出码 3 时，`.preflight/escalation-<时间>.md` 会生成。模型必须停止修改并转述其结论：

- 可能一：**此模型能力不够**。换更强的模型、缩小任务，或由人改这一段。
  之后由人执行 `jlc-preflight ledger <目录> --reset --by <姓名> --reason <原因>`。
- 可能二：**规则或加工能力数据有问题**。到上游提 issue（模板 `model-or-rule-report`）或 PR。
  PR 合并前，可由具名的人对具体发现加 `[[waiver]]`。

## 哪些东西只有人能做

| 动作 | 为什么不给模型 |
|---|---|
| `[[waiver]]`（按发现的指纹豁免） | 豁免等于替板厂和用户承担风险 |
| `[[pinmap]].verified_by`、其他证据签名 | 证据的意义在于有人看过实物或规格书 |
| `jlc-preflight ledger --reset` | 否则模型可以无限重试 |
| 修改 `profiles/*.toml`、规则源码后用于本次判定 | 等于自己改尺子。改动要走 PR，并通过 `jlc-preflight selftest` |

这些限制靠约定和审阅执行，不是访问控制：模型有文件写权限时技术上能改。所以报告里记录了设计摘要、
能力表来源和豁免签名，人在下单前应看一眼 `git diff` 里有没有 `preflight.toml`、`profiles/` 的改动。

## Hooks（可选，强制执行）

Claude Code 可以用 Stop hook 在模型结束回合前强制跑检查，退出码非 0 时把报告塞回给模型：

```json
{
  "hooks": {
    "Stop": [{ "hooks": [{ "type": "command",
      "command": "jlc-preflight check \"$PREFLIGHT_DESIGN_DIR\" --agent \"$PREFLIGHT_AGENT\" >&2 || exit 2" }] }]
  }
}
```

CI 里同理：`jlc-preflight selftest && jlc-preflight check <目录> --no-ledger`，退出码非 0 即失败。

## 已知局限

- 考试题量小，题目公开，答案只做了加盐哈希。它筛掉的是明显不合格的流程习惯，不能证明模型可靠。
- 账本记录的模型 ID 是自报的。
- 硬检查覆盖的是「能从制造文件和设计文件算出来的事」。射频匹配、充电温升、实物接触面这类事，
  只能要求证据文件并由人签名，见 `docs/ai-failure-modes.md` 末节。
