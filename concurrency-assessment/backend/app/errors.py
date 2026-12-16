"""Domain errors mapped to HTTP responses in app.api.routes."""


class NotFound(Exception):
    pass


class ConversationBusy(Exception):
    """Another request currently holds the conversation lease."""


class VersionConflict(Exception):
    """Optimistic concurrency check failed: state changed since it was read."""
