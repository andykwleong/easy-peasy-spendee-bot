"""Household bank accounts, in one place.

`OWN_ACCOUNT_LAST4S` is a comma-separated list of account last-4s. A row is one
account that belongs to the household. These are bank accounts, not credit cards.
The two people's names are the existing `ME_LABEL` and `WIFE_LABEL` values.
Nothing here is a real account number.
"""

from __future__ import annotations

import re
from dataclasses import dataclass


_SPLIT = re.compile(r"[,;\s]+")


@dataclass(frozen=True)
class HouseholdAccounts:
    last4s: frozenset[str]
    names: frozenset[str]

    def owns(self, name: str, last4s: tuple[str, ...]) -> bool:
        if any(item in self.last4s for item in last4s):
            return True
        folded = " ".join((name or "").casefold().split())
        if not folded:
            return False
        for label in self.names:
            if len(label) < 2:
                continue
            if re.search(rf"(?<![a-z0-9]){re.escape(label)}(?![a-z0-9])", folded):
                return True
        return False


def household_accounts(last4s_raw: str, me_label: str, wife_label: str) -> HouseholdAccounts:
    last4s: list[str] = []
    for part in _SPLIT.split((last4s_raw or "").strip()):
        digits = re.sub(r"\D", "", part)
        if len(digits) < 4:
            continue
        value = digits[-4:]
        if value not in last4s:
            last4s.append(value)
    names: list[str] = []
    for label in (me_label, wife_label):
        cleaned = " ".join((label or "").split()).casefold()
        if cleaned and cleaned not in names:
            names.append(cleaned)
    return HouseholdAccounts(frozenset(last4s), frozenset(names))
