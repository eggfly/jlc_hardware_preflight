"""Cross-check physical pad positions against a separately reviewed mating map."""

import csv
import hashlib
import io
import json
import math
from collections import defaultdict
from zipfile import ZipFile

from shapely import LineString, Point, STRtree, affinity, box

from .fab import limits
from .gerber import require

MIL = 0.0254


def records(text):
    for line in text.splitlines()[1:]:
        if not line.strip():
            continue
        h, sep, v = line.partition("||")
        if v == "|":
            continue
        require(sep and v.startswith("{"), "未知 epru 记录")
        head = json.loads(h)
        yield head["type"], head.get("id"), json.loads(v.rstrip("|"))


def project(path, board_id):
    with ZipFile(path) as z:
        (f,) = [f for f in z.infolist() if f.filename.endswith(".epru")]
        require(f.file_size < 180_000_000, "epru 过大")
        text = z.read(f).decode()
    docs = {}
    for block in text.split('{"type":"DOCHEAD"')[1:]:
        head = json.loads(block.partition("\n")[0].split("||")[1].rstrip("|"))
        if head["docType"] in ("PCB", "FOOTPRINT"):
            require(head["uuid"] not in docs, "文档 UUID 重复")
            docs[head["uuid"]] = (head["docType"], block)
    boards = [
        v
        for k, (t, v) in docs.items()
        if t == "PCB" and (not board_id or board_id == k)
    ]
    require(
        len(boards) == 1,
        f"匹配到 {len(boards)} 份 PCB 文档，多板工程请在策略指定唯一 board_id",
    )
    board = boards[0]
    data = defaultdict(dict)
    for t, i, v in records(board):
        if t in (
            "COMPONENT",
            "ATTR",
            "PAD_NET",
            "LINE",
            "VIA",
            "POUR",
            "POURED",
            "ARC",
        ):
            require(i not in data[t], f"{t} 重复 ID")
            data[t][i] = v
    require(data["COMPONENT"], "空 PCB")
    return data, docs


def components(obj):
    db = obj["components"]
    require(db and isinstance(db, dict), "空网表")
    refs = {v["props"]["Designator"]: k for k, v in db.items()}
    require(len(refs) == len(db) and all(refs), "位号重复或缺失")
    return db, refs


def pins(part):
    return {k: v["net"] for k, v in part["pinInfoMap"].items()}


def netlist(a):
    # Byte-identical independent exports are valid. Aliases and hard links are not.
    if a.file("sch").samefile(a.file("pcb")):
        a.fail("D01", "原理图和 PCB 网表指向同一文件，请分别独立导出")
    sch, srefs = components(a.json("sch"))
    pcb, refs = components(a.json("pcb"))
    a.refs = refs
    a.parts = {r: pcb[k] for r, k in refs.items()}
    a.stats["components"] = len(refs)
    if srefs != refs:
        a.fail(
            "D01",
            "位号或唯一 ID 不同 "
            + str(
                sorted(
                    k for k in srefs.keys() | refs.keys() if srefs.get(k) != refs.get(k)
                )[:15]
            ),
        )
    for k in pcb.keys() & sch.keys():
        name = pcb[k]["props"]["Designator"]
        if pins(sch[k]) != pins(pcb[k]):
            a.fail("D02", name + " 原理图与 PCB 逐脚网络不一致")
        for key in (
            "Footprint",
            "Supplier Part",
            "Value",
            "Add into BOM",
            "Convert to PCB",
        ):
            if sch[k]["props"].get(key, "") != pcb[k]["props"].get(key, ""):
                (a.need if key == "Footprint" else a.fail)(
                    "D03", f"{name} {key} 不一致"
                )
    for r, part in a.cfg.get("parts", {}).items():
        props = pcb[refs[r]]["props"]
        for k, v in part.items():
            if props.get(k) != v:
                a.fail("D04", f"{r} {k} 实际 {props.get(k)}，要求 {v}")
    for r, expected in a.cfg.get("pinout", {}).items():
        got = pins(pcb[refs[r]])
        if got != {str(i): v for i, v in enumerate(expected, 1)}:
            a.fail("D05", f"{r} 与独立脚表不符，实际 {got}")
    if not a.cfg.get("pinout"):
        a.need("D05", "缺独立接口脚表，或需人工确认无接口")
    for ref, net in a.cfg.get("required_sources", {}).items():
        r, p = ref.rsplit(".", 1)
        part = a.parts.get(r, {})
        if (
            not part
            or pins(part).get(p) != net
            or any(
                part["props"].get(k) != "yes"
                for k in ("Add into BOM", "Convert to PCB")
            )
            or r in a.cfg.get("exclude", [])
        ):
            a.fail("D06", f"{ref} 无有效在装电源端点 {net}")
    if not a.cfg.get("required_sources"):
        a.need("D06", "需要声明实际电源入口及对应网络")


