"""Run against the exact predecessor archive during release assembly."""

import ast
import os
import runpy
import tarfile
from pathlib import Path
from uuid import uuid4

import pytest


def test_pinned_monitor_recipient_isolation():
    prepare = runpy.run_path(str(
        Path(__file__).resolve().parents[1] / "scripts/deployment/prepare_post18_monitor.py"
    ))["prepare_monitor"]
    with pytest.raises(ValueError):
        prepare(b"unrecognized monitor")
    archive = os.environ.get("TIME_TL_POST17_ARCHIVE")
    if not archive:
        pytest.skip("requires the post17 controller archive")
    with tarfile.open(archive) as packet:
        source = packet.extractfile(next(
            item for item in packet if item.name.endswith("/monitor.py")
        )).read()
    tree = ast.parse(prepare(source))
    tree.body = [
        node for node in tree.body if isinstance(node, ast.FunctionDef)
        and node.name in {
            "_outbox_rows", "expected_policy_cancellation", "explicit_private_refusal",
            "identity_error_deltas",
        }
    ]
    namespace = {}
    exec(compile(tree, "monitor.py", "exec"), namespace)
    compare = namespace["identity_error_deltas"]

    def sample(*rows):
        return {
            "outbox_policy_rows": list(rows),
            "outbox_dead_total": sum(row["dead"] for row in rows),
            "outbox_retry_total": sum(row["attempts"] for row in rows),
        }

    refusal = dict(
        id=str(uuid4()), attempts=1, dead=True, delivered=False, dispatch_started=True,
        indeterminate=False, error="telegram_recipient_refused", event="ALERT_STARTED",
        aggregate="alert_scope",
    )
    assert compare(sample(refusal), sample()) == (0, 0)
    assert compare(sample(refusal), sample(refusal)) == (0, 0)
    for changes in (
        dict(error="delivery_outcome_indeterminate", indeterminate=True),
        dict(indeterminate=True), dict(aggregate="schedule"), dict(dispatch_started=False),
        dict(delivered=True), dict(attempts=2), dict(error="telegram_permanent"),
    ):
        failure = dict(refusal, **changes)
        with pytest.raises(ValueError):
            compare(sample(failure), sample(refusal))
        failure["id"] = str(uuid4())
        assert compare(sample(refusal, failure), sample()) == (1, failure["attempts"])
