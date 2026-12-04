"""Persist owner-authored action voice names outside immutable action content."""

import sqlalchemy as sa
from alembic import op

revision = "0026_action_name_overrides"
down_revision = "0025_manual_action_approvals"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "action_name_overrides",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("owner_id", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("action_id", sa.Uuid(), nullable=False),
        sa.Column("analysis_id", sa.Uuid(), nullable=False),
        sa.Column("deck_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("action_sha256", sa.String(length=64), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=False),
        sa.Column("request_sha256", sa.String(length=64), nullable=False),
        sa.CheckConstraint("sequence >= 0", name="ck_action_name_overrides_sequence"),
        sa.CheckConstraint(
            "length(name) BETWEEN 1 AND 128", name="ck_action_name_overrides_name_length"
        ),
        sa.CheckConstraint(
            "action_sha256 ~ '^[0-9a-f]{64}$'", name="ck_action_name_overrides_action_digest"
        ),
        sa.CheckConstraint(
            "request_sha256 ~ '^[0-9a-f]{64}$'", name="ck_action_name_overrides_request_digest"
        ),
        sa.ForeignKeyConstraint(
            ["action_id", "analysis_id", "deck_id", "owner_id"],
            [
                "slide_actions.id",
                "slide_actions.analysis_id",
                "slide_actions.deck_id",
                "slide_actions.owner_id",
            ],
            name="fk_action_name_overrides_action_identity",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["owner_id"],
            ["users.id"],
            name="fk_action_name_overrides_owner_id_users",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="pk_action_name_overrides"),
        sa.UniqueConstraint(
            "action_id", "sequence", name="uq_action_name_overrides_action_sequence"
        ),
        sa.UniqueConstraint(
            "owner_id", "request_id", name="uq_action_name_overrides_owner_request"
        ),
    )
    for column in ("owner_id", "action_id", "analysis_id", "deck_id"):
        op.create_index(f"ix_action_name_overrides_{column}", "action_name_overrides", [column])
    op.execute("""
        CREATE FUNCTION prevent_action_name_override_update() RETURNS trigger AS $$
        BEGIN
            RAISE EXCEPTION 'action name history cannot be changed';
        END;
        $$ LANGUAGE plpgsql
    """)
    op.execute("""CREATE TRIGGER action_name_overrides_immutable
        BEFORE UPDATE ON action_name_overrides
        FOR EACH ROW EXECUTE FUNCTION prevent_action_name_override_update()""")


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT count(*) FROM action_name_overrides")):
        raise RuntimeError("Preserve action name history before downgrading")
    op.execute("DROP TRIGGER action_name_overrides_immutable ON action_name_overrides")
    op.execute("DROP FUNCTION prevent_action_name_override_update()")
    op.drop_table("action_name_overrides")
