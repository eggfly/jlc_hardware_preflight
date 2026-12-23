"""Offline gate. No upload, no self-approval and no automatic repair."""

import argparse
import sys
import hashlib
import json
import tomllib
from pathlib import Path

from . import cad, design, eda, fab
from .gerber import require


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def strict_json(path):
    def unique(pairs):
        data = dict(pairs)
        require(len(data) == len(pairs), "重复 JSON 键")
        return data

    def bad(value):
        raise ValueError("非法数值 " + value)

    return json.loads(
        path.read_text("utf-8-sig"), object_pairs_hook=unique, parse_constant=bad
    )


class Audit:
    def __init__(self, root, policy):
        self.root = Path(root).resolve()
        self.cfg = tomllib.loads(policy.read_text("utf-8"))
        self.stats = {}
        self.files = {}
        self.hashes = {"policy": sha(policy)}
        self.messages = []
        self.ran = []

    def file(self, key):
        if key not in self.files:
            name = self.cfg["files"][key]
            require(
                "/" not in name and "\\" not in name and name and "**" not in name,
                "仅接受当前目录内的文件名",
            )
            matches = list(self.root.glob(name))
            require(len(matches) == 1, f"{name} 匹配 {len(matches)} 份，需要唯一文件")
            p = matches[0]
            require(
                not p.is_symlink() and p.is_file() and p.stat().st_size > 0,
                "文件为空或链接 " + name,
            )
            self.hashes[key] = sha(p)
            self.files[key] = p
        return self.files[key]

    def json(self, key):
        return strict_json(self.file(key))

    def add(self, level, rule, message):
        self.messages.append({"level": level, "rule": rule, "message": str(message)})

    def fail(self, r, m):
        self.add("BLOCK", r, m)

    def need(self, r, m):
        self.add("REVIEW", r, m)

    def warn(self, r, m):
        self.add("WARN", r, m)

    def run(self, label, fn):
        try:
            fn(self)
            self.ran.append(label)
        except Exception as error:  # noqa: BLE001 -- incomplete check must be reported
            self.need("E00", f"{label} 未完整执行，{type(error).__name__} {error}")

    def result(self):
        status = (
            "BLOCK"
            if any(i["level"] == "BLOCK" for i in self.messages)
            else "REVIEW"
            if any(i["level"] == "REVIEW" for i in self.messages)
            else "PASS"
        )
        return {
            "status": status,
            "checks_completed": self.ran,
            "sha256": self.hashes,
            "metrics": self.stats,
            "findings": sorted(
                self.messages, key=lambda x: (x["level"], x["rule"], x["message"])
            ),
        }


def evidence(a):
    manifest = a.json("manifest")
    if manifest.get("manufacturing_ready") is False:
        a.need("E01", "原工程标记未放行，不覆盖其状态")
    if manifest.get("pcb") and manifest["pcb"] != a.cfg.get("board_id"):
        a.fail("E02", "清单 PCB 标识不一致")
    for key in a.cfg["files"]:
        if key == "manifest":
            continue
        try:
            p = a.file(key)
        except (OSError, ValueError) as error:
            a.need("E18", f"{key} 无法核对摘要，{error}")
            continue
        found = [v for n, v in manifest["artifacts"].items() if Path(n).name == p.name]
        if found != [a.hashes[key]]:
            a.fail("E03", p.name + " 清单摘要缺失、不唯一或不符")
    for key, p in a.files.items():
        if key not in a.cfg["files"] or sha(p) != a.hashes[key]:
            a.fail("E04", key + " 未列入清单或执行期间发生改变")


def issues(a):
    def walk(items):
        require(isinstance(items, list), "DRC 应为列表")
        for i in items:
            if "list" in i:
                yield from walk(i["list"])
            else:
                require(i.get("errorType"), "DRC 结构不受支持")
                yield i

    errors = list(walk(a.json("drc")))
    a.stats["drc"] = len(errors)
    for i in errors:
        a.fail(
            "E05",
            i["errorType"]
            + " "
            + i.get("errorObjType", "")
            + " "
            + str([i.get(k, {}).get("suffix") for k in ("obj1", "obj2")]),
        )
    erc = a.json("erc")
    require(isinstance(erc, list), "ERC 应为列表")
    a.stats["erc"] = len(erc)
    for i in erc:
        (a.need if i["type"] == "warn" else a.fail)("E06", i["rule"])


