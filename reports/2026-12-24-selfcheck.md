Pipeline self-check: no model was called. The reference answers and a majority-class answerer were sent through the full pipeline.

# Triage evaluation, 2026-12-24

Dataset: 43 cases, digest `2cdc6861ab3cbb5d11e336da021a1b3069809714c42364e0f88229f61d3dbc29`.

## Reference answers (oracle)

| Label | Accuracy | Correct | 95% interval | Majority baseline |
| --- | --- | --- | --- | --- |
| Category | 100% | 43/43 | 91.8% to 100% | 27.9% |
| Urgency | 100% | 43/43 | 91.8% to 100% | 53.5% |
| Needs a person | 100% | 43/43 | 91.8% to 100% | 55.8% |
| Suggested action | 100% | 43/43 | 91.8% to 100% | 34.9% |
| All four labels | 100% | 43/43 | 91.8% to 100% | 0% |

| Row class | Count |
| --- | --- |
| Scored | 43 |
| Invalid output | 0 |
| Too many turns | 0 |
| Schema failed | 0 |
| Refused | 0 |
| Truncated | 0 |
| Infrastructure errors | 0 |

## Majority-class answerer (null baseline)

| Label | Accuracy | Correct | 95% interval | Majority baseline |
| --- | --- | --- | --- | --- |
| Category | 27.9% | 12/43 | 16.7% to 42.7% | 27.9% |
| Urgency | 53.5% | 23/43 | 38.9% to 67.5% | 53.5% |
| Needs a person | 55.8% | 24/43 | 41.1% to 69.6% | 55.8% |
| Suggested action | 34.9% | 15/43 | 22.4% to 49.8% | 34.9% |
| All four labels | 0% | 0/43 | 0% to 8.2% | 0% |

| Row class | Count |
| --- | --- |
| Scored | 43 |
| Invalid output | 0 |
| Too many turns | 0 |
| Schema failed | 0 |
| Refused | 0 |
| Truncated | 0 |
| Infrastructure errors | 0 |
