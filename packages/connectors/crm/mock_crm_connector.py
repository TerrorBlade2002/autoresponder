"""MockCRMConnector — records upserts in memory, always succeeds. Demonstrates
the CRM seam without overbuilding (HubSpot/Salesforce later).
"""
from __future__ import annotations

import uuid

from core.ports.crm import CRMConnector, CRMSyncResult


class MockCRMConnector(CRMConnector):
    def __init__(self) -> None:
        self.upserts: list[dict] = []

    def upsert_lead(self, lead: dict) -> CRMSyncResult:
        self.upserts.append(lead)
        return CRMSyncResult(ok=True, crm_lead_id=f"mock_{uuid.uuid4().hex[:12]}")