def connectivity(a):
    c = a.json("connectivity")
    require(type(c["nets"]) is int and c["nets"] > 0 and c["pads"] > 0, "空连通性报告")
    for k in ("opens", "shorts", "NC_bridges", "unassigned_copper"):
        require(isinstance(c[k], (list, dict)), k + " 格式不符")
        if c[k]:
            a.fail("E07", k + " " + str(c[k])[:400])
    if len(c["layers"]) != a.cfg["order"]["layers"] or c["vias"] != len(
        a.holes.get("via", [])
    ):
        a.fail("E08", "连通性报告层数或过孔数不一致")
    for row in c["layers"].values():
        ext = Path(row["file"]).suffix[1:].upper()
        if row["features"] != len(a.layers[ext].shapes):
            a.fail("E08", ext + " 连通报告与实际图元数不同")
    a.stats["reported_nets"] = c["nets"]


def solid(a):
    s = a.json("solid")
    if s["sha"] != sha(a.file("step")):
        a.fail("E09", "STEP 与碰撞报告摘要不一致")
    require(s["checked"] > 0 and isinstance(s["pairs"], list), "缺实体碰撞记录")
    require(
        isinstance(s["missing"], list) and s["stage"] == "after",
        "需给出最终实体检查结果",
    )
    if s["missing"]:
        a.need("E10", "缺少实体，逐项核实不贴项、测试点或缺模型 " + str(s["missing"]))
    for u, v, mm, vol in s["pairs"]:
        if vol > 0:
            a.need("E11", f"{u}/{v} 相交 {vol:.4f} mm³，确认装配态或参考占位")
    if s["mechanical"]:
        a.need("E12", "机械检查存在记录，核对 STEP 报告")


def confirmation(a):
    """Human review references. Trust originates in externally pinned hashes, not names in JSON."""
    r = a.json("review")
    for key in (
        "stackup",
        "pin_mating",
        "power",
        "return_path",
        "mechanical",
        "assembly",
        "independent",
    ):
        item = r[key]
        require(
            item["accepted"] is True
            and item["reviewer"].strip()
            and item["evidence"].strip(),
            key + " 缺人工复核证据",
        )
    if r.get("unresolved") != []:
        a.fail("E13", "独立复核仍有未结异议")


def cad_stage(a, tier, board_id, model):
    """The signed order and project selection govern the full run."""
    order = a.cfg["order"]
    selected = a.cfg.get("board_id")
    if board_id is not None and board_id != selected:
        a.fail("E21", "--board-id 与策略 board_id 不一致，请核实受保护策略")
    layers = order["layers"]
    if layers == 2:
        expected = "jlc_2l_standard"
    elif layers in (4, 6):
        expected = "jlc_4l_6l_standard"
    elif layers == 8 and order["thickness"] == 0.8:
        expected = "jlc_8l_0p8mm_standard"
    else:
        a.need("E22", "订单没有对应的 CAD 档位，需独立复核")
        return
    if tier is not None and tier != expected:
        a.fail("E21", f"--tier {tier} 与订单推导的 {expected} 不一致")
    report = cad.audit_cad(a.file("project"), tier=expected, model=model, board_id=selected)
    if report["sha256"]["board"] != a.hashes["project"]:
        a.fail("E04", "CAD 检查期间工程摘要发生变化")
    a.hashes["cad_policy"] = report["sha256"]["policy"]
    a.stats["cad_coverage"] = report.get("coverage", {})
    a.stats["cad"] = metrics = report["metrics"]
    a.tier = expected
    a.messages.extend(report["findings"])
    a.ran.extend(report["checks_completed"])
    if metrics["thickness_mm"] is not None and abs(metrics["thickness_mm"] - order["thickness"]) > 0.001:
        a.fail("E21", "CAD 标称板厚与订单不一致")
    if metrics["copper_layers"] and metrics["copper_layers"] != layers:
        a.fail("E21", "CAD 铜层数与订单不一致")


