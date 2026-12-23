"""Importing this package registers every rule and attaches the pitfalls each rule guards against."""
from ..core import RULES
from . import assembly, connectivity, design, fab, policy  # noqa: F401

# rule id -> pitfall ids in docs/pitfalls/ (the real incidents behind the rule)
PITFALLS = {
    "D001": ("FP01", "FP02", "FP03", "FP04", "FP06", "ET17"),
    "D002": ("SE11",),
    "D003": ("ET22",),
    "D004": ("RV01", "RV07", "RV08", "RV09", "RV10", "RV11", "RV17"),
    "F004": ("RV06",),
    "F008": ("BO02", "BO03", "SM03", "ET23"),
    "F009": ("LP09", "RV15", "SM04"),
    "F010": ("BO14",),
    "A003": ("SM02",),
    "A004": ("BM13", "BM14"),
    "A005": ("ET02",),
    "A006": ("SM01", "SM02"),
    "A008": ("LP10", "SM07"),
    "P001": ("LP09", "RV03", "RV04"),
    "P002": ("HS10", "RV02", "RV05", "RV06"),
    "P003": ("ET02", "ET04"),
    "P004": ("RF03", "RF05", "LP05", "LP06", "LP13"),
}
for _id, _p in PITFALLS.items():
    RULES[_id].pitfalls = _p
