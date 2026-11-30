"""Development web workers reload source and templates while ignoring scratch data."""

from __future__ import annotations

import os
import subprocess
import time
from pathlib import Path

WEB_LAUNCHER = Path(__file__).resolve().parents[1] / "start-web"
WSGI_PROBE = """
import os
from pathlib import Path

from survey_lib import VALUE

with Path('starts').open('a') as stream:
    print(os.environ['DJANGO_SETTINGS_MODULE'], VALUE, file=stream)

def application(environ, start_response):
    start_response('200 OK', [])
    return [b'ok']
"""


def test_local_reloader_watches_application_overlay_and_template_changes(
    tmp_path: Path,
) -> None:
    config: Path = tmp_path / "config"
    config.mkdir()
    (config / "__init__.py").touch()
    source: Path = config / "wsgi.py"
    source.write_text(WSGI_PROBE)
    library: Path = tmp_path / "overlay" / "survey_lib"
    library.mkdir(parents=True)
    overlay: Path = library / "__init__.py"
    overlay.write_text("VALUE = 'initial'\n")
    template: Path = config / "templates" / "page.html"
    template.parent.mkdir()
    template.touch()

    starts: Path = tmp_path / "starts"
    log: Path = tmp_path / "granian.log"
    environment: dict[str, str] = os.environ | {
        "GRANIAN_PORT": "0",
        "PYTHONPATH": str(library.parent),
    }
    environment.pop("DJANGO_SETTINGS_MODULE", None)

    with (
        log.open("w") as output,
        subprocess.Popen(  # noqa: S603
            [str(WEB_LAUNCHER)],
            cwd=tmp_path,
            env=environment,
            stdout=output,
            stderr=subprocess.STDOUT,
        ) as process,
    ):

        def wait_for_start(count: int) -> list[str]:
            deadline: float = time.monotonic() + 10
            while time.monotonic() < deadline:
                assert process.poll() is None, log.read_text()
                records: list[str] = (
                    starts.read_text().splitlines() if starts.exists() else []
                )
                if len(records) >= count:
                    return records
                time.sleep(0.05)
            raise AssertionError(log.read_text())

        try:
            assert wait_for_start(1) == ["config.settings.local initial"]
            for ignored in (".workdir/git/generated.py", "config/static/asset.js"):
                path: Path = tmp_path / ignored
                path.parent.mkdir(parents=True)
                path.write_text("generated")
            time.sleep(1)
            assert len(starts.read_text().splitlines()) == 1

            source.write_text(WSGI_PROBE + "\n")
            wait_for_start(2)
            overlay.write_text("VALUE = 'updated overlay'\n")
            assert wait_for_start(3)[-1] == "config.settings.local updated overlay"
            template.write_text("Updated")
            wait_for_start(4)
        finally:
            process.terminate()
            process.wait(timeout=10)