def audit(root, policy, *, fab_only=False, policy_sha=None, manifest_sha=None,
          tier=None, board_id=None, model="unknown"):
    a = Audit(root, policy)
    if policy_sha and policy_sha != a.hashes["policy"]:
        a.fail("E17", "策略摘要不一致")
    if fab_only:
        if tier is not None or board_id is not None:
            a.need("E21", "光绘模式不读取 CAD 档位和板号")
        a.run("订单", fab.order_check)
        a.run("光绘", fab.artwork)
        a.need("E14", "仅光绘筛查，不能作为全套送审依据")
        return a.result()
    if not policy_sha or not manifest_sha:
        a.need("E15", "完整预检需要独立保管的策略与清单 SHA-256")
    if manifest_sha and a.hashes.get("manifest") is None:
        a.file("manifest")
        if a.hashes["manifest"] != manifest_sha:
            a.fail("E16", "外部清单摘要不一致")
    a.run("CAD", lambda audit: cad_stage(audit, tier, board_id, model))
    for label, fn in [
        ("订单", fab.order_check),
        ("双网表", design.netlist),
        ("实物脚位", design.physical),
        ("走线", design.routes),
        ("DRC/ERC", issues),
        ("STEP 报告", solid),
        ("光绘", fab.artwork),
        ("实贴清单", design.assembly),
        ("钢网采样", design.paste),
        ("通断报告", connectivity),
        ("人工证据", confirmation),
        ("同版摘要", evidence),
    ]:
        a.run(label, fn)
    if sha(policy) != a.hashes["policy"]:
        a.fail("E17", "检查期间策略变化")
    result = a.result()
    result["tier"] = getattr(a, "tier", None)
    return result


NOTICE = "禁止自动送审或下单。请先核实导出、版本和规则适用范围。反复失败时可能是模型能力不足，也可能是约束或解析器有误。保留证据，停止盲改，可提交脱敏 PR https://github.com/eggfly/jlc_hardware_preflight/pulls"


def markdown(r):
    lines = [
        "# JLC Hardware Preflight · " + r["status"],
        "",
        "本地预检，仅覆盖已执行规则。工厂可选组合、功能与整机仍需独立核实。",
        "",
        "完成检查组　" + "、".join(r["checks_completed"]),
        "",
    ]
    if r.get("environment"):
        lines.extend(["EDA001 · " + r["environment"]["backend"], ""])
    if r.get("tier_label"):
        lines.extend([f"目标工艺档位　`{r['tier']}` — {r['tier_label']}", ""])
    if r["status"] != "PASS":
        lines.extend([r.get("notice", NOTICE), ""])
    if r.get("model_hint"):
        lines.extend([f"> 🤖 {r['model_hint']}", ""])
    for i in r["findings"]:
        line_s = f"- **{i['level']} {i['rule']}**　{i['message']}"
        if i.get("fix"):
            line_s += f"\n  - 整改要求：{i['fix']}"
        lines.append(line_s)
    return (
        "\n".join(
            lines
            + [
                "",
                "## 实测和报告摘要",
                "",
                "```json",
                json.dumps(r["metrics"], ensure_ascii=False, indent=2),
                "```",
                "",
                "## 输入 SHA-256",
                "",
            ]
            + [f"- {k}　`{v}`" for k, v in r["sha256"].items()]
        )
        + "\n"
    )


PROOF_COMMANDS = {"init", "check", "rules", "caps", "ledger", "selftest", "exam"}


