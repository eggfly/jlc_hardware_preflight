# JLC Hardware Preflight

[English](README.en.md) · [数据契约](docs/contract.md) · [规则清单与用法](docs/proof.md) · [中国站工艺核查](docs/fab-audit.md)

JLC Hardware Preflight 在本机检查准备交给嘉立创的 PCB 和制造文件。它会指出哪项规则未满足、哪些证据缺失，方便工程师在打样前定位问题。工具不会上传设计、改板或下单。

**按本项目的 SOP，满足所有适用的硬约束是投产的必要条件，但仅凭预检通过，不能批准投产。** 报告只对本次检查的文件、订单条件和规则版本有效。

![从环境检查、设计与导出，到同版文件的逐条检查和完整签核，再到工程审核](docs/assets/preflight-zh.svg)

## AI 越来越强，为什么还要维护这个项目？

模型可以学会连接器的编号规律。要知道这一次导出的 1 脚到底落在哪里，还得量这块板。我们曾用同一套独立配对坐标核对两版 24 针屏幕座。原理图和 PCB 网表一致，旧版仍有 **24 个触点错位**。修正版的错位数降到 **0**，但贴片清单和 DRC 仍有问题。只看其中一项，就会得出错误的送审结论。[查看案例](docs/lessons.md)

**每次复盘都给下一版留一道能重跑的测试。** 发现漏检或误报后，提交一对脱敏样例，一份应通过，一份应拦截。换模型或解析器后再跑一遍，就知道旧错误有没有重现。板厂调整工艺时，保留旧条件，给新条件补测试。[如何贡献反例](CONTRIBUTING.md)

### 哪些是红线，哪些会更新？

本轮评审开始前先固定规则版本、订单条件和项目基线。如果怀疑规则有误，先暂停判定、提交证据，不能在评审中临时放宽要求。

| 类别 | 本次评审怎么处理 | 什么时候更新 |
|---|---|---|
| 证据与权限红线 | 缺必需证据就停。Agent 不得代签、改阈值消警、重置账本或绕过锁定件 | 更换模型不改变这些要求 |
| 制造能力与项目硬约束 | 按站点、工艺、订单及受保护的项目基线判定。先用 `jlc-preflight caps` 查适用条件，表中没有的能力记为未验证 | 板厂变更、器件换版或项目要求调整时，记录来源、日期、单位和适用范围，经复核和回归后发布新版本，再重跑 |
| 工程建议与风险提示 | 例如反馈电阻离芯片过远，需要结合具体电路复核。报告中的阻断必须处理，不能把所有经验值都当成板厂极限 | 用数据手册、实测和误报案例修正判据，保留正反例 |

例如，裸板订单的贴片规则可以是 `n/a`。有贴片要求却缺少坐标文件，则应补齐证据。`check` 中的 `WAIVED` 只记录具名人员对具体问题的豁免，不能改变板厂的加工能力，也不能替代完整签核。

## 能检查到哪一步？

| 范围 | 工具核对的内容 | 仍需独立确认 |
|---|---|---|
| 设计与电路 | 封装焊盘、异网净距、过孔、铺铜状态、部分电源与布局风险 | 冷启动、反灌、信号完整性、热设计及实际工作状态 |
| 制造 | Gerber 与钻孔的板框、线宽线距、孔环、板边距离、阻焊、丝印及钢网 | 当前订单可选工艺、特殊叠层和板厂生产稿 |
| 贴片与接口 | BOM、贴片坐标、料号、不贴件、吸取中心、双网表与逐针配对坐标 | 物料替代、实物公母与观察面、排线弯折方向 |
| 装配与版本 | 锁定件、保护网络、文件摘要、外部 CAM 通断和带件 STEP 碰撞报告 | 独立生成报告，验证整机运动净距、首件功能、可靠性和量产良率 |

用 `jlc-preflight rules` 查看 `check` 的 31 条规则。CAD 快检和完整签核还有各自的检查项。具体格式与覆盖缺口见[数据契约](docs/contract.md)。

## 安装和环境检查

