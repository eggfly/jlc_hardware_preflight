# JLC Hardware Preflight

[English](README.en.md) · [数据契约](docs/contract.md) · [规则清单与用法](docs/proof.md) · [中国站工艺核查](docs/fab-audit.md)

下单前，先检查准备交给工厂的那一版文件。这个工具在本机读取 PCB、Gerber、钻孔、BOM 和贴片坐标，核对实物脚序、装配和签核证据。它不会上传设计、修改板子或下单。

例如，两份网表里的 1 脚可能都叫 GND，实物插上后却接到另一端。遇到这类问题，需要用对侧器件图纸逐针核对封装坐标。DRC 和网表比对各自只能回答一部分问题。

## 安装和环境检查

在独立的工具仓库中安装，使用 Python 3.11 或更高版本。不要在待审设计目录里安装或运行来历不明的脚本。

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -e .
jlc-preflight selftest
jlc-preflight doctor
```

`selftest` 测试工具本身。`doctor` 执行 [EDA001](jlc_hardware_preflight/eda.py)。以下设计与制造检查每次都会重新执行这条规则。环境不合格时退出码为 **2**，请先恢复 DRC 接口。

| 环境 | 验证命令 | 检测内容 |
|---|---|---|
| KiCad | `jlc-preflight doctor --eda kicad` | 使用 kicad-cli 对临时缺板框样例运行 DRC，核对报告中的预期错误 |
| 嘉立创 EDA 专业版 / EasyEDA Pro | `jlc-preflight doctor --eda easyeda` | 打开桌面编辑器，检查本地连接、版本、结果通道及会话中的 `pcb_Drc.check` 函数 |
| 其他 EDA | `jlc-preflight doctor --eda adapter` | 管理员安装[独立适配器](docs/contract.md#eda001)，用一对已知好坏样例验证 DRC |

环境检查不会对当前打开的板子执行 DRC。改板后，请重灌铺铜，在 EDA 中执行 DRC，再导出同版报告。没有证据的项目只能记为未验证。

## 选用检查入口

| 工作阶段 | 命令 | 结果怎么读 |
|---|---|---|
| 布局布线 | `jlc-preflight board.kicad_pcb --tier jlc_2l_standard` | 按实际工艺选择档位。KiCad 直检可读同目录的 drc.json |
| 多板工程 | `jlc-preflight project.epro2 --board-id "$BOARD_ID" --tier jlc_4l_6l_standard` | 明确选哪块 PCB。焊盘几何缺失时不能认定净距合格 |
| 制造文件 | `jlc-preflight "$DIR" --policy "$FAB_POLICY" --fab-only` | 按[订单模板](examples/fab.toml)核对光绘和钻孔，单独运行不会放行 |
| 逐条硬规则 | `jlc-preflight check "$DIR" --agent "$AGENT_ID"` | 首次用 `jlc-preflight init "$DIR"` 创建配置，按真实订单填写。查看 .preflight/report.md |
| 完整签核 | [完整命令与输入](docs/contract.md) | 按[项目策略](examples/board_6l_pofv.toml)联合检查 CAD、光绘、装配和独立证据。当前完整签核支持专业版导出包 |

准备送审时，逐条硬规则和完整签核都要运行。只有两者都返回 0，且人工复核已完成，才可以交给工程师审核。`--only` 只用于定位问题。检查覆盖范围见报告，KiCad 快检不能代替完整签核。

| 退出码 | 下一步 |
|---|---|
| 0 | 当前命令完成。逐条看警告、适用范围和人工复核项 |
| 1 | 明确错误，按规则号、位号和坐标定位 |
| 2 | 缺环境、输入或证据，补齐后重新检查 |
| 3 | 停止自动修改，保留报告并交独立复核 |

## 开发与协作

- [Agent 操作说明](.agents/skills/jlc-hardware-preflight/SKILL.md) · [Codex](AGENTS.md) · [Claude Code](CLAUDE.md) · [Gemini](GEMINI.md)
- [制造与工程余量](docs/fab.md) · [事故复盘](docs/lessons.md) · [常见问题目录](docs/pitfalls/README.md)
- [贡献指南](CONTRIBUTING.md) · [MIT 许可证](LICENSE)
