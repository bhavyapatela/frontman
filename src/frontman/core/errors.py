from typing import Any


class FrontmanError(Exception):
    """Base domain exception for all FRONTMAN subsystems."""

    default_code: str = "FRONTMAN_ERROR"
    default_recoverable: bool = False

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        recoverable: bool | None = None,
        context: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message: str = message
        self.code: str = code if code is not None else self.default_code
        self.recoverable: bool = (
            recoverable if recoverable is not None else self.default_recoverable
        )
        self.context: dict[str, Any] = dict(context) if context is not None else {}

    def to_dict(self) -> dict[str, Any]:
        """Return a structured, serializable representation of the error."""
        return {
            "error_type": type(self).__name__,
            "code": self.code,
            "message": self.message,
            "recoverable": self.recoverable,
            "context": dict(self.context),
        }


class ConfigurationError(FrontmanError, RuntimeError):
    """Raised when configuration is missing, invalid, or unsafe."""

    default_code = "CONFIGURATION_ERROR"
    default_recoverable = False


class DatabaseError(FrontmanError):
    """Raised for database connectivity, transaction, or persistence failures."""

    default_code = "DATABASE_ERROR"
    default_recoverable = True


class ArtifactError(FrontmanError):
    """Raised when artifact creation, versioning, or checksum validation fails."""

    default_code = "ARTIFACT_ERROR"
    default_recoverable = False


class WorkflowError(FrontmanError):
    """Raised when workflow state transitions or execution invariants fail."""

    default_code = "WORKFLOW_ERROR"
    default_recoverable = False


class ApprovalWorkflowError(FrontmanError):
    """Raised when approval gate creation, lookup, or resolution fails."""

    default_code = "APPROVAL_WORKFLOW_ERROR"
    default_recoverable = True


class BudgetError(FrontmanError):
    """Raised when token budget reservation or accounting limits are exceeded."""

    default_code = "BUDGET_ERROR"
    default_recoverable = False


class SecurityPolicyError(FrontmanError):
    """Raised when a security policy, path rule, or command restriction is violated."""

    default_code = "SECURITY_POLICY_ERROR"
    default_recoverable = False


class RecoveryError(FrontmanError):
    """Raised when crash recovery cannot safely reconcile workspace or DB state."""

    default_code = "RECOVERY_ERROR"
    default_recoverable = False


class ValidationError(FrontmanError):
    """Raised when domain input, DAG topology, or schema validation fails."""

    default_code = "VALIDATION_ERROR"
    default_recoverable = False
