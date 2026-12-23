---
name: 模型过不了规则 / 规则可能有问题
about: jlc-preflight check 升级（退出码 3）后使用：是模型能力不够，还是规则或加工能力数据错了
title: "[rule] <规则号>: <一句话>"
labels: rule-report
---

**不要上传私有设计文件。** 请用 `fixtures/` 的合成板做最小重现。

## 哪条规则
- 规则号：
- 版本（`jlc-preflight check --version` 或 `pip show jlc-hardware-preflight`）：
- `jlc-preflight selftest` 结果：

## 谁在跑
- 模型 ID（账本里的 agent）：
- 考试等级（A / B / C / 未考）：
- 在几个不同的设计状态上失败：

## 你的判断
- [ ] 规则误报（板子其实做得出来 / 设计其实是对的）
- [ ] 规则漏报
- [ ] 加工能力数值过期或有误（请引用来源页面的原句和日期）
- [ ] 不确定：可能只是模型能力不够

## 证据
规则的发现（`.preflight/report.json` 里该规则的片段，去掉敏感网名）：

```json
```

为什么认为它错了（板厂回复、规格书页码、实物照片、订单页截图）：

## 最小重现
用 `fixtures/synth.py` 或 `fixtures/synth_design.py` 描述：
