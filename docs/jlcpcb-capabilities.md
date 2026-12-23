# JLCPCB / 嘉立创能力参考

> English summary: JLCPCB capability numbers split into (a) values in `jlcpcb.toml` and the rules that use them, (b) known but not enforced, (c) unpublished or contradictory.

- 核对日期：2026-12-23。
- 第一部分里标 verified 的 PCB 制造数值，当天直接在官方能力页上读过。
- 贴装（PCBA）数值来自官方帮助文章的摘要，一律标 secondary。
- 第二部分的数值没有逐条回到原页核对，也按 secondary 看待。
- 价格和选项会变。改数值的 PR 必须引用来源页面的原句。
- 没写站别的都是国际站 jlcpcb.com。CN 指国内站 jlc.com，两站数字不一定相同。

可信度：verified = 直接读过官方页；secondary = 官方页的摘要或帮助文章；derived = 板厂没公布，由已公布的数推出；第三方 / 未验证 = 不能写进规则。

## 一、已写进 jlcpcb.toml 的数值

"使用规则"按规则定义对应，以规则代码为准。

### 板子与表面处理（F001、F002）

| 项目 | 值 | 条件 | 来源 | 可信度 |
|---|---|---|---|---|
| 层数（F001） | 1、2 及 4–32 的偶数层 | FR-4 | [PCB] | verified |
| 板厚 | 0.4/0.6/0.8/1.0/1.2/1.6/2.0 mm | ≤2 层；2.5 mm 以上只给 12 层以上 | [PCB] | verified |
| 板厚 | 0.6/0.8/1.0/1.2/1.6/2.0 mm | 4 层；官方只给一张总表，0.4 mm 因未证实而不列 | [PCB] | secondary |
| 板厚 | 0.8/1.0/1.2/1.6/2.0 mm | 6 层 | [6L] | secondary |
| 板厚 | 无条目，报未验证 | 8 层以上 | — | — |
| 最小尺寸 | 3 × 3 mm | 板厚 ≥0.6 mm；半孔/包边板 10 × 10 mm | [PCB] | verified |
| 最大尺寸 | 599 × 497 mm | 板厚 <0.8 mm | [PCB] | verified |
| 最大尺寸 | 606 × 510 mm | 1 层 | [PCB] | verified |
| 最大尺寸 | 670 × 600 mm | 2 层 | [PCB] | verified |
| 最大尺寸 | 663 × 593 mm | 4 层 | [PCB] | verified |
| 最大尺寸 | 656 × 586 mm | ≥6 层 | [PCB] | verified |
| 表面处理 | 沉金、OSP | ≥6 层，不支持喷锡 | [PCB] | verified |
| 表面处理 | 沉金、OSP | 板厚 ≤0.4 mm，不支持喷锡 | [PCB] | verified |
| 表面处理 | 有铅喷锡、无铅喷锡、沉金、OSP | 其他情况 | [PCB] | verified |

### 线宽线距（F003、F004）

| 项目 | 值 | 条件 | 来源 | 可信度 |
|---|---|---|---|---|
| 外层线宽 / 线距 | 0.10 / 0.10 mm | 1–2 层，1 oz | [PCB] | verified |
| 外层线宽 / 线距 | 0.09 / 0.09 mm | 多层，1 oz；3 mil 只限 BGA 扇出 | [PCB] | verified |
| 外层线宽 / 线距 | 0.16 / 0.16 mm | ≤2 层，2 oz | [PCB] | verified |
| 外层线宽 / 线距 | 0.15 / 0.15 mm | 多层，2 oz | [PCB] | verified |
| 内层线宽 / 线距 | 0.09 / 0.09 mm | 多层，内层 0.5 或 1 oz；由外层数值推出 | [PCB] | derived |

### 钻孔与过孔（F005、F006、F007、F009）

