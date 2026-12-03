## prerequisite — an alma api key

in the Alma dashboard, open **Settings → API configuration** and copy the **live API key**, then paste it into oto. Reference: [Alma API](https://docs.almapay.com/reference/v10).
- one key per **merchant account**: a parent account reaches its child accounts (`merchant="all"` on the balance transactions)
- Alma keys carry **no scope**: the same key could move money in Alma, oto only reads with it (no payment, cancel, capture or refund is served)
- the organization's own key only: no shared oto key
- the "test connection" button lists the latest payments: no side effect

## usage — payments and payouts

`alma` reads; each call names its function in `op`. Amounts are integers in **euro cents**, dates are **POSIX timestamps in seconds**.

- "the payments of October" → `alma(op="list_payments", created_after=1790805600, created_before=1793487599, limit=100)`; when `has_more` is true, pass the `id` of the last payment as `starting_after`
- "the installments of this payment" → `alma(op="get_payment", payment_id="payment_…")`: `payment_plan` gives each installment's `due_date`, `date_paid` and `state` (`pending`, `paid`, `covered`); `kind` (P1X, P3X, P10X…) and `installments_count` the payment type
- "what was paid out" → `alma(op="list_balance_transactions", kind="from_payout", limit=100)`; `included_in_payout_id` links a payment's transaction to its payout
- link a payment to an invoice of yours with `orders[].merchant_reference`

## note — what never comes back

- the customer (name, email, phone), the shipping and billing addresses, the seller, the merchant's free-form data (`custom_data`, `cart`), the Alma payment page and the order tracking page are stripped from every payment
- no search by customer email
- not served: creating, changing, cancelling or capturing a payment, refunds, payment links by SMS or email, orders — done in the Alma dashboard
