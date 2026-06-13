"""CRMConnector port — mock now, HubSpot/Salesforce/Sheet later. Core depends
only on upsert_lead(); the demo uses MockCRMConnector.
"""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass


@dataclass(frozen=True)
class CRMSyncResult:
    ok: bool
    crm_lead_id: str | None = None
    error: str | None = None


class CRMConnector(ABC):
    @abstractmethod
    def upsert_lead(self, lead: dict) -> CRMSyncResult: ...
