"""Process discovery uses live Linux stat records without task children files."""

from __future__ import annotations

import os
import subprocess
import sys

from speleodb.testing.processes import process_descendants
from speleodb.testing.processes import process_identity

CHILD_SCRIPT = "import sys; print('ready', flush=True); sys.stdin.read()"


def test_process_discovery_finds_live_child_and_preserves_its_identity() -> None:
    with subprocess.Popen(  # noqa: S603 - fixed interpreter and child script.
        [sys.executable, "-c", CHILD_SCRIPT],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        assert child.stdout is not None
        assert child.stdout.readline().strip() == "ready"
        identity = process_identity(child.pid)
        assert identity is not None
        assert identity.parent_pid == os.getpid()
        assert any(
            descendant.pid == child.pid and descendant.started == identity.started
            for descendant in process_descendants(os.getpid())
        )
    current = process_identity(child.pid)
    assert current is None or current.started != identity.started