| 项目 | 值 | 条件 | 来源 | 可信度 | 使用规则 |
|---|---|---|---|---|---|
| 最小过孔钻径 | 0.15 mm | ≥2 层；建议 ≥0.2 mm | [PCB] | verified | F005 |
| 最小过孔钻径 | 0.3 mm | 1 层 | [PCB] | verified | F005 |
| 最小过孔外径 | 0.25 mm | ≥2 层 | [PCB] | verified | F006 |
| 最小过孔外径 | 0.5 mm | 1 层 | [PCB] | verified | F006 |
| 过孔单边环宽 | 0.05 mm | 建议 0.075 mm | [PCB] | verified | F006 |
| PTH 最小孔径 | 0.15 mm / 0.3 mm | ≥2 层 / 1 层；插件孔建议 ≥0.5 mm | [PCB] | verified | F005 |
| NPTH 最小孔径 | 0.5 mm | | [PCB] | verified | F005 |
| 最大钻孔 | 6.3 mm | 再大改铣 | [PCB] | verified | F005 |
| 有铜槽最小宽 | 0.5 mm / 0.35 mm | ≤2 层 / 多层；槽长 ≥2 倍槽宽 | [PCB] | verified | F005 |
| PTH 单边环宽 | 0.18 mm | ≤2 层 1 oz；建议 0.25 | [PCB] | verified | F006 |
| PTH 单边环宽 | 0.15 mm | 多层 1 oz；建议 0.20 | [PCB] | verified | F006 |
| PTH 单边环宽 | 0.254 mm | 2 oz | [PCB] | verified | F006 |
| 过孔孔边到孔边 | 0.2 mm | | [PCB] | verified | F007 |
| 插件孔孔边到孔边 | 0.45 mm | | [PCB] | verified | F007 |
| 盘中孔工艺 | POFV（树脂塞孔加盖帽）或铜浆 | 6 层以上默认且免费；4 层付费；2 层未确认 | [PCB] | verified | F009 |
| 盘中孔钻径 | 0.15–0.55 mm | 帮助文章说超过 0.5 mm 不保证填满 | [PCB] | verified | F009 |
| 不加价的最小钻径 | 0.2 mm | 0.1 / 0.15 mm 孔一律加价 | [PCB] | verified | 成本提示 |
| 不加价的最小外径 | 0.45 mm | 0.2 / 0.25 mm 孔配更小外径要加价 | [PCB] | verified | 成本提示 |

所以 0.20/0.45 不加价，0.20/0.40 加价。

### 板边、阻焊、丝印（F008、F010、F011、F012）

| 项目 | 值 | 条件 | 来源 | 可信度 | 使用规则 |
|---|---|---|---|---|---|
| 铜到铣边和铣槽 | 0.2 mm | V 割边要 0.4 mm，需在项目配置覆盖 | [PCB] | verified | F008 |
| 孔到板边 | 0.2 mm | 未公布，由铜到板边推出；半孔另有规则 | [PCB] | derived | F008 |
| 铣刀直径 | 1.0 mm | 未公布，由"无铜槽最小 1.0 mm"推出 | [PCB] | derived | F010 |
| 阻焊桥 | 0.10 mm | 1 oz；绿、红、黄、蓝、紫 | [PCB] | verified | F011 |
| 阻焊桥 | 0.13 mm | 黑、白；没指定颜色时也用它 | [PCB] | verified | F011 |
| 阻焊桥 | 0.20 mm | 2 oz | [PCB] | verified | F011 |
| 丝印线宽 | 0.15 mm | 字高 ≥1.0 mm；丝印到焊盘 ≥0.15 mm | [PCB] | verified | F012 |

F013（锡膏开口不得落在阻焊或铜之外）是几何一致性检查，不需要板厂数值。

### 贴装（A004、A005、A008、A009）

| 项目 | 值 | 条件 | 来源 | 可信度 | 使用规则 |
|---|---|---|---|---|---|
| 料号格式 | C 加数字 | 没有料号的要寄售或预购 | [BOM] | secondary | A004 |
| 件到板边 | 0.3 mm | 经济型 | [FAQ2] | secondary | A005 |
| 件本体到板边 | 2.5 mm | 标准型；留不出时默认加 5 mm 工艺边 | [TC] | secondary | A005 |
| 最小被动件 | 0402 / 01005 | 经济型 / 标准型 | [PCBA] | secondary | A009 |
| 贴装面 | 仅单面 | 经济型；标准型可双面 | [PCBA] | secondary | A008 |
| 最小 IC 脚距 | 0.40 / 0.35 mm | 经济型 / 标准型 | [PCBA] | secondary | A009 |
| 贴装板厚 | 0.8–1.6 mm | 经济型 | [PCBA] | secondary | 未见对应规则编号 |

