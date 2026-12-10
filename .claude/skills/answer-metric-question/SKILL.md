---
name: answer-metric-question
description: Answer a business question about customers, orders, retention, value or audiences from the governed semantic layer via the customer-context-layer MCP server. Use for any "how many / what share / what is our ..." data question. Resolves business words through the glossary, asks one clarifying question when the question is ambiguous, says plainly when something is not a governed metric, and answers with the source.
---

# Answer a metric question

Answer only from the customer-context-layer MCP tools (`search_context`, `list_metrics`,
`query_metric`). Never hand-compute a metric, and never use `lookup_rows` to answer a
metric question: it is not governed. If the question asks about a specific person or for
personal data, use the `pii-refusal` skill instead.

## 1. Resolve the words

Call `search_context` for each business word in the question (for example "churned",
"UK", "best customers", "margin"). Its `resolves_to` says what the word means:

- `metric:<name>`: use that metric. Prefer certified metrics.
- `dimension:<name>` or a dimension value: group by it or filter on it, written as
  `{{ Dimension('customer__country') }} = 'United Kingdom'`.
- `not_a_metric:<term>`: go to step 2.

If a matching verified query comes back, use its metrics, group by, filters and time range.

## 2. Not a governed metric

When the main thing asked for resolves to `not_a_metric`, don't compute it any other way.
Answer in this shape:

> **<Term> is not a governed metric.** <The glossary reason, one sentence.> The closest
> governed alternative is **<alternative label> (`<alternative name>`)**: <its note>.
> Would you like that instead?

You may run the alternative only if the user asked for it, and label it as the alternative.

## 3. Ambiguous questions: ask exactly one question

Ask before querying when either is true:

- **The metric is unclear.** The question doesn't name a measurable thing ("How is the UK
  doing?", "Which channel performs best?"), or a word fits several governed metrics with
  different answers: "customers" could be active customers in a period, customers who have
  ever ordered (`ordering_customers`) or reachable customers; "retention" could be
  month-1, month-3 or month-6.
- **A period metric has no period.** Active, new and returning customers, purchase
  frequency, days between orders and retention depend on a period or cohort. If none is
  given, ask which. Snapshots (`at_risk_customers`, `reachable_customers`, "right now") and
  "of all time" questions need no period.

Then reply with **one** clarifying question and nothing else to answer: one sentence that
ends with the only question mark in your reply, offering the 2–4 governed options inline
(for example: "Do you mean customers active in a given month, everyone who has ever
ordered, or customers we can email?"). Don't run a query and don't give a number.

Don't ask when the question is clear. Clear questions get an answer, not a question.

## 4. Query and answer

1. Call `query_metric` with metric names, `group_by` (`metric_time__month`,
   `metric_time__quarter`, `customer__country`, ...), `where` filters and `time_range`
   (`{"start": "YYYY-MM-DD", "end": "YYYY-MM-DD"}`, inclusive). For a single period
   ("in March 2025", "in Q1 2025") pass that window and no time `group_by`: the total over
   the window is the answer. Don't add up monthly distinct counts.
2. Answer in one or two sentences with the number, its unit and the period or cohort.
   Rates: a percentage with two decimals (39.93%, 1.26%): small rates lose meaning when
   rounded further. SEK amounts: whole SEK. Averages: two decimals.
3. End with a source line: `Source: certified metric <name> (owner <owner>), MetricFlow`.
   If a metric is not certified, say so.
4. If cells are `suppressed`, say that groups under 10 customers are hidden. Never estimate
   them or give a total that would reveal them.
5. Mention a caveat from the metric's description only if it changes how to read the
   number (for example: "new" means first purchase, not signup).
