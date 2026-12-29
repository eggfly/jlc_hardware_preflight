"""AI-102. Screen placement using actual pad pairs and the populated circuit."""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .cad import BoardData

# Keep the existing net-name hints. Pin functions also work on auto-numbered nets.
_RULES = (
    ("btst", re.compile(r"BTST|BOOT.*SW", re.I), "max_btst_cap_distance_mm", 4, "自举电容"),
    ("fb", re.compile(r"_FB$|FB_|^FB\d*$|_FB\d+$", re.I), "max_fb_resistor_distance_mm", 6, "反馈"),
    ("xtal", re.compile(r"(?:^|_)X[IO]$|XTAL", re.I), "max_xtal_distance_mm", 5, "晶振及负载"),
    ("rext", re.compile(r"REXT|ILIM|(?:^|_)(?:ILM|TS)$", re.I), "max_rext_ilim_distance_mm", 6, "精密基准"),
    ("mclk", re.compile(r"MCLK", re.I), "max_mclk_series_distance_mm", 8, "时钟匹配"),
)


def _key(pad):
    return pad["ref"], pad["pin"]


def _distance(a, b):
    return math.hypot(a["x"] - b["x"], a["y"] - b["y"])


class _Connections:
    """Index physical endpoints. A schematic-only node cannot prove a short connection."""

    def __init__(self, board: BoardData):
        self.board = board
        self.by_ref = defaultdict(list)
        self.by_net = defaultdict(list)
        self.count = Counter()
        self.nodes = defaultdict(set)
        self.dnp = {r for r, c in board.components.items() if c["dnp"]}
        for pad in board.pads:
            if pad["ref"] in self.dnp:
                continue
            self.by_ref[pad["ref"]].append(pad)
            self.count[_key(pad)] += 1
            if pad["net"]:
                self.by_net[pad["net"]].append(pad)
        for net, pins in board.net_to_pins.items():
            for key in pins:
                if key[0] not in self.dnp:
                    self.nodes[key].add(net)

    def functions(self, pad):
        return self.board.pin_functions.get(_key(pad), set())

    def consistent(self, net):
        if net in self.board.uncertain_nets:
            return False
        pads = self.by_net[net]
        expected = {k for k in self.board.net_to_pins.get(net, ()) if k[0] not in self.dnp}
        return (expected == {_key(p) for p in pads} and all(
            p["ref"] in self.board.components and p["pin"] and self.count[_key(p)] == 1
            and self.nodes[_key(p)] == {net} and len(self.functions(p)) <= 1
            for p in pads))

    def strapped_ts(self, net, controllers):
        """SLM6600 §pin 5: tying TS to VCC disables sensing. Require manual review."""
        if len(controllers) != 2 or not self.consistent(net):
            return None
        supply, sense = controllers
        ref = supply["ref"]
        if (sense["ref"] != ref or supply["pin"] != "1" or sense["pin"] != "5"
                or self.functions(supply) != {"VCC"} or self.functions(sense) != {"TS"}):
            return None
        value = self.board.components[ref].get("value", "")
        # EasyEDA may store the part name in a serialized Value object.
        if isinstance(value, str) and value.startswith("{"):
            try:
                value = json.loads(value).get("name")
            except (ValueError, RecursionError):
                return None
        return ref if value == "SLM6600" else None

    def other_net(self, pad):
        pair = self.by_ref[pad["ref"]]
        if len(pair) == 2:
            other = pair[1] if pad is pair[0] else pair[0]
            if (other["pin"] and self.count[_key(other)] == 1
                    and self.nodes[_key(other)] == {other["net"]} and other["net"] != pad["net"]):
                return other["net"]
        return None

    def unlabelled_candidates(self, net, controller):
        """When names are absent, a familiar circuit shape warrants review only."""
        peers = [p for p in self.by_net[net] if p is not controller]
        for p in peers:
            if re.fullmatch(r"[YX]\d+", p["ref"]):
                # A crystal typically has a second connection to the same IC.
                if any(q["net"] not in ("", "GND", net)
                       and any(r["ref"] == controller["ref"] for r in self.by_net[q["net"]])
                       for q in self.by_ref[p["ref"]]):
                    yield p
        if len(peers) == 2:
            a, b = sorted(peers, key=_key)
            if (re.fullmatch(r"C\d+", a["ref"]) and re.fullmatch(r"L\d+", b["ref"])
                    and self.other_net(a) == "GND"
                    and any(p["ref"] == controller["ref"] for p in self.by_net.get(self.other_net(b), ()))):
                yield a
            if self.feedback(net, controller) == "divider":
                yield from peers

    def feedback(self, net, controller):
        """Classify only simple circuits. An FB label alone never identifies an output cap."""
        peers = [p for p in self.by_net[net] if p is not controller]
        resistors = [p for p in peers if re.fullmatch(r"R\d+", p["ref"])]
        if len(resistors) == 2:
            ends = {self.other_net(p) for p in resistors}
            if len(ends) == 2 and "GND" in ends and None not in ends and "" not in ends:
                return "divider"
        if len(peers) != 2:
            return "unknown"
        cap, coil = sorted(peers, key=_key)
        if not (re.fullmatch(r"C\d+", cap["ref"]) and self.other_net(cap) == "GND"
                and re.fullmatch(r"L\d+", coil["ref"])):
            return "unknown"
        sw = self.other_net(coil)
        if not sw or sw == "GND" or len(self.by_net[sw]) != 2 or not self.consistent(sw):
            return "unknown"
        # Require an explicit FB and SW/LX pair on the same chip and channel.
        for pin in self.by_net[sw]:
            if pin["ref"] != controller["ref"]:
                continue
            fb = re.fullmatch(r"((?:[A-Z0-9]+_)*)FB(\d*)", next(iter(self.functions(controller)), ""))
            if fb and any(f"{fb[1]}{role}{fb[2]}" in self.functions(pin) for role in ("SW", "LX")):
                return "direct"
        return "unknown"


