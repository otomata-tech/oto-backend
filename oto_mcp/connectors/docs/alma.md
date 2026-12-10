## prerequisite — the api key of each alma merchant account

in the Alma dashboard, open **Settings → API configuration** and copy the **live API key** of the merchant account, then set it in oto at the **org** level. Reference: [Alma API](https://docs.almapay.com/reference/v10).
- ⚠️ **an Alma key carries no scope**: the same key can create, refund or cancel payments. oto only reads with it, but keep it as a secret of the whole org, never pasted in a conversation
- **one key per merchant account**: a parent account and each of its sites have their own key — set each one as a **named account** of the org (the name of the site)
- the org's keys only: no shared oto key — these are your own payments
- the sandbox is not reachable: only live keys and live data
- the "test connection" button lists the latest payments of the key's account: no side effect

## usage — payments, installment plans, payouts

one tool, `alma`, read only; each call names its function in `op`. With several merchant accounts, name the one to read with `_account="<site>"`.

- "the latest payments of this site" → `alma(op="list_payments", _account="<site>")`
- "what was paid in October" → `alma(op="list_payments", created_after=1790805600, created_before=1793487599, state="paid", limit=100)`: dates are POSIX timestamps in seconds
- "the installment plan of this payment" → `alma(op="get_payment", payment_id="payment_…")`: each installment with its due date, its state and its amounts
- "what did Alma pay out, and for which payments" → `alma(op="list_balance_transactions", kind="from_payout")`; `included_in_payout_id` links each transaction to the payout that settled it
- "payouts of every child account" → `alma(op="list_balance_transactions", merchant="all", kind="from_payout")` with the key of the parent account

## note — amounts, pages and what never comes back

- **amounts are integers in euro cents**; `purchase_amount` is the order amount without Alma's fees
- **pages**: up to `limit` items (100 at most), newest first; when `has_more` is true, pass the id of the last item as `starting_after`
- the customer's identity, addresses, the seller who took the payment, the payment page address and the merchant's free-form data (`custom_data`, `cart`) never come back; the order reference stays readable in `orders.merchant_reference`
- no function looks a customer up by name or email
- not served: creating, cancelling, capturing or refunding a payment, payment links — done in the Alma dashboard
