"""EDA001: probe local DRC capabilities without opening the user's PCB."""
from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

# An absent outline is deliberate. A version string or an empty report is not a test.
PROBE = """(kicad_pcb (version 20240108) (generator "preflight")
(layers (0 "F.Cu" signal) (31 "B.Cu" signal) (44 "Edge.Cuts" user))
(net 0 "") (net 1 "A") (net 2 "B")
(segment (start 1 2) (end 3 2) (width 0.3) (layer "F.Cu") (net 1))
(segment (start 2 1) (end 2 3) (width 0.3) (layer "F.Cu") (net 2)))
"""

TOOLS = {
    "kicad": ("kicad-cli", "/Applications/KiCad/KiCad.app/Contents/MacOS/kicad-cli",
              "/Applications/KiCad.app/Contents/MacOS/kicad-cli"),
    "easyeda": ("lceda-pro", "easyeda-pro", "/Applications/嘉立创EDA(专业版).app/Contents/MacOS/LCEDA-Pro",
                "/Applications/EasyEDA Pro.app/Contents/MacOS/EasyEDA-Pro"),
}


# Discovery hints only. A GUI executable is never evidence of working DRC.
OTHER_TOOLS = {"Altium Designer": "X2.EXE", "Cadence Allegro": "allegro",
               "OrCAD": "Capture.exe", "Autodesk EAGLE": "eagle",
               "LibrePCB": "librepcb-cli", "PADS": "powerpcb.exe"}


def candidates(root):
    # Never look for executables in the supplied design or accept commands from its TOML.
    excluded = {root.resolve(), Path.cwd().resolve()}
    found = []
    for kind, names in TOOLS.items():
        for name in names:
            if path := shutil.which(name):
                found.append((kind, Path(path)))
    if os.name == "nt":
        programs = Path(os.environ.get("ProgramFiles", r"C:\Program Files"))
        found.extend(("kicad", p) for p in sorted(programs.glob("KiCad/*/bin/kicad-cli.exe"), reverse=True))
    if adapter := os.environ.get("PREFLIGHT_DRC_ADAPTER"):
        found.append(("adapter", Path(adapter)))
    for kind, path in dict.fromkeys(found):
        if not path.is_absolute() or not path.is_file() or not os.access(path, os.X_OK):
            continue
        if any(path.is_relative_to(d) or path.resolve().is_relative_to(d) for d in excluded):
            continue
        yield kind, path.resolve()


def run(path, cwd, *args):
    return subprocess.run([str(path), *args], cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True,
                          encoding="utf-8", timeout=20, check=True).stdout


def probe(kind, path, tmp):
    if kind == "kicad":
        (tmp / "probe.kicad_pcb").write_text(PROBE, encoding="utf-8")
        run(path, tmp, "pcb", "drc", "--format", "json", "-o", "probe.json", "probe.kicad_pcb")
        data = json.loads((tmp / "probe.json").read_text(encoding="utf-8"))
        if data["source"] != "probe.kicad_pcb" or not any(
            v["type"] == "invalid_outline" and v["severity"] == "error" for v in data["violations"]
        ):
            raise ValueError("invalid DRC response")
        return "KiCad DRC · invalid_outline"
    if kind == "easyeda":
        info = json.loads(run(path, tmp, "doctor"))
        if info["ok"] is not True or not all(info["value"][k] is True for k in
                                             ("connected", "versionMatch", "resultChannel")):
            raise ValueError("editor disconnected")
        sessions = json.loads(run(path, tmp, "session", "list"))
        if sessions["ok"] is not True or not sessions["value"]:
            raise ValueError("no editor session")
        session = str(sessions["value"][0]["sessionId"])
        api = json.loads(run(path, tmp, "invoke", "--session", session, "--timeout", "4000",
                             "--code", 'return typeof eda.pcb_Drc?.check === "function";'))
        if api["ok"] is not True or api["value"] is not True:
            raise ValueError("no DRC method")
        return "EasyEDA Pro · doctor + PCB_Drc.check"
    data = json.loads(run(path, tmp, "probe"))
    if data["drc"] is not True or type(data["clean_errors"]) is not int or data["clean_errors"] != 0 or not (
        type(data["bad_errors"]) is int and data["bad_errors"] > 0 and
        isinstance(data["eda"], str) and data["eda"].strip()
    ):
        raise ValueError("adapter did not distinguish fixtures")
    return data["eda"]


def backend(path):
    return {".kicad_pcb": "kicad", ".epro2": "easyeda", ".epru": "easyeda",
            ".epcb": "easyeda", ".pcbdoc": "adapter", ".brd": "adapter",
            ".lpp": "adapter", ".pcb": "adapter"}.get(Path(path).suffix.lower(), "auto")


def project_backend(root):
    if root.is_dir():
        kinds = {backend(p) for p in root.iterdir() if p.is_file()} - {"auto"}
        if len(kinds) == 1:
            return kinds.pop()
    return "auto"


def inspect(root, requested="auto"):
    attempts = []
    for kind, path in candidates(root):
        if requested not in ("auto", kind):
            continue
        try:
            with tempfile.TemporaryDirectory() as folder:
                evidence = probe(kind, path, Path(folder))
            return {"rule": "EDA001", "backend": kind, "evidence": evidence}
        except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.SubprocessError) as exc:
            attempts.append(f"{kind}: {type(exc).__name__}")
    detail = ", ".join(attempts) or requested
    detected = [name for name, exe in OTHER_TOOLS.items() if shutil.which(exe)]
    if detected:
        detail += "；发现 " + ", ".join(detected) + "，需配置独立 DRC 适配器"
    return {"rule": "EDA001", "level": "REVIEW", "message":
            f"不符合硬件开发环境要求，未验证可用的 EDA DRC 接口（{detail}）。"
            "请安装并连接对应 EDA，再运行 jlc-preflight doctor。No usable DRC backend."}


def gate(root, requested, as_json, *, doctor=False):
    result = inspect(root, requested)
    if "level" in result:
        report = {"status": "REVIEW", "checks_completed": [], "metrics": {}, "sha256": {}, "findings": [result]}
        print(json.dumps(report, ensure_ascii=False) if as_json else "EDA001 · " + result["message"])
        return None
    if doctor:
        print(json.dumps(result, ensure_ascii=False) if as_json else "EDA001 · " + result["evidence"])
    return result