def row_xy(pose, pad):
    t = math.radians(pose["angle"])
    x, y = pad["centerX"], pad["centerY"]
    return (
        (pose["x"] + x * math.cos(t) - y * math.sin(t)) * MIL,
        (pose["y"] + x * math.sin(t) + y * math.cos(t)) * MIL,
    )


def valid_pair(value):
    return (
        isinstance(value, list) and len(value) == 2
        and all(type(v) in (int, float) and math.isfinite(v) for v in value)
    )


def check_anchor_coverage(a, ref, net, mapping):
    # A no-connect may still be an electrical contact. Never infer mechanical
    # tabs from an empty net or from their position at the end of a pin table.
    mechanical = a.cfg.get("mechanical_pins", {}).get(ref, [])
    require(isinstance(mechanical, list), f"{ref} 机械脚应为编号列表")
    tabs = set(mechanical)
    if len(tabs) != len(mechanical) or any(net.get(n) != "" for n in tabs):
        a.fail("D20", f"{ref} 机械脚重复、不存在或有电气网络")
    required = net.keys() - tabs
    if not required or not mapping or required - mapping.keys():
        a.need("D20", f"{ref} 缺配对坐标，未覆盖触点 {sorted(required - mapping.keys())}")
    if mapping.keys() - net.keys():
        a.fail("D20", f"{ref} 配对基准含未知脚号 {sorted(mapping.keys() - net.keys())}")


def physical(a):
    pcb, refs = components(a.json("pcb"))
    raw, docs = project(a.file("project"), a.cfg.get("board_id"))
    poses = {v["attrs"]["Unique ID"]: (k, v) for k, v in raw["COMPONENT"].items()}
    require(len(poses) == len(raw["COMPONENT"]), "PCB Unique ID 重复")
    if poses.keys() != pcb.keys():
        a.fail("D07", "epro2 与网表的唯一 ID 集合不同")
    feet = {
        v["parentId"]: v["value"]
        for v in raw["ATTR"].values()
        if v["key"] == "Footprint"
    }
    links = defaultdict(dict)
    for key, d in raw["PAD_NET"].items():
        _, owner, n, pad_id = json.loads(key)
        require(pad_id not in links[owner], "重复 PAD_NET")
        links[owner][pad_id] = (n, d["padNet"])
    a.stats["locked"] = sum(p["locked"] for _, p in poses.values())
    filled = {json.loads(k)[1] for k, v in raw["POURED"].items() if v.get("pourFill")}
    if filled != raw["POUR"].keys() or (
        "pours" in a.cfg and len(filled) != a.cfg["pours"]
    ):
        a.fail("D08", f"铺铜定义 {len(raw['POUR'])}，非空结果 {len(filled)}，检查重铺")
    locks = a.cfg.get("locks", {})
    if not locks:
        a.need("D09", "缺独立锁定件基线")
    else:
        locked = {r for r, k in refs.items() if poses[k][1]["locked"]}
        if locked != locks.keys():
            a.fail("D09", "锁定集合变化 " + str(sorted(locked ^ locks.keys())))
        for ref, (uid, x, y, angle, side) in locks.items():
            _, q = poses[refs[ref]]
            if refs[ref] != uid or any(
                abs(u - v) > 1e-4
                for u, v in zip(
                    (x, y, angle, side),
                    (q["x"] * MIL, q["y"] * MIL, q["angle"], q["layerId"]),
                )
            ):
                a.fail("D09", ref + " ID、位置、旋转或层变化")
    a.poses = poses
    locations = {}
    for ref, k in refs.items():
        owner, q = poses[k]
        if owner not in feet and q.get("footprintPrimitives"):
            a.stats["embedded_pads"] = a.stats.get("embedded_pads", 0) + 1
        elif feet[owner] != pcb[k]["props"]["Footprint"]:
            a.fail("D10", ref + " 库封装与网表不符")
        net = pins(pcb[k])
        for num, actual in links[owner].values():
            if net.get(num) != actual:
                a.fail("D11", f"{ref}.{num} 实物焊盘网络 {actual} 与网表不符")
        if set(net) != {p for p, _ in links[owner].values()}:
            a.fail("D11", ref + " 焊盘编号集合不符")
        mapping = a.cfg.get("anchors", {}).get(ref, {})
        if ref in a.cfg.get("pinout", {}):
            check_anchor_coverage(a, ref, net, mapping)
        paste = a.cfg.get("paste", {}).get(ref, {})
        if not (mapping or paste):
            continue
        pads = {}
        for t, pid, v in records(docs[feet[owner]][1]):
            if t == "PAD" and v["num"]:
                n = v["num"]
                if n in pads and (n in mapping or n in paste):
                    a.need("D20", f"{ref}.{n} 对应多个焊盘，无法唯一定位")
                pads[n] = pid, v
        if mapping:
            require(
                ref in a.cfg["pinout"] and ref in locks,
                "扣合基准必须有独立锁定和脚表 " + ref,
            )
            for n, xy in mapping.items():
                if not valid_pair(xy) or n not in pads or n not in net:
                    a.need("D20", f"{ref}.{n} 基准坐标无效或缺对应焊盘")
                    continue
                x, y = xy
                pid, p = pads[n]
                actual = (p["centerX"] * MIL, p["centerY"] * MIL)
                if (
                    not all(map(math.isfinite, actual))
                    or math.dist(actual, (x, y)) > 0.005
                    or links[owner].get(pid) != (n, net[n])
                    or p["layerId"] != 1
                    or q["layerId"] != 1
                ):
                    a.fail(
                        "D12",
                        f"{ref}.{n} 本地焊盘 {tuple(round(v, 4) for v in actual)}，扣合目标 {(x, y)} mm 或焊盘关联/面错误",
                    )
        for n, expected in paste.items():
            _, p = pads[n]
            require(
                q["layerId"] == 1 and p["layerId"] == 1 and type(expected) is bool,
                "钢网采样只支持顶层 SMD",
            )
            locations[ref + "." + n] = (q, p, expected)
    if not a.cfg.get("anchors"):
        a.need("D12", "需提供独立的配对面坐标基准")
    require(a.cfg.get("mechanical_pins", {}).keys() <= a.cfg.get("pinout", {}).keys(),
            "机械脚声明缺独立脚表")
    for section in ("paste", "anchors", "pickup_mm"):
        require(set(a.cfg.get(section, {})) <= refs.keys(), section + " 未找到指定器件")
    a.paste = locations
    a.raw = raw


