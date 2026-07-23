# Deploy runbook

A step-by-step for getting InboxTriage live on AWS Free Tier. Assumes the AWS
CLI and AWS SAM CLI are installed and configured.

## 0. Prerequisites

- An AWS account (new accounts get Free Tier + credits covering Bedrock, Nova,
  Lambda, EventBridge Scheduler, DynamoDB, SES).
- **Bedrock model access** enabled for your chosen model in the target region
  (Console → Bedrock → Model access → enable Amazon Nova).
- An email account to read from (Gmail with an **app password** is easiest for
  IMAP).

## 1. Store email credentials in Secrets Manager

Never hardcode these. For the IMAP path:

```bash
aws secretsmanager create-secret \
  --name inboxtriage/email \
  --secret-string '{"username":"you@gmail.com","password":"<gmail-app-password>"}'
```

For the Gmail API path, store the OAuth token instead:

```bash
aws secretsmanager create-secret --name inboxtriage/email \
  --secret-string '{"token":"...","refresh_token":"...","client_id":"...","client_secret":"..."}'
```

## 2. Verify SES identities

While SES is in the sandbox you must verify **both** the sender and the
recipient:

```bash
aws ses verify-email-identity --email-address you@your-domain.com   # sender
aws ses verify-email-identity --email-address you@your-inbox.com    # recipient
```

Click the confirmation links. (To send to unverified addresses later, request
production access for SES.)

## 3. Configure and deploy

Edit `infra/samconfig.toml` — set `BriefFrom`, `BriefTo`, and confirm
`EmailSource`, then:

```bash
cd infra
sam build
sam deploy      # first time: sam deploy --guided
```

The stack creates the DynamoDB table, the Lambda, the EventBridge schedule
(enabled), and the scoped IAM roles.

## 4. Test the end-to-end run once, on demand

You don't have to wait until 6 AM to confirm it works:

```bash
aws lambda invoke --function-name inboxtriage-agent /dev/stdout
```

Check your inbox for the brief and CloudWatch Logs for the run summary. Note:
this manual invoke is for *testing only* — in normal operation nothing invokes
the function except the schedule.

## 5. Capture proof it runs autonomously

- **Schedule firing:** Console → EventBridge → Schedules → `inboxtriage-morning`
  → screenshot the "Last invocation" timestamp (or the CloudWatch
  `Invocations` metric for the function showing the 6 AM data point).
- **The brief it produced:** screenshot the delivered 6 AM email.

Those two side by side are the "it ran without me" evidence.

## 6. (Optional) Run-history dashboard

The `RUN` items in DynamoDB are a ready-made feed. Point a small Amplify-hosted
page (behind Cognito) at a read-only query of `pk = "RUN"` to show past runs and
briefs, if you want a deployed app link in addition to the email.

## Troubleshooting

| Symptom | Likely cause |
| --- | --- |
| `AccessDeniedException` on Bedrock | Model access not enabled in this region, or IAM missing `bedrock:Converse`. |
| SES `MessageRejected` | Sender/recipient not verified, or wrong `SES_REGION`. |
| No mail fetched | Wrong `IMAP_HOST`/mailbox, or app password not used; check the secret. |
| Brief arrives but empty | Nothing new in the window — expected on a quiet night. |
| Same mail every run | Checkpoint not advancing — check the run didn't error before send. |
