# CLI 接入、信任边界与数据契约 (`docs/contract.md`)

`jlc-preflight`（包名 `jlc-hardware-preflight`）提供**三级渐进式离线门禁**，同时覆盖「设计期 CAD 源文件与 AI 幻觉直检」、「导出期 Gerber 光绘几何筛查」与「投板前 SHA-256 全证据链签核」。所有检查在本地只读执行，不连接云端、不改写 EDA 文件、不自动下单。

---

## 一、三级运行模式

### 1. CAD 源文件与 AI 防翻车直检（零 TOML 配置，支持 `.kicad_pcb` 与 `.epro2`）
```sh
jlc-preflight /path/to/board.kicad_pcb --tier jlc_8l_0p8mm_standard --model claude --format json > run-1.json
jlc-preflight /path/to/project.epro2 --tier jlc_4l_6l_standard --model gemini --board-id <optional_pcb_uuid>
```
- 省略 `--policy` 时自动启用。支持单文件（`.kicad_pcb` / `.epro2` / `.epru`）或包含唯一 CAD 源文件的目录。
- KiCad 模式下自动读取同名工程对应的 `.xml` 网表、`.kicad_sch` / `.kicad_sym` 与同目录 `drc.json`。
- 执行 `JLC-001..009`（含 Shapely `STRtree` 源级异网走线净距 `JLC-003B`）与 `AI-101..105`。

#### AI-102 关键器件布局

规则同时查网名和 IC 引脚功能。KiCad 读取焊盘及同名 XML 的 `pinfunction`，专业版按器件、符号、引脚编号和物理焊盘关联。自动命名的网络也可识别。多功能脚没有独立功能依据时不猜测复用状态。没有可识别网名和脚名时，只对部分典型晶振、反馈接法提示复核，无法覆盖任意拓扑。

