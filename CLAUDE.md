# CLAUDE.md — working notes for coding agents

## What this is
InboxTriage: an autonomous email triage + morning-brief agent. EventBridge
Scheduler fires a Lambda at 6 AM; the Lambda fetches overnight mail, classifies
and scores it with Bedrock, detects stale threads, drafts the top replies,
assembles a brief, and emails it via SES. State (dedup + checkpoint + run log)
lives in DynamoDB.

## Non-negotiable invariant
**Draft only. Never send a reply, never delete/mutate source mail.** There is no
send-reply or delete code path, and the IMAP mailbox is opened read-only. Keep it
that way — do not add one. The only outbound email is the brief to the owner
(`sender.py`).

## Layout
- `src/inboxtriage/` — pipeline, one module per stage. `handler.run_pipeline` is
  the orchestration and is AWS-free (takes source/store/sender/llm as args) so it
  runs under test and locally.
- `src/inboxtriage/prompts/*.txt` — prompt templates. `render()` substitutes only
  known `{tokens}`; literal JSON braces in a template are fine.
- `infra/template.yaml` — AWS SAM stack.
- `scripts/local_run.py` — full pipeline on fake mail, no AWS, no network.
- `tests/` — unit tests for the pure stages.

## Design rules to preserve
- The model is reached ONLY through `LLMClient` (`llm_client.py`). Don't call
  boto3 bedrock elsewhere. Swapping models = change `BEDROCK_MODEL_ID`.
- Classify one email per model call (batching drifts). Parsing must degrade to
  FYI on failure — never drop a message.
- Advance the DynamoDB checkpoint only AFTER a successful send.
- Nothing may hit AWS at import time (tests rely on this). boto3 is imported
  lazily inside constructors/functions.

## Commands
- `make test` — unit tests (no AWS)
- `make preview` — writes `docs/sample_brief.html`
- `make deploy` — `sam build && sam deploy`

## The article
`docs/article.md` is the AWS Builder Center write-up. It must keep: title with
"Weekend Agent Challenge: InboxTriage", the `#agents` tag, and the six required
sections (Vision & What the Agent Does / How You Built It / AWS Services &
Architecture / What You Learned / Link). Keep it ≥ 500 words.
