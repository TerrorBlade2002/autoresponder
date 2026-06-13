"""Multi-inbox token_path + canonical-status CHECK constraints.

- mailboxes.token_path: per-mailbox OAuth token file so ONE process serves all
  3 inboxes (identity is data, not process config).
- CHECK constraints: leads.status / scheduled_jobs.status /
  outbound_messages.send_status are DB-enforced to the canonical vocabularies.

Revision ID: c7d2e91a4b3f
Revises: b5aeb4f07fa6
Create Date: 2026-06-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "c7d2e91a4b3f"
down_revision = "b5aeb4f07fa6"
branch_labels = None
depends_on = None

_LEAD_STATUSES = (
    "new", "not_interested", "details_complete", "awaiting_details", "followup_sent",
    "partial_details", "needs_human", "closed_no_response", "failed",
)


def upgrade() -> None:
    op.add_column("mailboxes", sa.Column("token_path", sa.String(length=512), nullable=True))
    op.create_check_constraint(
        "ck_leads_status_canonical",
        "leads",
        "status IN ({})".format(", ".join(f"'{s}'" for s in _LEAD_STATUSES)),
    )
    op.create_check_constraint(
        "ck_jobs_status_canonical",
        "scheduled_jobs",
        "status IN ('pending', 'running', 'completed', 'failed', 'cancelled')",
    )
    op.create_check_constraint(
        "ck_outbox_send_status_canonical",
        "outbound_messages",
        "send_status IN ('pending', 'sent', 'failed')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_outbox_send_status_canonical", "outbound_messages", type_="check")
    op.drop_constraint("ck_jobs_status_canonical", "scheduled_jobs", type_="check")
    op.drop_constraint("ck_leads_status_canonical", "leads", type_="check")
    op.drop_column("mailboxes", "token_path")
