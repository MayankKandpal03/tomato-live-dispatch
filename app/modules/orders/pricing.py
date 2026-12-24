# ADDED: Integer paise and whole metres keep billing independent of ETA.
from app.modules.memberships.service import BASE_FEE, EXTRA_KM_FEE, INCLUDED_METRES


def fee(metres: int, plus: bool) -> int:
    if metres < 0:
        raise ValueError("Negative distance")
    excess = max(0, metres - INCLUDED_METRES)
    return (0 if plus else BASE_FEE) + ((excess + 999) // 1000) * EXTRA_KM_FEE
