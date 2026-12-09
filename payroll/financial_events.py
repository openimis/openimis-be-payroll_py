"""
Financial events published by the payroll module.

Other modules (e.g. ledger) connect to these signals instead of binding to
payroll service internals. Receivers run inside the transaction that stores the
change: if a receiver raises, the change is rolled back. A receiver that must
never block the payroll (such as ledger posting) catches and records its own errors.

Both signals take the same keyword arguments:
  payroll  - the Payroll the benefits belong to
  benefits - list of the BenefitConsumption rows that changed status
  amount   - Decimal, the total amount of those benefits
  date     - the date of the movement
  user     - the core User who ran the operation
"""
from django.dispatch import Signal

# Sent when the payment gateway accepted benefits for payment (APPROVE_FOR_PAYMENT).
payroll_disbursed = Signal()

# Sent when the payment gateway confirmed paid benefits (RECONCILED).
payment_point_reconciled = Signal()
