"""Domain vocabulary shared by models, schemas and services."""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

# Adding a currency also needs a migration that seeds its system bank and payout clearing accounts.
SUPPORTED_CURRENCIES = ('INR', 'USD')
Currency = Literal['INR', 'USD']

# A user's wallet. Its balance can never go negative.
USER_WALLET = 'user_wallet'
# The platform's settlement account at the bank, one per currency. Money enters the ledger
# through it (deposits) and leaves through it (withdrawals). Its balance is normally negative:
# that number is how much money users have placed with the platform.
SYSTEM_BANK = 'system_bank'
# Money that has left a wallet but not yet reached the user's bank (a pending payout). Its
# balance always equals the sum of pending payouts, and reconciliation checks exactly that.
PAYOUT_CLEARING = 'payout_clearing'

TransactionType = Literal['deposit', 'withdrawal', 'transfer', 'payout_settlement', 'payout_reversal']
PayoutStatus = Literal['pending', 'settled', 'failed']
Direction = Literal['debit', 'credit']

CENT = Decimal('0.01')


def format_money(amount: Decimal) -> str:
    """Render money the same way everywhere: a string with exactly two decimals."""
    return str(amount.quantize(CENT))