def route_digest(raw, net):
    # Deliberately includes IDs and lock bits. Keep the reference outside candidate exports.
    selected = sorted(
        (t, i, v)
        for t in ("LINE", "VIA", "ARC")
        for i, v in raw.get(t, {}).items()
        if v.get("netName") == net
    )
    require(selected, net + " 缺少冻结的走线")
    return hashlib.sha256(
        json.dumps(selected, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def routes(a):
    r = a.raw
    limit = limits(a.cfg["order"])
    require(r["LINE"], "无走线")
    for net, frozen in a.cfg.get("protect", {}).items():
        if route_digest(r, net) != frozen:
            a.fail("D19", net + " 保护线路、过孔或锁定属性改变")
    a.stats["protected_routes"] = len(a.cfg.get("protect", {}))
    if r["ARC"]:
        a.need("D13", "含 ARC，直线长度不足以验证")
    lengths = defaultdict(float)
    tracks = defaultdict(list)
    for d in r["LINE"].values():
        if d["layerId"] not in (1, 2, *range(15, 45)):
            continue
        seg = LineString(
            [(d[p + "X"] * MIL, d[p + "Y"] * MIL) for p in ("start", "end")]
        )
        w = d["width"] * MIL
        if w < limit - 1e-5:
            a.fail("D13", f"{d['netName']} 线宽 {w:.5f} < {limit}")
        lengths[d["netName"]] += seg.length
        tracks[d["layerId"]].append((d["netName"], seg, w))
    for layer, items in tracks.items():
        tree = STRtree([g for _, g, _ in items])
        wmax = max(w for _, _, w in items)
        for i, (net, g, w) in enumerate(items):
            for j in tree.query(
                g, predicate="dwithin", distance=(wmax + w) / 2 + limit
            ):
                net2, g2, w2 = items[j]
                if j < i and net != net2:
                    distance = g.distance(g2) - (w + w2) / 2
                    if distance < limit - 1e-5:
                        a.fail(
                            "D14",
                            f"L{layer} {net}/{net2} 异网线距 {distance:.5f} < {limit} mm，起点 {g.coords[0]}",
                        )
    for d in r["VIA"].values():
        if (d["viaDiameter"] - d["holeDiameter"]) * MIL < 0.09999:
            a.fail("D15", d["netName"] + " 过孔内外径差 <0.10 mm")
    for name, group in a.cfg.get("lengths", {}).items():
        nets = group["nets"]
        require(math.isfinite(group["max_mm"]) and group["max_mm"] >= 0, "无效长度约束")
        require(
            len(set(nets)) >= 2 and set(nets) <= lengths.keys(), "长度组缺线 " + name
        )
        skew = max(lengths[n] for n in nets) - min(lengths[n] for n in nets)
        a.stats[name + "_line_sum_delta_mm"] = round(skew, 5)
        if skew > group["max_mm"]:
            a.fail("D16", f"{name} 平面极差 {skew:.5f} > {group['max_mm']} mm")
    if "qspi" in a.cfg["files"]:
        items = a.json("qspi")
        nets = a.cfg["lengths"]["QSPI"]["nets"]
        for n in nets:
            if abs(items[n]["sum"] - lengths[n]) > 0.001:
                a.fail("D18", n + " 报告与源线段和不一致")
        local = [items[n]["planar"] for n in nets]
        require(all(x > 0 and math.isfinite(x) for x in local), "QSPI 路径无效")
        delta = max(local) - min(local)
        a.stats["QSPI_report_planar_delta_mm"] = round(delta, 5)
        if delta > a.cfg["lengths"]["QSPI"]["max_mm"]:
            a.fail("D18", f"QSPI 路径极差 {delta:.4f} mm 超限")
    if "buses" in a.cfg["files"]:
        for name, limit in a.cfg["buses"].items():
            require(math.isfinite(limit) and limit >= 0, "无效长度约束")
            paths = a.json("buses")[name]["routes"]
            require(
                set(paths) == {"CLK", "CMD", "DAT0", "DAT1", "DAT2", "DAT3"},
                "缺少完整 SDIO 路径",
            )
            values = [v["mm"] for v in paths.values()]
            require(all(math.isfinite(x) and x > 0 for x in values), "无效长度")
            delta = max(values) - min(values)
            a.stats[name + "_report_delta_mm"] = round(delta, 5)
            if delta > limit:
                a.fail("D17", f"{name} 路径报告极差 {delta:.4f} > {limit} mm")


def table(path):
    b = path.read_bytes()
    s = b.decode("utf-16" if b.startswith((b"\xff\xfe", b"\xfe\xff")) else "utf-8-sig")
    rows = csv.DictReader(
        io.StringIO(s), delimiter="\t" if "\t" in s.splitlines()[0] else ","
    )
    out = {}
    for row in rows:
        ids = [t.strip() for t in row["Designator"].split(",")]
        if "Quantity" in row:
            require(int(row["Quantity"]) == len(ids), "BOM 数量与位号不一致")
        for ref in ids:
            require(ref and ref not in out, "空或重复位号 " + ref)
            out[ref] = row
    require(out, "空 CSV")
    return out


def assembly(a):
    if a.cfg["order"]["assembly"] == "none":
        return
    bom = table(a.file("bom"))
    cpl = table(a.file("cpl"))
    exclude = set(a.cfg.get("exclude", []))
    expected = {
        r for r, v in a.parts.items() if v["props"]["Add into BOM"] == "yes"
    } - exclude
    if not expected:
        a.need("A04", "未声明有效贴片集合")
    for t, rows in [("BOM", bom), ("CPL", cpl)]:
        if expected - rows.keys():
            a.fail("A04", f"{t} 缺件 {sorted(expected - rows.keys())}")
        if rows.keys() - expected:
            a.fail(
                "A05",
                f"{t} 含不应贴装项或多余位号 {sorted(rows.keys() - expected)}，请生成实贴版",
            )
    for ref in expected & bom.keys() & cpl.keys():
        props = a.parts[ref]["props"]
        row = bom[ref]
        pos = cpl[ref]
        for attr in ("Value", "Supplier Part"):
            if row.get(attr, "") != props.get(attr, ""):
                a.fail("A06", f"{ref} {attr} 与网表不符")
        if not row.get("Supplier Part"):
            a.need("A07", ref + " 无立创编码，核实自供料")
        x, y = (float(pos["Mid " + t].removesuffix("mm")) for t in "XY")
        require(
            all(map(math.isfinite, [x, y, float(pos["Rotation"])])), "非法 CPL 坐标"
        )
        if not a.board.covers(Point(x, y)):
            a.need("A08", ref + " 贴片中心在板外，复核坐标原点和悬边")
        side = {1: "T", 2: "B"}[a.poses[a.refs[ref]][1]["layerId"]]
        if pos["Layer"] != side or (
            side == "B" and a.cfg["order"]["assembly"] == "top"
        ):
            a.fail("A09", ref + " 贴装面不符")
        q = a.poses[a.refs[ref]][1]
        offset = a.cfg.get("pickup_mm", {}).get(ref)
        origin = (q["x"] * MIL, q["y"] * MIL)
        if offset is None:
            delta = math.dist((x, y), origin)
            if delta > 0.01:
                a.need("A13", f"{ref} CPL 中心偏离原点 {delta:.4f} mm，需独立 pickup_mm 基准")
        elif side == "T":
            require(valid_pair(offset), f"{ref} pickup_mm 需两个有限数值")
            target = row_xy(q, {"centerX": offset[0] / MIL, "centerY": offset[1] / MIL})
            delta = math.dist((x, y), target)
            if delta > 0.01:
                a.fail("A13", f"{ref} CPL 中心 {(x, y)} 与吸取基准 {target} 偏差 {delta:.4f} > 0.01 mm")
        if side == "B":
            a.need("A10", ref + " 底面旋转定义需复核")
        if (
            side == "T"
            and abs(math.remainder(float(pos["Rotation"]) - q["angle"], 360)) > 0.01
        ):
            a.need("A10", ref + " CPL 角度不同，确认零度定义")
        if not ("Ref X" in pos and "Ref Y" in pos):
            a.need("A11", ref + " 缺参考坐标")
        if "Ref X" in pos and "Ref Y" in pos:
            xy = [float(pos["Ref " + t].removesuffix("mm")) for t in "XY"]
            if (
                not all(map(math.isfinite, xy))
                or math.dist(xy, [q["x"] * MIL, q["y"] * MIL]) > 0.01
            ):
                a.need("A11", ref + " CPL 参考坐标不一致")


def stencil_pad(q, p):
    """Return the supported top pad area in board mm, never a guessed box."""
    spec = p.get("defaultPad") or {}
    w, h = (spec.get(k, 0) * MIL for k in ("width", "height"))
    if not all(math.isfinite(v) and v > 0 for v in (w, h)):
        return None
    if spec.get("padType") == "RECT" and not spec.get("radius"):
        shape = box(-w / 2, -h / 2, w / 2, h / 2)
    elif spec.get("padType") == "ELLIPSE":
        shape = affinity.scale(Point(0, 0).buffer(1, quad_segs=64), w / 2, h / 2)
    elif spec.get("padType") == "OVAL":
        dx, dy = max(w - h, 0) / 2, max(h - w, 0) / 2
        shape = LineString([(-dx, -dy), (dx, dy)]).buffer(min(w, h) / 2, quad_segs=64)
    else:
        return None
    angle = q["angle"] + (p.get("padAngle") or 0)
    return affinity.translate(affinity.rotate(shape, angle, origin=(0, 0)), *row_xy(q, p))


def paste(a):
    if a.cfg["order"]["assembly"] == "none":
        return
    openings = STRtree(a.layers["GTP"].shapes)
    checked = 0
    for pad, (q, p, expected) in a.paste.items():
        center = Point(row_xy(q, p))
        hit = len(openings.query(center, predicate="intersects")) > 0
        if hit != expected:
            a.fail("A12", f"{pad} GTP 中心开口 {hit}，预期 {expected}")
        if expected or hit:
            continue
        area = stencil_pad(q, p)
        if area is None:
            a.need("A12", f"{pad} 禁开钢网焊盘缺尺寸或形状未支持")
            continue
        checked += 1
        for i in openings.query(area):
            overlap = openings.geometries[i].intersection(area).area
            if overlap > 0:
                a.fail("A12", f"{pad} 禁开钢网焊盘与 GTP 开口重叠 {overlap:.8g} mm²")
                break
    a.stats["paste_centers"] = len(a.paste)
    a.stats["paste_forbidden_areas"] = checked