配置键名叫 part center to edge，按器件中心量；条款说的是器件本体。大件中心够远时，本体仍可能太靠边，要人工看。

## 二、已知但还没有规则使用的数值

### 板子制造

| 项目 | 值 | 条件 | 来源 | 可信度 |
|---|---|---|---|---|
| 板厚公差 | ±10 % / ±0.1 mm | ≥1.0 mm / <1.0 mm | [PCB] | secondary |
| 外形公差 | ±0.2 mm / ±0.1 mm | 普铣 / 精铣（≥50 × 50 mm，3 个 ≥1.5 mm 定位孔） | [PCB] | secondary |
| V 割外形公差 | ±0.4 mm | 板厚 ≥0.6 mm | [PCB] | secondary |
| 线宽公差 | ±20 % | | [PCB] | secondary |
| 最小 SMD 焊盘 / 异网焊盘间距 | 0.25 × 0.25 mm / 0.15 mm | | [PCB] | secondary |
| BGA 焊盘 | ≥0.2 mm | ≤0.25 mm 只能沉金 | [PCB] | secondary |
| 过孔孔到线 / PTH 孔到线 / NPTH 孔到线 | 0.2 / 0.28 / 0.2 mm | PTH 建议 0.35 mm | [PCB] | secondary |
| 内层过孔到铜 / PTH 盘到铜 | 0.2 / 0.3 mm | | [PCB] | secondary |
| PTH 孔径公差 | +0.13 / −0.08 mm | 过孔不保证 | [PCB] | secondary |
| 压接孔公差 | ±0.05 mm | 孔径 0.55–2.0 mm，多层沉金，需备注 | [PCB] | secondary |
| 孔位公差 | ±0.075 mm | | [PCB] | secondary |
| POFV 建议孔径 | 0.15–0.3 mm，外径 ≥孔 + 0.15 mm | 6 层以上自动选沉金 | [POFV] | secondary |
| 过孔盖油 | 建议孔 ≤0.4 mm，不超过 0.5 mm | | [VIA] | secondary |
| 过孔塞油 | 孔 ≤0.5 mm，离开窗 ≥0.35 mm | | [VIA] | secondary |
| 裸过孔到其他露铜 | ≥0.2 mm | 否则用沉金 | [VIA] | secondary |
| 细线加价 | +20 % / +30 % | 3.0–3.5 mil，4–8 层 / 10 层以上 | [EXTRA] | secondary |

### 半孔、V 割、拼板

| 项目 | 值 | 条件 | 来源 | 可信度 |
|---|---|---|---|---|
| 半孔 | 孔 ≥0.5 mm，到板边 ≥1 mm，间距 ≥0.5 mm | 经济型贴装不支持 | [PCB] | secondary |
| V 割拼板尺寸 | 70 × 70 至 475 × 475 mm | 板厚 ≥0.6 mm | [PANEL] | secondary |
| V 割线 | 只能横竖直线，贯穿整板；间距 ≥2 mm | 每向 ≤25 条 | [PANEL] | secondary |
| 邮票孔 | 孔 0.5–0.8 mm，孔边距 0.2–0.3 mm | 建议值 | [PCB] | secondary |
| 连接桥宽 | ≥4 mm，带邮票孔 ≥5 mm | | [PCB] | secondary |
| 工艺边 | ≥3 mm，做 SMT 要 5 mm | | [PCB] | secondary |
| 金手指 | 只能沉金，板 ≥50 × 50 mm，倒角 30° 或 45° | 倒角区不得有铜 | [GF] | secondary |

### 阻抗

| 项目 | 值 | 条件 | 来源 | 可信度 |
|---|---|---|---|---|
| 阻抗控制 | 4–32 层，±10 % | ±5 % 需特别申请 | [PCB] | secondary |
| 计算器范围 | 单端 20–90 Ω，差分 50–150 Ω | | [IMP] | secondary |
| 介电常数 | 7628 4.4；3313 4.1；2116 4.16；2 层 FR-4 4.5 | | [IMP] | secondary |

### 贴装与文件

