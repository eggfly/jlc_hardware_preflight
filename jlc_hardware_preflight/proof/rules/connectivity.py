"""D004: the copper in the Gerber package being ordered connects exactly the nets of the design.

Why this exists (docs/pitfalls RV01, RV07-RV11): netlist-vs-layout comparison and an EDA's "all connected" both
look at the design database. The fab builds the Gerber. Real cases: copper pours missing from the export split
GND into 108 regions; stale copper after a part swap shorted two nets while every pad still had the right net name.

Method: copper islands per layer -> joined through plated holes -> each group is one conductor. Pads and vias of
the design label the groups with net names. One group with two nets is a short; one net in two groups is an open.
"""
from __future__ import annotations

from shapely import Point, STRtree

from ..core import ERROR, WARN, Context, Finding, rule

MAX_LISTED = 20


class _Groups:
    def __init__(self):
        self.parent: dict = {}

    def find(self, k):
        self.parent.setdefault(k, k)
        while self.parent[k] != k:
            self.parent[k] = self.parent[self.parent[k]]
            k = self.parent[k]
        return k

    def union(self, a, b):
        a, b = self.find(a), self.find(b)
        if a != b:
            self.parent[b] = a


@rule("D004", "Gerber copper connects exactly the design's nets (no shorts, no opens)", needs=("gerber", "drill", "design"),
      pitfalls=("RV01", "RV07", "RV08", "RV09", "RV10", "RV11"), source="geometry only")
def gerber_connectivity(ctx: Context) -> list[Finding]:
    board, design = ctx.board, ctx.design
    layers = board.copper
    trees = [STRtree(la.parts) if la.parts else None for la in layers]
    side_index = {"top": 0, "bottom": len(layers) - 1}

    def islands_at(x, y, which):
        hits = []
        for li in which:
            if trees[li] is None:
                continue
            for k in trees[li].query(Point(x, y), predicate="intersects"):
                hits.append((li, int(k)))
        return hits

    groups = _Groups()
    every = range(len(layers))
    for h in board.holes:
        if not h.plated:
            continue
        hits = islands_at(h.x, h.y, every)
        if h.slot_end is not None:
            hits += islands_at(*h.slot_end, every)
        for other in hits[1:]:
            groups.union(hits[0], other)

    points = [(v.x, v.y, v.net, every, "via") for v in design.vias if v.net]
    for comp in design.components.values():
        for p in comp.pads:
            if not p.net:
                continue
            which = every if p.plated_hole else [side_index.get(p.side, 0)]
            points.append((p.x, p.y, p.net, which, f"{comp.ref}.{p.number}"))

    nets_of_group: dict = {}
    groups_of_net: dict = {}
    where: dict = {}
    floating = []
    for x, y, net, which, name in points:
        hits = islands_at(x, y, which)
        if not hits:
            floating.append((name, x, y))
            continue
        g = groups.find(hits[0])
        for other in hits[1:]:  # a through-hole pad or via with no drill record still joins its layers
            groups.union(g, other)
            g = groups.find(g)
        where.setdefault((g, net), (name, x, y))
        nets_of_group.setdefault(g, set()).add(net)
        groups_of_net.setdefault(net, set()).add(g)
    # unions made while labelling can merge groups: normalise
    merged_nets: dict = {}
    for g, nets in nets_of_group.items():
        merged_nets.setdefault(groups.find(g), set()).update(nets)
    merged_groups = {net: {groups.find(g) for g in gs} for net, gs in groups_of_net.items()}
    loc = {(groups.find(g), net): v for (g, net), v in where.items()}

    out = []
    for g, nets in sorted(merged_nets.items(), key=lambda kv: sorted(kv[1])):
        if len(nets) > 1:
            names = sorted(nets)
            a, b = loc[(g, names[0])], loc[(g, names[1])]
            out.append(Finding("D004", ERROR, f"SHORT in the Gerber copper: nets {', '.join(names[:6])}"
                               f"{' …' if len(names) > 6 else ''} are one conductor (e.g. {a[0]} and {b[0]})",
                               ref="short:" + "+".join(names[:6]), x=b[1], y=b[2],
                               fix="design: remove the bridging copper, then re-export the Gerber"))
    for net, gs in sorted(merged_groups.items()):
        if len(gs) > 1:
            names = sorted(loc[(g, net)][0] for g in gs)
            first = min((loc[(g, net)] for g in gs), key=lambda v: v[0])
            out.append(Finding("D004", ERROR, f"OPEN in the Gerber copper: net {net} is in {len(gs)} separate pieces "
                               f"(e.g. {', '.join(names[:4])} are not joined)", ref=f"open:{net}", x=first[1], y=first[2],
                               measured=len(gs), limit=1,
                               fix="design: re-pour copper / route the net, then re-export the Gerber"))
    listed = out[:MAX_LISTED]
    if len(out) > MAX_LISTED:
        listed.append(Finding("D004", ERROR, f"{len(out) - MAX_LISTED} further shorts/opens are not listed",
                              ref=f"+{len(out) - MAX_LISTED} more"))
    if floating:
        name, x, y = floating[0]
        listed.append(Finding("D004", WARN, f"{len(floating)} pads or vias with a net have no copper under their centre "
                              f"in the Gerber (first: {name}); they were not checked", ref=f"{len(floating)} unchecked",
                              x=x, y=y, fix="check the pad shape or the export"))
    return listed
