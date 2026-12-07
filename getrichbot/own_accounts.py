"""Household bank accounts, in one place.

`OWN_ACCOUNT_LAST4S` is a comma-separated list of account last-4s. One value is
one bank account, not a credit card. `OWN_ACCOUNT_NAMES` is a comma-separated
list of the full names the banks print. A party matches a name only when the
whole name is the same, ignoring case and extra spaces. `OWN_MOBILE_LAST4S` is
optional. It is the last 4 digits after `MOBILE ending` on a PayNow name the
bank has masked. Nothing here is a real account number or a real name.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass


LOGGER = logging.getLogger(__name__)
_SPLIT = re.compile(r"[,;\s]+")
_WARNED = False
BLANK_OWN_ACCOUNTS_WARNING = (
    "OWN_ACCOUNT_LAST4S and OWN_ACCOUNT_NAMES are both blank. "
    "Transfers between the household's own accounts will be logged. "
    "Set those two variables to skip them."
)


@dataclass(frozen=True)
class HouseholdAccounts:
    last4s: frozenset[str]
    names: frozenset[str]
    mobiles: frozenset[str]

    def owns(self, name: str, account_last4s: tuple[str, ...], mobile_last4s: tuple[str, ...] = ()) -> bool:
        if any(item in self.last4s for item in account_last4s):
            return True
        if any(item in self.mobiles for item in mobile_last4s):
            return True
        folded = " ".join((name or "").casefold().split())
        return bool(folded) and folded in self.names


def household_accounts(last4s_raw: str = "", names_raw: str = "", mobiles_raw: str = "") -> HouseholdAccounts:
    return HouseholdAccounts(_last4s(last4s_raw), _names(names_raw), _last4s(mobiles_raw))


def warn_if_own_accounts_blank(last4s_raw: str, names_raw: str) -> None:
    """One startup warning when both household lists are blank. Later calls stay quiet."""
    global _WARNED
    if (last4s_raw or "").strip() or (names_raw or "").strip():
        return
    if _WARNED:
        return
    _WARNED = True
    LOGGER.warning("%s", BLANK_OWN_ACCOUNTS_WARNING)


def reset_own_account_warning() -> None:
    global _WARNED
    _WARNED = False


def _last4s(raw: str) -> frozenset[str]:
    found: list[str] = []
    for part in _SPLIT.split((raw or "").strip()):
        if not part:
            continue
        digits = re.sub(r"\D", "", part)
        if len(digits) < 4:
            continue
        value = digits[-4:]
        if value not in found:
            found.append(value)
    return frozenset(found)


def _names(raw: str) -> frozenset[str]:
    found: list[str] = []
    for part in (raw or "").split(","):
        cleaned = " ".join(part.split()).casefold()
        if cleaned and cleaned not in found:
            found.append(cleaned)
    return frozenset(found)
