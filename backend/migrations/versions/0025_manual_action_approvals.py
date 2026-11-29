"""Record explicit owner approvals separately from validator results."""

import sqlalchemy as sa
from alembic import op

revision = "0025_manual_action_approvals"
down_revision = "0024_preflight_publication"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "action_approvals",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("deck_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("operation", sa.String(length=8), nullable=False),
        sa.Column("action_sha256", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("request_sha256", sa.String(length=64), nullable=False),
        sa.CheckConstraint(
            "action_sha256 ~ '^[0-9a-f]{64}$'", name="ck_action_approvals_action_digest"
        ),
        sa.CheckConstraint(
            "operation IN ('approve','revoke')", name="ck_action_approvals_operation"
        ),
        sa.CheckConstraint("sequence >= 0", name="ck_action_approvals_sequence"),
        sa.CheckConstraint(
            "request_sha256 ~ '^[0-9a-f]{64}$'", name="ck_action_approvals_request_digest"
        ),
        sa.ForeignKeyConstraint(
            ["action_id", "analysis_id", "deck_id", "owner_id"],
            [
                "slide_actions.id",
                "slide_actions.analysis_id",
                "slide_actions.deck_id",
                "slide_actions.owner_id",
            ],
            name="fk_action_approvals_action_identity",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_action_approvals_owner_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_action_approvals"),
        sa.UniqueConstraint("action_id", "sequence", name="uq_action_approvals_action_sequence"),
        sa.UniqueConstraint("owner_id", "request_id", name="uq_action_approvals_owner_request"),
    )
    for column in ("owner_id", "action_id", "analysis_id", "deck_id"):
        op.create_index(f"ix_action_approvals_{column}", "action_approvals", [column])
    op.execute(
        """
        CREATE FUNCTION prevent_action_approval_update() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'action approval history cannot be changed';
        END;
        $$ LANGUAGE plpgsql
        """
    )
    op.execute(
        """CREATE TRIGGER action_approvals_immutable
        BEFORE UPDATE ON action_approvals
        FOR EACH ROW EXECUTE FUNCTION prevent_action_approval_update()"""
    )


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM action_approvals")):
        raise RuntimeError("Preserve manual action approval history before downgrading")
    op.execute("DROP TRIGGER action_approvals_immutable ON action_approvals")
    op.execute("DROP FUNCTION prevent_action_approval_update()")
    op.drop_table("action_approvals")
