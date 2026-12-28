"""Shared failure taxonomy and bounded retry policy for Team-Lead fallbacks."""

FAILURE_CLASSES = (
    "quota_exhausted",
    "rate_limited",
    "transient",
    "model_unsupported",
    "auth",
    "permission",
    "invalid_request",
    "policy_refusal",
    "unknown",
    "execution_uncertain",
)

TERMINAL_FAILURES = {"invalid_request", "policy_refusal"}
ACCOUNT_WIDE_FAILURES = {"auth"}
ACCOUNT_MODEL_FAILURES = {"quota_exhausted", "model_unsupported", "permission"}
RETRYABLE_FAILURES = {"rate_limited", "transient", "unknown", "execution_uncertain"}

MAX_ATTEMPTS_PER_TARGET = 2
MAX_ATTEMPTS_PER_PROFILE = 3
MAX_ATTEMPTS_TOTAL = 5


def validate_failure_class(value):
    if value not in FAILURE_CLASSES:
        raise ValueError(
            f"unknown failure class {value!r}; expected one of {', '.join(FAILURE_CLASSES)}"
        )
    return value


def failure_scope(value):
    """Return the exclusion scope used by the selector."""
    validate_failure_class(value)
    if value in TERMINAL_FAILURES:
        return "terminal"
    if value == "execution_uncertain":
        return "task"
    if value in ACCOUNT_WIDE_FAILURES:
        return "account"
    return "account_model"


def retry_policy(value):
    """Expose a machine-readable retry policy for callers and tests."""
    validate_failure_class(value)
    if value == "quota_exhausted":
        return {"retry": False, "next": "account", "scope": "account_model"}
    if value == "rate_limited":
        return {"retry": True, "max_retries": 1, "next": "same_target", "scope": "account_model"}
    if value == "transient":
        return {"retry": True, "max_retries": 1, "next": "account_or_profile", "scope": "account_model"}
    if value in {"model_unsupported", "permission"}:
        return {"retry": False, "next": "account_or_profile", "scope": "account_model"}
    if value == "auth":
        return {"retry": False, "next": "profile", "scope": "account"}
    if value in TERMINAL_FAILURES:
        return {"retry": False, "next": "stop", "scope": "terminal"}
    if value == "execution_uncertain":
        return {"retry": False, "next": "check_status", "scope": "task"}
    return {"retry": True, "max_retries": 1, "next": "account_or_profile", "scope": "account_model"}


def classify_failure(error_code):
    """Normalize common provider error labels without guessing on unknown values."""
    if not isinstance(error_code, str):
        return "unknown"
    key = error_code.strip().casefold().replace("-", "_").replace(" ", "_")
    aliases = {
        "quota": "quota_exhausted",
        "quota_exhausted": "quota_exhausted",
        "rate_limit": "rate_limited",
        "ratelimited": "rate_limited",
        "unsupported": "model_unsupported",
        "unauthorized": "auth",
        "forbidden": "permission",
        "bad_request": "invalid_request",
        "policy": "policy_refusal",
        "uncertain": "execution_uncertain",
    }
    return aliases.get(key, key if key in FAILURE_CLASSES else "unknown")
