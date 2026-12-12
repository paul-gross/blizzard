"""Join the binding history and usage migration branches."""

revision = "20261212_1000_merge_history_usage"
down_revision = ("20261210_1000_binding_history", "20261210_1000_usage_effort")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
