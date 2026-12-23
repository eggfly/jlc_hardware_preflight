# 贡献规则 (`CONTRIBUTING.md`)

欢迎向 `jlc_hardware_preflight` 提交 Issue 或 Pull Request！无论是当你在用 Google Gemini、Claude Code、OpenAI GPT/Codex 画板遇到**模型反复修不好（触发 `ESCALATE` 退出码 `3`）**，还是发现本仓库的嘉立创工艺阈值对某种特殊拓扑存在**误报 / 漏检**，都可以通过 PR 让这套硬门禁变得更准。

---

## 一、提交新规则或修正误报的 4 条铁律

1. **必须附带可查证的物理或官方出处**
   * 制程类规则（`F*` / `JLC-*`）：注明嘉立创中国大陆站《PCB 工艺能力说明》、《SMT 可制造性设计规范》或官方阻抗叠层表的具体条款、层数、铜厚与单位（一律公制 `mm`）。
   * 器件/拓扑类规则（`D*` / `AI-*`）：注明对应芯片原厂 Datasheet 页码或真实翻车事故机理（如 0V BMS 过放死锁、负压裸露散热盘、FPC S 弯镜像）。
2. **一正一反最小合成回归测试（严禁上传真实客户板）**
   * 每次新增或调整规则，必须在 `tests/` 下提供**一条应放行（PASS）**与**一条应拦截（BLOCK / REVIEW）**的最小合成测试（Synthetic Fixture，几行 Gerber / `.epru` / `.kicad_pcb` S-expression 即可）。
   * **绝对禁止**在仓库或 Issue/PR 中提交包含私人/客户完整商业工程（`.epro2`、完整 Gerber `.zip`、`.step`）、立创账号、订单号或本机绝对路径的文件。
3. **Fail-Closed（缺证据宁拦勿放）**
   * 任何将 `BLOCK` 降级为 `WARN`、放宽线宽/间距/孔径下限或缩窄检查范围的改动，必须论证为何不会放过真实废板，并确保输入残缺、格式超范围时依然返回 `REVIEW (2)` 而非 `PASS (0)`。
4. **本地自检全绿后再提 PR**

```sh
python3 -m unittest discover -s tests -v
jlc-preflight --help
```

---

## 二、当 AI 模型触发熔断时如何提 Issue / PR

当 CLI 输出 `ESCALATE`（退出码 `3`）或持续 `BLOCK`（退出码 `1`）时，请附带以下脱敏信息：

1. **运行环境与命令**：`jlc-preflight` 版本、运行模式（`--policy` / `--fab-only` / 直接 `.kicad_pcb` 或 `.epro2`）、目标工艺档位（`--tier`）及使用的 AI 模型（Gemini / Claude Code / GPT）。
2. **触发的规则 ID 与实测值**：如 `JLC-005`、`AI-102`、`D12`、`F09`，以及脚本报出的实测尺寸与你的预期判断。
3. **归因分类**：
   * **A 类（AI 模型能力边界）**：规则完全正确，但当前模型无法完成局部高密扇出、3D 腔体避让或跨电源域死锁拆解 → 可补充进 `docs/lessons.md` 与 `docs/models.md` 作为经典反例基准（Benchmark）。
   * **B 类（规则误判 / 特殊工艺豁免）**：如可折断邮票孔、射频微带渐变线、沉板连接器悬边焊盘、阻焊开窗可割断铜桥（`CB*`）被常规规则误伤 → 欢迎提 PR 增加精准几何识别条件！

## 规则引擎（`jlc_hardware_preflight/proof/`）的贡献

- 更新加工能力：改 `jlc_hardware_preflight/proof/profiles/*.toml` 的条目，更新 `checked` 日期，在 PR 里引用来源页面原句。
- 修规则误报或漏报：先在 `fixtures/` 加一个会失败的合成板变异体，再改规则；`jlc-preflight selftest` 必须全过。
- 补坑位：按 `docs/pitfalls/` 的格式新增条目，编号接着往后编，不重排；板子和项目名用代号，不放私有文件、路径、订单号。
