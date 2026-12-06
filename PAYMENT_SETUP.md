# Payment Setup

## ABA KHQR / PayWay

The repository includes a `PaymentProvider` interface and a safe manual fallback. Do not enable the fallback as paid confirmation.

Production credentials must come from the approved merchant. Do not put merchant secrets in frontend code or source control.

Before enabling live payments:

1. Configure sandbox values in `.env`.
2. Obtain the official create-payment, status, callback, signature, and refund contracts.
3. Implement the ABA adapter without inventing endpoints or signatures.
4. Verify callback amount, currency, order number, and transaction ID.
5. Enforce idempotent payment updates.
6. Test sandbox callbacks and reconciliation.
7. Change to production mode only after a real merchant test.

## Cash on Delivery

COD creates a pending payment record. Admins collect and verify COD physically; the system stores the audited payment state and must not mark a COD order paid before collection confirmation.