在独立的工具仓库中安装，使用 Python 3.11 或更高版本。不要在待审设计目录里安装或运行来历不明的脚本。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
jlc-preflight selftest
jlc-preflight doctor
```

`selftest` 测试工具本身。`doctor` 执行 [EDA001](jlc_hardware_preflight/eda.py)。后续设计与制造检查每次都会重新执行这条规则。环境不合格时退出码为 **2**，请先恢复 DRC 接口。

| 环境 | 验证命令 | 检测内容 |
|---|---|---|
| KiCad | `jlc-preflight doctor --eda kicad` | 使用 kicad-cli 对临时缺板框样例运行 DRC，核对报告中的预期错误 |
| 嘉立创 EDA 专业版 / EasyEDA Pro | `jlc-preflight doctor --eda easyeda` | 打开桌面编辑器，检查本地连接、版本、结果通道及会话中的 `pcb_Drc.check` 函数 |
| 其他 EDA | `jlc-preflight doctor --eda adapter` | 管理员安装[独立适配器](docs/contract.md#eda001)，用一对已知好坏样例验证 DRC |

环境检查不会对当前打开的板子执行 DRC。改板后，请重灌铺铜，在 EDA 中执行 DRC，再导出同版报告。没有证据的项目只能记为未验证。

## 标准操作流程（SOP）

### 1. 确认工程、版本和订单

完成上面的环境检查。确认板号、装配变体、层数、板厚、铜厚和表面处理。把 `DIR` 指向本次导出目录，`AGENT_ID` 填实际执行者标识。首次配置时，在已有的导出目录执行 `jlc-preflight init "$DIR"`，按订单填写生成的 `preflight.toml`，核对自动识别的文件名。Agent 改板前还需确认[操作权限](docs/model-gate.md)。

### 2. 在 EDA 中检查当前设计

改板后重新灌铜，运行 DRC 和 ERC，导出同版报告。按实际工程选择一条命令。下面分别以双层 KiCad 和四层或六层嘉立创专业版为例。KiCad 的 `drc.json` 放在 PCB 同目录。多板工程明确指定 `BOARD_ID`。

```sh
jlc-preflight board.kicad_pcb --tier jlc_2l_standard
jlc-preflight project.epro2 --board-id "$BOARD_ID" --tier jlc_4l_6l_standard
```

### 3. 导出并冻结同一版文件

导出 Gerber、钻孔、双网表和带件 STEP。需要贴片时一并导出 BOM 和贴片坐标。收集独立 CAM 通断与碰撞报告。工程师按[复核清单](examples/review.json)记录证据。由独立复核人确认[项目策略](examples/board_6l_pofv.toml)和版本清单，在候选目录外保管策略及两个 SHA-256 摘要。

只想先看制造问题时，可用[订单模板](examples/fab.toml)运行 `jlc-preflight "$DIR" --policy "$FAB_POLICY" --fab-only`。这一步只做筛查，即使没有阻断也会返回 `2`。

### 4. 对最终文件执行两项检查

每次改板后重跑 `check`。送审前，使用同一份最终导出包执行以下两条命令。将 `POLICY` 指向已审核的策略文件，两个摘要从独立保管处取得。每轮用新文件保存报告。下例中第一项失败时会停下，避免第二条命令覆盖前一条的退出码。

```sh
jlc-preflight check "$DIR" --agent "$AGENT_ID" &&
jlc-preflight "$DIR" --policy "$POLICY" --policy-sha256 "$POLICY_SHA" \
  --manifest-sha256 "$MANIFEST_SHA" --format json > run-1.json
```

检查退出码，查看本轮生成的 `$DIR/.preflight/report.md` 和 `run-1.json`。当前完整签核支持嘉立创 EDA 专业版导出包。KiCad 快检、`--only` 局部检查和 `doctor` 均不能替代完整签核。

### 5. 决定下一步

| 退出码 | 处理方式 |
|---|---|
| `0` | 核对警告、`WAIVED` 和 `n/a`。确认没有漏配必需规则，两项检查均返回 0 且人工复核齐全，才提交工程审核 |
| `1` | 定位失败项。获授权改板后回到第 2 步，重新导出、复核并重跑 |
| `2` | 恢复环境或补齐缺失证据。仅运行光绘筛查时，继续完成正式检查 |
| `3` | 停止自动修改，保留报告和账本，交独立人员复核 |

第二轮完整签核加 `--previous run-1.json`，输出到 `run-2.json`。连续两轮仍有阻断就停止自动修改。重新导出、变更订单或更新规则后，旧报告不能沿用。

## 开发与协作

- [Agent 操作说明](.agents/skills/jlc-hardware-preflight/SKILL.md) · [Codex](AGENTS.md) · [Claude Code](CLAUDE.md) · [Gemini](GEMINI.md)
- [制造与工程余量](docs/fab.md) · [事故复盘](docs/lessons.md) · [常见问题目录](docs/pitfalls/README.md)
- [贡献指南](CONTRIBUTING.md) · [MIT 许可证](LICENSE)
