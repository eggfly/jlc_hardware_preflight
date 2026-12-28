"""Direct CAD source (.kicad_pcb / .epro2) & AI-PCB hallucination preflight engine."""

from __future__ import annotations

import collections
import hashlib
import json
import math
import re
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

from shapely import LineString, Point, STRtree, box
from shapely.affinity import rotate
from shapely.ops import nearest_points

from .placement import check_placement
from .proof.loaders.design import _make_pad, parse_epru

MIL_TO_MM = 0.0254
DEFAULT_RULES_PATH = Path(__file__).resolve().parent / "rules" / "jlcpcb_capabilities.json"

MODEL_HINTS = {
    "claude": "Claude Code 专项提示：请检查是否因一次性生成脚本使用了全 passive 引脚规避 ERC、或因二维网格占满把 BTST/FB/ILIM/MCLK 阻容回退甩到了板边空位。",
    "gemini": "Google Gemini 专项提示：请确认已读取最新导出的真实 3D STEP 核对限高腔体（模组+IPEX天线叠加高度）与 Multi-Layer(12) 挖槽实体，并导出高清 PNG 做视觉终审。",
    "gpt": "OpenAI GPT/Codex 专项提示：请逐焊盘核对高密连接器公母角色与四角坐标（奇偶交错 vs U形顺排）、底部裸焊盘负压电位及 0V 电池过放冷启动状态机。",
}


def sha256_file(path: Path) -> str:
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fval(x: Any, default: float = 0.0) -> float:
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# S-expression parser & 2D geometry helpers
# ---------------------------------------------------------------------------
_TOKEN_RE = re.compile(r'\s*(?:(\()|(\))|"((?:[^"\\]|\\.)*)"|([^\s()"]+))')


def parse_sexp(text: str) -> Any:
    stack: list[list[Any]] = [[]]
    for m in _TOKEN_RE.finditer(text):
        lp, rp, qstr, atom = m.groups()
        if lp:
            new_list: list[Any] = []
            stack[-1].append(new_list)
            stack.append(new_list)
        elif rp:
            if len(stack) > 1:
                stack.pop()
        elif qstr is not None:
            stack[-1].append(qstr.replace('\\"', '"').replace("\\\\", "\\"))
        elif atom is not None:
            stack[-1].append(atom)
    return stack[0][0] if stack[0] else []


def find_children(node: list[Any], tag: str) -> list[list[Any]]:
    return [c for c in node[1:] if isinstance(c, list) and c and c[0] == tag]


def find_first(node: list[Any], tag: str) -> list[Any] | None:
    for c in node[1:]:
        if isinstance(c, list) and c and c[0] == tag:
            return c
    return None


