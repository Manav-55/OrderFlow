"""Domain errors.

IMPORTANT: Step Functions matches Lambda failures by the exception CLASS NAME (the Lambda
`errorType`). The state machine in infra/stacks/app/workflow.tf lists these names in its Retry and
Catch blocks, and tests/unit/test_state_machine.py checks that they stay in sync.
Renaming a class here means renaming it there.
"""


class OrderflowError(Exception):
    """Base class for all domain errors."""


class ValidationError(OrderflowError):
    """The request is malformed (becomes HTTP 400)."""


class OrderNotFound(OrderflowError):
    """No such order."""


class InvalidTransition(OrderflowError):
    """The order is not in a state that allows this change."""


# ---- saga business failures: the workflow compensates and marks the order FAILED ----
class InsufficientStock(OrderflowError):
    """At least one SKU does not have enough stock."""


class PaymentDeclined(OrderflowError):
    """The payment provider refused the charge (permanent: do not retry)."""


# ---- transient failures: the workflow retries with backoff ----
class TransientPaymentError(OrderflowError):
    """The payment provider timed out or is unavailable (temporary: retry)."""


class TransientInventoryError(OrderflowError):
    """The inventory transaction was throttled or conflicted (temporary: retry)."""
