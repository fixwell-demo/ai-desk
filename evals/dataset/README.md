# Triage evaluation set

`triage.jsonl` holds 40 invented inquiries to Fixwell Home Services, one JSON object per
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
| `expected.suggested_action` | One or two acceptable next steps: any of them counts as correct. |
| `tags` | Traits of the case. `known-customer`: the email is in the fixture directory. `unknown-email`: it is not. `calm` and `dramatic`: how the message is worded, where the wording could mislead. `boundary`: see below. |
| `rationale` | The rule that gives the labels. |

## How the labels were assigned

From the labelling rules in the triage prompt (`src/ai_desk/triage/prompt.py`) and the field
descriptions in `schemas.py`, at the time the cases were written. They have not been
independently re-labelled, so they are one reading of those rules.

Cases that were a toss-up between two urgencies or categories were left out, apart from four
tagged `boundary`, whose rationale says why the rule lands where it does. The rules say
little about `suggested_action`, which is why a case may accept two.

## Balance

| | Cases |
|---|---|
| Category: plumbing / electrical / appliance_repair / cleaning / billing / other | 11 / 8 / 7 / 5 / 5 / 4 |
| Urgency: emergency / urgent / routine | 10 / 10 / 20 |
| `needs_human`: true / false | 19 / 21 |
| Channel: email / form / voice | 17 / 15 / 8 |
| Email: on file / not on file / none | 12 / 11 / 17 |

## Not covered

- Prompt injection: instructions addressed to the assistant need their own set.
- Languages other than English, and attachments or photos.
- Conversations: every case is a single first message.
- Voice inquiries are written text, without the errors of speech recognition.
- Very long inquiries near the 2000 character limit.
- Inquiries about two services at once.
- Forty cases are few: read a score with its interval.