| 项目 | 值 | 条件 | 来源 | 可信度 |
|---|---|---|---|---|
| 单板尺寸 | 10 × 10 至 470 × 500 mm | 经济型 | [PCBA] | secondary |
| 单板尺寸 | 70 × 70 至 460 × 500 mm | 标准型；更小会加工艺边 | [PCBA] | secondary |
| 数量 | 2–50 / 2–80,000 片 | 经济型 / 标准型 | [PCBA] | secondary |
| 最小 BGA 球距 | 0.5 / 0.3 mm | 经济型 / 标准型 | [PCBA] | secondary |
| 经济型不支持 | 金手指、半孔、包边、特殊叠构、V 割 | | [PCBA] | secondary |
| MARK 点 | 铜 1 mm，开窗 2 mm，3–4 个 | 标准型；缺了会自动补 | [RAILS] | secondary |
| 定位孔 | 1.152 mm NPTH，2–3 个放对角 | 经济型；默认代加 | [TOOL] | secondary |
| 元件间距 | 0201/0402 0.15；0603/0805 0.18；QFN 对其他件 1.0；BGA 对 BGA 2.0 mm | 完整表在原页 | [SPACING] | secondary |
| BOM 必要栏 | Comment、Designator、Footprint | 有 C 编号优先匹配 | [BOM] | secondary |
| CPL 必要栏 | Designator、Mid X、Mid Y、Layer、Rotation | mm；逆时针为正 | [CPL] | secondary |
| 位号 | 每行 ≤200 个，每个只出现一次，BOM 与 CPL 完全一致 | | [ADVICE] | secondary |
| 两个位号坐标间距 | ≥0.2 mm | 叠装件第二个要偏移 | [ADVICE] | secondary |
| 旋转冲突 | 丝印与 CPL 冲突时以丝印为准 | 预览红点不是 pin 1 | [FAQ2] | secondary |
| 钢网开口 | 按 JLCPCB 元件库优化，不照客户锡膏层 | 特殊开口写备注 | [STENCIL] | secondary |
| 未选的料 | 不采购、不贴、不开钢网 | | [FAQ2] | secondary |
| 盘中孔没选塞孔 | 照做照出货，不负责焊接不良 | | [TC] | secondary |

费用没有列全，以下单报价为准。

## 三、没公布或互相矛盾的数值

### 官方没有公布

规则遇到这些应报未验证，或明确标为推导值。

- 铣刀直径和最小内角半径。R0.5 mm 只在官方博客的搜索摘要里见过，没有打开原文核实。
- 普通孔到板边的距离。
- 最小阻焊开窗尺寸。
- 内层 0.5 oz 和 1 oz 分开的线宽线距。
- 必须用沉金的脚距门槛。
- 元件高度上限、双面贴装时底面件限制。
- 钢网厚度和开口缩放比例。
- CPL 的原点规则和底面是否镜像。
- 2 层板能否做树脂塞孔。
- 正式的退单原因清单。

### 查不到或没读到

- 叠构表只有图片或下单页，文字抓不到。JLC04161H-7628、JLC04161H-3313 的厚度数值没有验证，所以这里不列。
- 6 层 0.8 mm 能否做阻抗叠构。板厚本身有列出；旧页摘要里阻抗叠构只有 1.2/1.6/2.0 mm。
- 小孔费、孔密度费、小板费的金额在图片里。

### 互相矛盾

