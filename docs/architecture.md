# Architecture

## Reference diagram

```
                       ┌──────────────────────────────┐
   6:00 AM daily  ───► │  Amazon EventBridge Scheduler │   (autonomous trigger)
                       └───────────────┬──────────────┘
                                       │ invokes
                                       ▼
                       ┌──────────────────────────────┐
                       │        AWS Lambda            │  (agent orchestrator)
                       │  1. fetch new messages       │
                       │  2. classify + score         │
                       │  3. detect stale threads     │
                       │  4. draft replies (top N)    │
                       │  5. assemble brief           │
                       └───┬───────────┬──────────┬───┘
                           │           │          │
              read/write   │           │ AI calls │  send
                           ▼           ▼          ▼
              ┌────────────────┐ ┌───────────┐ ┌──────────────┐
              │ Amazon DynamoDB│ │  Amazon   │ │  Amazon SES  │
              │ run log +      │ │  Bedrock  │ │ morning brief│
              │ dedup +        │ │ (Nova)    │ │   email      │
              │ checkpoint     │ │ reasoning │ └──────────────┘
              └────────────────┘ └───────────┘        │
                                                       ▼
                                                You, at 6:05 AM ☕
```

## Component roles

| Component | Role |
| --- | --- |
| **EventBridge Scheduler** | The autonomous heartbeat. A cron (`cron(0 6 * * ? *)`) invokes the Lambda directly. There is no manual invocation path — that's what makes it "always-on." |
| **AWS Lambda** | Single orchestrator function holding the agent logic (`run_pipeline`). Times out at 120s, 512 MB. |
| **Amazon Bedrock (Nova)** | The reasoning layer for classification, prioritization, stale-thread nudges, and reply drafting. Wrapped behind `LLMClient` so the model is a one-line swap via `BEDROCK_MODEL_ID`. Called through the unified **Converse** API. |
| **Amazon DynamoDB** | Single-table store for three things: a **checkpoint** (window end of the last successful run), **dedup markers** (processed message ids, with TTL), and a **run log** (counts + decisions per run, for history). |
| **Amazon SES** | Delivers the assembled morning brief. The *only* outbound-email path in the system. |
| **Email source** | IMAP (default, Gmail app-password friendly) or Gmail API read-only. Opened `readonly` so source mail is never mutated. |
| **AWS Secrets Manager** | Holds email credentials/token. Never hardcoded, never in env vars. |

## Data model (DynamoDB single-table)

| Item | `pk` | `sk` | Payload |
| --- | --- | --- | --- |
| Checkpoint | `CHECKPOINT` | `last_run` | `window_end` (ISO) |
| Processed marker | `MSG` | `<message-id>` | `ttl` (auto-prune) |
| Thread tail | `THREAD` | `<thread-id>` | `last_activity`, `subject`, `from_me`, `to_me`, `ttl` |
| Run log | `RUN` | `<iso timestamp>` | counts, `delivered`, `error` |

**Why thread tails are persisted:** a thread is "stale" precisely because it has
had *no* recent activity, so staleness can't be judged from the overnight fetch
window (everything there is new). Each run records the newest activity per
thread; stale detection reads those tails — including threads untouched for days
— and flags any idle past `STALE_AFTER_DAYS` where the owner plausibly owes the
next reply. Bodies are never persisted (less PII at rest); a TTL prunes
long-dead threads so they stop nagging.

## Failure & correctness properties

- **No message lost on crash.** The checkpoint only advances *after* a
  successful send. A crashed run re-processes the same window next time; the
  dedup markers prevent double-counting once a run completes.
- **One bad email can't kill the run.** Classification and drafting catch
  per-message errors and degrade gracefully (an unclassifiable message becomes
  an FYI so it still surfaces to the human).
- **Draft-only is structural.** There is no code path that sends a reply or
  deletes mail. The `DRAFT_ONLY` flag documents the intent; the absence of a
  send-reply function enforces it.

## Trigger detail

The schedule is defined as an `AWS::Scheduler::Schedule` with a dedicated IAM
role that may only `lambda:InvokeFunction` on this one function. `State:
ENABLED` on deploy means the agent is live immediately; the next 06:00 UTC tick
produces the first brief with zero human involvement — which is also the proof
that it ran on its own (screenshot the schedule's last-invocation timestamp next
to the delivered brief).

## Extending it

- **Swap the model:** change `BEDROCK_MODEL_ID` (e.g. to a Claude model on
  Bedrock). No code change — Converse handles the call shape.
- **Change cadence:** edit `ScheduleExpression` (e.g. twice daily).
- **Optional dashboard:** the `RUN` items in DynamoDB are a ready-made feed for
  an Amplify + Cognito page showing run history and past briefs.
