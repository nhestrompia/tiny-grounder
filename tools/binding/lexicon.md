# Generic binding lexicon

This file is the documented lexical input to the deterministic rule binder. It is a general English/schema
lexicon, not a list extracted from task instances. It intentionally contains no WebArena task ids, template ids,
template text, product names, customer names, or evaluator answers. The binder may use these general synonyms
together with the live collection schema (column ids, labels, and types), but it may not use template-specific
regular expressions or per-task exceptions. The file is frozen for the reported evaluation.

## Schema synonyms

- order: order, purchase, purchase order
- order id: order id, order number, id, number
- customer: customer, client, shopper, bill-to name, billing name, buyer
- name: name, customer name, billing name, nickname, reviewer, author
- email: email, email address, mail
- phone: phone, phone number, telephone, mobile
- product: product, item, merchandise, model
- product name: product name, item name, title, name
- title: title, headline, name
- review: review, comment, feedback
- rating: rating, stars, score
- date: date, created, purchase date, ordered, order date
- price: price, cost, amount, final price
- subtotal: subtotal, item total, merchandise total, product total
- total: total, order total, grand total, amount
- quantity: quantity, qty, ordered quantity, count sold
- brand: brand, make, manufacturer
- type: type, category, kind, product type
- sku: sku, product sku, product skus
- status: status, order status, state

## Status and ordering synonyms

- cancelled/canceled: cancelled, canceled, cancellation, cancellations
- complete: complete, completed, complete order
- pending: pending, awaiting
- processing: processing, under delivery
- on hold: on hold, held
- fraud: fraud, fraud suspect, suspected fraud
- recent/newest: recent, most recent, newest, latest, last
- old/earliest: old, oldest, earliest, first

## Aggregation and ranking words

- count: count, how many, number of, total number
- sum: sum, total, total amount, total spend, spend, spent, refund
- minimum: minimum, min, lowest, least, cheapest
- maximum: maximum, max, highest, most, most expensive
- average: average, mean
- top: top, best-selling, best selling, most
- each month: each month, monthly, per month

## Negative satisfaction and participant words

Negative satisfaction: unhappy, dissatisfied, disappointed, least satisfied.
People/participants: customer, client, shopper, buyer, reviewer, author, person, name.

## Date words

Year, quarter, month, month names, day, date, from, through, to, inclusive, during, in, on, since,
so far, and beginning.

## Generic function words ignored for operand matching

a, an, and, are, as, at, be, being, by, for, from, in, is, it, of, on, or, our, that, the, to, was,
were, with, without.

## Common morphological equivalents

- buy/bought/purchase/purchased/ordered
- cancel/cancelled/canceled/cancellation
- complete/completed
- cost/price
- item/product
- rating/stars/score
- fake/artificial

The last pair is a general English synonym, not a catalog fact. It is used only when rewriting a free-text
operand for token matching.
