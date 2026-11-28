"""Linux subprocess identities and ancestry for real process-lifecycle tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProcessIdentity:
    pid: int
    parent_pid: int
    started: str
    command: str
    state: str


def process_identity(pid: int) -> ProcessIdentity | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except FileNotFoundError, ProcessLookupError:
        return None
    prefix, suffix = stat.rsplit(")", 1)
    fields = suffix.split()
    return ProcessIdentity(
        pid=pid,
        parent_pid=int(fields[1]),
        started=fields[19],
        command=prefix.split("(", 1)[1],
        state=fields[0],
    )


def process_descendants(parent_pid: int) -> list[ProcessIdentity]:
    children: dict[int, list[ProcessIdentity]] = {}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdecimal():
            continue
        identity = process_identity(int(entry.name))
        if identity is not None:
            children.setdefault(identity.parent_pid, []).append(identity)
    descendants: list[ProcessIdentity] = []
    remaining = [parent_pid]
    seen = {parent_pid}
    while remaining:
        for identity in children.get(remaining.pop(), []):
            if identity.pid in seen:
                continue
            seen.add(identity.pid)
            descendants.append(identity)
            remaining.append(identity.pid)
    return descendants
