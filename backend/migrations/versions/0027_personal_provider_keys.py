"""Owner-bound encrypted personal provider credentials; additive to existing workflows."""

import sqlalchemy as sa
from alembic import op

revision = "0027_personal_provider_keys"
down_revision = "0026_action_name_overrides"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "provider_credentials",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("provider", sa.String(16), nullable=False),
        sa.Column("ciphertext", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint("provider IN ('deepgram','cohere','claude')", name="provider"),
        sa.CheckConstraint(
            "octet_length(ciphertext) BETWEEN 1 AND 8192",
            name="ciphertext_size",
        ),
        sa.ForeignKeyConstraint(["owner_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("owner_id", "provider"),
    )
    op.create_index("ix_provider_credentials_owner_id", "provider_credentials", ["owner_id"])


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM provider_credentials")):
        raise RuntimeError("Remove personal provider credentials before downgrading")
    op.drop_table("provider_credentials")
