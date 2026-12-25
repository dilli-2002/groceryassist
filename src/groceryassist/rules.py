"""Store rules used by the code. The files in policies/ explain them to customers.

tests/test_policies.py fails if the two disagree. The database also enforces the
refund limit, so changing it here needs a migration too.
"""

from decimal import Decimal
from zoneinfo import ZoneInfo

STORE_TZ = ZoneInfo("Australia/Melbourne")

AUTOMATIC_REFUND_LIMIT = Decimal(50)  # refunds of this much or more need a person

REFUND_HOURS = 48  # how long after delivery a customer can ask

LATE_REFUND_RATE = Decimal("0.10")  # share of the order total
LATE_REFUND_MINIMUM = Decimal(1)

SLOT_HOURS = 2
SLOT_STARTS = (7, 9, 11, 13, 15, 17, 19)
MAX_DAYS_AHEAD = 4
