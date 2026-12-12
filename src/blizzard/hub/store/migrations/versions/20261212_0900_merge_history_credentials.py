"""Join the repository history and credential migration branches."""

revision = "20261212_0900_merge_history_credentials"
down_revision = ("20261210_1000_target_history", "20261211_0900_credential_references_required")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
