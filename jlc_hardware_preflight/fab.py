"""JLC China FR4, conventional through holes. All geometry in mm."""

from collections import Counter

from shapely import LineString, Point, STRtree, prepare, union_all
from shapely.ops import nearest_points

from .gerber import outline, read_zip, require


def limits(order):
    require(
        order["material"] == "FR4"
        and order["process"] == "through"
        and order["edge"] == "routed",
        "仅支持 FR4 机械通孔、普通锣边单板",
    )
    n = order["layers"]
    require(type(n) is int and n in range(2, 21, 2), "仅支持 2–20 偶数层")
    require(order["finish"] in ("ENIG", "OSP", "HASL", "LF-HASL"), "表面处理未知")
    require(order["via"] in ("POFV", "standard"), "需明确过孔工艺")
    require(order["assembly"] in ("top", "both", "none"), "贴片面未知")
    require(
        type(order["thickness"]) in (int, float) and 0 < order["thickness"] < 100,
        "板厚必须为正，单位 mm",
    )
    oz = order["copper_oz"]
    require(type(oz) in (int, float) and oz in (1, 2), "只覆盖 1 oz 或 2 oz 成品铜厚")
    return {(True, 1): 0.10, (False, 1): 0.09, (True, 2): 0.16, (False, 2): 0.15}[
        n == 2, oz
    ]


def order_check(a):
    o = a.cfg["order"]
    w = limits(o)
    t = o["thickness"]
    if t < 0.4 or t > 4.8:
        a.fail("F01", f"板厚 {t} mm 超出 0.4–4.8 mm")
    if (o["layers"] >= 6 or t <= 0.4) and "HASL" in o["finish"]:
        a.fail("F02", "六层及以上或板厚 ≤0.4 mm 不做喷锡，改选可用表面处理并重新确认")
    if o["layers"] >= 6 and o["via"] != "POFV":
        a.need("F19", "六层及以上默认盖帽，核实非默认工艺")
    a.stats.update(
        layers=o["layers"], min_line_gap_mm=w, finish=o["finish"], via=o["via"]
    )


def gap(shapes):
    # Distinct connected islands only. Bridges within one island require independent net proof.
    merged = union_all(shapes)
    islands = list(getattr(merged, "geoms", [merged]))
    if len(islands) < 2:
        return None
    tree = STRtree(islands)
    pairs, ds = tree.query_nearest(islands, exclusive=True, return_distance=True)
    idx = ds.argmin()
    i, j = pairs[:, idx]
    p = nearest_points(islands[i], islands[j])[0]
    return float(ds[idx]), (p.x, p.y)


def drill_check(a, holes, board, layers):
    pth = holes.get("pth", [])
    vias = holes.get("via", [])
    require(pth or holes.get("npth"), "无钻孔信息，需复核无孔板或缺文件")
    require(not Counter(vias) - Counter(pth), "Via 文件不是 PTH 的子集")
    require(len(vias) == len(set(vias)), "Via 清单重复")
    if pth and not vias:
        a.need("F11", "需要独立 Via 子表以区分过孔和插件孔")
    allholes = pth + holes.get("npth", [])
    via = set(vias)
    a.stats.update(
        vias=len(vias), pth_other=len(pth) - len(vias), npth=len(allholes) - len(pth)
    )
    centers = []
    minimum = 1e10
    for k, (d, xy) in enumerate(allholes):
        p = Point(xy) if len(xy) == 2 else LineString([xy[:2], xy[2:]])
        if not board.covers(p.buffer(d / 2)):
            a.fail("F12", f"孔或槽超出板框 {xy}")
        if d < 0.15 or d > 6.3:
            a.need("F13", f"钻径 {d} mm 超常规 0.15–6.3，特殊微孔/扩孔需确认 {xy}")
        isvia = (d, xy) in via
        if isvia and a.cfg["order"]["via"] == "POFV" and not 0.15 <= d <= 0.55:
            a.fail("F14", f"POFV 孔径 {d} mm 不在 0.15–0.55 {xy}")
        centers.append(p)
    tree = STRtree(centers)
    maxd = max(d for d, _ in allholes)
    for k, (d, xy) in enumerate(allholes):
        for j in tree.query(
            centers[k], predicate="dwithin", distance=d / 2 + maxd / 2 + 1
        ):
            if k <= j:
                continue
            d2, xy2 = allholes[j]
            dist = centers[k].distance(centers[j]) - (d + d2) / 2
            both = (d, xy) in via and (d2, xy2) in via
            if both:
                minimum = min(minimum, dist)
            if dist < -0.00001 or (both and dist < 0.2 - 0.00001):
                a.fail(
                    "F15", f"孔重叠或过孔孔边 <0.20 mm，实测 {dist:.5f} mm {xy} / {xy2}"
                )
            elif (
                not both
                and k < len(pth)
                and (d, xy) not in via
                and (d2, xy2) not in via
                and dist < 0.45 - 0.00001
            ):
                a.need(
                    "F16",
                    f"金属化非 Via 孔距 {dist:.5f} mm <0.45，核实插件孔分类 {xy} / {xy2}",
                )
    if minimum < 1e9:
        a.stats["via_gap_min_in_search_mm"] = round(minimum, 6)
    if vias:
        for name in ("GTL", "GBL"):
            flashes = layers[name].flashes
            tree = STRtree(flashes)
            for d, xy in vias:
                p = Point(xy)
                if not any(
                    flashes[i].covers(p.buffer((d + 0.1) / 2 - 0.0001, 64))
                    for i in tree.query(p)
                ):
                    a.need(
                        "F17",
                        f"{name} {xy} 未找到足够的单个闪绘焊盘，外径需 ≥{d + 0.1:.3f} mm，复核合并铜",
                    )
        if a.cfg["order"]["via"] != "POFV":
            for name in ("GTP", "GBP", "GTS", "GBS"):
                if name not in layers:
                    continue
                tree = STRtree(layers[name].shapes)
                for d, xy in vias:
                    if len(tree.query(Point(xy).buffer(d / 2), predicate="intersects")):
                        a.need(
                            "F18", f"{xy} 孔与 {name} 开口重叠，核实盘中孔和塞孔工艺"
                        )


