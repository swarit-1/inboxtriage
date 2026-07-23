# ☕ InboxTriage

**An always-on email triage & morning-brief agent.** It wakes up before you do,
reads everything that landed overnight, decides what actually needs you, and has
a single prioritized brief waiting in your inbox before coffee.

It doesn't just summarize — it *decides*: what needs a reply today, what's an
FYI, what's noise, and which threads have gone quiet and deserve a nudge. For the
top few "reply today" items it even drafts a suggested response you can approve
or ignore.

> **Safety rule, baked into the architecture:** InboxTriage **drafts but never
> sends or deletes anything.** Every state-changing action stays with the human.
> There is literally no send-a-reply or delete code path — the only outbound
> email is the brief to you.

---

## What it does on each run

```
fetch new mail  →  classify + score  →  detect stale threads  →  draft top replies  →  assemble brief  →  email it to you
```

1. **Fetch** everything received since the last run.
2. **Classify** each message: `Reply Today` · `FYI / Read` · `Noise`.
3. **Score** the reply-today items by urgency × sender importance.
4. **Detect stale threads** you owe a reply on (idle > N days) and suggest a nudge.
5. **Draft** replies for the top 3 reply-today items (draft only, never sent).
6. **Assemble** a morning brief and **deliver** it via SES; **log** the run to
   DynamoDB so nothing is ever processed twice.

## Architecture

```
   6:00 AM daily ─► EventBridge Scheduler ─► AWS Lambda (agent orchestrator)
                                                │
                        ┌───────────────────────┼───────────────────────┐
                     DynamoDB               Amazon Bedrock            Amazon SES
                (dedup + run log +           (Nova model:            (morning-brief
                 checkpoint)              classify/score/draft)          email)
```

The **only** trigger is the EventBridge cron — no button, no manual path. See
[docs/architecture.md](docs/architecture.md) for the full diagram and component
roles.

| Concern | Service |
| --- | --- |
| Autonomous trigger | Amazon EventBridge Scheduler (`cron(0 6 * * ? *)`) |
| Agent orchestration | AWS Lambda (Python 3.12) |
| Reasoning (classify / prioritize / draft / nudge) | Amazon Bedrock — Nova |
| Dedup, checkpoint & run history | Amazon DynamoDB |
| Brief delivery | Amazon SES |
| Email read path | IMAP (default) or Gmail API read-only |
| Credentials | AWS Secrets Manager (never hardcoded) |

Everything fits the AWS **Free Tier**.

## Repo layout

```
src/inboxtriage/       the agent pipeline (one module per stage)
  handler.py           Lambda entry point + run_pipeline orchestration
  email_source.py      IMAP / Gmail / fake fetch backends
  classifier.py        LLM classification + scoring
  stale.py             stale-thread detection + nudge drafting
  drafter.py           top-N reply drafting (draft only)
  brief.py             assemble + render HTML/text brief
  sender.py            SES delivery (the only outbound path)
  store.py             DynamoDB dedup / checkpoint / run log
  llm_client.py        Bedrock wrapper behind a one-line-swappable interface
  prompts/             prompt templates as plain .txt (tune without code edits)
infra/template.yaml    AWS SAM stack (Lambda, DynamoDB, Scheduler, IAM)
scripts/local_run.py   run the whole pipeline locally, no AWS, no network
tests/                 unit tests for every pure stage
docs/article.md        the AWS Builder Center write-up
```

## Run it locally (no AWS needed)

```bash
make install          # pip install -r requirements-dev.txt
make test             # unit tests
make preview          # runs pipeline on sample mail, writes docs/sample_brief.html
```

`scripts/local_run.py` uses an in-memory `FakeSource` and a `ScriptedClient`
"model," so you can see the exact brief the agent produces without touching AWS.

## Deploy

```bash
# 1. Verify your SES sender/recipient (or move SES out of sandbox).
# 2. Store email creds in Secrets Manager:
aws secretsmanager create-secret --name inboxtriage/email \
  --secret-string '{"username":"you@gmail.com","password":"<app-password>"}'
# 3. Edit infra/samconfig.toml addresses, then:
cd infra && sam build && sam deploy
```

The scheduler is enabled on deploy; the first brief arrives at the next 6 AM UTC.
To prove it ran on its own, grab a screenshot of the schedule's last-invocation
in the console alongside the delivered brief.

## Configuration

All behavior is env-driven (see [.env.example](.env.example)) — swap the Bedrock
model with one variable (`BEDROCK_MODEL_ID`), change the wake time
(`ScheduleExpression`), the stale threshold (`STALE_AFTER_DAYS`), or the number
of drafts (`MAX_DRAFTS`).

## License

MIT — see [LICENSE](LICENSE).