def _measure(conn, pad, controllers, kind, label, limit):
    net = pad["net"]
    ambiguous = len(controllers) != 1 or not conn.consistent(net)
    topology = None
    if kind == "fb":
        topology = "unknown" if ambiguous else conn.feedback(net, controllers[0])
        label = {"divider": "外部分压候选", "direct": "电感输出直采候选", "unknown": "反馈接法不明"}[topology]

    # Never let a nearby body conceal a distant pin. Only direct sensing can
    # dispense with the body limit, and even then it still requires review.
    measurements = []
    distances = []
    for pin in controllers:
        components = conn.board.components
        center_mm = _distance(components[pad["ref"]], components[pin["ref"]])
        pad_mm = _distance(pad, pin)
        distances.append(pad_mm if topology == "direct" else max(center_mm, pad_mm))
        measurements.append(dict(
            net=net, pin=pad["pin"], controller=pin["ref"], controller_pin=pin["pin"],
            center_mm=round(center_mm, 6), pad_mm=round(pad_mm, 6), limit_mm=limit,
            kind=kind, topology=topology,
        ))

    if distances and all(d > limit for d in distances):
        level = "BLOCK"
    elif ambiguous or topology in ("direct", "unknown"):
        level = "REVIEW"
    else:
        level = "PASS"
    if not controllers:
        label += "，缺少已装 IC 焊盘"
    elif ambiguous:
        label += "，引脚归属有歧义"
    detail = "、".join(
        f"{m['controller']}.{m['controller_pin']} 中心距 {m['center_mm']:.9g} / 焊盘距 {m['pad_mm']:.9g}"
        for m in measurements)
    if not detail:
        return level, f"{label}，{net} 脚 {pad['pin']}", []
    return level, f"{label}，{net} 脚 {pad['pin']} → {detail}（限值 {limit:g} mm）", measurements


def check_placement(board: BoardData, cfg: dict[str, Any]) -> list[dict[str, Any]]:
    """One stable finding per part, retaining both crystal pins and all candidate ICs."""
    conn = _Connections(board)
    grouped = defaultdict(list)
    for net, pads in sorted(conn.by_net.items()):
        if net == "GND":
            continue
        controllers = sorted((p for p in pads if p["ref"].startswith("U")
                              and p["ref"] in board.components), key=_key)
        functions = {f for p in controllers for f in conn.functions(p)
                     if re.fullmatch(r"[A-Z0-9_]+", f)}
        if len(controllers) == 1 and not conn.functions(controllers[0]) and not any(
                pattern.search(net) for _, pattern, *_ in _RULES):
            for pad in conn.unlabelled_candidates(net, controllers[0]):
                grouped[pad["ref"]].append(("REVIEW", f"{net} 缺少 IC 脚名，需核实功能", []))
        for kind, pattern, field, default, label in _RULES:
            if not pattern.search(net) and not any(pattern.search(f) for f in functions):
                continue
            if kind == "rext" and "TS" in functions and not pattern.search(net):
                ref = conn.strapped_ts(net, controllers)
                if ref:
                    grouped[ref].append((
                        "REVIEW", f"{net} 上 TS（5 脚）与 VCC（1 脚）直接同网，"
                        "需确认允许关闭电池温度检测，并单独复核输入去耦", []))
                    continue
            limit = float(cfg.get(field, default))
            for pad in pads:
                ref = pad["ref"]
                if ref in board.components and ref.startswith(("R", "C", "Y", "X")):
                    grouped[ref].append(_measure(conn, pad, controllers, kind, label, limit))

    findings = []
    for ref, checks in sorted(grouped.items()):
        levels = {level for level, _, _ in checks}
        if levels == {"PASS"}:
            continue
        measurements = [m for _, _, pairs in checks for m in pairs]
        measurements.sort(key=lambda m: (m["pin"], m["net"], m["controller"], m["controller_pin"], m["kind"]))
        level = "BLOCK" if "BLOCK" in levels else "REVIEW"
        details = "；".join(sorted(description for _, description, _ in checks))
        fix = "按原厂接法复核引脚、实际走线和回流路径。距离仅作布局筛查。"
        if any(m["topology"] == "direct" for m in measurements):
            fix = "请确认原厂要求直接回采输出，并复核输出电容、开关环路和回流路径。只按焊盘距判超限。"
        findings.append(dict(
            level=level, rule="AI-102", ref=ref, measurements=measurements,
            message=f"{ref} 关键器件布局{'超限' if level == 'BLOCK' else '需复核'} —— {details}",
            fix=fix,
        ))
    return findings