def artwork(a):
    layers, holes = read_zip(a.file("gerber"))
    a.layers = layers
    o = a.cfg["order"]
    width = limits(o)
    expected = {"GTL", "GBL"} | {f"G{i}" for i in range(1, o["layers"] - 1)}
    actual = {k for k in layers if k in ("GTL", "GBL") or k[1:].isdigit()}
    if actual != expected:
        a.fail("F03", f"铜层不符，差异 {sorted(expected ^ actual)}")
    for name in {"GTO", "GBO", "GTS", "GBS"} - layers.keys():
        a.need("F04", name + " 缺层，确认是否有意省略")
    board = outline(layers["GKO"])
    prepare(board)
    a.board = board
    a.stats["board_bbox_mm"] = list(board.bounds)
    details = a.stats["artwork"] = {}
    for name, l in sorted(layers.items()):
        if name == "GKO":
            continue
        details[name] = info = {"features": len(l.shapes)}
        for item in l.shapes:
            if not board.covers(item) and not board.buffer(0.0002).covers(item):
                a.fail(
                    "F05",
                    f"{name} 板外图元，包围框 {tuple(round(v, 4) for v in item.bounds)}",
                )
        if l.widths:
            w, pos = min(l.widths)
            info["stroke_min_mm"] = w
            if name in actual and w + 1e-6 < width:
                a.fail("F06", f"{name} 线宽 {w} < {width} mm，起点 {pos}")
            if name in ("GTO", "GBO") and w < 0.1 - 1e-6:
                a.warn("F07", f"{name} 丝印笔画 {w} <0.10 mm，可能缺字 {pos}")
        if name not in actual:
            continue
        if not l.shapes:
            a.fail("F08", name + " 空铜层")
            continue
        dist, g = min(
            ((s.distance(board.boundary), s) for s in l.shapes), key=lambda z: z[0]
        )
        info["edge_min_mm"] = round(dist, 6)
        if dist < 0.2 - 0.0002:
            a.fail("F09", f"{name} 铜到锣边/内槽 {dist:.5f} <0.20 mm，图元 {g.bounds}")
        nearest = gap(l.shapes)
        if nearest:
            d, p = nearest
            info["island_gap_mm"] = round(d, 6)
            if d < width - 0.0002:
                a.need("F10", f"{name} 独立铜区间距 {d:.5f} <{width} mm，位置 {p}")
    if any(not layers[k].shapes for k in ("GTS", "GBS") if k in layers):
        a.need("F21", "存在空阻焊层，确认该面是否应当无开窗")
    if o["assembly"] != "none":
        for n in ("GTP", "GBP"):
            if n not in layers:
                a.need("A01", n + " 缺失，需显式空层或完整钢网")
            elif n == "GBP" and o["assembly"] == "top" and layers[n].shapes:
                a.fail("A02", "只贴顶面，GBP 存在开口")
            elif (n == "GTP" or o["assembly"] == "both") and not layers[n].shapes:
                a.fail("A03", n + " 无开口")
    drill_check(a, holes, board, layers)
    for side in ("T", "B"):
        silk = "G" + side + "O"
        mask = "G" + side + "S"
        if silk in layers and mask in layers and layers[mask].shapes:
            tree = STRtree(layers[mask].shapes)
            count = sum(
                bool(len(tree.query(g, predicate="dwithin", distance=0.14999)))
                for g in layers[silk].shapes
            )
            if count:
                a.warn(
                    "F20",
                    f"{silk} 有 {count} 个图元距阻焊开窗 <0.15 mm，可能被裁剪，复核 1 脚标记",
                )
    a.holes = holes