def main(args=None):
    argv = list(sys.argv[1:] if args is None else args)
    if argv and argv[0] == "doctor":
        parser = argparse.ArgumentParser(prog="jlc-preflight doctor")
        parser.add_argument("--eda", choices=("auto", "kicad", "easyeda", "adapter"), default="auto")
        parser.add_argument("--json", action="store_true")
        opts = parser.parse_args(argv[1:])
        return 0 if eda.gate(Path.cwd(), opts.eda, opts.json, doctor=True) else 2
    if argv and argv[0] in PROOF_COMMANDS:  # hard-rule engine: jlc-preflight check <dir>, exam, ledger, ...
        from .proof.cli import main as proof_main

        return proof_main(argv)
    p = argparse.ArgumentParser(
        description="嘉立创 PCB 离线硬约束预检（支持 KiCad / EasyEDA Pro .epro2 源文件直检与 Gerber 全证据链签核）",
        epilog="规则引擎子命令：jlc-preflight {doctor|init|check|rules|caps|ledger|selftest|exam} --help",
    )
    p.add_argument("folder", type=Path, help="候选导出目录，或单个 .kicad_pcb / .epro2 文件")
    p.add_argument("--policy", type=Path, default=None, help="项目 TOML 策略（省略时自动进入 CAD 源文件与 AI 防翻车直检模式）")
    p.add_argument("--fab-only", action="store_true", help="只看订单与光绘，不放行")
    p.add_argument(
        "--tier",
        default=None,
        choices=["jlc_2l_standard", "jlc_4l_6l_standard", "jlc_8l_0p8mm_standard", "jlc_hdi_1step"],
        help="CAD 直检默认 4/6 层，完整模式须与受保护订单一致",
    )
    p.add_argument(
        "--model",
        default="unknown",
        choices=["gemini", "claude", "gpt", "unknown"],
        help="当前运行或被审计的 AI 模型，用于输出差异化防翻车提示",
    )
    p.add_argument("--board-id", default=None, help="多板 .epro2 工程中指定要审查的 PCB UUID")
    p.add_argument("--manifest-sha256", help="由复核方独立保管的已审清单摘要")
    p.add_argument("--format", choices=["md", "json"], default="md")
    p.add_argument("--policy-sha256", help="由受保护 CI 或人工保管的基准策略摘要")
    p.add_argument(
        "--previous", type=Path, help="上次 JSON，重复阻断时以 3 退出并请求独立复核"
    )
    ns = p.parse_args(args)
    root = ns.folder if ns.folder.is_dir() else ns.folder.parent
    backend = "auto" if ns.fab_only else "easyeda" if ns.policy else eda.backend(ns.folder)
    if not ns.policy and ns.folder.is_dir():
        try:
            backend = eda.backend(cad.discover_cad_file(ns.folder))
        except ValueError:
            pass  # the normal parser reports ambiguous or missing input below
    environment = eda.gate(root, backend, ns.format == "json")
    if not environment:
        return 2
    try:
        if ns.policy is not None:
            require(ns.folder.is_dir(), "输入目录不存在")
            require(
                not ns.policy_sha256 or ns.policy_sha256 == sha(ns.policy),
                "策略摘要与外部基准不一致",
            )
            r = audit(
                ns.folder,
                ns.policy,
                fab_only=ns.fab_only,
                policy_sha=ns.policy_sha256,
                manifest_sha=ns.manifest_sha256,
                tier=ns.tier, board_id=ns.board_id, model=ns.model,
            )
        else:
            require(ns.folder.exists(), "输入文件或目录不存在")
            require(not ns.fab_only, "--fab-only 光绘模式需要通过 --policy 指定订单参数（如 examples/fab.toml）")
            r = cad.audit_cad(
                ns.folder,
                tier=ns.tier or "jlc_4l_6l_standard",
                model=ns.model,
                board_id=ns.board_id,
            )
    except Exception as e:  # noqa: BLE001 -- malformed input never passes
        r = {
            "status": "REVIEW",
            "checks_completed": [],
            "metrics": {},
            "sha256": {},
            "findings": [{"rule": "E00", "level": "REVIEW", "message": str(e)}],
        }
    mode = "fab" if ns.fab_only else "full" if ns.policy else "cad"
    r["environment"] = environment
    r["mode"] = mode
    metrics = r["metrics"].get("cad", r["metrics"])
    target = ns.folder.resolve()
    if mode == "cad" and target.is_dir() and metrics.get("board_file"):
        target = target / metrics["board_file"]
    # Do not expose private absolute paths in reports.
    scope = [mode, str(target), metrics.get("board_uuid"), r["sha256"].get("cad_policy")]
    r["project_key"] = hashlib.sha256(json.dumps(scope).encode()).hexdigest()
    if r["status"] != "PASS":
        r["notice"] = NOTICE
        if ns.model in cad.MODEL_HINTS:
            r["model_hint"] = cad.MODEL_HINTS[ns.model]
    if ns.previous and r["status"] != "PASS":
        try:
            last = strict_json(ns.previous)
            def blockers(report):
                return {(x["rule"], x["message"]) for x in report["findings"]
                        if x["level"] == "BLOCK" and x["rule"] != "E19"}

            repeated = {rule for rule, _ in blockers(last) & blockers(r)}
            if (
                repeated
                and last.get("project_key") == r["project_key"]
                and r["sha256"].get("policy")
                and r["sha256"].get("policy") == last["sha256"].get("policy")
            ):
                r["status"] = "ESCALATE"
                r["findings"].append(
                    {
                        "level": "BLOCK",
                        "rule": "E19",
                        "message": "同工程、策略和问题再次触发 "
                        + ", ".join(sorted(repeated))
                        + "。停止自动修改，交独立复核或提脱敏 PR。",
                    }
                )
        except (OSError, ValueError, TypeError, KeyError) as err:
            r["findings"].append(
                {
                    "level": "REVIEW",
                    "rule": "E20",
                    "message": "历史记录无效 " + str(err),
                }
            )
    print(
        json.dumps(r, ensure_ascii=False, indent=2)
        if ns.format == "json"
        else markdown(r)
    )
    return {"PASS": 0, "BLOCK": 1, "REVIEW": 2, "ESCALATE": 3}[r["status"]]
