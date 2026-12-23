"""No app-facing response or event payload may carry what an agent privately thought or scored."""

from typing import Any

PRIVATE_KEYS = {
    "inner_thought",
    "signals",
    "interest_delta",
    "wants_to_end",
    "reciprocity",
    "shared_ground",
    "humour_fit",
    "friction_handled",
    "score",
    "rating",
    "overall",
}


def assert_no_private(payload: Any) -> None:
    """Raise AssertionError naming the path of the first private key in a JSON-like payload."""
    stack = [((), payload)]
    while stack:
        path, value = stack.pop()
        if isinstance(value, dict):
            for key, child in value.items():
                if key in PRIVATE_KEYS:
                    where = ".".join([*path, key])
                    # Raised explicitly, so that `python -O` cannot switch the check off.
                    raise AssertionError(f"private key at {where}")
                stack.append(((*path, str(key)), child))
        elif isinstance(value, (list, tuple)):
            stack.extend(((*path, str(i)), child) for i, child in enumerate(value))
