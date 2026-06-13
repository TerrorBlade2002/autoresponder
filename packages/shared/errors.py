"""Typed error hierarchy. Distinguishes transient (retry) from permanent
(dead-letter) failures so the reliability spine can decide correctly."""
from __future__ import annotations


class MosaicError(Exception):
    """Base for all application errors."""


class ConfigError(MosaicError):
    """Invalid or missing configuration."""


class TransientError(MosaicError):
    """Temporary failure (network, rate limit, 5xx). Safe to retry with backoff."""


class PermanentError(MosaicError):
    """Unrecoverable failure. Route to dead-letter / failed state."""


class ConnectorError(MosaicError):
    """Base for connector/adapter failures; subclass as transient/permanent."""


class MailboxError(ConnectorError):
    pass


class HistoryExpiredError(MailboxError):
    """Gmail history.list returned 404: the stored historyId is too old. Recover
    with a full reconcile/poll rather than an incremental history walk."""


class LLMError(ConnectorError):
    pass