[SLM6600 中文 V1.3 第 4 页](https://taoic.oss-cn-hangzhou.aliyuncs.com/8298/product/lanyun1688_1688019303000.pdf#page=4) 给出将 TS 直接接 VCC 的用法。此时芯片关闭电池温度检测。若型号严格匹配、板级连接与网表一致、同网控制器焊盘只有同一颗芯片的 VCC（1）和 TS（5），且网名没有独立的精密基准提示，AI-102 对芯片报一次 REVIEW，要求确认温度保护及输入去耦。该供电网上的指示灯电阻、下拉和电容不参与 TS 分压距离计算。独立 TS、功能冲突、其他型号和连接证据缺失时仍走原有检查，其他网络规则继续生效。

每个位号最多报告一次。JSON 的 `ref` 为被查位号，`measurements[]` 逐项保留 `net`、`pin`、`controller`、`controller_pin`、`kind`、`topology`、`center_mm`、`pad_mm` 和 `limit_mm`。两种距离分别按封装原点和同网焊盘中心计算平面直线距离。缺少可配对的焊盘时不填虚构距离。

一般按两种距离中较大者检查。[电感输出直采候选](lessons.md) 只按焊盘距判超限，限内也报 `REVIEW`。多颗 IC 有歧义时保留全部配对，全部超限才报 `BLOCK`，其余报 `REVIEW`。同一位号取最严重结果。重复拦截仍按 E19 处理，升级规则前后的问题描述可能不同，请保留原报告。

### 2. 光绘与钻孔真多边形筛查（`--fab-only`）
```sh
jlc-preflight /path/to/gerber_dir --policy examples/fab.toml --fab-only --format md > fab-report.md
```
- 解析专业版导出的公制 `MM 4.5` 正片 Gerber `.zip` 与 Excellon 钻孔表，执行 `F01..F21`、`A01..A03`。
- 固定附加 `REVIEW E14`（退出码 `2`），标明仅做光绘几何筛查，不替代网表与装配签核。

### 3. 全证据链独立签核（受保护 CI 必过门禁）

FULL 按策略的层数和板厚选择 CAD 档位，同轮执行源文件检查与光绘、装配及证据核对。显式板号或档位与策略冲突报 E21，缺对应档位报 E22。CAD 净距覆盖已命名网络的直线、常规焊盘和通孔，未覆盖铜区、圆弧、盲埋孔和未命名网络。另跑 `jlc-preflight check`，保留独立规则报告。
维护者根据器件手册、配对实测与上一版基线冻结项目策略 TOML（参见全合成模板 [examples/board_6l_pofv.toml](../examples/board_6l_pofv.toml)）；独立复核人确认版本清单与策略后，将两个 SHA-256 存入受保护 CI 变量。候选目录只读挂载，严禁从待审分支加载信任摘要或可执行代码：

```sh
set -eu
: "${POLICY_SHA:?}" "${MANIFEST_SHA:?}" "${POLICY:?}" "${CANDIDATE:?}" "${REPORT:?}"
jlc-preflight "$CANDIDATE" --policy "$POLICY" \
  --policy-sha256 "$POLICY_SHA" --manifest-sha256 "$MANIFEST_SHA" \
  --format json > "$REPORT"
python3 -c 'import json,sys; sys.exit(json.load(open(sys.argv[1]))["status"]!="PASS")' "$REPORT"
```

---

## 二、全证据链模式（`--policy`）输入文件规范

每个候选版本对应一个平铺目录，`[files]` 表支持本层单文件名或唯一匹配 glob（拒绝软链接与空文件）。多板 `.epro2` 必须在 TOML 顶层声明 `board_id = "<PCB_UUID>"`。

| `[files]` 键 | 格式与校验要求 |
|---|---|
| `gerber` | 专业版正片 `MM 4.5` ZIP：含 `GKO`、`GTL`、`GBL`、连续 `G1…Gn`、`GTO/GBO`、`GTS/GBS`（贴片含 `GTP/GBP`），以及公制绝对坐标 `Drill_PTH_Through.DRL`、`Drill_NPTH_Through.DRL`、`Drill_PTH_Through_Via.DRL`（支持 `G85` 直槽） |
| `project` | `.epro2` 压缩包（内部 `mil` 自动转 `mm`），按 `DOCHEAD` 提取指定 `PCB` 与 `FOOTPRINT` 图元、`PAD_NET`、`POUR/POURED` 与锁定状态 |
| `sch` / `pcb` | 同版原理图与 PCB 两份专业版 JSON 网表：按 `Unique ID` 索引，核对 `Designator`、`Footprint`、`Value`、`Supplier Part`、`Add into BOM`、`Convert to PCB` 及逐脚 `pinInfoMap` |
| `bom` / `cpl` | 实贴版 CSV/TSV（支持 UTF-8 与 UTF-16）：校验实贴集合与 `exclude` 不贴集合无缺漏无混入，比对料号、坐标在板内、贴装面（`T/B`）与旋转角 |
| `drc` / `erc` | 专业版导出 JSON 数组：支持嵌套 `list` 的 DRC（隐藏项同样阻断）与按 `warn/error` 分级的 ERC |
| `step` / `solid` | 带件 3D STEP 与同 SHA-256 绑定的实体碰撞 JSON（`stage="after"`, `checked>0`, `pairs`, `missing`, `mechanical`） |
| `connectivity` | 独立 CAM 光绘通断 JSON：校验 `opens`、`shorts`、`NC_bridges`、`unassigned_copper` 全空，且层数、图元数、过孔数与真实光绘完全一致 |
| `qspi` / `buses` | 可选高速等长报告：交叉复算源线段总长与平面路径极差（如 `CLK/CMD/DAT0..3`） |
| `review` | [七组人工复核记录](../examples/review.json)（叠层、配对脚序、电源、回流、结构、装配、独立复核）及 `unresolved=[]`，严禁 AI 自签 |
| `manifest` | 将目录内其余所有产物文件名映射到小写 SHA-256 的清单（`manufacturing_ready=false` 时保留未放行状态） |

### 策略表关键约束段
- `[order]`：声明 `material="FR4"`、`process="through"`、`edge="routed"`、`layers`、`thickness`、`copper_oz (1|2)`、`via ("POFV"|"standard")`、`finish`、`assembly ("top"|"both"|"none")`。
- `[locks]`：如 `J1=["UID", 12.5, 8.0, 90, 1]`，冻结全部锁定件的 `UID / X / Y / 角度 / 层`。
- `[pinout]` & `[anchors.<ref>]`：从实物或原厂手册独立确认的完整脚表与顶面封装局部毫米坐标（容差 `0.005 mm`），专杀镜像封装。
- `[required_sources]`：如 `"J_BAT.2"="VBAT_IN"`，确保关键供电入口未被设为不贴或不转 PCB。
- `[protect]`：冻结已验证关键网络（含 `LINE / VIA / ARC` ID 与锁定属性）的 SHA-256 摘要。
- 板级坐标以 PCB 原点为准。`[anchors]` 用顶面封装局部毫米坐标，由锁定的位姿换算到板级。记录 1、2、N−1、N 脚，另列每排实际端点。U 形 24 触点的两排端点为 1、12、13、24。标明公母、观察面及 FPC 弯折方向，底面不支持时转人工。每个 `[pinout]` 位号均需完整坐标。仅允许在 `[mechanical_pins]` 显式列出无网的机械脚。缺基准报 D20。
- `[pickup_mm]` 记录顶层封装局部吸取偏移。无基准且中心偏离原点超过 0.01 mm 报 A13 待复核，有基准而超差则阻断。此处为项目校验容差。
- `[paste]` 为 true 时检查顶面 GTP 中心开窗，为 false 时还检查支持的焊盘区域与开口是否相交。未知几何需复核。

---

## 三、统一退出码与状态机契约

| 退出码 | `status` | 判定条件 | 下一步强制动作 |
| :---: | :---: | :--- | :--- |
| **`0`** | `PASS` | 当前模式已覆盖的确定性检查通过（可含 `WARN` / `INFO`） | 逐项核对警告与人工 3D 签核，不自动下单 |
| **`1`** | `BLOCK` | 制程超限、AI 致命拓扑缺陷、脚位/网表/锁定件冲突或 SHA-256 失配 | **禁止提审**；定位坐标与规则，获授权后最多 ≤ 2 轮合规修复 |
| **`2`** | `REVIEW` | 缺少外部 SHA-256 摘要、文件超范围、缺证据或仅跑 `--fab-only` | **禁止声称通过**；列出证据缺口交人工补齐 |
| **`3`** | `ESCALATE` | 传入 `--previous` 时，同一路径、模式、板号和策略前后两轮重复触发相同 `BLOCK` 规则号及问题描述（`E19`） | **立即熔断停止自动改板！** 报告可能为模型能力边界或规则误判，指引提脱敏 PR |

## EDA001

`jlc-preflight doctor --json` 只检查环境。CAD、FAB、FULL、init 和 check 会各自重新检测。指定 CAD 源格式时必须匹配相应后端，不能用另一套 EDA 的探测结果替代。KiCad 在临时目录实跑反例。嘉立创 EDA 专业版通过本地 CLI 检查现有会话中的函数，不会切换文档或对当前打开的板执行 DRC。没有活动会话时请打开桌面客户端。

对其他 EDA，管理员可在受保护环境变量 `PREFLIGHT_DRC_ADAPTER` 中指定独立可执行文件的绝对路径。程序必须位于工作目录和候选目录之外。使用无原生格式绑定的入口，例如中间格式 .design.json 的 check。适配器接收参数 `probe`，在 20 秒内对自带正反例实际运行 DRC。成功时以 0 退出，标准输出为 JSON 对象，包含非空字符串 `eda`、布尔值 `drc=true`、整数 `clean_errors=0` 和正整数 `bad_errors`。缺失、超时或不符合协议均退出 2。适配器由运维方独立审核，不能使用待检工程自带程序。

For a third-party EDA, point `PREFLIGHT_DRC_ADAPTER` to an independently installed executable outside both the candidate and working directories. The CLI runs it with the argument `probe` and a 20-second timeout. Run DRC on a known clean fixture and a known faulty fixture. Return JSON with a nonempty `eda` name, boolean `drc`, integer `clean_errors` and integer `bad_errors`. Only true, zero and a positive count respectively are accepted. Use this adapter with neutral input such as .design.json. Native board formats require their matching tool.
