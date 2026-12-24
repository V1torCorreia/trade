"""Share classes of the same company (GOOG/GOOGL, BRK.A/BRK.B, ...).

Analysing two classes of the same company costs twice the LLM calls and, if both are bought,
doubles the exposure (the per-ticker cap applied to each one). So the run and the scout
keep only one class per company. Add other pairs here if they come up.
"""

from __future__ import annotations

SHARE_CLASSES = (
    ("GOOGL", "GOOG"),    # Alphabet A / C
    ("BRK.B", "BRK.A"),   # Berkshire Hathaway
    ("FOXA", "FOX"),      # Fox Corp
    ("NWSA", "NWS"),      # News Corp
    ("UAA", "UA"),        # Under Armour
    ("Z", "ZG"),          # Zillow
    ("LBRDK", "LBRDA"),   # Liberty Broadband
    ("FWONK", "FWONA"),   # Liberty Media / Formula One
    ("BF.B", "BF.A"),     # Brown-Forman
    ("LEN", "LEN.B"),     # Lennar
    ("HEI", "HEI.A"),     # HEICO
)
_COMPANY = {sym: group[0] for group in SHARE_CLASSES for sym in group}


def company(symbol: str) -> str:
    """Company key: the first class of the pair, or the symbol itself."""
    return _COMPANY.get(symbol, symbol)


def same_company(a: str, b: str) -> bool:
    return a != b and company(a) == company(b)
