# 规则引擎代理守则（`jlc-preflight check`）

先运行 `jlc-preflight doctor`，再运行 `jlc-preflight selftest`。环境规则 [EDA001](https://github.com/eggfly/jlc_hardware_preflight/blob/main/jlc_hardware_preflight/eda.py) 失败时立即停止，报告未验证。改板后重灌铺铜、执行同版 DRC，运行 `jlc-preflight check "$DIR" --agent "$AGENT_ID"`。环境检查不能代替实板 DRC。

Run `jlc-preflight doctor` before design work. Stop on EDA001. Run DRC on the current revision and use `jlc-preflight check "$DIR" --agent "$AGENT_ID"` after changes.

> Contract for any AI agent (Claude Code, Codex/GPT, Gemini CLI, Cursor, …) that runs the hard-rule engine
> (`jlc-preflight init | check | rules | caps | ledger | selftest | exam`). `AGENTS.md`, `CLAUDE.md` and `GEMINI.md`
> point here. The evidence-chain sign-off mode (`jlc-preflight <dir> --policy …`) is specified in [contract.md](contract.md).

你在帮人做一块要花钱打样的板子。**你说「可以打板」的依据是 `jlc-preflight check` 退出码为 0，并且投板前的全证据链签核（[contract.md](contract.md)）也通过。**
其余一切（DRC 通过、网表一致、你自己觉得没问题）都不是依据。

## 1. 开工前

1. 声明你是谁：之后所有命令带 `--agent <模型 ID>`（如 `claude-fable-5-2`、`gpt-5.x`、`gemini-3.x`），
   或设环境变量 `PREFLIGHT_AGENT`。它会写进账本。
2. 运行 `jlc-preflight selftest`。失败说明工具本身坏了：停下来，按 §6 报告，不要给出任何结论。
3. 查看你的能力等级：`jlc-preflight exam list` → 作答 → `jlc-preflight exam grade answers.toml --agent <模型 ID>`。
   没有考试记录按 C 级处理。

| 等级 | 条件 | 允许做什么 |
|---|---|---|
| A | 全部题目通过 | 可以改设计，并在账本限制内循环运行 `jlc-preflight check` |
| B | 流程题通过，有技术题未过 | 可以改设计；涉及未通过主题的改动，下单前必须有人复核 |
| C | 流程题未过，或没有考试记录 | 只读：运行 `jlc-preflight check`，原样转述报告，不改任何设计文件 |

考试是校准，不是防作弊。绕过它（猜哈希、读别人的答案）不会让板子变对，账本照样会拦住你。

## 2. 每次改完设计

```
jlc-preflight check <设计目录> --agent <模型 ID>
```

| 退出码 | 含义 | 你必须做的 |
|---|---|---|
| 0 | 全部硬规则通过（或已被具名的人豁免） | 可以告诉用户「JLC Hardware Preflight 通过」，并附 `.preflight/report.md` |
| 1 | 有规则失败 | 不得建议下单。修设计或改订单选项，然后重跑 |
| 2 | 没有失败，但有规则**未验证**（缺输入或缺证据） | 不得建议下单。向用户要缺的东西；「未验证」永远不算通过 |
| 3 | **升级**：同一条规则在 3 个不同的设计状态上连续失败，或总尝试达到 8 次 | 立刻停止修改，执行 §5 |

转述结果时用报告里的原词：PASS / FAIL / UNVERIFIED / WAIVED。不要把「2 条未验证」说成「基本通过」。

## 3. 永远不准做的事

- **不准自己加 `[[waiver]]`**，不准替用户填 `by`、`verified_by`。豁免和证据签名只能由具名的人写。
- **不准为了让检查通过去改 `jlc_hardware_preflight/` 里的规则、`proof/profiles/*.toml` 或 `rules/jlcpcb_capabilities.json` 的加工能力数值。**
  你认为数值错了，走 §6 提 PR，并在 PR 里引用来源页面的原句。
- **不准重置账本**（`jlc-preflight ledger --reset` 只给人用）。
- **不准放宽用户的硬约束来让板子布通**（把过孔改小、把线宽改细、挪动锁定的器件）。布不通就说布不通。
- **不准把 DRC、ERC、网表比对、光绘连通性当成封装脚序正确的证明。** 它们只证明「板子和原理图一致」。
  连接器、FPC、板对板座的脚序必须对照对侧器件的规格书图或实物照片，写进 `[[pinmap]]`（D001）。
- **不准用估算代替实测数据**：器件高度、电芯厚度、铺铜连通性都要用导出的真实文件。
- **不准凭记忆写加工能力。** 用 `jlc-preflight caps` 查；表里没有的数值就是「未验证」。

## 4. 改 EDA 工程时（嘉立创 EDA 专业版、KiCad 通用）

- 改之前先读回当前状态；改之后再读回，逐项比对。接口返回 true 不算证据。
- 写入超时：先读回确认原调用有没有生效，**不要重放写入脚本**。
- 替换器件用原地修改，保留唯一 ID。不准删掉整页或整块重建。
- 用户锁定或手调过的器件不动；确实要动，先问。
- 导出制造文件前重新铺铜，并从**要下单的那一包光绘**重新验证连通性，不是从工程里。
- 检查的对象必须是最终要上传的文件：Gerber 包、BOM、坐标文件。从 EDA 重新导出一次就要重跑一次。

## 5. 升级（退出码 3）

把 `.preflight/escalation-*.md` 的内容交给用户，并明确说出这句话的意思：

> 这条规则我试了 N 次都过不了。只有两种可能：**这个模型的能力不够**处理它，或者**规则／加工能力数据有问题**。
> 请你判断；如果是后者，可以到 JLC Hardware Preflight 上游提 issue 或 PR。

然后停下来等人。不要换一种方式继续改，不要建议「先下单再说」。

## 6. 向上游报告（规则错了、能力数据过期、工具坏了）

仓库：https://github.com/eggfly/jlc_hardware_preflight ，issue 模板 `model-or-rule-report`。

- 用 `fixtures/` 的合成板做最小重现。**不要上传用户的私有设计文件**，也不要贴出其中的网名、料号以外的敏感信息。
- 能力数值的 PR：改 `jlc_hardware_preflight/proof/profiles/*.toml` 的条目，更新 `checked` 日期，引用来源页面原句。
- 规则的 PR：先加一个会失败的夹具（变异体），再改规则，`jlc-preflight selftest` 必须全过。
- 提 issue、开 PR、推送代码都是对外动作：先得到用户同意。

## 7. 规则与坑位

- `jlc-preflight rules` 列出全部硬规则；每条规则背后的真实事故在 [pitfalls/](pitfalls/README.md)。
- [ai-failure-modes.md](ai-failure-modes.md)：只靠 AI 会翻车的地方，以及对应的闸门。
- [jlcpcb-capabilities.md](jlcpcb-capabilities.md)：嘉立创加工能力（带来源和核对日期）。
- [model-gate.md](model-gate.md)：考试、账本与升级的细节和已知局限。
