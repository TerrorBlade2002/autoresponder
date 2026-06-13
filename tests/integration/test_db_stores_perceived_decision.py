"""Phases 0+1+2 together, through the DB: perceive a fixture email (P2), decide
(P1), and persist the result into the Phase-0 schema, then read it back. Proves
the three layers interoperate and the schema accommodates their outputs.
"""
from __future__ import annotations

from datetime import UTC, datetime

from connectors.perception import build_perception_service
from core.domain.enums import Direction, LeadStatus
from core.domain.models import InboundEvent, LeadState
from core.services.policy_engine import decide
from db.models import Classification, EmailMessage, Lead, LeadEvent, Mailbox
from shared.config import get_settings

NOW = datetime(2026, 6, 7, tzinfo=UTC)


def test_perceive_decide_persist_roundtrip(
    db_sessionmaker, classification_config, policy_config, load_email
):
    svc = build_perception_service(classification_config, settings=get_settings())
    perceived = svc.perceive(load_email("shares_both.txt"))
    decision = decide(
        LeadState(status=LeadStatus.NEW),
        InboundEvent(
            classification=perceived.classification,
            contact=perceived.contact,
            received_at=NOW,
        ),
        policy_config,
    )
    assert decision.new_status is LeadStatus.DETAILS_COMPLETE

    with db_sessionmaker() as s:
        mailbox = Mailbox(provider="gmail", email_address="brand@gmail.com")
        s.add(mailbox)
        s.flush()

        msg = EmailMessage(
            mailbox_id=mailbox.id,
            provider_message_id="msg-1",
            provider_thread_id="thread-1",
            sender_email="creator@example.com",
            raw_body=load_email("shares_both.txt"),
            cleaned_body=perceived.parsed_reply,
            received_at=NOW,
            direction=Direction.INBOUND.value,
        )
        lead = Lead(
            mailbox_id=mailbox.id,
            provider_thread_id="thread-1",
            creator_email="creator@example.com",
            status=decision.new_status.value,
            stop_reason=decision.stop_reason,
            whatsapp_present=perceived.contact.whatsapp_present,
            address_present=perceived.contact.address_present,
            whatsapp_raw=perceived.contact.phone_raw,
            address_raw=perceived.contact.address_raw,
            requires_human_review=decision.requires_human_review,
        )
        s.add_all([msg, lead])
        s.flush()

        s.add(
            Classification(
                message_id=msg.id,
                lead_id=lead.id,
                intent=perceived.classification.intent.value,
                confidence=perceived.classification.confidence,
                model_provider=perceived.classification.model_provider,
                whatsapp_present=perceived.contact.whatsapp_present,
                address_present=perceived.contact.address_present,
            )
        )
        s.add(
            LeadEvent(
                lead_id=lead.id,
                event_type="AUTOMATION_STOPPED",
                new_status=decision.new_status.value,
                reason=decision.stop_reason,
                message_id=msg.id,
                event_metadata={"decision": decision.decision},
            )
        )
        s.commit()
        lead_id = lead.id

    # Read back in a fresh session.
    with db_sessionmaker() as s:
        stored = s.get(Lead, lead_id)
        assert stored.status == LeadStatus.DETAILS_COMPLETE.value
        assert stored.whatsapp_present is True
        assert stored.address_present is True
        assert len(stored.events) == 1
        assert stored.events[0].event_metadata["decision"] == decision.decision
