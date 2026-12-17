"""Static checks on the Step Functions definition (infra/stacks/app/order_workflow.asl.json.tftpl).

The workflow is infrastructure, but it has logic: which errors retry, which compensate, which fail.
A typo in an error name would silently turn a business failure into a stuck order, so these tests
parse the definition and check it against the real exception classes.
"""

import inspect
import json
import re
from collections import deque
from pathlib import Path

import pytest

from orderflow.common import errors

TEMPLATE = Path(__file__).resolve().parents[2] / "infra" / "stacks" / "app" / "order_workflow.asl.json.tftpl"
BUILTIN_PREFIXES = ("States.", "Lambda.")


@pytest.fixture(scope="module")
def definition():
    # Terraform fills ${...} placeholders with Lambda ARNs: substitute dummies to get plain JSON
    def dummy_arn(match):
        return f"arn:aws:lambda:us-east-1:123456789012:function:{match.group(1)}"

    return json.loads(re.sub(r"\$\{(\w+)\}", dummy_arn, TEMPLATE.read_text()))


@pytest.fixture(scope="module")
def states(definition):
    return definition["States"]


def targets(state):
    found = []
    if "Next" in state:
        found.append(state["Next"])
    found += [catch["Next"] for catch in state.get("Catch", [])]
    return found


def test_start_state_exists(definition, states):
    assert definition["StartAt"] in states


def test_every_transition_points_at_a_real_state(states):
    for name, state in states.items():
        for target in targets(state):
            assert target in states, f"{name} -> {target} does not exist"


def test_every_state_is_reachable(definition, states):
    seen, queue = set(), deque([definition["StartAt"]])
    while queue:
        name = queue.popleft()
        if name in seen:
            continue
        seen.add(name)
        queue.extend(targets(states[name]))
    assert seen == set(states), f"unreachable: {set(states) - seen}"


def test_every_task_either_continues_or_ends(states):
    for name, state in states.items():
        if state["Type"] == "Task":
            assert "Next" in state or state.get("End"), f"{name} is a dead end"


def test_error_names_match_real_exception_classes(states):
    classes = inspect.getmembers(errors, inspect.isclass)
    known = {name for name, cls in classes if issubclass(cls, Exception)}
    for name, state in states.items():
        for rule in state.get("Retry", []) + state.get("Catch", []):
            for error in rule["ErrorEquals"]:
                is_known = error.startswith(BUILTIN_PREFIXES) or error in known
                assert is_known, f"{name}: unknown error {error!r}"


def test_catch_all_is_always_last(states):
    for name, state in states.items():
        catches = state.get("Catch", [])
        for catch in catches[:-1]:
            assert "States.ALL" not in catch["ErrorEquals"], f"{name}: States.ALL must be the last Catch"


def test_every_business_outcome_is_a_successful_execution(states):
    # CONFIRMED and FAILED are both valid, handled outcomes. Only an unhandled problem may fail the execution.
    assert states["OrderCompleted"]["Type"] == "Succeed"
    assert states["OrderRejected"]["Type"] == "Succeed"
    assert states["WorkflowFailed"]["Type"] == "Fail"


def test_insufficient_stock_goes_straight_to_failure_without_a_refund(states):
    catch = next(c for c in states["ReserveInventory"]["Catch"] if "InsufficientStock" in c["ErrorEquals"])
    assert catch["Next"] == "MarkFailedInsufficientStock"  # nothing was reserved, so nothing to release


def test_payment_failures_release_the_stock_before_failing(states):
    catches = {tuple(c["ErrorEquals"]): c["Next"] for c in states["ProcessPayment"]["Catch"]}
    declined_release = catches[("PaymentDeclined",)]
    unexpected_release = catches[("States.ALL",)]
    for release_state in (declined_release, unexpected_release):
        assert states[release_state]["Resource"] == "arn:aws:states:::lambda:invoke"
        assert "release_inventory" in states[release_state]["Parameters"]["FunctionName"]
        assert states[states[release_state]["Next"]]["Parameters"]["Payload"]["status"] == "FAILED"


def test_unexpected_reservation_errors_also_release_the_stock(states):
    # A timeout can happen AFTER the reservation committed, so releasing (idempotent) is the safe move
    catch = next(c for c in states["ReserveInventory"]["Catch"] if c["ErrorEquals"] == ["States.ALL"])
    assert "release_inventory" in states[catch["Next"]]["Parameters"]["FunctionName"]


def test_transient_errors_are_retried_with_backoff(states):
    payment_retry = states["ProcessPayment"]["Retry"][0]
    assert "TransientPaymentError" in payment_retry["ErrorEquals"]
    assert payment_retry["MaxAttempts"] >= 2
    assert payment_retry["BackoffRate"] > 1
    assert "PaymentDeclined" not in payment_retry["ErrorEquals"]  # a declined card must never be retried
    reserve_retry = states["ReserveInventory"]["Retry"][0]
    assert "TransientInventoryError" in reserve_retry["ErrorEquals"]


def test_confirming_is_the_only_path_that_marks_confirmed(states):
    confirmed = [
        name
        for name, state in states.items()
        if state.get("Parameters", {}).get("Payload", {}).get("status") == "CONFIRMED"
    ]
    assert confirmed == ["MarkConfirmed"]
