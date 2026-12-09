class AgentRelayError(Exception):
    """An expected application error."""

    exit_code = 1


class ValidationError(AgentRelayError):
    exit_code = 2


class ConflictError(AgentRelayError):
    exit_code = 3


class StorageError(AgentRelayError):
    pass
