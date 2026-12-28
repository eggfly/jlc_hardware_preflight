"""Invented placement fixtures. Coordinates only describe pad centres, not a working circuit."""
import json


def part(ref, x, y, pins, *, dnp=False):
    """KiCad test footprint with local pads (dx, dy, net, pin function)."""
    pads = []
    for i, (dx, dy, net, role) in enumerate(pins, 1):
        fn = f'(pinfunction "{role}")' if role else ''
        pads.append(f'(pad "{i}" smd rect (at {dx} {dy}) (size 0.4 0.4) '
                    f'(layers "F.Cu" "F.Mask") (net "{net}") {fn})')
    attr = "(attr smd dnp)" if dnp else "(attr smd)"
    return (f'(footprint "Demo:{ref}" (layer "F.Cu") (at {x} {y}) '
            f'(property "Reference" "{ref}") {attr} {" ".join(pads)})')


def board(*parts):
    return ('(kicad_pcb (general (thickness 1.6)) '
            '(layers (0 "F.Cu" signal) (4 "In1.Cu" signal) (6 "In2.Cu" signal) (2 "B.Cu" signal)) '
            '(gr_rect (start 0 0) (end 48 38) (layer "Edge.Cuts")) '
            '(segment (start 1 1) (end 3 1) (width 0.3) (layer "F.Cu") (net "DEMO")) '
            + ' '.join(parts) + ')\n')


def buck(*, direct=False, distance=8, offset=5, net="REG_FB", switch="SW", role="FB"):
    chip = part("U7", 15, 12, [(offset, 0, net, role), (offset, 1, "N2", switch)])
    if direct:
        return board(chip, part("C5", 15 + distance, 12, [(-0.5, 0, net, ""), (0.5, 0, "GND", "")]),
                     part("L3", 21, 15, [(0.5, 0, net, ""), (-0.5, 0, "N2", "")]))
    return board(chip, part("R5", 15 + distance, 12, [(-0.5, 0, net, ""), (0.5, 0, "GND", "")]),
                 part("R6", 19, 15, [(-0.5, 0, net, ""), (0.5, 0, "OUT", "")]))


def crystal(nets=("OSC_XI", "OSC_XO"), distance=9):
    a, b = nets
    return board(part("U7", 15, 12, [(1, 0, a, "XI"), (1, 1, b, "XO")]),
                 part("Y3", 15 + distance, 12, [(0, 0, a, ""), (0, 1, b, "")]))


def epru(*, direct=False):
    """Auto-numbered nets with deliberately shuffled symbol records."""
    lines = []

    def put(kind, uid, **kwargs):
        head = json.dumps({"type": kind, "id": uid})
        lines.append(f"{head}||{json.dumps(kwargs)}|")

    put("DOCHEAD", "", docType="SYMBOL", uuid="sym")
    roles = ((2, "REG_LX"), (1, "REG_FB")) if direct else ((2, "CLK_XO"), (1, "CLK_XI"))
    for i, fn in roles:
        put("PIN", f"slot{i}")
        for k, val in (("Pin Number", str(i)), ("Pin Name", fn)):
            put("ATTR", f"{k}{i}", parentId=f"slot{i}", key=k, value=val)
    put("DOCHEAD", "", docType="DEVICE", uuid="dev")
    put("META", "m", attributes={"Symbol": "sym", "Footprint": "fp"})
    for fp, dx in (("fp", 250 if direct else 0), ("passive", 0)):
        put("DOCHEAD", "", docType="FOOTPRINT", uuid=fp)
        for i in (1, 2):
            put("PAD", f"pad{i}", num=str(i), centerX=dx, centerY=i*40, layerId=1,
                defaultPad={"padType": "RECT", "width": 16, "height": 16})
    put("DOCHEAD", "", docType="PCB", uuid="demo")
    parts = [("U7", 100)] + ([("C5", 500), ("L3", 410)] if direct else [("Y3", 500)])
    for ref, x in parts:
        fp = "fp" if ref == "U7" else "passive"
        put("COMPONENT", ref, x=x, y=100, layerId=1, attrs={"Designator": ref, "Footprint": fp})
        if ref == "U7":
            put("ATTR", "link", parentId=ref, key="Device", value="dev")
        for i in (1, 2):
            net = "GND" if ref == "C5" and i == 2 else f"$1N90{i}"
            put("PAD_NET", json.dumps(["PAD_NET", ref, str(i), f"pad{i}"]), padNet=net)
    return "\n".join(lines) + "\n"
