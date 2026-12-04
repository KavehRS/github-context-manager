class GCMError(Exception):
    """Base class for all GitHub Context Manager errors."""


class ConfigError(GCMError):
    pass


class CredentialsError(GCMError):
    pass


class GitHubAPIError(GCMError):
    def __init__(self, message: str, status: int | None = None, path: str | None = None):
        super().__init__(message)
        self.status = status
        self.path = path


class NotFoundError(GitHubAPIError):
    pass


class ConflictError(GitHubAPIError):
    """The branch moved while a commit was being prepared, or the repository is empty."""


class GrokAPIError(GCMError):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class InvalidModelOutputError(GCMError):
    pass


class BudgetExceededError(GCMError):
    pass


class SafetyViolationError(GCMError):
    def __init__(self, message: str, path: str | None = None, rule: str | None = None):
        super().__init__(message)
        self.path = path
        self.rule = rule
