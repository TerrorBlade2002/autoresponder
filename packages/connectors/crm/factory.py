"""CRM connector factory. mock now; HubSpot/Salesforce/Sheet register here later."""
from __future__ import annotations

from core.ports.crm import CRMConnector


def build_crm(provider: str, *, settings=None) -> CRMConnector:
    provider = (provider or "mock").lower()
    if provider == "mock":
        from .mock_crm_connector import MockCRMConnector

        return MockCRMConnector()
    if provider == "hubspot":  # pragma: no cover - future
        raise NotImplementedError("HubSpotConnector is a future extension point.")
    raise ValueError(f"Unknown CRM provider: {provider!r}")