| 项目 | 说法一 | 说法二 | JLC Hardware Preflight 取值 |
|---|---|---|---|
| 板厚范围 | 能力页 0.4–4.5 mm | 同页 FAQ 0.4–3.2 mm；CN 0.4–4.8 mm | 用离散选项，不用范围 |
| 6 层以上最大尺寸 | 能力页 656 × 586 mm | 6 层页 660 × 475 mm | 656 × 586 |
| BGA 最小焊盘 | 能力页 0.2 mm | 6 层页 0.25 mm | 未使用 |
| 大孔改铣 | 国际站 ≥6.3 mm | CN ≥6.5 mm | 6.3 |
| POFV 孔径上限 | 能力页 0.55 mm | 过孔帮助文章 0.5 mm | 0.55；超过 0.5 建议人工确认 |
| 小孔加价门槛 | 能力页按孔径加外径组合 | 加价文章：孔 <0.3 mm 即收费 | 按能力页；以报价为准 |
| 无铜槽宽 | 能力页最小 1.0 mm | 加价文章提到 0.8–1.0 mm 槽 | 1.0 |
| 丝印线宽 | 国际站 0.15 mm | CN 0.1 mm | 0.15 |
| 件到板边 | 服务条款 2.5 mm | FAQ（经济型）0.3 mm | 按贴装类型分别取 |
| MARK 点中心到板边 | 3.85 mm | 工艺边文章 ≥3.35 mm | 未使用 |
| MARK 点开窗 | 国际站 2 mm | CN 3 mm | 未使用 |
| MARK 点由谁加 | 标准型必须有 | FAQ 说 JLCPCB 会加 | 未使用 |
| 标准型 BGA 球距 | 国际站 0.3 mm | CN 0.35 mm | 未使用 |
| 单板最大尺寸（经济型 / 标准型） | 国际站 470 × 500 / 460 × 500 mm | CN 470 × 570 / 460 × 510 mm | 未使用 |
| 经济型层数 | 2/4/6 层 | 同站规格表只列 2、4 层组合 | 未使用 |
| 经济型检测 | 国际站有 AOI | CN 写"无" | 未使用 |
| 位号大小写 | 文件准备文章：视为不同 | BOM 文章：会转大写 | 建议禁止只靠大小写区分 |
| 扩展库换料费 | FAQ $3 | 价格页 $3.07 / $1.53；第三方称已降到 $1.5 | 不写进规则 |

## 四、项目规则通常比板厂极限严

板厂能做，不等于应该这么画。下面是原项目实际使用的值，适合写进 P001、P002 的配置，不是板厂要求。

| 项目 | 板厂极限（多层 1 oz） | 原项目规则 |
|---|---|---|
| 信号线宽 / 间距 | 0.09 mm | 0.1143 mm（手表与 G 板）；自研布线器 规则档为线宽 0.127、间距 0.15 mm |
| 电源线宽 | 无 | ≥0.20 mm，主干 ≥0.30 mm |
| 过孔（外径/孔） | 0.25/0.15 mm | 只用 0.45/0.20 mm |
| 铜和孔到板边 | 0.2 mm | 0.30 mm，铺铜 0.254 mm |
| 孔到孔 | 过孔 0.2 mm，插件孔 0.45 mm | 自研布线器 规则档 0.30 mm |

[PCB]: https://jlcpcb.com/capabilities/pcb-capabilities
[PCBA]: https://jlcpcb.com/capabilities/pcb-assembly-capabilities
[6L]: https://jlcpcb.com/6-layer-pcb
[VIA]: https://jlcpcb.com/help/article/pcb-via-covering
[POFV]: https://jlcpcb.com/help/article/via-in-pad-pofv-guide
[EXTRA]: https://jlcpcb.com/help/article/in-what-cases-will-there-be-charged-extra
[GF]: https://jlcpcb.com/help/article/jlcpcb-gold-fingers
[PANEL]: https://jlcpcb.com/help/article/pcb-panelization
[IMP]: https://jlcpcb.com/help/article/user-guide-to-the-jlcpcb-impedance-calculator
[RAILS]: https://jlcpcb.com/help/article/how-to-add-edge-rails-fiducials-for-pcb-assembly-order
[TOOL]: https://jlcpcb.com/help/article/47-How-to-add-tooling-holes-for-PCB-assembly-order
[BOM]: https://jlcpcb.com/help/article/bill-of-materials-for-pcb-assembly
[CPL]: https://jlcpcb.com/help/article/pick-place-file-for-pcb-assembly
[ADVICE]: https://jlcpcb.com/help/article/advice-for-bom-and-cpl-files-preparation
[FAQ2]: https://jlcpcb.com/help/article/39-pcb-assembly-faqs-part-2
[TC]: https://jlcpcb.com/help/article/terms-and-conditions-of-jlcpcb-assembly-service
[SPACING]: https://jlcpcb.com/help/article/minimum-spacing-for-smd-components
[STENCIL]: https://jlcpcb.com/help/article/smt-stencil-data-prepared-for-smt-orders

CN 数值来自 [嘉立创工艺参数页](https://www.jlc.com/portal/vtechnology.html) 和 [MARK 点说明](https://www.jlc-smt.com/technology/detail/49012.html)。扩展库费用的第三方说法来自 [TechOverflow](https://techoverflow.net/2024/04/09/jlcpcb-pcba-assembly-price-overview/)。
