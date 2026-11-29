"""출발일 임박 알림 발송 기록: 022 -> 023."""
import sqlalchemy as sa

from alembic import op

revision = "023"
down_revision = "022"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "ticket_departure_reminders",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column(
            "ticket_id",
            sa.String(),
            sa.ForeignKey("tickets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "user_id",
            sa.String(),
            sa.ForeignKey("users.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("days_before", sa.Integer(), nullable=False),
        sa.Column(
            "sent_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        # 같은 티켓·수신자·임계값으로 두 번 발송되지 않게 DB가 막는다.
        sa.UniqueConstraint(
            "ticket_id",
            "user_id",
            "days_before",
            name="uq_ticket_departure_reminders_target",
        ),
    )
    op.create_index(
        "ix_ticket_departure_reminders_ticket_id",
        "ticket_departure_reminders",
        ["ticket_id"],
    )
    op.create_index(
        "ix_ticket_departure_reminders_user_id",
        "ticket_departure_reminders",
        ["user_id"],
    )


def downgrade():
    op.drop_index(
        "ix_ticket_departure_reminders_user_id",
        table_name="ticket_departure_reminders",
    )
    op.drop_index(
        "ix_ticket_departure_reminders_ticket_id",
        table_name="ticket_departure_reminders",
    )
    op.drop_table("ticket_departure_reminders")
