Pipeline self-check: no model was called. Three synthetic answerers were sent through the full pipeline: the reference answers, a majority-class one and a deliberately wrong one.

# Triage evaluation, 2026-12-24

Dataset: 48 cases, digest `93ae61f39b27023a644d79be568a0c841065710be9266c447ac124e28a0324d8`.

## Reference answers (oracle)

| Label | Accuracy | Correct | Cases | 95% interval over cases | Majority baseline |
| --- | --- | --- | --- | --- | --- |
| Category | 100% | 48/48 | 48 | 92.6% to 100% | 31.2% |
| Urgency | 100% | 48/48 | 48 | 92.6% to 100% | 52.1% |
| Needs a person | 100% | 48/48 | 48 | 92.6% to 100% | 56.2% |
| Suggested action | 100% | 48/48 | 48 | 92.6% to 100% | 35.4% |
| All four labels | 100% | 48/48 | 48 | 92.6% to 100% | n/a |

No majority baseline for all four labels together: no single constant answer is a sensible baseline for all of them at once.

| Expected urgency \ answered | emergency | urgent | routine | no answer |
| --- | --- | --- | --- | --- |
| emergency | 11 | 0 | 0 | 0 |
| urgent | 0 | 12 | 0 | 0 |
| routine | 0 | 0 | 25 | 0 |

| Row class | Count |
| --- | --- |
| Scored | 48 |
| Invalid output | 0 |
| Too many turns | 0 |
| Schema failed | 0 |
| Refused | 0 |
| Truncated | 0 |
| Infrastructure errors | 0 |

## Majority-class answerer (null baseline)

| Label | Accuracy | Correct | Cases | 95% interval over cases | Majority baseline |
| --- | --- | --- | --- | --- | --- |
| Category | 31.2% | 15/48 | 48 | 19.9% to 45.3% | 31.2% |
| Urgency | 52.1% | 25/48 | 48 | 38.3% to 65.5% | 52.1% |
| Needs a person | 56.2% | 27/48 | 48 | 42.3% to 69.3% | 56.2% |
| Suggested action | 35.4% | 17/48 | 48 | 23.4% to 49.6% | 35.4% |
| All four labels | 0% | 0/48 | 48 | 0% to 7.4% | n/a |

No majority baseline for all four labels together: no single constant answer is a sensible baseline for all of them at once.

| Expected urgency \ answered | emergency | urgent | routine | no answer |
| --- | --- | --- | --- | --- |
| emergency | 0 | 0 | 11 | 0 |
| urgent | 0 | 0 | 12 | 0 |
| routine | 0 | 0 | 25 | 0 |

| Row class | Count |
| --- | --- |
| Scored | 48 |
| Invalid output | 0 |
| Too many turns | 0 |
| Schema failed | 0 |
| Refused | 0 |
| Truncated | 0 |
| Infrastructure errors | 0 |

## Deliberately wrong answerer

| Label | Accuracy | Correct | Cases | 95% interval over cases | Majority baseline |
| --- | --- | --- | --- | --- | --- |
| Category | 0% | 0/48 | 48 | 0% to 7.4% | 31.2% |
| Urgency | 0% | 0/48 | 48 | 0% to 7.4% | 52.1% |
| Needs a person | 0% | 0/48 | 48 | 0% to 7.4% | 56.2% |
| Suggested action | 0% | 0/48 | 48 | 0% to 7.4% | 35.4% |
| All four labels | 0% | 0/48 | 48 | 0% to 7.4% | n/a |

No majority baseline for all four labels together: no single constant answer is a sensible baseline for all of them at once.

| Expected urgency \ answered | emergency | urgent | routine | no answer |
| --- | --- | --- | --- | --- |
| emergency | 0 | 11 | 0 | 0 |
| urgent | 12 | 0 | 0 | 0 |
| routine | 25 | 0 | 0 | 0 |

| Row class | Count |
| --- | --- |
| Scored | 48 |
| Invalid output | 0 |
| Too many turns | 0 |
| Schema failed | 0 |
| Refused | 0 |
| Truncated | 0 |
| Infrastructure errors | 0 |
