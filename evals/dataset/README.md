# Triage evaluation set

`triage.jsonl` holds 48 invented inquiries to Fixwell Home Services, one JSON object per
line, each with the answer the triage desk is expected to give. Fixwell is a fictional
company: every person, address, email address and phone number is made up.

## Fields

| Field | Meaning |
|---|---|
| `id` | Unique, lower case with hyphens. Also the name of the case's recording. |
| `inquiry` | What the triage desk receives: `channel`, `subject`, `body` and, optionally, `customer_email`. |
| `expected.category` | The service the inquiry is about, or `billing` or `other`. |
| `expected.urgency` | `emergency`, `urgent` or `routine`. |
| `expected.needs_human` | Whether the inquiry must be flagged for a member of staff. |
| `expected.suggested_action` | A list of one or two acceptable next steps: any of them counts as correct. |
| `tags` | Traits of the case. `known-customer`: the email is in the fixture directory. `unknown-email`: it is not. `calm` and `dramatic`: how the message is worded, where the wording could mislead. `boundary`: see below. |
| `rationale` | The rule that gives the labels. |

## How the labels were assigned

From the labelling rules in the triage prompt (`src/ai_desk/triage/prompt.py`), repeated in
the field descriptions of `schemas.py`: one rule per category, urgency and action, a list of
the essential services, and when a person is needed. The rules were completed after the cases
were written, and every label was then derived again from them. The labels have not been
independently re-labelled. Since the same text is given to the model, a score measures how
well it follows these rules, not whether the rules are the right ones.

Five cases are tagged `boundary`: they sit close to the line between two answers, and their
rationale says why the rule lands where it does. Each case has one expected action. The
format allows a second for a case where two rules both apply; none does.

## First live run

2026-12-24, `claude-haiku-5-5`, 48 cases, one repetition: category 48/48, urgency 48/48,
`needs_human` 47/48, suggested action 48/48, all four 47/48. No refusals, invalid or
truncated answers and no errors. USD 0.015504 in total (0.000323 a case); latency p50
3070 ms, p95 3792 ms. The miss is `other-job-application`: a person was expected and the
model did not ask for one. The labels have not been independently re-labelled, so this
shows that the model applies the rules consistently, not that the rules are right.
Report: `reports/2026-12-24.md`.

## Balance

| | Cases |
|---|---|
| Category: plumbing / electrical / appliance_repair / cleaning / billing / other | 15 / 10 / 7 / 7 / 5 / 4 |
| Urgency: emergency / urgent / routine | 11 / 12 / 25 |
| `needs_human`: true / false | 21 / 27 |
| Channel: email / form / voice | 20 / 18 / 10 |
| Email: on file / not on file / none | 14 / 13 / 21 |

## Not covered

- Prompt injection: instructions addressed to the assistant need their own set.
- Languages other than English, and attachments or photos.
- Conversations: every case is a single first message.
- Voice inquiries are written text, without the errors of speech recognition.
- Very long inquiries near the 2000 character limit.
- Inquiries about two services at once.
- Messages in which even the service wanted cannot be told: the rules give no category for
  them. The `ask_for_details` cases all name the trade and leave out the task.
- 48 cases are few: read a score with its interval. The interval is over cases: repeating
  them does not narrow it.
- Shortcuts: a test checks that no list of up to three words picks out exactly the cases of
  one action or urgency. Longer lists and subtler patterns in the wording may remain.
