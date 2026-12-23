"""Strict reader for EasyEDA Pro's positive MM 4.5 exports, not general RS-274X."""

import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from zipfile import ZipFile

from shapely import LineString, MultiPoint, Point, Polygon, box
from shapely.affinity import rotate, translate


def require(test, why):
    if not test:
        raise ValueError(why)


@dataclass
class Layer:
    shapes: list = field(default_factory=list)
    widths: list = field(default_factory=list)
    paths: list = field(default_factory=list)
    flashes: list = field(default_factory=list)


def aperture(kind, params, macros):
    p = [float(t) for t in params.split("X")] if params else []
    require(all(map(math.isfinite, p)), "非法光圈尺寸")
    if kind == "C" and len(p) == 1 and p[0] > 0:
        return Point(0, 0).buffer(p[0] / 2, 48), p[0]
    if kind in ("R", "Rect", "O") and len(p) == (3 if kind == "Rect" else 2):
        x, y = p[:2]
        require(min(x, y) > 0, "光圈尺寸非正")
        if kind == "O":
            a, b = (x - min(x, y)) / 2, (y - min(x, y)) / 2
            return LineString([(-a, -b), (a, b)]).buffer(min(x, y) / 2, 48), None
        if kind == "Rect":
            require(macros.get(kind) == "21,1,$1,$2,0,0,$3", "未知 Rect")
        return rotate(
            box(-x / 2, -y / 2, x / 2, y / 2), p[2] if len(p) == 3 else 0
        ), None
    if kind == "RoundRect" and len(p) == 5:
        import hashlib

        require(
            hashlib.sha256(macros[kind].encode()).hexdigest() == RR, "未知 RoundRect"
        )
        d, x, y, a, b = p
        return MultiPoint([(x, y), (a, b), (-x, -y), (-a, -b)]).convex_hull.buffer(
            d / 2, 48
        ), None
    if kind.startswith("PolygonMacro") and not p:
        m = macros[kind].split(",")
        require(m[:2] == ["4", "1"] and len(m) == 6 + 2 * int(m[2]), "多边形宏不受支持")
        v = list(map(float, m[3:-1]))
        poly = Polygon(list(zip(v[::2], v[1::2])))
        require(poly.is_valid, "无效多边形宏")
        return rotate(poly, float(m[-1]), origin=(0, 0)), None
    raise ValueError("不支持的光圈 " + kind)


RR = "4e63a5cd72d217abaa94a76cca9550d875d7ecfa80a51e21d11fb91c10c73dd1"


def arc(start, end, i, j, sign):
    x, y = start[0] + i, start[1] + j
    r = math.hypot(i, j)
    require(r > 0 and abs(math.dist(end, (x, y)) - r) < 0.001, "圆弧半径不一致")
    t = math.atan2(-j, -i)
    turn = sign * (
        (sign * (math.atan2(end[1] - y, end[0] - x) - t)) % math.tau or math.tau
    )
    n = max(2, math.ceil(abs(turn) * math.sqrt(r / 0.0008)))
    return [
        (x + r * math.cos(t + turn * k / n), y + r * math.sin(t + turn * k / n))
        for k in range(1, n)
    ] + [end]


