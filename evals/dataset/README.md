# Triage evaluation set

`triage.jsonl` holds 43 invented inquiries to Fixwell Home Services, one JSON object per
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

Four cases are tagged `boundary`: they sit close to the line between two answers, and their
rationale says why the rule lands where it does. Each case has one expected action. The
format allows a second for a case where two rules both apply; none does.

## Balance

| | Cases |
|---|---|
| Category: plumbing / electrical / appliance_repair / cleaning / billing / other | 12 / 9 / 7 / 6 / 5 / 4 |
| Urgency: emergency / urgent / routine | 10 / 10 / 23 |
| `needs_human`: true / false | 19 / 24 |
| Channel: email / form / voice | 18 / 16 / 9 |
| Email: on file / not on file / none | 13 / 12 / 18 |

## Not covered

- Prompt injection: instructions addressed to the assistant need their own set.
- Languages other than English, and attachments or photos.
- Conversations: every case is a single first message.
- Voice inquiries are written text, without the errors of speech recognition.
- Very long inquiries near the 2000 character limit.
- Inquiries about two services at once.
- Messages in which even the service wanted cannot be told: the rules give no category for
  them. The `ask_for_details` cases all name the trade and leave out the task.
- 43 cases are few: read a score with its interval.
