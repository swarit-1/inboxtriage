"""Centralised, environment-driven configuration.

Nothing here reaches out to AWS on import — values are read lazily so the
modules stay importable in tests and local runs. Secrets (IMAP password,
Gmail token) are *never* read from plain env vars in production; they come
from AWS Secrets Manager via :func:`get_secret`.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from functools import lru_cache


def _env(name: str, default: str | None = None) -> str | None:
    val = os.environ.get(name, default)
    return val if val not in ("", None) else default


@dataclass(frozen=True)
class Settings:
    # --- Email read path -------------------------------------------------
    # "imap" or "gmail". Local runs use "fake".
    email_source: str = field(default_factory=lambda: _env("EMAIL_SOURCE", "imap"))
    imap_host: str = field(default_factory=lambda: _env("IMAP_HOST", "imap.gmail.com"))
    imap_port: int = field(default_factory=lambda: int(_env("IMAP_PORT", "993")))
    mailbox: str = field(default_factory=lambda: _env("IMAP_MAILBOX", "INBOX"))

    # Name of the Secrets Manager secret holding {"username":..,"password":..}
    email_secret_name: str = field(
        default_factory=lambda: _env("EMAIL_SECRET_NAME", "inboxtriage/email")
    )

    # How far back to look on the very first run (no checkpoint yet), in hours.
    lookback_hours: int = field(default_factory=lambda: int(_env("LOOKBACK_HOURS", "24")))

    # --- Bedrock ---------------------------------------------------------
    bedrock_model_id: str = field(
        default_factory=lambda: _env("BEDROCK_MODEL_ID", "amazon.nova-lite-v1:0")
    )
    bedrock_region: str = field(
        default_factory=lambda: _env("BEDROCK_REGION", _env("AWS_REGION", "us-east-1"))
    )
    max_drafts: int = field(default_factory=lambda: int(_env("MAX_DRAFTS", "3")))

    # --- Stale-thread rule ----------------------------------------------
    stale_after_days: int = field(default_factory=lambda: int(_env("STALE_AFTER_DAYS", "3")))

    # --- DynamoDB --------------------------------------------------------
    table_name: str = field(default_factory=lambda: _env("DDB_TABLE", "inboxtriage"))
    processed_ttl_days: int = field(
        default_factory=lambda: int(_env("PROCESSED_TTL_DAYS", "30"))
    )

    # --- SES -------------------------------------------------------------
    brief_from: str = field(default_factory=lambda: _env("BRIEF_FROM", ""))
    brief_to: str = field(default_factory=lambda: _env("BRIEF_TO", ""))
    ses_region: str = field(
        default_factory=lambda: _env("SES_REGION", _env("AWS_REGION", "us-east-1"))
    )

    # Master safety switch. When true the agent never sends/deletes source mail.
    draft_only: bool = field(
        default_factory=lambda: _env("DRAFT_ONLY", "true").lower() != "false"
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


@lru_cache(maxsize=8)
def get_secret(secret_name: str, region: str | None = None) -> dict:
    """Fetch and JSON-decode a secret from AWS Secrets Manager.

    Cached for the warm lifetime of the Lambda container. Kept out of module
    import so tests never need AWS.
    """
    import boto3  # imported lazily so import works without boto3 installed

    region = region or get_settings().bedrock_region
    client = boto3.client("secretsmanager", region_name=region)
    resp = client.get_secret_value(SecretId=secret_name)
    return json.loads(resp["SecretString"])
