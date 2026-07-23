"""InboxTriage — an always-on email triage & morning-brief agent.

The package is organised as a small, testable pipeline:

    email_source  ->  classifier  ->  stale  ->  drafter  ->  brief  ->  sender
                          \\_______________ store (dedup + run log) ______________/

Every module is import-safe without AWS credentials so the pipeline can be
exercised locally with the in-memory fakes in ``scripts/local_run.py``.
"""

__version__ = "0.1.0"
