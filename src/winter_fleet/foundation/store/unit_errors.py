"""The misuse errors of a write unit, free of the database stack so a domain module can name them."""


class TransactionMisuse(RuntimeError):
    """A transaction was used outside its lifetime or without the required authority."""


class GraduationError(TransactionMisuse):
    """A transaction cannot acquire locks after a statement or a prior graduation."""