def point_to_segment_dist(px: float, py: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    l2 = dx * dx + dy * dy
    if l2 <= 1e-12:
        return math.hypot(px - x1, py - y1)
    t = max(0.0, min(1.0, ((px - x1) * dx + (py - y1) * dy) / l2))
    return math.hypot(px - (x1 + t * dx), py - (y1 + t * dy))


def discretize_epro_arc(
    x1: float, y1: float, sweep_deg: float, x2: float, y2: float, steps: int = 6
) -> list[tuple[float, float]]:
    dx, dy = x2 - x1, y2 - y1
    chord = math.hypot(dx, dy)
    if chord < 1e-6 or abs(sweep_deg) < 1.0 or abs(sweep_deg) >= 359.0:
        return [(x2, y2)]
    theta = math.radians(sweep_deg)
    tan_half = math.tan(theta / 2.0)
    if abs(tan_half) < 1e-6:
        return [(x2, y2)]
    mx, my = (x1 + x2) / 2.0, (y1 + y2) / 2.0
    nx, ny = -dy / chord, dx / chord
    h = chord / (2.0 * tan_half)
    cx, cy = mx + h * nx, my + h * ny
    rx0, ry0 = x1 - cx, y1 - cy
    pts: list[tuple[float, float]] = []
    for k in range(1, steps + 1):
        ang = theta * (k / steps)
        ca, sa = math.cos(ang), math.sin(ang)
        pts.append((cx + rx0 * ca - ry0 * sa, cy + rx0 * sa + ry0 * ca))
    return pts


def parse_epro_path_mm(tokens: list[Any]) -> list[tuple[float, float]]:
    if not tokens:
        return []
    pts: list[tuple[float, float]] = []
    i, n = 0, len(tokens)
    while i < n:
        tok = tokens[i]
        if isinstance(tok, str):
            u = tok.upper()
            if u in ("L", "M"):
                i += 1
            elif u == "ARC":
                if i + 3 < n and pts:
                    sw = fval(tokens[i + 1])
                    ex, ey = fval(tokens[i + 2]) * MIL_TO_MM, fval(tokens[i + 3]) * MIL_TO_MM
                    pts.extend(discretize_epro_arc(pts[-1][0], pts[-1][1], sw, ex, ey))
                    i += 4
                else:
                    i += 1
            elif u == "C":
                if i + 6 < n:
                    pts.append((fval(tokens[i + 5]) * MIL_TO_MM, fval(tokens[i + 6]) * MIL_TO_MM))
                    i += 7
                else:
                    i += 1
            else:
                i += 1
        elif isinstance(tok, (int, float)) and i + 1 < n and isinstance(tokens[i + 1], (int, float)):
            pts.append((fval(tok) * MIL_TO_MM, fval(tokens[i + 1]) * MIL_TO_MM))
            i += 2
        else:
            i += 1
    return pts


def count_closed_loops(segs: list[tuple[float, float, float, float]], tol: float = 0.08) -> int:
    if not segs:
        return 0
    parent = list(range(len(segs)))

    def find(a: int) -> int:
        while parent[a] != a:
            parent[a] = parent[parent[a]]
            a = parent[a]
        return a

    for i, (ax1, ay1, ax2, ay2) in enumerate(segs):
        for j in range(i + 1, len(segs)):
            bx1, by1, bx2, by2 = segs[j]
            if (
                math.hypot(ax1 - bx1, ay1 - by1) < tol
                or math.hypot(ax1 - bx2, ay1 - by2) < tol
                or math.hypot(ax2 - bx1, ay2 - by1) < tol
                or math.hypot(ax2 - bx2, ay2 - by2) < tol
            ):
                ri, rj = find(i), find(j)
                if ri != rj:
                    parent[ri] = rj
    return len({find(i) for i in range(len(segs))})


# ---------------------------------------------------------------------------
# Board Intermediate Representation & Loaders
# ---------------------------------------------------------------------------
class BoardData:
    def __init__(self, source_path: Path, fmt: str):
        self.source_path = source_path
        self.fmt = fmt  # "kicad" | "epro2"
        self.board_uuid: str = ""
        self.pcb_doc_count: int = 1
        self.copper_layers: int = 2
        self.thickness_mm: float | None = None
        self.attachments: dict[str, str] = {}
        self.drc_findings: list[tuple[str, str]] = []
        self.incomplete: list[str] = []
        self.pad_links = 0
        self.has_stackup: bool = False
        self.vippo_configured: bool = False
        self.pad_to_mask_clearance_mm: float = 0.0
        self.tracks: list[dict[str, Any]] = []
        self.vias: list[dict[str, Any]] = []
        self.pads: list[dict[str, Any]] = []
        self.components: dict[str, dict[str, Any]] = {}
        self.outline_segs: list[tuple[float, float, float, float]] = []
        self.zones: list[dict[str, Any]] = []
        self.unconnected_drc: int | None = None
        self.missing_fp_refs: list[str] = []
        self.hold_fp_refs: list[str] = []
        self.sch_pin_types: collections.Counter[str] = collections.Counter()
        self.net_to_pins: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
        # Keep contradictory function names rather than trusting whichever document came last.
        self.pin_functions: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
        self.uncertain_nets: set[str] = set()
        self.epro_outline_closed_polys: int = 0
        self.epro_multilayer_cutouts: int = 0
        self.panel_fiducials: int = 0


def _valid_at(at):
    return bool(at and len(at) >= 3 and all(math.isfinite(fval(v, math.nan)) for v in at[1:4]))


def load_kicad_board(pcb_path: Path) -> BoardData:
    bd = BoardData(pcb_path, "kicad")
    raw = pcb_path.read_text(encoding="utf-8", errors="ignore")
    tree = parse_sexp(raw)
    if not tree or tree[0] != "kicad_pcb":
        raise ValueError(f"非法的 KiCad PCB 文件: {pcb_path}")

    layers_node = find_first(tree, "layers")
    cu_names = []
    if layers_node:
        for item in layers_node[1:]:
            if isinstance(item, list) and len(item) >= 3 and str(item[1]).endswith(".Cu"):
                cu_names.append(str(item[1]))
    bd.copper_layers = len(cu_names)

    gen = find_first(tree, "general")
    if gen:
        th = find_first(gen, "thickness")
        if th and len(th) >= 2:
            bd.thickness_mm = fval(th[1])

    setup = find_first(tree, "setup")
    if setup:
        bd.has_stackup = find_first(setup, "stackup") is not None
        pm = find_first(setup, "pad_to_mask_clearance")
        if pm and len(pm) >= 2:
            bd.pad_to_mask_clearance_mm = fval(pm[1], 0.0)
        cap = find_first(setup, "capping")
        fill = find_first(setup, "filling")
        if (cap and len(cap) >= 2 and cap[1] == "yes") or (
            fill and len(fill) >= 2 and fill[1] == "yes"
        ):
            bd.vippo_configured = True

    net_id_map: dict[str, str] = {}
    for n in find_children(tree, "net"):
        if len(n) >= 3:
            net_id_map[str(n[1])] = str(n[2])

    for g in tree[1:]:
        if not isinstance(g, list) or not g:
            continue
        tag = g[0]
        if tag == "gr_line":
            lay = find_first(g, "layer")
            if lay and len(lay) >= 2 and lay[1] == "Edge.Cuts":
                st, en = find_first(g, "start"), find_first(g, "end")
                if st and en:
                    bd.outline_segs.append((fval(st[1]), fval(st[2]), fval(en[1]), fval(en[2])))
        elif tag == "gr_arc":
            lay = find_first(g, "layer")
            if lay and len(lay) >= 2 and lay[1] == "Edge.Cuts":
                st, mid, en = find_first(g, "start"), find_first(g, "mid"), find_first(g, "end")
                if st and mid and en:
                    bd.outline_segs.append((fval(st[1]), fval(st[2]), fval(mid[1]), fval(mid[2])))
                    bd.outline_segs.append((fval(mid[1]), fval(mid[2]), fval(en[1]), fval(en[2])))
        elif tag == "gr_rect":
            lay = find_first(g, "layer")
            if lay and len(lay) >= 2 and lay[1] == "Edge.Cuts":
                st, en = find_first(g, "start"), find_first(g, "end")
                if st and en:
                    x1, y1, x2, y2 = fval(st[1]), fval(st[2]), fval(en[1]), fval(en[2])
                    bd.outline_segs.extend(
                        [(x1, y1, x2, y1), (x2, y1, x2, y2), (x2, y2, x1, y2), (x1, y2, x1, y1)]
                    )
        elif tag == "segment":
            st, en = find_first(g, "start"), find_first(g, "end")
            w = find_first(g, "width")
            lay = find_first(g, "layer")
            net = find_first(g, "net")
            if st and en:
                raw_n = str(net[1]) if net and len(net) >= 2 else ""
                net_name = net_id_map.get(raw_n, "" if raw_n == "0" else raw_n)
                bd.tracks.append(
                    {
                        "net": net_name,
                        "layer": str(lay[1]) if lay and len(lay) >= 2 else "",
                        "x1": fval(st[1]),
                        "y1": fval(st[2]),
                        "x2": fval(en[1]),
                        "y2": fval(en[2]),
                        "width": fval(w[1]) if w and len(w) >= 2 else 0.0,
                    }
                )
        elif tag == "via":
            at = find_first(g, "at")
            sz = find_first(g, "size")
            dr = find_first(g, "drill")
            net = find_first(g, "net")
            vtype = "blind" if ("blind" in g or "micro" in g) else "through"
            if at and sz and dr:
                raw_n = str(net[1]) if net and len(net) >= 2 else ""
                net_name = net_id_map.get(raw_n, "" if raw_n == "0" else raw_n)
                bd.vias.append(
                    {
                        "net": net_name,
                        "x": fval(at[1]),
                        "y": fval(at[2]),
                        "size": fval(sz[1]),
                        "drill": fval(dr[1]),
                        "via_type": vtype,
                    }
                )
        elif tag == "zone":
            zn_net = find_first(g, "net_name")
            zn_lay = find_first(g, "layer") or find_first(g, "layers")
            bd.zones.append(
                {
                    "net": str(zn_net[1]) if zn_net and len(zn_net) >= 2 else "",
                    "layer": " ".join(str(x) for x in zn_lay[1:]) if zn_lay else "",
                    "filled": find_first(g, "filled_polygon") is not None,
                    "keepout": find_first(g, "keepout") is not None,
                }
            )
        elif tag == "footprint":
            fp_name = str(g[1]) if len(g) >= 2 else ""
            lay_node = find_first(g, "layer")
            fp_layer = str(lay_node[1]) if lay_node and len(lay_node) >= 2 else "F.Cu"
            at = find_first(g, "at")
            fx = fval(at[1]) if at and len(at) >= 3 else 0.0
            fy = fval(at[2]) if at and len(at) >= 3 else 0.0
            frot = fval(at[3]) if at and len(at) >= 4 else 0.0

            ref, val = "", ""
            ref_visible = True
            for prop in find_children(g, "property"):
                if len(prop) >= 3 and prop[1] == "Reference":
                    ref = str(prop[2])
                    if ["hide", "yes"] in prop or "hide" in prop:
                        ref_visible = False
                elif len(prop) >= 3 and prop[1] == "Value":
                    val = str(prop[2])
            if not ref:
                for ft in find_children(g, "fp_text"):
                    if len(ft) >= 3 and ft[1] == "reference":
                        ref = str(ft[2])
                        if "hide" in ft:
                            ref_visible = False
                    elif len(ft) >= 3 and ft[1] == "value":
                        val = str(ft[2])

            attr_node = find_first(g, "attr")
            is_dnp = bool(attr_node and "dnp" in attr_node)
            if ref:
                bd.components[ref] = {
                    "value": val,
                    "fp": fp_name,
                    "x": fx,
                    "y": fy,
                    "rot": frot,
                    "layer": fp_layer,
                    "ref_visible": ref_visible,
                    "dnp": is_dnp,
                }
                if any(tok in fp_name.upper() for tok in ("COMPARE_ONLY", "HOLD")):
                    bd.hold_fp_refs.append(f"{ref} ({fp_name})")

            rad = math.radians(frot)
            cos_a, sin_a = math.cos(rad), math.sin(rad)
            # KiCad stores bottom-side pad positions already flipped.

            for pad in find_children(g, "pad"):
                if len(pad) < 4:
                    continue
                pin_num = str(pad[1])
                ptype = str(pad[2])
                pat = find_first(pad, "at")
                psz = find_first(pad, "size")
                players = find_first(pad, "layers")
                pnet = find_first(pad, "net")
                pdr = find_first(pad, "drill")
                pmask = find_first(pad, "solder_mask_margin")

                lx = fval(pat[1]) if pat and len(pat) >= 3 else 0.0
                ly = (fval(pat[2]) if pat and len(pat) >= 3 else 0.0)
                bx = fx + lx * cos_a + ly * sin_a
                by = fy - lx * sin_a + ly * cos_a
                pw = fval(psz[1]) if psz and len(psz) >= 3 else 0.0
                ph = fval(psz[2]) if psz and len(psz) >= 3 else 0.0
                p_rot = fval(pat[3]) if pat and len(pat) >= 4 else frot
                radius = find_first(pad, "roundrect_rratio")

                net_name = ""
                if pnet and len(pnet) >= 3:
                    net_name = str(pnet[2])
                elif pnet and len(pnet) >= 2:
                    raw_n = str(pnet[1])
                    net_name = net_id_map.get(raw_n, "" if raw_n == "0" else raw_n)

                if not (_valid_at(at) and _valid_at(pat)):
                    bd.incomplete.append(f"{ref}.{pin_num} 缺少有效坐标")
                    bd.uncertain_nets.add(net_name)
                    continue

                drill_d = 0.0
                if pdr and len(pdr) >= 2:
                    drill_d = fval(pdr[2] if pdr[1] == "oval" and len(pdr) >= 3 else pdr[1])

                bd.pads.append(
                    {
                        "ref": ref,
                        "pin": pin_num,
                        "net": net_name,
                        "x": bx,
                        "y": by,
                        "w": pw,
                        "h": ph,
                        "ptype": ptype,
                        "shape": pad[3],
                        "rotation": -p_rot,
                        "radius": min(pw, ph) * fval(radius[1]) if radius else 0.0,
                        "layers": [str(x) for x in (players[1:] if players else [])],
                        "drill": drill_d,
                        "mask_margin": (
                            fval(pmask[1])
                            if pmask and len(pmask) >= 2
                            else bd.pad_to_mask_clearance_mm
                        ),
                    }
                )
                if ref and pin_num and net_name:
                    bd.net_to_pins[net_name].append((ref, pin_num))
                    for fn in find_children(pad, "pinfunction"):
                        if len(fn) == 2 and fn[1]:
                            bd.pin_functions[ref, pin_num].add(str(fn[1]).strip().upper())

    parent = pcb_path.parent
    drc_json = parent / "drc.json"
    if drc_json.exists():
        bd.attachments[drc_json.name] = sha256_file(drc_json)
        try:
            drc = json.loads(drc_json.read_text(encoding="utf-8"))
            if not isinstance(drc, dict):
                raise ValueError
            if drc.get("source") and Path(drc["source"]).name != pcb_path.name:
                raise ValueError
            for key in ("violations", "schematic_parity"):
                entries = drc.get(key, [] if key == "schematic_parity" else None)
                if not isinstance(entries, list):
                    bd.drc_findings.append(("REVIEW", f"{key} 缺失或格式错误"))
                    continue
                for entry in entries:
                    severity = entry.get("severity") if isinstance(entry, dict) else None
                    level = {"error": "BLOCK", "warning": "WARN"}.get(severity, "REVIEW")
                    bd.drc_findings.append((level, str(entry)))
            if not isinstance(drc.get("unconnected_items"), list):
                raise ValueError
            bd.unconnected_drc = len(drc["unconnected_items"])
        except (ValueError, TypeError):
            bd.drc_findings.append(("REVIEW", "drc.json 格式无效、内容不全或来源与当前板不符"))

    xml_path = pcb_path.with_suffix(".xml")
    if xml_path.exists():
        bd.attachments[xml_path.name] = sha256_file(xml_path)
        try:
            xroot = ET.parse(xml_path).getroot()
            for comp in xroot.findall(".//components/comp"):
                cref = comp.get("ref", "")
                fp_el = comp.find("footprint")
                fp_txt = (fp_el.text or "").strip() if fp_el is not None else ""
                if cref and not fp_txt and cref not in bd.components:
                    bd.missing_fp_refs.append(cref)
            for lpart in xroot.findall(".//libparts/libpart"):
                for pin in lpart.findall(".//pins/pin"):
                    bd.sch_pin_types[pin.get("type", "unknown")] += 1
            for net_el in xroot.findall(".//nets/net"):
                nname = net_el.get("name", "")
                for nd in net_el.findall("node"):
                    pair = (nd.get("ref", ""), nd.get("pin", ""))
                    if nname and pair not in bd.net_to_pins[nname]:
                        bd.net_to_pins[nname].append(pair)
                    if nname and nd.get("pinfunction"):
                        bd.pin_functions[pair].add(nd.get("pinfunction").strip().upper())
        except ET.ParseError:
            bd.incomplete.append("XML 网表格式无效")
    else:
        for sym_file in (pcb_path.with_suffix(".kicad_sym"), pcb_path.with_suffix(".kicad_sch")):
            if not sym_file.exists():
                continue
            bd.attachments[sym_file.name] = sha256_file(sym_file)
            txt = sym_file.read_text(encoding="utf-8", errors="ignore")
            for m in re.finditer(r"\(pin\s+([a-z_]+)\s+[a-z_]+", txt):
                bd.sch_pin_types[m.group(1)] += 1

    return bd


def _symbol_functions(symbol):
    """Join live PIN attributes by parent ID, never by order or graphic position."""
    if not symbol or symbol.type != "SYMBOL":
        return {}
    fields = {pid: collections.defaultdict(set) for pid, _ in symbol.all("PIN")}
    for _, attr in symbol.all("ATTR"):
        key, value = attr.get("key"), attr.get("value")
        pin = fields.get(attr.get("parentId"))
        if pin is not None and key in ("Pin Number", "Pin Name") and value is not None:
            pin[key].add(str(value).strip().upper())
    functions = collections.defaultdict(set)
    for attrs in fields.values():
        numbers = attrs["Pin Number"]
        if len(numbers) == 1:
            functions[next(iter(numbers))].update(attrs["Pin Name"])
    return functions


def load_epro2_board(epro_path: Path, board_id: str | None = None) -> BoardData:
    bd = BoardData(epro_path, "epro2")
    if zipfile.is_zipfile(epro_path):
        with zipfile.ZipFile(epro_path) as zf:
            streams = [n for n in zf.namelist() if n.endswith((".epru", ".epcb"))]
            if not streams:
                raise ValueError(f"压缩包内未找到 .epru/.epcb 流: {epro_path}")
            text = "\n".join(zf.read(ep).decode("utf-8") for ep in streams)
    else:
        text = epro_path.read_text(encoding="utf-8")
    docs = parse_epru(text, epro_path)
    pcb_uuids = [uid for uid, doc in docs.items() if doc.type == "PCB"]
    if (board_id and board_id not in pcb_uuids) or (not board_id and len(pcb_uuids) != 1):
        raise ValueError(f"请通过 --board-id 指定唯一 PCB，可选 UUID: {pcb_uuids}")
    bd.board_uuid = board_id or pcb_uuids[0]
    pcb = docs[bd.board_uuid]
    cu_layers = 0
    phys_th_mil = 0.0
    poured_ids: set[str] = set()
    pour_id_to_idx: dict[str, int] = {}
    comp_id_to_ref: dict[str, str] = {}
    poses, feet, links, devices, bom = {}, {}, {}, {}, {}
    free_pads = []
    for (rtype, record_id), (_, b) in pcb.records.items():
        if b is None:
            continue
        if rtype == "PAD":
            free_pads.append(b)
        elif rtype == "LAYER":
            if b.get("use") and b.get("layerType") in ("TOP", "BOTTOM", "INNER", "SIGNAL", "PLANE"):
                cu_layers += 1
            elif b.get("use") and "Inner" in str(b.get("layerName", "")):
                cu_layers += 1
        elif rtype == "LAYER_PHYS":
            phys_th_mil += fval(b.get("thickness"), 0.0)
            if fval(b.get("permittivity"), 0.0) > 1.0:
                bd.has_stackup = True
        elif rtype == "LINE":
            lid = b.get("layerId")
            sx = b.get("startX")
            ex = b.get("endX")
            x1, y1 = fval(sx) * MIL_TO_MM, fval(b.get("startY")) * MIL_TO_MM
            x2, y2 = fval(ex) * MIL_TO_MM, fval(b.get("endY")) * MIL_TO_MM
            w = (fval(b.get("lineWidth")) or fval(b.get("width"))) * MIL_TO_MM
            if lid == 11:
                bd.outline_segs.append((x1, y1, x2, y2))
            elif lid in (1, 2) or (isinstance(lid, int) and 15 <= lid <= 46):
                bd.tracks.append(
                    {
                        "net": str(b.get("netName") or ""),
                        "layer": {1: "F.Cu", 2: "B.Cu"}.get(lid, f"In{lid-14}.Cu"),
                        "x1": x1,
                        "y1": y1,
                        "x2": x2,
                        "y2": y2,
                        "width": w,
                    }
                )
        elif rtype == "VIA":
            v_diam = fval(b.get("viaDiameter")) or fval(b.get("diameter"))
            bd.vias.append(
                {
                    "net": str(b.get("netName") or ""),
                    "x": fval(b.get("centerX")) * MIL_TO_MM,
                    "y": fval(b.get("centerY")) * MIL_TO_MM,
                    "size": v_diam * MIL_TO_MM,
                    "drill": fval(b.get("holeDiameter")) * MIL_TO_MM,
                    "via_type": "blind" if b.get("viaType") not in (None, "NORMAL", 0) else "through",
                }
            )
        elif rtype == "PANELIZE":
            if b.get("on"):
                hz, vz = b.get("horizontalSize") or {}, b.get("verticalSize") or {}
                if (hz.get("on") and fval(hz.get("markDiameter")) > 0) or (
                    vz.get("on") and fval(vz.get("markDiameter")) > 0
                ):
                    bd.panel_fiducials = max(bd.panel_fiducials, 4)
        elif rtype == "POUR":
            pid = str(record_id)
            pour_id_to_idx[pid] = len(bd.zones)
            bd.zones.append(
                {
                    "net": str(b.get("netName") or ""),
                    "layer": str(b.get("layerId")),
                    "filled": False,
                    "keepout": False,
                }
            )
        elif rtype == "POURED":
            raw_id = str(record_id)
            try:
                parsed = json.loads(raw_id)
                if isinstance(parsed, list) and len(parsed) >= 2:
                    if b.get("pourFill", True):
                        poured_ids.add(str(parsed[1]))
            except Exception:
                poured_ids.add(raw_id)
        elif rtype == "POLY" and b.get("layerId") == 11:
            coords = parse_epro_path_mm(b.get("path") or [])
            for p1, p2 in zip(coords, coords[1:]):
                bd.outline_segs.append((p1[0], p1[1], p2[0], p2[1]))
        elif rtype == "FILL" and b.get("layerId") == 12:
            bd.epro_multilayer_cutouts += 1
        elif rtype == "COMPONENT":
            cid = str(record_id)
            attrs = b.get("attrs") or {}
            ref = str(attrs.get("Designator") or cid)
            poses[cid] = b
            if attrs.get("Footprint"):
                feet.setdefault(cid, attrs["Footprint"])
            comp_id_to_ref[cid] = ref
            bd.components[ref] = {
                "value": str(attrs.get("Value") or attrs.get("DeviceName") or ""),
                "fp": str(attrs.get("FootprintName") or ""),
                "x": fval(b.get("x")) * MIL_TO_MM,
                "y": fval(b.get("y")) * MIL_TO_MM,
                "rot": fval(b.get("angle")),
                "layer": "F.Cu" if b.get("layerId") == 1 else "B.Cu",
                "ref_visible": True,
                "dnp": str(attrs.get("Add into BOM", "yes")).lower() in ("no", "false", "0"),
            }
        elif rtype == "ATTR":
            pid = str(b.get("parentId") or "")
            if b.get("key") == "Add into BOM":
                bom[pid] = str(b.get("value")).lower() in ("no", "false", "0")
            if b.get("key") == "Device":
                devices[pid] = b.get("value")
            if b.get("key") == "Footprint":
                feet[pid] = b.get("value")
            if b.get("key") == "Designator" and pid in comp_id_to_ref:
                old_ref = comp_id_to_ref[pid]
                new_ref = str(b.get("value") or old_ref)
                if old_ref in bd.components and new_ref != old_ref:
                    bd.components[new_ref] = bd.components.pop(old_ref)
                    comp_id_to_ref[pid] = new_ref
                if b.get("show") is False and new_ref in bd.components:
                    bd.components[new_ref]["ref_visible"] = False
        elif rtype == "PAD_NET":
            _, owner, pin, pad_id = json.loads(record_id)
            key = (owner, pad_id)
            if key in links:
                bd.incomplete.append("重复 PAD_NET")
                bd.uncertain_nets.update((links[key][1], str(b.get("padNet") or "")))
            links[key] = (str(pin), str(b.get("padNet") or ""))

    def append_pad(ref, raw, net, pose):
        pad = _make_pad(raw, net, pose)
        through = raw.get("layerId") == 12 or pad.plated_hole
        layer = "F.Cu" if pad.side == "top" else "B.Cu"
        bd.pads.append(dict(ref=ref, pin=pad.number, net=pad.net, x=pad.x, y=pad.y,
                            w=pad.w, h=pad.h, shape=pad.shape, rotation=pad.rotation,
                            ptype="thru_hole" if through else "smd", drill=pad.plated_hole or 0,
                            layers=["*.Cu" if through else layer], mask_margin=0.0))
        if net:
            bd.net_to_pins[net].append((ref, pad.number))

    bd.pad_links = len(links)
    symbol_cache = {}
    for cid, component in poses.items():
        ref = comp_id_to_ref[cid]
        device = docs.get(devices.get(cid) or (component.get("attrs") or {}).get("Device"))
        defaults = (device.meta.get("attributes") or {}) if device else {}
        if cid in bom:
            bd.components[ref]["dnp"] = bom[cid]
        if ref.startswith("U"):
            symbol_id = defaults.get("Symbol")
            if symbol_id not in symbol_cache:
                symbol_cache[symbol_id] = _symbol_functions(docs.get(symbol_id))
            for number, functions in symbol_cache[symbol_id].items():
                bd.pin_functions[ref, number].update(functions)
        fp = docs.get(feet.get(cid) or defaults.get("Footprint"))
        pads = dict(fp.all("PAD")) if fp and fp.type == "FOOTPRINT" else {}
        if not pads or component.get("layerId") not in (1, 2):
            bd.incomplete.append(f"{ref} 无封装焊盘或贴装面")
            continue
        pose = (component["x"], component["y"], fval(component.get("angle")), component["layerId"] == 2)
        for pad_id, raw in pads.items():
            pin, net = links.pop((cid, pad_id), (None, ""))
            if raw.get("num") and pin != str(raw["num"]):
                bd.incomplete.append(f"{ref} 焊盘编号与 PAD_NET 不符或关联缺失")
                bd.uncertain_nets.add(net)
            append_pad(ref, raw, net, pose)
    for raw in free_pads:
        append_pad("", raw, raw.get("netName") or "", None)
    if links:
        bd.uncertain_nets.update(net for _, net in links.values())
        bd.incomplete.append(f"{len(links)} 个 PAD_NET 缺少物理焊盘")

    for pid, idx in pour_id_to_idx.items():
        if pid in poured_ids:
            bd.zones[idx]["filled"] = True

    bd.pcb_doc_count = len(pcb_uuids)
    bd.copper_layers = cu_layers
    if phys_th_mil > 5.0:
        bd.thickness_mm = round(phys_th_mil * MIL_TO_MM, 3)
    bd.epro_outline_closed_polys = count_closed_loops(bd.outline_segs)
    return bd


# ---------------------------------------------------------------------------
# Rule Engine (JLC-001..009 + Shapely STRtree JLC-003B + AI-101..105)
# ---------------------------------------------------------------------------
POWER_NET_PAT = re.compile(
    r"^(?!.*(?:BTST|BOOT|_FB$|FB_|ILIM|_ILM$|_TS$|REXT|ALLOW|_EN$))(SYS|VSYS|VCC.*|VDD.*|VIN.*|.*_VIN$|VBAT.*|VBUS.*|.*_PWR$|\+?[1-5]V[0-9]*.*|PWR_.*|BAT_P)$",
    re.I,
)
NEGATIVE_EP_PAT = re.compile(r"(VN|VNEG|VEE|NEG)", re.I)
XTAL_RF_PAT = re.compile(r"(XTAL|_XI$|_XO$|^XI$|^XO$|_RF$|_ANT$|RF_FEED)", re.I)
DIFF_PAT = re.compile(
    r"(MIPI|CSI|DSI|DP_D\d|DP_TX\d|DP_RX\d|LVDS|PCIE|[A-Z0-9]+_D\d_[PN]$|[A-Z0-9]+_CK_[PN]$|[A-Z0-9]+_CLK_[PN]$|HDMI|USB_D[PM]|HID_D[PM])",
    re.I,
)


def evaluate_board(
    bd: BoardData, tier_cfg: dict[str, Any], ai_cfg: dict[str, Any]
) -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []

    def add(level: str, rule: str, title: str, detail: str, fix: str) -> None:
        findings.append(
            {
                "level": level,  # BLOCK | REVIEW | WARN | INFO
                "rule": rule,
                "message": f"{title} —— {detail}",
                "fix": fix,
            }
        )

    if bd.copper_layers < 2:
        add("REVIEW", "JLC-000", "未解析到有效铜层", str(bd.copper_layers), "核对层定义。")
    elif bd.copper_layers not in tier_cfg["layers"]:
        add("BLOCK", "JLC-000", "铜层数与所选档位不符", f"{bd.copper_layers} 层，档位 {tier_cfg['layers']}", "核对 --tier。")
    thickness = tier_cfg.get("board_thickness_mm")
    if thickness and bd.thickness_mm != thickness:
        add("REVIEW" if bd.thickness_mm is None else "BLOCK", "JLC-000", "板厚与档位不符或未知",
            f"{bd.thickness_mm} mm，档位 {thickness} mm", "核对叠层与 --tier。")
    for level, detail in bd.drc_findings:
        add(level, "JLC-001", "KiCad DRC", detail, "核对并重新导出同版 drc.json。")
    if bd.fmt == "kicad" and "drc.json" not in bd.attachments:
        add("WARN", "JLC-001", "未提供 drc.json", "未验证 DRC 和飞线", "导出同版 KiCad DRC。")
    if not bd.tracks and len(bd.components) > 1 and not bd.zones:
        add("REVIEW", "JLC-001", "未解析到走线和铜区", "连通性未知", "核对实际布线。")
    if bd.components and not bd.pads:
        bd.incomplete.append("未解析到物理焊盘")

    if bd.fmt == "epro2" and bd.pcb_doc_count > 1:
        add(
            "INFO",
            "JLC-000",
            f"多板 .epro2 工程（共 {bd.pcb_doc_count} 份 PCB 文档，当前检查 UUID={bd.board_uuid}）",
            "若需检查工程内另一块子板，请通过 --board-id <uuid> 显式指定。",
            "多板工程正式送审前建议按 UUID 逐板独立跑通预检。",
        )

    # JLC-001: Connectivity & Unpoured Copper Zones
    if bd.unconnected_drc and bd.unconnected_drc > 0:
        add(
            "BLOCK",
            "JLC-001",
            f"存在 {bd.unconnected_drc} 处未连通飞线 (DRC Unconnected)",
            f"drc.json 报告 {bd.unconnected_drc} 处未连通项（当前仅布 {len(bd.tracks)} 段铜线、{len(bd.vias)} 个过孔）。未 100% 连通的半成品发嘉立创必成废板。",
            "完成全部信号与电源回路布线，重灌铺铜并确认 unconnected_items == 0。",
        )
    elif len(bd.components) == 0 and len(bd.tracks) == 0:
        add(
            "BLOCK",
            "JLC-001",
            "空板骨架（0 器件、0 走线，尚未从原理图同步导入 PCB）",
            "PCB 仅含板框或叠层初始化配置，尚未导入封装与铜皮走线。",
            "在 KiCad / 嘉立创 EDA 执行『从原理图更新 PCB』并完成布局布线。",
        )
    elif len(bd.components) > 15 and len(bd.tracks) == 0:
        add(
            "BLOCK",
            "JLC-001",
            "全板 0 段走线（尚未开始布线）",
            f"板内已放置 {len(bd.components)} 个器件，但铜层线段数为 0。",
            "完成全部网表布线后再执行投板导出。",
        )

    unfilled_zones = [z for z in bd.zones if not z["keepout"] and not z["filled"]]
    if unfilled_zones:
        add(
            "BLOCK",
            "JLC-001",
            f"发现 {len(unfilled_zones)} 个未灌注实铜的覆铜区 (Unpoured Zones)",
            f"覆铜网络 {[z['net'] for z in unfilled_zones[:5]]} 无实铺铜多边形（改线后未重铺直导 Gerber 会导致电源/地网络大面积断网）。",
            "在 KiCad 按 'B' 或嘉立创 EDA 按 'Shift+B' 重灌所有覆铜并回读确认 POURED 非空。",
        )

    if bd.fmt == "epro2" and bd.epro_outline_closed_polys > 1 and bd.epro_multilayer_cutouts == 0:
        add(
            "WARN",
            "JLC-001",
            "嘉立创 EDA 板框层存在独立内框但无 Multi-Layer(12) 挖槽实体",
            f"检测到 layer 11 闭合环数 = {bd.epro_outline_closed_polys}，但 layer 12 FILL 挖槽数 = 0。嘉立创不会自动铣空纯板框内线！",
            "板内开孔（如电池窗）必须同步放置 Multi-Layer(12) SOLID FILL 挖槽区并导出 STEP 核验。",
        )

    # JLC-002: Missing & HOLD/COMPARE_ONLY Footprints
    if bd.missing_fp_refs:
        add(
            "BLOCK",
            "JLC-002",
            f"{len(bd.missing_fp_refs)} 个原理图器件缺失 PCB 物理封装",
            f"无封装位号: {', '.join(bd.missing_fp_refs)}。相关网络在 PCB 上无落脚焊盘。",
            "获取连接器/外设原厂规格书，建立精确焊盘与定位孔封装并核对正反面线序。",
        )
    if bd.hold_fp_refs:
        add(
            "BLOCK",
            "JLC-002",
            f"{len(bd.hold_fp_refs)} 个器件使用未核实占位封装 (HOLD / COMPARE_ONLY)",
            f"高风险占位封装: {', '.join(bd.hold_fp_refs[:8])}。",
            "对照当批原厂封装 CAD 图纸逐焊盘核准尺寸、中心散热盘与钢网分窗后再解除 HOLD。",
        )

    # JLC-003 & JLC-003B (Shapely STRtree Cross-Net Track Clearance):
    min_tw = fval(tier_cfg.get("min_track_width_mm"), 0.1143)
    fab_tw = fval(tier_cfg.get("fab_limit_track_width_mm"), min_tw)
    fab_clr = fval(tier_cfg.get("fab_limit_clearance_mm"), fab_tw)
    rec_pwr_w = fval(tier_cfg.get("recommended_power_width_mm"), 0.25)

    under_fab = [t for t in bd.tracks if 0 < t["width"] < fab_tw - 1e-4]
    under_rec = [t for t in bd.tracks if fab_tw - 1e-4 <= t["width"] < min_tw - 1e-4]
    thin_pwr = [
        t for t in bd.tracks if POWER_NET_PAT.match(t["net"]) and 0 < t["width"] < rec_pwr_w - 1e-4
    ]

    if under_fab:
        s0 = under_fab[0]
        add(
            "BLOCK",
            "JLC-003",
            f"{len(under_fab)} 段走线线宽低于嘉立创工艺极限 ({fab_tw} mm)",
            f"最细线段 '{s0['net']}' 仅 {s0['width']:.3f} mm @ ({s0['x1']:.1f},{s0['y1']:.1f})，板厂审核将拒单或加收特制费。",
            f"将所有信号线宽提升至 ≥ {min_tw:.4f} mm。",
        )
    elif under_rec:
        add(
            "WARN",
            "JLC-003",
            f"{len(under_rec)} 段走线窄于稳健推荐线宽 ({min_tw} mm)",
            f"最细 {min(t['width'] for t in under_rec):.3f} mm（虽在工厂极限 {fab_tw} mm 内，但良率余量偏紧）。",
            f"空间允许时优先采用 ≥ {min_tw:.4f} mm (4.5~5 mil) 常规线宽。",
        )
    if thin_pwr:
        nets_hit = sorted({t["net"] for t in thin_pwr})
        add(
            "WARN",
            "JLC-003",
            f"电源主干网络存在 {len(thin_pwr)} 段细信号线宽 (< {rec_pwr_w} mm)",
            f"涉及电源轨: {', '.join(nets_hit[:6])}（最细 {min(t['width'] for t in thin_pwr):.3f} mm），峰值负载下易产生压降。",
            f"按峰值电流加宽电源走线至 ≥ {rec_pwr_w}~0.60 mm 或改用铺铜连接。",
        )

    # Distances between geometric cores, minus the two radii. Avoid approximating
    # round caps by polygons, and keep copper on opposite layers independent.
    layers = ["F.Cu", "B.Cu"] + [f"In{i}.Cu" for i in range(1, bd.copper_layers - 1)]
    by_layer = collections.defaultdict(list)
    for t in bd.tracks:
        if t["net"] and t["width"] > 0:
            line = LineString([(t["x1"], t["y1"]), (t["x2"], t["y2"])])
            by_layer[t["layer"]].append((t["net"], line, t["width"] / 2, "走线"))
    for via in bd.vias:
        if via["net"] and via["via_type"] == "through":
            for layer in layers:
                by_layer[layer].append((via["net"], Point(via["x"], via["y"]), via["size"] / 2, "过孔"))
    for p in bd.pads:
        if p["ptype"] == "np_thru_hole":
            continue
        label = f"{p['ref']}.{p['pin']}"
        copper = [l for l in p["layers"] if l.endswith(".Cu")]
        if not copper:
            continue
        x, y, w, h = p["x"], p["y"], p["w"], p["h"]
        if min(w, h) <= 0 or p["shape"] not in {"rect", "roundrect", "circle", "oval"}:
            bd.incomplete.append(f"{label} 焊盘尺寸缺失或不支持 {p['shape']}")
            continue
        radius = min(w, h) / 2 if p["shape"] in ("oval", "circle") else p.get("radius", 0.0)
        dx, dy = w / 2 - radius, h / 2 - radius
        if not dx and not dy:
            core = Point(x, y)
        elif not dx or not dy:
            core = LineString([(x-dx, y-dy), (x+dx, y+dy)])
        else:
            core = box(x-dx, y-dy, x+dx, y+dy)
        core = rotate(core, p["rotation"], origin=(x, y))
        p["bounds"] = core.bounds
        p["rounding"] = radius
        if not p["net"]:
            continue
        for layer in layers if "*.Cu" in copper else copper:
            by_layer[layer].append((p["net"], core, radius, label))
    if bd.incomplete:
        add("REVIEW", "JLC-002", "几何或关联数据不完整", "；".join(bd.incomplete[:5]), "补齐封装和网络数据后复核。")

    clr_hits: list[str] = []
    for lay, items in by_layer.items():
        if len(items) < 2:
            continue
        tree = STRtree([item[1] for item in items])
        rmax = max(item[2] for item in items)
        for i, (net1, g1, r1, label1) in enumerate(items):
            for j in tree.query(g1, predicate="dwithin", distance=rmax + r1 + fab_clr):
                if j <= i:
                    continue
                net2, g2, r2, label2 = items[j]
                if net1 == net2:
                    continue
                dist = g1.distance(g2) - r1 - r2
                if dist < fab_clr - 1e-4:
                    pt = nearest_points(g1, g2)[0]
                    clr_hits.append(f"{lay} {label1} {net1}/{label2} {net2} 净距 {max(dist,0):.3f}mm "
                                    f"< {fab_clr}mm @({pt.x:.3f},{pt.y:.3f})")
                    if len(clr_hits) >= 8:
                        break
            if len(clr_hits) >= 8:
                break
    if clr_hits:
        add(
            "BLOCK",
            "JLC-003B",
            f"Shapely 几何引擎检出异网铜间距不足或短路（< {fab_clr} mm）",
            "违规位置: " + "；".join(clr_hits[:5]),
            f"拉开相邻异网走线间距至 ≥ {fval(tier_cfg.get('min_clearance_mm'), fab_clr):.4f} mm 并消除交叉短路。",
        )

    # JLC-004: Via Geometry & VIPPO / PTH-in-Thermal-Pad
    min_vd = fval(tier_cfg.get("min_via_drill_mm"), 0.20)
    min_vo = fval(tier_cfg.get("min_via_diameter_mm"), 0.45)
    min_ar = fval(tier_cfg.get("min_annular_ring_mm"), 0.075)
    allow_laser = bool(tier_cfg.get("laser_microvia", False))

    bad_vias = []
    blind_vias = []
    for v in bd.vias:
        ar = (v["size"] - v["drill"]) / 2.0
        if v["via_type"] != "through" and not allow_laser:
            blind_vias.append(v)
        if v["drill"] < min_vd - 1e-4 or v["size"] < min_vo - 1e-4 or ar < min_ar - 1e-4:
            bad_vias.append((v, ar))

    if blind_vias:
        add(
            "BLOCK",
            "JLC-004",
            f"当前选定常规通孔工艺，但板内包含 {len(blind_vias)} 个盲埋孔/微孔",
            "常规多层工艺不支持激光盲埋孔。",
            "改用通孔扇出，或切换 --tier jlc_hdi_1step 一阶 HDI 工艺。",
        )
    if bad_vias:
        v0, ar0 = bad_vias[0]
        add(
            "BLOCK",
            "JLC-004",
            f"{len(bad_vias)} 个过孔尺寸或孔环低于嘉立创当前档位下限",
            f"示例过孔 '{v0['net']}' @ ({v0['x']:.2f},{v0['y']:.2f}): 外径 {v0['size']:.3f} / 孔径 {v0['drill']:.3f} mm (孔环 {ar0:.3f} mm < 要求 {min_vo}/{min_vd}, 孔环 ≥{min_ar})。",
            f"统一过孔尺寸为 ≥ {min_vo}/{min_vd} mm（推荐 0.45/0.20 mm）。",
        )

    smd_pads = [
        p
        for p in bd.pads
        if p["ptype"] == "smd"
        and p["w"] > 0
        and p["h"] > 0
        and (not p["layers"] or any(lay.endswith(".Cu") for lay in p["layers"]))
    ]
    pth_in_ep = []
    for ep in [p for p in smd_pads if max(p["w"], p["h"]) >= 1.4 and p["ref"].startswith("U")]:
        for tp in bd.pads:
            if tp["ref"] == ep["ref"] and tp["ptype"] == "thru_hole" and tp["drill"] > 0:
                if abs(tp["x"] - ep["x"]) <= ep["w"] / 2 and abs(tp["y"] - ep["y"]) <= ep["h"] / 2:
                    pth_in_ep.append(f"{ep['ref']}.{ep['pin']}")
                    break
    if pth_in_ep and not bd.vippo_configured:
        add(
            "WARN",
            "JLC-004",
            f"QFN/DFN 散热焊盘内含未塞孔通孔 ({', '.join(sorted(set(pth_in_ep)))})",
            "工程设置未开启树脂塞孔电镀盖帽 (VIPPO)，SMT 回流焊时锡膏会顺孔漏光导致虚焊或背面锡珠。",
            "嘉立创 6/8 层板盘中孔免费：下单务必勾选【盘中孔：树脂塞孔+电镀盖帽】并在 Setup 开启 capping/filling。",
        )

    vip_margin = fval(tier_cfg.get("vippo_pad_margin_mm"), 0.05)
    oversize_vip = []
    for v in bd.vias:
        for p in smd_pads:
            if abs(v["x"] - p["x"]) <= p["w"] / 2 and abs(v["y"] - p["y"]) <= p["h"] / 2:
                if not tier_cfg.get("free_vippo", False):
                    oversize_vip.append(f"{p['ref']}.{p['pin']} (当前档位无免费盘中孔)")
                elif min(p["w"], p["h"]) < v["size"] + vip_margin - 1e-4:
                    oversize_vip.append(
                        f"{p['ref']}.{p['pin']} (焊盘短边 {min(p['w'], p['h']):.2f} < 孔盘+余量 {v['size'] + vip_margin:.2f}mm)"
                    )
    if oversize_vip:
        add(
            "BLOCK",
            "JLC-004",
            f"发现 {len(oversize_vip)} 处违规盘中孔（焊盘过小破盘或无塞孔工艺）",
            f"违规示例: {', '.join(oversize_vip[:5])}。",
            "盘中孔仅允许打在短边 ≥ 过孔外径+0.05mm 的焊盘内；小焊盘请拉出狗骨扇出或升级一阶激光盲孔。",
        )

    # JLC-005: 0.40mm Interior-Grid Array WLCSP / BGA HDI Cost-Cliff Detector
    pads_by_ref: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for p in smd_pads:
        if p["ref"]:
            pads_by_ref[p["ref"]].append(p)

    for ref, plist in pads_by_ref.items():
        small_pads = [p for p in plist if max(p["w"], p["h"]) <= 0.65]
        if len(small_pads) < 16:
            continue
        # Determine interior rows in footprint space. An oblique two-row
        # connector has many "interior" points in a board-aligned bounding box.
        angle = math.radians(bd.components[ref]["rot"])
        if bd.fmt == "epro2":
            angle = -angle
        c, s = math.cos(angle), math.sin(angle)
        xy = [(c*p["x"] - s*p["y"], s*p["x"] + c*p["y"]) for p in small_pads]
        xs, ys = zip(*xy)
        xmin, xmax, ymin, ymax = min(xs), max(xs), min(ys), max(ys)
        interior_balls = [(x, y) for x, y in xy
                          if xmin + 0.30 < x < xmax - 0.30 and ymin + 0.30 < y < ymax - 0.30]
        if len(interior_balls) >= 4:
            min_pitch = min(
                math.hypot(a["x"] - b["x"], a["y"] - b["y"])
                for i, a in enumerate(small_pads)
                for b in small_pads[i + 1 :]
                if math.hypot(a["x"] - b["x"], a["y"] - b["y"]) > 0.15
            )
            avg_d = sum(min(p["w"], p["h"]) for p in small_pads) / len(small_pads)
            copper_gap = min_pitch - avg_d
            need_space_for_1_trace = fab_tw + 2 * fab_clr
            if (
                min_pitch <= 0.45
                and not allow_laser
                and (copper_gap < need_space_for_1_trace or avg_d < min_vo)
            ):
                add(
                    "BLOCK",
                    "JLC-005",
                    f"{ref} 为 {min_pitch:.2f}mm 球距阵列 WLCSP/BGA，无法用嘉立创常规通孔工艺扇出！",
                    f"{ref} ({bd.components.get(ref, {}).get('value', '')}) 共 {len(small_pads)} 球（内圈 {len(interior_balls)} 球），焊盘 {avg_d:.2f}mm，球间净缝仅 {copper_gap:.2f}mm < 穿单线所需 {need_space_for_1_trace:.2f}mm 且小于机械孔盘 {min_vo:.2f}mm，必须上激光盲孔！",
                    "二选一：① 换用四周引脚 QFN 替代料立省数千元 HDI 制板费；② 切换 --tier jlc_hdi_1step 按一阶激光盲孔 HDI + 沉金投产。",
                )

    # JLC-006: Copper-to-Edge Clearance & Acute Outline Corners
    edge_min = fval(tier_cfg.get("edge_clearance_copper_mm"), 0.30)
    if bd.outline_segs:
        edge_violations = []
        for p in bd.pads:
            if p["w"] <= 0 or p["h"] <= 0 or p["ptype"] == "np_thru_hole":
                continue
            if p["layers"] and not any(lay.endswith(".Cu") for lay in p["layers"]):
                continue
            r_eff = min(p["w"], p["h"]) / 2.0
            d_edge = min(point_to_segment_dist(p["x"], p["y"], *seg) for seg in bd.outline_segs) - r_eff
            if -0.2 < d_edge < edge_min - 1e-3:
                edge_violations.append(
                    f"{p['ref']}.{p['pin']} (距板边 {max(0.0, d_edge):.3f}mm < {edge_min}mm)"
                )
        for v in bd.vias:
            d_edge = (
                min(point_to_segment_dist(v["x"], v["y"], *seg) for seg in bd.outline_segs)
                - v["size"] / 2.0
            )
            if d_edge < edge_min - 1e-3:
                edge_violations.append(
                    f"Via({v['net']}@{v['x']:.1f},{v['y']:.1f}) 距板边 {d_edge:.3f}mm"
                )
        if edge_violations:
            add(
                "BLOCK",
                "JLC-006",
                f"{len(edge_violations)} 处焊盘/过孔距板边不足 {edge_min:.2f} mm（存在铣刀切盘风险）",
                f"违规项: {', '.join(edge_violations[:6])}。",
                f"将靠边器件或过孔向板内收缩，确保焊盘/铜皮外缘距板框 ≥ {edge_min:.2f} mm。",
            )

        min_ang = fval(ai_cfg.get("min_outline_corner_angle_deg"), 88.0)
        acute_pts = []
        for i, s1 in enumerate(bd.outline_segs):
            for s2 in bd.outline_segs[i + 1 :]:
                for (ax, ay, bx, by), (cx, cy, dx, dy) in [
                    (s1, s2),
                    ((s1[2], s1[3], s1[0], s1[1]), s2),
                    (s1, (s2[2], s2[3], s2[0], s2[1])),
                    ((s1[2], s1[3], s1[0], s1[1]), (s2[2], s2[3], s2[0], s2[1])),
                ]:
                    if math.hypot(ax - cx, ay - cy) < 1e-3:
                        v1x, v1y = bx - ax, by - ay
                        v2x, v2y = dx - cx, dy - cy
                        l1, l2 = math.hypot(v1x, v1y), math.hypot(v2x, v2y)
                        if l1 > 0.8 and l2 > 0.8:
                            cos_t = max(-1.0, min(1.0, (v1x * v2x + v1y * v2y) / (l1 * l2)))
                            ang = math.degrees(math.acos(cos_t))
                            if 5.0 < ang < min_ang:
                                acute_pts.append(f"({ax:.1f},{ay:.1f})={ang:.1f}°")
        if acute_pts:
            add(
                "WARN",
                "JLC-006",
                f"板框存在尖锐转角 (< {min_ang:.0f}°): {', '.join(acute_pts[:4])}",
                "尖角易扎手、应力集中开裂，且内直角嘉立创锣刀会自然留 R0.5~R0.8 圆角。",
                "将板框外凸角倒圆 R ≥ 0.5 mm，内凹角倒圆 R ≥ 0.8 mm。",
            )

    # JLC-007: 0.4mm Fine-Pitch Solder Mask Bridge & ENIG
    ldi_min = fval(tier_cfg.get("ldi_min_solder_mask_bridge_mm"), 0.08)
    fine_pitch_ics = []
    mask_bridge_fails = []
    for ref, plist in pads_by_ref.items():
        sig_pads = [p for p in plist if p["pin"] and max(p["w"], p["h"]) < 1.2]
        if len(sig_pads) < 8:
            continue
        for i, a in enumerate(sig_pads):
            for b in sig_pads[i + 1 :]:
                if a["pin"] == b["pin"] or (a["net"] and a["net"] == b["net"]):
                    continue
                dx, dy = abs(a["x"] - b["x"]), abs(a["y"] - b["y"])
                dist_c = math.hypot(dx, dy)
                if 0.30 <= dist_c <= 0.46 and (dx < 0.06 or dy < 0.06):
                    fine_pitch_ics.append(ref)
                    if "bounds" not in a or "bounds" not in b:
                        continue
                    axis = 0 if dy < 0.06 else 1
                    mask_open = sum((p["bounds"][axis+2] - p["bounds"][axis]) / 2
                                    + p["rounding"] + p["mask_margin"] for p in (a, b))
                    web = dist_c - mask_open
                    if web < ldi_min - 1e-3:
                        mask_bridge_fails.append(
                            f"{ref} (间距{dist_c:.2f} - 阻焊窗{mask_open:.2f} = 绿油桥{web:.3f}mm < {ldi_min}mm)"
                        )
                    break
            if ref in fine_pitch_ics:
                break
    if mask_bridge_fails:
        add(
            "BLOCK",
            "JLC-007",
            "0.4mm 细间距器件阻焊桥过窄，存在嘉立创削绿油桥连锡风险",
            f"违规器件: {', '.join(sorted(set(mask_bridge_fails)))}。",
            f"将 0.4mm pitch 焊盘宽度控制在 0.20mm 且阻焊外扩设为 0~0.01mm，保留 ≥ {ldi_min}mm LDI 绿油桥。",
        )
    elif fine_pitch_ics:
        add(
            "INFO",
            "JLC-007",
            f"检测到 ≤0.45mm 细间距器件 ({', '.join(sorted(set(fine_pitch_ics))[:6])}) —— 表面处理须选沉金 (ENIG)",
            "普通喷锡 (HASL) 平整度不足，0.4mm pitch 回流焊极易桥连短路。",
            "嘉立创下单表面处理必选【沉金 1U\"】，阻焊走多层板 LDI 曝光。",
        )

    # JLC-008: Controlled Impedance Stackup
    diff_nets = [n for n in bd.net_to_pins if DIFF_PAT.search(n)]
    if diff_nets and not bd.has_stackup and bd.copper_layers >= 4:
        add(
            "WARN",
            "JLC-008",
            f"含 {len(diff_nets)} 条高速差分/视频/USB 网络，但工程未写入嘉立创阻抗叠层参数",
            f"示例高速网络: {', '.join(sorted(diff_nets)[:6])}（{bd.copper_layers} 层 {bd.thickness_mm}mm 板未配置 stackup 介电层厚度）。",
            "在嘉立创阻抗计算器锁定对应板厚官方叠层（如 JLC04161H-3313 或 8层 0.8mm 叠层）并写入差分线宽线距。",
        )

    # JLC-009: PCBA / SMT Readiness
    populated_smd = [r for r, c in bd.components.items() if not c["dnp"] and not r.startswith("TP")]
    fiducials = [
        r
        for r, c in bd.components.items()
        if "FIDUCIAL" in c["fp"].upper() or r.upper().startswith(("FID", "MARK"))
    ]
    total_fiducials = len(fiducials) + bd.panel_fiducials
    if len(populated_smd) >= 15 and total_fiducials < int(ai_cfg.get("min_fiducials_for_smt", 3)):
        add(
            "WARN",
            "JLC-009",
            f"SMT 贴片缺少光学定位点 (当前 Fiducials = {total_fiducials}，要求 ≥ 3)",
            f"板载 {len(populated_smd)} 个贴片元件且板厚 {bd.thickness_mm}mm，缺马克点与 5mm 工艺边会影响嘉立创 SMT 视觉对位及薄板过炉平整度。",
            "添加 5mm 拼板工艺边，并在对角放置至少 3~4 个 1mm 铜点 / 2mm 阻焊开窗光学定位点。",
        )

    hidden_refs = [r for r in populated_smd if not bd.components[r]["ref_visible"]]
    if populated_smd and len(hidden_refs) / max(1, len(populated_smd)) > fval(
        ai_cfg.get("max_hidden_ref_silkscreen_ratio"), 0.85
    ):
        add(
            "WARN",
            "JLC-009",
            f"{len(hidden_refs)}/{len(populated_smd)} 个元件丝印位号被全局隐藏",
            "AI 脚本常全局执行 Reference hide=yes，导致首板示波器点测与手工返修无法定位元件。",
            "恢复关键 IC、测试点、跳线与调试阻容的丝印位号并排列在阻焊面上。",
        )

    has_large_lga_mod = any(
        max(p["w"], p["h"]) >= 1.1 and len(pads_by_ref[r]) >= 50
        for r in pads_by_ref
        for p in pads_by_ref[r][:1]
    )
    if has_large_lga_mod and fine_pitch_ics:
        add(
            "WARN",
            "JLC-009",
            "同板存在大型 LGA 邮票孔/底部焊盘模组与 0.4mm 细间距 IC 的钢网厚度冲突",
            "大型邮票孔/底部焊盘无线模组通常需 0.18~0.20mm 厚钢网防虚焊，而 0.4mm QFN/WLCSP 需 0.10mm 薄钢网防连锡。",
            "首样建议按 0.10~0.12mm 薄钢网贴细间距 IC 与阻容，大型 LGA 模组后焊或定制阶梯钢网。",
        )

    # AI-101: Passive-Pin ERC Masquerade Detector
    total_sch_pins = sum(bd.sch_pin_types.values())
    if total_sch_pins >= 50:
        passive_cnt = bd.sch_pin_types.get("passive", 0) + bd.sch_pin_types.get("unspecified", 0)
        ratio = passive_cnt / total_sch_pins
        if ratio > fval(ai_cfg.get("max_passive_pin_ratio_erc"), 0.85):
            add(
                "BLOCK",
                "AI-101",
                f"检测到『全无源引脚伪造 ERC』({passive_cnt}/{total_sch_pins} = {ratio:.1%} 引脚为 passive)",
                "原理图符号未标注真实电气方向 (power_in / power_out / output / open_collector)，0 ERC 报错完全无法证明供电与电平安全！",
                "为 IC 电源脚、推挽输出、开漏脚恢复真实电气类型后重跑 ERC，并完成三态电源死锁表核签。",
            )

    # AI-102: critical passive placement and feedback topology
    findings.extend(check_placement(bd, ai_cfg))

    # AI-103: Exposed Thermal Pad 0-Via & Negative-Rail Short-Circuit Guard
    zero_via_eps = []
    neg_ep_warnings = []
    for ep in [p for p in smd_pads if min(p["w"], p["h"]) >= 1.6 and p["ref"].startswith("U")]:
        vias_in_ep = [
            v
            for v in bd.vias
            if abs(v["x"] - ep["x"]) <= ep["w"] / 2 + 0.05
            and abs(v["y"] - ep["y"]) <= ep["h"] / 2 + 0.05
        ]
        if ep["net"] == "GND" and len(vias_in_ep) == 0 and len(pth_in_ep) == 0:
            zero_via_eps.append(f"{ep['ref']}.{ep['pin']}({ep['w']:.1f}×{ep['h']:.1f}mm)")
        elif ep["net"] and ep["net"] != "GND" and NEGATIVE_EP_PAT.search(ep["net"]):
            bad_gnd_via = [v for v in vias_in_ep if v["net"] == "GND"]
            if bad_gnd_via:
                add(
                    "BLOCK",
                    "AI-103",
                    f"致命短路：{ep['ref']} 负压裸露焊盘 ({ep['net']}) 被打入了 GND 过孔！",
                    f"{ep['ref']}.{ep['pin']} 电位为 {ep['net']}（非地负压），与 GND 过孔直接短接，上电即烧毁！",
                    f"立即删除 {ep['ref']} 裸焊盘内所有 GND 过孔并添加 Keepout 隔离区。",
                )
            else:
                neg_ep_warnings.append(f"{ep['ref']}.{ep['pin']}={ep['net']}")
    if zero_via_eps:
        add(
            "WARN",
            "AI-103",
            f"{len(zero_via_eps)} 颗芯片底部 GND 散热大焊盘为 0 散热过孔",
            f"涉及芯片: {', '.join(zero_via_eps[:6])}。影响大电流/视频桥散热及内层 GND 参考回流。",
            "在 GND 裸焊盘内补充 0.20/0.45mm 接地过孔阵列，并在嘉立创勾选免费树脂塞孔+电镀盖帽。",
        )
    if neg_ep_warnings:
        add(
            "WARN",
            "AI-103",
            f"高危提醒：{', '.join(neg_ep_warnings)} 底部裸焊盘为负压网络（严禁连地！）",
            "后续补散热过孔、铺整板 GND 铜皮或装金属外壳/导热垫时一旦碰地将直接炸机。",
            "在该芯片底部焊盘添加禁止 GND 过孔与铺铜的 Keepout 规则，并在装配图注明绝缘隔离。",
        )

    # AI-104: RF & Crystal Zero-Via Discipline
    xtal_rf_vias = [v for v in bd.vias if XTAL_RF_PAT.search(v["net"])]
    if xtal_rf_vias:
        nets_v = sorted({v["net"] for v in xtal_rf_vias})
        add(
            "BLOCK",
            "AI-104",
            f"晶振或射频馈线网络违规打了 {len(xtal_rf_vias)} 颗换层过孔 ({', '.join(nets_v)})",
            "违反『主晶振 XI/XO 与 50Ω RF 天线馈线全表层、0 过孔、最短直连包地』硬规则。",
            "在空板阶段最先手工布好晶振与 RF 顶层短直线并锁定，禁止自动布线器将其挤入内层。",
        )

    # AI-105: Cold-Boot VBUS Enable Deadlock Heuristic
    vbus_allow_nets = [n for n in bd.net_to_pins if re.search(r"VBUS.*(ALLOW|EN)", n, re.I)]
    for vn in vbus_allow_nets:
        connected_refs = [r for r, _ in bd.net_to_pins[vn]]
        has_efuse_and_mcu = sum(1 for r in connected_refs if r.startswith("U")) >= 2
        only_one_resistor = [r for r in connected_refs if r.startswith("R")]
        if has_efuse_and_mcu and len(only_one_resistor) == 1:
            r_ref = only_one_resistor[0]
            r_nets = {
                n for n, plist in bd.net_to_pins.items() if any(rr == r_ref for rr, _ in plist)
            }
            if "GND" in r_nets:
                add(
                    "BLOCK",
                    "AI-105",
                    f"检测到电池 0V 亏电 USB 冷启动死锁拓扑 (网络 {vn})",
                    f"USB 输入开关使能网 '{vn}' 被 {r_ref} 默认下拉到 GND，仅靠 MCU 唤醒拉高；当单节电池 BMS 过放锁死在 0V 时，MCU 断电无法拉高 '{vn}'，外部 5V 被死死挡在充电器门外，整机永久变砖！",
                    "将输入 eFuse 的 EN 改由 VBUS 输入分压自开启（保留 5.7V OVP 钳位），依靠后级充电 IC 的 CE_N 默认上拉锁死充电，待 MCU 得电自检通过后再解锁电池充电。",
                )

    return findings


def discover_cad_file(target: Path) -> Path:
    if target.is_file():
        return target
    candidates = sorted(
        list(target.glob("*.kicad_pcb"))
        + list(target.glob("*.epro2"))
        + list(target.glob("*.epru"))
    )
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        raise ValueError(f"目录 {target} 内未找到 .kicad_pcb 或 .epro2/.epru 文件（若审查光绘目录请传 --policy）")
    raise ValueError(f"目录 {target} 内存在多份 CAD 文件 {[c.name for c in candidates]}，请直接指定具体文件路径")


def audit_cad(
    target: Path,
    *,
    tier: str = "jlc_4l_6l_standard",
    model: str = "unknown",
    board_id: str | None = None,
    rules_path: Path = DEFAULT_RULES_PATH,
) -> dict[str, Any]:
    board_file = discover_cad_file(target)
    cfg = json.loads(rules_path.read_text(encoding="utf-8"))
    if tier not in cfg["tiers"]:
        raise ValueError(f"未知的嘉立创工艺档位 {tier!r}")
    tier_cfg = cfg["tiers"][tier]
    ai_cfg = cfg["ai_layout_guardrails"]

    suffix = board_file.suffix.lower()
    if suffix == ".kicad_pcb":
        bd = load_kicad_board(board_file)
    elif suffix in (".epro2", ".epru", ".epcb"):
        bd = load_epro2_board(board_file, board_id=board_id)
    else:
        raise ValueError(f"不支持的 CAD 文件后缀 {suffix!r}（支持 .kicad_pcb / .epro2 / .epru）")

    findings = evaluate_board(bd, tier_cfg, ai_cfg)
    status = (
        "BLOCK"
        if any(i["level"] == "BLOCK" for i in findings)
        else "REVIEW"
        if any(i["level"] == "REVIEW" for i in findings)
        else "PASS"
    )
    level_rank = {"BLOCK": 0, "REVIEW": 1, "WARN": 2, "INFO": 3}
    sorted_findings = sorted(
        findings, key=lambda x: (level_rank.get(x["level"], 9), x["rule"], x["message"])
    )
    rules_hash = hashlib.sha256(
        (rules_path.read_bytes() + f"|tier={tier}".encode("utf-8"))
    ).hexdigest()

    return {
        "status": status,
        "mode": "cad",
        "tier": tier,
        "tier_label": tier_cfg["label"],
        "model": model,
        "checks_completed": ["CAD源解析"] + ([] if bd.incomplete else ["已命名网络的直线、通孔及常规焊盘净距"]),
        "coverage": {
            "pad_geometry": "REVIEW" if bd.incomplete or not bd.pads else "parsed",
            "drc": "未提供" if "drc.json" not in bd.attachments else
                   "REVIEW" if any(level == "REVIEW" for level, _ in bd.drc_findings) else "parsed",
            "clearance_exclusions": ["铜区", "圆弧", "盲埋孔", "未命名网络"],
        },
        "sha256": {
            "board": sha256_file(board_file),
            "policy": rules_hash,
            **bd.attachments,
        },
        "metrics": {
            "board_file": board_file.name,
            "format": bd.fmt,
            "board_uuid": bd.board_uuid or None,
            "copper_layers": bd.copper_layers,
            "thickness_mm": bd.thickness_mm,
            "components": len(bd.components),
            "pads": len(bd.pads),
            "pad_links": bd.pad_links,
            "tracks": len(bd.tracks),
            "vias": len(bd.vias),
            "block_count": sum(1 for x in findings if x["level"] == "BLOCK"),
            "warn_count": sum(1 for x in findings if x["level"] == "WARN"),
        },
        "findings": sorted_findings,
    }
