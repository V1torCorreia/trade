"""Classes de ações da mesma empresa (GOOG/GOOGL, BRK.A/BRK.B, ...).

Analisar duas classes da mesma empresa gasta LLM a dobrar e, se as duas forem compradas,
duplica a exposição (o limite por ticker aplicava-se a cada uma). Por isso a corrida e o scout
só ficam com uma classe por empresa. Acrescenta aqui outros pares se aparecerem.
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
    """Chave da empresa: a primeira classe do par, ou o próprio símbolo."""
    return _COMPANY.get(symbol, symbol)


def same_company(a: str, b: str) -> bool:
    return a != b and company(a) == company(b)