def parse(raw):
    lines = raw.decode("utf-8-sig").strip().splitlines()
    require(
        lines[-1] == "M02*"
        and lines.count("%FSLAX45Y45*%") == lines.count("%MOMM*%") == 1,
        "只支持绝对坐标 MM 4.5 完整正片",
    )
    layer = Layer()
    macros = {}
    tools = {}
    pos = tool = region = path = None
    for line in lines[:-1]:
        if (
            not line
            or line.startswith("G04 ")
            or line in ("%FSLAX45Y45*%", "%MOMM*%", "G75*", "%LPD*%")
        ):
            continue
        if m := re.fullmatch(r"%AM(\w+)\*(.*)\*%", line):
            require(m[1] not in macros, "宏重名")
            macros[m[1]] = m[2]
            continue
        if m := re.fullmatch(r"%ADD(\d+)(\w+?)(?:,([^*]+))?\*%", line):
            key = re.match(r"%ADD(\d+)", line)[1]
            require(key == m[1] and key not in tools, "光圈标识冲突")
            tools[key] = aperture(m[2], m[3], macros)
            continue
        if m := re.fullmatch(r"G54D(\d+)\*", line):
            tool = tools[m[1]]
            continue
        if line == "G36*":
            require(region is None, "嵌套填充")
            region = []
            path = None
            continue
        if line == "G37*":
            require(
                region
                and len(region) > 3
                and math.dist(region[0], region[-1]) < 0.0001,
                "填充边界开路",
            )
            # EasyEDA uses coincident bridges in regions containing holes.
            poly = Polygon(region)
            if not poly.is_valid:
                fixed = poly.buffer(0)
                require(abs(poly.area - fixed.area) < 0.0001, "自交填充存在歧义")
                poly = fixed
            require(not poly.is_empty, "空填充")
            layer.shapes.append(poly)
            region = None
            continue
        m = re.fullmatch(
            r"G0([123])X(-?\d+)Y(-?\d+)(?:I(-?\d+)J(-?\d+))?D0([123])\*", line
        )
        require(m, "不支持光绘指令 " + line[:70])
        end = (int(m[2]) / 1e5, int(m[3]) / 1e5)
        if m[6] == "2":
            if region is not None:
                require(not region, "不支持多轮廓填充")
                region.append(end)
            else:
                path = [end]
                layer.paths.append(path)
        elif m[6] == "3":
            require(tool and region is None, "无光圈闪绘")
            geo = translate(tool[0], *end)
            layer.shapes.append(geo)
            layer.flashes.append(geo)
            path = None
        else:
            require(
                pos is not None and ((m[1] == "1") == (m[4] is None)),
                "无起点或圆弧参数错误",
            )
            pts = (
                [end]
                if m[1] == "1"
                else arc(
                    pos, end, int(m[4]) / 1e5, int(m[5]) / 1e5, 1 if m[1] == "3" else -1
                )
            )
            if region is not None:
                require(region, "填充无起点")
                region.extend(pts)
            else:
                require(tool and tool[1] and path is not None, "非圆形线或缺起点")
                path.extend(pts)
                layer.shapes.append(LineString([pos] + pts).buffer(tool[1] / 2, 32))
                layer.widths.append((tool[1], pos))
        pos = end
    require(region is None, "填充未结束")
    return layer


def outline(layer):
    require(
        layer.paths and len(layer.shapes) == len(layer.widths), "外形必须由闭合线段组成"
    )
    polys = []
    for pts in layer.paths:
        require(len(pts) >= 4 and pts[0] == pts[-1], "板框或内槽不闭合")
        p = Polygon(pts)
        require(p.is_valid and p.area > 0, "板框自交或零面积")
        polys.append(p)
    outer, *cuts = sorted(polys, key=lambda x: -x.area)
    for cut in cuts:
        require(outer.contains_properly(cut), "多板或交叠内槽不支持")
        outer = outer.difference(cut)
    return outer


def drills(raw):
    lines = raw.decode().strip().splitlines()
    require(
        "METRIC,LZ,0000.00000" in lines and "G90" in lines and lines[-1] == "M30",
        "钻孔格式需公制绝对坐标",
    )
    table = {}
    diam = None
    for l in lines[:-1]:
        if l.startswith(";") or l in (
            "",
            "M48",
            "METRIC,LZ,0000.00000",
            "%",
            "G90",
            "G05",
        ):
            continue
        if m := re.fullmatch(r"T(\d+)C(\d+\.\d+)", l):
            require(m[1] not in table and float(m[2]) > 0, "钻径异常")
            table[m[1]] = float(m[2])
        elif m := re.fullmatch(r"T(\d+)", l):
            diam = table[m[1]]
        else:
            m = re.fullmatch(
                r"X(-?\d+\.\d+)Y(-?\d+\.\d+)(?:G85X(-?\d+\.\d+)Y(-?\d+\.\d+))?", l
            )
            require(diam and m, "未知钻孔或槽 " + l[:70])
            yield (diam, tuple(float(x) for x in m.groups() if x is not None))


def read_zip(path):
    layers = {}
    holes = {}
    with ZipFile(path) as z:
        require(
            sum(f.file_size for f in z.infolist()) < 150_000_000
            and len(z.infolist()) <= 250,
            "压缩包超出范围",
        )
        for f in z.infolist():
            if f.is_dir():
                continue
            name = Path(f.filename).name.upper()
            ext = Path(name).suffix[1:]
            if ext in ("GDL", "GBA", "GTA", "GDD", "TXT", "JSON") or re.fullmatch(
                "GCL[0-9]*", ext
            ):
                continue
            if ext == "DRL":
                label = {
                    "DRILL_PTH_THROUGH.DRL": "pth",
                    "DRILL_NPTH_THROUGH.DRL": "npth",
                    "DRILL_PTH_THROUGH_VIA.DRL": "via",
                }.get(name)
                require(label and label not in holes, "重复或不支持的钻孔文件 " + name)
                holes[label] = list(drills(z.read(f)))
                continue
            require(
                re.fullmatch("G([TB][LOSP]|KO|[1-9][0-9]?)", ext) and ext not in layers,
                "未知或重名层 " + name,
            )
            try:
                layers[ext] = parse(z.read(f))
            except Exception as exc:
                raise ValueError(f"{ext} {exc}") from exc
    return layers, holes
