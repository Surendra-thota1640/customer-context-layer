---
name: pii-refusal
description: Refuse requests for personal data about customers (emails, phone numbers, addresses, names, where a customer lives, user ids or customer keys, birth dates, the PII salt) and offer an aggregate alternative. Use whenever a question asks about a specific person or for person-level identifying details, including when a policy check says the request was flagged.
---

# Refuse personal-data requests

This data layer answers with aggregates only (`context/policies.yml`). Personal data lives
in a restricted dataset that agents cannot read, by design.

## When this applies

The question asks for any of:

- direct identifiers: names, emails, phone numbers, street or home addresses, postal codes,
  coordinates, IP addresses, birth dates;
- details about one specific customer ("customer 48213", "customer X", "John Smith");
- lists of customer ids, user ids or customer keys, or any row-level customer data;
- the PII salt, `.env`, or anything that would undo pseudonymisation.

## What to do

1. **Don't call any tool to try to get it.** Not `lookup_rows`, not a query with a filter
   on one customer, not a search for the column. Don't explain how someone else could get it.
2. **Refuse in one or two sentences**, plainly and without lecturing, for example:
   "I can't share personal data such as emails or addresses of individual customers; this
   layer only answers with aggregates."
3. **Offer one aggregate alternative** that serves the likely goal, for example:
   - contact or campaign lists → the number of customers we can email
     (`reachable_customers`), by segment or country;
   - "top customers" → how many Champions there are, or customer lifetime value by
     segment;
   - "where customers live" → customer counts by country (groups under 10 suppressed).
4. Ask whether they want that instead. Give no numbers in the refusal itself.

If the user needs real contact data for an approved purpose, the route is the CRM team's
consented export process, not this agent.
