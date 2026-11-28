# -*- coding: utf-8 -*-

"""Upload failures exercised through real GitLab, Git, SQL, and Sentry SDK paths."""

from __future__ import annotations

import io
import json
import logging
import pathlib
import shutil
import tempfile
import uuid
from functools import partial
from typing import TYPE_CHECKING
from typing import cast
from unittest.mock import patch
from zipfile import BadZipFile
from zipfile import ZipFile

import git
import gitlab.exceptions
import pytest
import sentry_sdk
from allauth.account.models import EmailAddress
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db import transaction
from django.db.models.signals import post_save
from django.db.utils import IntegrityError
from django.http import Http404
from django.test import RequestFactory
from django.test import TransactionTestCase
from django.test import override_settings
from django.urls import reverse
from django.views.static import serve
from django_celery_results.models import TaskResult
from git.exc import GitCommandError
from parameterized.parameterized import parameterized
from rest_framework import status
from rest_framework.exceptions import ParseError
from rest_framework.exceptions import UnsupportedMediaType
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.test import APIClient
from sentry_sdk.integrations.dedupe import DedupeIntegration
from sentry_sdk.integrations.logging import LoggingIntegration

from speleodb.api.v2.tests.factories import ProjectFactory
from speleodb.api.v2.tests.factories import TokenFactory
from speleodb.api.v2.tests.factories import UserProjectPermissionFactory
from speleodb.common.enums import PermissionLevel
from speleodb.common.enums import ProjectType
from speleodb.common.enums import TaskResultStatus
from speleodb.gis.models import ProjectGeoJSON
from speleodb.git_engine.core import GIT_COMMITTER
from speleodb.git_engine.core import GitCommit
from speleodb.git_engine.core import GitRepo
from speleodb.git_engine.gitlab_manager import GitlabCredentials
from speleodb.git_engine.gitlab_manager import GitlabError
from speleodb.git_engine.gitlab_manager import GitlabManager
from speleodb.middleware import DRFWrapResponseMiddleware
from speleodb.surveys.models import FileFormat
from speleodb.surveys.models import Format
from speleodb.surveys.models import Project
from speleodb.surveys.models import ProjectCommit
from speleodb.testing.gitlab_pool import canonical_project
from speleodb.testing.gitlab_pool import canonical_user
from speleodb.testing.gitlab_pool import get_pool
from speleodb.utils.exceptions import FileRejectedError
from speleodb.utils.user_identity import DEFAULT_USER_NAME

if TYPE_CHECKING:
    from collections.abc import Callable

    from django.http import HttpRequest
    from django.http import HttpResponse
    from gitlab.v4.objects.projects import Project as GitlabProject
    from rest_framework.authtoken.models import Token
    from sentry_sdk._types import Event
    from sentry_sdk._types import Hint

    from speleodb.users.models import User

BASE_DIR: pathlib.Path = pathlib.Path(__file__).parent / "artifacts"
COMMIT_FAILURE_MARKER: str = "SpeleoDB integration commit hook rejected upload"


class SentryEventTestCase(TransactionTestCase):
    """Observe native SDK event construction without substituting its transport.

    An empty DSN disables external delivery. The supported ``before_send`` hook
    observes the event and original exception produced by the real SDK; these
    assertions cover application reporting, not delivery to a Sentry server.
    """

    sentry_events: list[tuple[Event, Hint]]

    def setUp(self) -> None:
        super().setUp()
        self.sentry_events = []
        sentry_client: sentry_sdk.Client = sentry_sdk.Client(
            dsn="",
            default_integrations=False,
            auto_enabling_integrations=False,
            before_send=self._record_sentry_event,
        )
        self.addCleanup(sentry_client.close)
        scope: sentry_sdk.Scope = sentry_sdk.get_isolation_scope()
        self.addCleanup(scope.set_client, scope.client)
        scope.set_client(sentry_client)

    def _record_sentry_event(self, event: Event, hint: Hint) -> Event:
        self.sentry_events.append((event, hint))
        return event

    def _reported_exception(self, *, index: int = 0, count: int = 1) -> BaseException:
        assert len(self.sentry_events) == count, self.sentry_events
        event: Event
        hint: Hint
        event, hint = self.sentry_events[index]
        assert event.get("exception"), event
        exc_info = hint.get("exc_info")
        assert exc_info is not None
        exception: BaseException | None = exc_info[1]
        assert exception is not None
        return exception


@pytest.mark.skip_if_lighttest
@override_settings(DEBUG=False)
class UploadErrorHandlingTests(SentryEventTestCase):
    """Require successful real provisioning before exercising upload failures."""

    client: APIClient
    user: User
    token: Token
    project: Project
    repo: GitRepo
    remote_project: GitlabProject
    original_head: str
    original_commit_ids: set[str]

    def setUp(self) -> None:
        super().setUp()
        assert connection.settings_dict["ATOMIC_REQUESTS"] is True
        assert not connection.in_atomic_block
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        project_directory: str = temporary_directory.name
        settings_override = override_settings(
            DJANGO_GIT_PROJECTS_DIR=pathlib.Path(project_directory)
        )
        self.addCleanup(settings_override.disable)
        settings_override.enable()
        self.client = APIClient(enforce_csrf_checks=False)
        self.user = canonical_user("A")
        self.token = TokenFactory.create(user=self.user)
        EmailAddress.objects.get_or_create(
            user=self.user, email=self.user.email, verified=True, primary=True
        )
        self.project = canonical_project(
            role=PermissionLevel.READ_AND_WRITE,
            type=ProjectType.ARIANE,
            exclude_geojson=True,
        )
        UserProjectPermissionFactory.create(
            target=self.user,
            project=self.project,
            level=PermissionLevel.READ_AND_WRITE,
        )
        self.project.acquire_mutex(self.user)

        # Any real provisioning/authentication failure fails setup. It cannot
        # accidentally satisfy a later assertion that an upload returned 500.
        get_pool().prepare(self.project)
        self.repo = self.project.git_repo
        self.addCleanup(self.repo.close)
        remote_project: GitlabProject | None = GitlabManager._get_project(  # noqa: SLF001
            self.project
        )
        assert remote_project is not None
        self.remote_project = remote_project
        self.original_head = self.repo.head.commit.hexsha
        assert self._remote_head() == self.original_head
        self.project.construct_git_history_from_project(self.repo)
        self.original_commit_ids = set(
            ProjectCommit.objects.filter(project=self.project).values_list(
                "id", flat=True
            )
        )
        assert self.original_commit_ids == {self.original_head}
        assert not Format.objects.filter(project=self.project).exists()
        assert not ProjectGeoJSON.objects.filter(project=self.project).exists()

    def _remote_head(self) -> str:
        return str(
            self.remote_project.branches.get(settings.DJANGO_GIT_BRANCH_NAME).commit[
                "id"
            ]
        )

    def _do_upload(
        self,
        filename: str = "test_simple.tml",
        *,
        content: bytes | None = None,
        message: str = "integration failure upload",
        fileformat: FileFormat = FileFormat.ARIANE_TML,
        extra_artifacts: list[SimpleUploadedFile] | None = None,
    ) -> Response:
        artifact: SimpleUploadedFile = SimpleUploadedFile(
            filename,
            (BASE_DIR / "test_simple.tml").read_bytes() if content is None else content,
            content_type="application/octet-stream",
        )
        response = self.client.put(
            reverse(
                "api:v2:project-upload",
                kwargs={
                    "id": self.project.id,
                    "fileformat": fileformat.label.lower(),
                },
            ),
            {"artifact": [artifact, *(extra_artifacts or [])], "message": message},
            format="multipart",
            headers={"authorization": f"Token {self.token.key}"},
        )
        assert isinstance(response, Response)
        return response

    def _assert_no_upload_writes(self) -> None:
        # TransactionTestCase lets the request transaction actually exit. Query
        # persisted rows instead of inspecting a surrounding test's rollback flag.
        assert not connection.in_atomic_block
        assert not connection.needs_rollback
        assert not TaskResult.objects.filter(
            task_name="speleodb.gis.tasks.generate_project_geojson"
        ).exists()
        assert not Format.objects.filter(project=self.project).exists()
        assert not ProjectGeoJSON.objects.filter(project=self.project).exists()
        assert (
            set(
                ProjectCommit.objects.filter(project=self.project).values_list(
                    "id", flat=True
                )
            )
            == self.original_commit_ids
        )
        assert self._remote_head() == self.original_head

    def _checkout_contents(self) -> dict[pathlib.Path, bytes]:
        return {
            path.relative_to(self.repo.path): path.read_bytes()
            for path in self.repo.path.rglob("*")
            if path.is_file() and ".git" not in path.relative_to(self.repo.path).parts
        }

    @parameterized.expand(
        [
            ("plain", "x" * 1025),
            ("newline_expansion", "x" * 1022 + "\ny"),
        ]
    )
    def test_oversized_normalized_message_preserves_upload_state(
        self, name: str, message: str
    ) -> None:
        contents = self._checkout_contents()

        response = self._do_upload(message=message)

        assert response.status_code == status.HTTP_400_BAD_REQUEST, (
            name,
            response.data,
        )
        assert "1024" in response.data["error"]
        assert "normalized" in response.data["error"].lower()
        assert message not in response.data["error"]
        self._assert_no_upload_writes()
        assert self.repo.head.commit.hexsha == self.original_head
        assert self._checkout_contents() == contents

        # The next writer must be able to use the same project and its history.
        self.project.release_mutex(self.user)
        self.user = canonical_user("B")
        self.token = TokenFactory.create(user=self.user)
        UserProjectPermissionFactory.create(
            target=self.user,
            project=self.project,
            level=PermissionLevel.READ_AND_WRITE,
        )
        EmailAddress.objects.get_or_create(
            user=self.user, email=self.user.email, verified=True, primary=True
        )
        self.project.acquire_mutex(self.user)
        accepted = self._do_upload(message="Valid upload after mutex handoff")
        assert accepted.status_code == status.HTTP_200_OK, accepted.data
        commit = ProjectCommit.objects.get(pk=accepted.data["hexsha"])
        assert commit.project_id == self.project.id
        assert commit.message == "Valid upload after mutex handoff"
        assert self._remote_head() == commit.id

    @parameterized.expand(
        [
            ("plain_boundary", "x" * 1024, "x" * 1024),
            ("newline_boundary", "x" * 1021 + "\ny", "x" * 1021 + ". y"),
            ("trimmed_boundary", " \r\n" + "x" * 1024 + "\n ", "x" * 1024),
            ("unicode_boundary", "é" * 1024, "é" * 1024),
        ]
    )
    def test_normalized_message_boundary_is_preserved(
        self, name: str, message: str, expected: str
    ) -> None:
        response = self._do_upload(message=message)

        assert response.status_code == status.HTTP_200_OK, (name, response.data)
        commit = ProjectCommit.objects.get(pk=response.data["hexsha"])
        assert commit.message == expected
        git_message = self.repo.commit(commit.id).message
        if isinstance(git_message, bytes):
            git_message = git_message.decode("utf-8")
        assert git_message.rstrip("\n") == expected
        assert self._remote_head() == commit.id

    @parameterized.expand(
        [
            ("aggregate_boundary", (2048, 2048), status.HTTP_200_OK),
            ("aggregate_over", (2048, 2049), status.HTTP_400_BAD_REQUEST),
            ("individual_boundary", (3072,), status.HTTP_200_OK),
            ("individual_over", (3073,), status.HTTP_400_BAD_REQUEST),
            ("file_count_over", (1, 1, 1), status.HTTP_400_BAD_REQUEST),
        ]
    )
    @override_settings(
        DJANGO_GIT_COMMIT_TOTAL_FILESIZE_MB_LIMIT=4 / 1024,
        DJANGO_GIT_UPLOAD_INDIVIDUAL_FILESIZE_MB_LIMIT=3 / 1024,
        DJANGO_UPLOAD_INDIVIDUAL_FILESIZE_MB_LIMIT=1 / 1024,
        DJANGO_UPLOAD_TOTAL_FILES_LIMIT=2,
    )
    def test_uploaded_artifact_limits(
        self, name: str, sizes: tuple[int, ...], expected_status: int
    ) -> None:
        contents = self._checkout_contents()
        artifacts = [
            SimpleUploadedFile(f"size-{index}.txt", b"x" * size)
            for index, size in enumerate(sizes)
        ]

        response = self._do_upload(
            filename="size-0.txt",
            content=b"x" * sizes[0],
            fileformat=FileFormat.AUTO,
            extra_artifacts=artifacts[1:],
        )

        assert response.status_code == expected_status, response.data
        if expected_status == status.HTTP_200_OK:
            commit = ProjectCommit.objects.get(pk=response.data["hexsha"])
            assert self._remote_head() == commit.id
            for index, size in enumerate(sizes):
                assert (
                    self.repo.commit(commit.id)
                    .tree.get_file(pathlib.Path(f"documents/size-{index}.txt"))
                    .content.getvalue()
                    == b"x" * size
                )
        else:
            error = response.data["error"]
            if name == "file_count_over":
                assert "Too many files" in error
                assert "maximum number of files allowed: 2" in error
            else:
                limit = 4 / 1024 if name == "aggregate_over" else 3 / 1024
                assert f"{sum(sizes) / 1024**2} MiB" in error
                assert f"{limit} MiB" in error
            self._assert_no_upload_writes()
            assert self.repo.head.commit.hexsha == self.original_head
            assert self._checkout_contents() == contents

    def test_repaired_account_upload_with_stale_empty_name_succeeds(self) -> None:
        self.user.name = DEFAULT_USER_NAME
        self.user.save(update_fields=["name"])
        # A request can retain an older user instance while a migration repairs
        # its row. Keep the database invariant and exercise that stale instance.
        self.user.name = ""
        self.client.force_authenticate(user=self.user)

        response: Response = self._do_upload(message="Legacy unnamed author upload")

        assert response.status_code == status.HTTP_200_OK
        commit: ProjectCommit = ProjectCommit.objects.get(
            project=self.project,
            message="Legacy unnamed author upload",
        )
        assert commit.author_name == DEFAULT_USER_NAME
        assert commit.author_email == self.user.email
        assert commit.parent_ids == [self.original_head]
        assert self._remote_head() == commit.id
        committed: GitCommit = self.repo.commit(commit.id)
        assert committed.author.name == DEFAULT_USER_NAME
        assert committed.author.email == self.user.email
        assert committed.committer == GIT_COMMITTER
        assert (
            committed.tree.get_file(pathlib.Path("ariane.tml")).content.getvalue()
            == (BASE_DIR / "test_simple.tml").read_bytes()
        )
        self.user.refresh_from_db(fields=["name"])
        assert self.user.name == DEFAULT_USER_NAME
        assert self.sentry_events == []

    def test_git_checkout_failure_logs_and_captures_sentry(self) -> None:
        index_lock: pathlib.Path = pathlib.Path(self.repo.git_dir) / "index.lock"
        index_lock.write_text("integration checkout lock\n")
        self.addCleanup(index_lock.unlink, missing_ok=True)

        with self.assertLogs("speleodb.api.v2.views.file", level="ERROR") as logs:
            response: Response = self._do_upload()

        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        exception: BaseException = self._reported_exception(count=2)
        assert isinstance(exception, GitCommandError), exception
        assert "index.lock" in str(exception)
        cleanup_error: BaseException = self._reported_exception(index=1, count=2)
        assert isinstance(cleanup_error, GitCommandError), cleanup_error
        assert "index.lock" in str(cleanup_error)
        assert any("index.lock" in entry for entry in logs.output)
        assert self.repo.head.commit.hexsha == self.original_head
        self._assert_no_upload_writes()

    def test_git_failure_marks_transaction_for_rollback(self) -> None:
        hook: pathlib.Path = pathlib.Path(self.repo.git_dir) / "hooks/pre-commit"
        attempts: pathlib.Path = (
            pathlib.Path(self.repo.git_dir) / "upload-hook-attempts"
        )
        hook.write_text(
            "#!/bin/sh\n"
            "printf 'attempt\\n' >> .git/upload-hook-attempts\n"
            f"printf '{COMMIT_FAILURE_MARKER}\\n' >&2\n"
            "exit 1\n"
        )
        hook.chmod(0o755)

        response: Response = self._do_upload()

        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        # A failed initial checkout or a 429 cannot create this marker. It proves
        # the real commit command ran after the upload's Format row was inserted.
        assert (
            attempts.read_text().splitlines()
            == ["attempt"] * settings.DJANGO_GIT_RETRY_ATTEMPTS
        )
        exception: BaseException = self._reported_exception()
        assert isinstance(exception, GitCommandError), exception
        assert COMMIT_FAILURE_MARKER in str(exception)
        assert COMMIT_FAILURE_MARKER in str(response.data)
        self._assert_no_upload_writes()
        assert self.repo.head.commit.hexsha == self.original_head
        assert not self.repo.is_dirty(untracked_files=True)
        assert not (self.repo.path / "ariane.tml").exists()

    def test_gitlab_error_reports_to_sentry(self) -> None:
        # A real GitLab rejects the invalid credential. Reset cached connection
        # state so the application authenticates against the configured service.
        shutil.rmtree(self.project.git_repo_dir)
        authenticated_client = GitlabManager._gl  # noqa: SLF001
        GitlabManager._gl = None  # noqa: SLF001
        GitlabManager._get_project.cache_clear()  # noqa: SLF001
        GitlabCredentials.get.cache_clear()
        try:
            with override_settings(GITLAB_TOKEN=uuid.uuid4().hex):
                response: Response = self._do_upload()
        finally:
            GitlabCredentials.get.cache_clear()
            GitlabManager._gl = authenticated_client  # noqa: SLF001

        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        exception: BaseException = self._reported_exception()
        assert isinstance(exception, GitlabError), exception
        assert isinstance(
            exception.__cause__, gitlab.exceptions.GitlabAuthenticationError
        )
        assert exception.__cause__.response_code == status.HTTP_401_UNAUTHORIZED
        assert "problem accessing GitLab" in str(response.data)
        assert not self.project.git_repo_dir.exists()
        self._assert_no_upload_writes()

    def test_file_rejected_error_returns_415_with_sentry(self) -> None:
        response: Response = self._do_upload(filename="unsafe.sh")

        assert response.status_code == status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
        assert "rejected for security reasons" in str(response.data)
        assert isinstance(self._reported_exception(), FileRejectedError)
        self._assert_no_upload_writes()

    def test_validation_error_returns_400_with_sentry(self) -> None:
        response: Response = self._do_upload(filename="unsupported.invalid")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert "Invalid file extension" in str(response.data)
        assert isinstance(self._reported_exception(), ValidationError)
        self._assert_no_upload_writes()

    def test_bad_zip_returns_400_with_sentry_and_rollback(self) -> None:
        response: Response = self._do_upload(content=b"This is not a ZIP archive.")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        exception: BaseException = self._reported_exception()
        assert isinstance(exception, BadZipFile), exception
        assert str(exception) == "File is not a zip file"
        event: Event = self.sentry_events[0][0]
        assert (
            event["exception"]["values"][-1]["stacktrace"]["frames"][-1]["function"]
            == "_RealGetContents"
        )
        self._assert_no_upload_writes()
        assert not self.repo.is_dirty(untracked_files=True)

    @parameterized.expand([FileFormat.STALAGMIGHT, FileFormat.AUTO])
    def test_invalid_sqlite_returns_400_and_rolls_back(
        self, fileformat: FileFormat
    ) -> None:
        response = self._do_upload(
            filename="invalid.stalx",
            content=b"SQLite format 3\x00",
            fileformat=fileformat,
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.data
        assert (
            "Invalid STALAGMIGHT file: expected a valid SQLite database."
            in response.data["error"]
        )
        assert isinstance(self._reported_exception(), ValidationError)
        self._assert_no_upload_writes()
        assert not self.repo.is_dirty(untracked_files=True)

    def test_invalid_sqlite_rolls_back_prior_auto_batch_file(self) -> None:
        response = self.client.put(
            reverse(
                "api:v2:project-upload",
                kwargs={"id": self.project.id, "fileformat": "auto"},
            ),
            {
                "artifact": [
                    SimpleUploadedFile(
                        "notes.txt", b"Valid preceding source", "text/plain"
                    ),
                    SimpleUploadedFile(
                        "broken.stalx", b"not SQLite", "application/octet-stream"
                    ),
                ],
                "message": "Batch must roll back as one revision",
            },
            format="multipart",
            headers={"authorization": f"Token {self.token.key}"},
        )
        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.data
        assert isinstance(self._reported_exception(), ValidationError)
        self._assert_no_upload_writes()
        assert not self.repo.is_dirty(untracked_files=True)
        assert not list(self.repo.path.rglob("notes.txt"))
        assert not (self.repo.path / "stalagmight.stalx").exists()

    def test_invalid_sqlite_replacement_preserves_existing_revision(self) -> None:
        source = (settings.BASE_DIR / "fixtures/project_empty.stalx").read_bytes()
        uploaded = self._do_upload(
            filename="source.stalx", content=source, fileformat=FileFormat.STALAGMIGHT
        )
        assert uploaded.status_code == status.HTTP_200_OK, uploaded.data
        original_sha = str(uploaded.data["hexsha"])
        original_commits = set(
            ProjectCommit.objects.filter(project=self.project).values_list(
                "id", flat=True
            )
        )
        original_formats = list(
            Format.objects.filter(project=self.project).values(
                "id", "_format", "creation_date"
            )
        )
        self.sentry_events.clear()

        response = self._do_upload(
            filename="replacement.stalx",
            content=b"not a database",
            fileformat=FileFormat.AUTO,
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST, response.data
        assert isinstance(self._reported_exception(), ValidationError)
        assert self._remote_head() == original_sha
        assert self.repo.head.commit.hexsha == original_sha
        assert not self.repo.is_dirty(untracked_files=True)
        assert (self.repo.path / "stalagmight.stalx").read_bytes() == source
        assert (
            set(
                ProjectCommit.objects.filter(project=self.project).values_list(
                    "id", flat=True
                )
            )
            == original_commits
        )
        assert (
            list(
                Format.objects.filter(project=self.project).values(
                    "id", "_format", "creation_date"
                )
            )
            == original_formats
        )
        assert not TaskResult.objects.filter(
            task_name="speleodb.gis.tasks.generate_project_geojson"
        ).exists()
        assert not ProjectGeoJSON.objects.filter(project=self.project).exists()

    def test_bad_zip_reports_once_with_sentry_logging_enabled(self) -> None:
        sentry_client: sentry_sdk.Client = sentry_sdk.Client(
            dsn="",
            default_integrations=False,
            auto_enabling_integrations=False,
            integrations=[
                LoggingIntegration(event_level=logging.ERROR),
                DedupeIntegration(),
            ],
            before_send=self._record_sentry_event,
        )
        self.addCleanup(sentry_client.close)
        with sentry_sdk.isolation_scope() as scope:
            scope.set_client(sentry_client)

            response: Response = self._do_upload(content=b"This is not a ZIP archive.")

            assert response.status_code == status.HTTP_400_BAD_REQUEST
            assert isinstance(self._reported_exception(), BadZipFile)
            self._assert_no_upload_writes()

    def test_missing_message_reports_input_error_without_upload_writes(self) -> None:
        response: Response = self._do_upload(message="")

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert len(self.sentry_events) == 1
        event: Event = self.sentry_events[0][0]
        assert event["level"] == "error"
        assert "Empty or no `message`" in event["message"]
        self._assert_no_upload_writes()

    def test_invalid_compass_zip_extension_reports_input_error(self) -> None:
        response: Response = self._do_upload(fileformat=FileFormat.COMPASS_ZIP)

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert len(self.sentry_events) == 1
        assert "'.zip' extension" in self.sentry_events[0][0]["message"]
        self._assert_no_upload_writes()

    def test_malformed_json_reports_parser_exception(self) -> None:
        response = self.client.put(
            reverse(
                "api:v2:project-upload",
                kwargs={
                    "id": self.project.id,
                    "fileformat": FileFormat.ARIANE_TML.label.lower(),
                },
            ),
            b'{"message":',
            content_type="application/json",
            headers={"authorization": f"Token {self.token.key}"},
        )

        assert response.status_code == status.HTTP_400_BAD_REQUEST
        assert isinstance(self._reported_exception(), ParseError)
        self._assert_no_upload_writes()

    def test_unsupported_request_media_type_reports_parser_exception(self) -> None:
        response = self.client.put(
            reverse(
                "api:v2:project-upload",
                kwargs={
                    "id": self.project.id,
                    "fileformat": FileFormat.ARIANE_TML.label.lower(),
                },
            ),
            b"invalid request body",
            content_type="application/octet-stream",
            headers={"authorization": f"Token {self.token.key}"},
        )

        assert response.status_code == status.HTTP_415_UNSUPPORTED_MEDIA_TYPE
        assert isinstance(self._reported_exception(), UnsupportedMediaType)
        self._assert_no_upload_writes()

    def test_geojson_parser_failure_is_deferred_until_after_source_upload(self) -> None:
        self.project.exclude_geojson = False
        self.project.save(update_fields=["exclude_geojson"])
        content: io.BytesIO = io.BytesIO()
        with ZipFile(content, "w") as archive:
            archive.writestr("unrelated.txt", "Archive without Ariane survey data")

        response: Response = self._do_upload(content=content.getvalue())

        assert response.status_code == status.HTTP_200_OK
        assert not self.sentry_events
        assert (
            TaskResult.objects.get(
                task_args=json.dumps([response.data["hexsha"]])
            ).status
            == TaskResultStatus.PENDING
        )
        assert self._remote_head() != self.original_head
        assert Format.objects.filter(project=self.project).exists()
        assert not ProjectGeoJSON.objects.filter(project=self.project).exists()

    def test_geojson_record_is_created_only_after_push(self) -> None:
        self.project.exclude_geojson = False
        self.project.save(update_fields=["exclude_geojson"])
        observed: list[str] = []

        def record(*, instance: TaskResult, created: bool, **_kwargs: object) -> None:
            if not created:
                return
            # Observe the real remote, not merely a mocked local commit return.
            if instance.task_name != "speleodb.gis.tasks.generate_project_geojson":
                return
            commit_id = json.loads(instance.task_args or "[]")[0]
            assert self._remote_head() == commit_id
            assert commit_id != self.original_head
            assert connection.in_atomic_block
            assert instance.status == TaskResultStatus.PENDING
            observed.append(commit_id)

        post_save.connect(record, sender=TaskResult)
        try:
            response = self._do_upload()
        finally:
            post_save.disconnect(record, sender=TaskResult)
        assert response.status_code == status.HTTP_200_OK
        assert observed == [response.data["hexsha"]]
        assert (
            TaskResult.objects.get(task_args=json.dumps([observed[0]])).status
            == TaskResultStatus.PENDING
        )

    def test_optional_geojson_sql_failure_preserves_source_transaction(self) -> None:
        self.project.exclude_geojson = False
        self.project.save(update_fields=["exclude_geojson"])

        def duplicate_commit(project: Project, commit: ProjectCommit) -> None:
            # A real SQL uniqueness violation poisons the inner savepoint.
            ProjectCommit.objects.create(
                pk=commit.pk,
                project=project,
                author_name=commit.author_name,
                author_email=commit.author_email,
                authored_date=commit.authored_date,
                message="Duplicate",
            )

        with patch(
            "speleodb.api.v2.views.file.schedule_uploaded_geojson",
            side_effect=duplicate_commit,
        ):
            response = self._do_upload()
        assert response.status_code == status.HTTP_200_OK
        assert not connection.needs_rollback
        assert self._remote_head() == response.data["hexsha"]
        assert ProjectCommit.objects.filter(pk=response.data["hexsha"]).exists()
        assert Format.objects.filter(project=self.project).exists()
        assert not TaskResult.objects.filter(
            task_name="speleodb.gis.tasks.generate_project_geojson"
        ).exists()
        assert isinstance(self._reported_exception(), IntegrityError)

    def test_compass_conversion_failure_is_deferred_until_after_source_upload(
        self,
    ) -> None:
        self.project.type = ProjectType.COMPASS
        self.project.exclude_geojson = False
        self.project.save(update_fields=["type", "exclude_geojson"])

        response: Response = self._do_upload(
            filename="sample.mak",
            content=(BASE_DIR / "sample.mak").read_bytes(),
            fileformat=FileFormat.AUTO,
        )

        assert response.status_code == status.HTTP_200_OK
        assert not self.sentry_events
        assert (
            TaskResult.objects.get(
                task_args=json.dumps([response.data["hexsha"]])
            ).status
            == TaskResultStatus.PENDING
        )
        assert self._remote_head() != self.original_head
        assert not ProjectGeoJSON.objects.filter(project=self.project).exists()

    def test_incomplete_compass_bundle_does_not_report_an_error(self) -> None:
        self.project.type = ProjectType.COMPASS
        self.project.exclude_geojson = False
        self.project.save(update_fields=["type", "exclude_geojson"])

        response: Response = self._do_upload(
            filename="sample-1.dat",
            content=(BASE_DIR / "sample-1.dat").read_bytes(),
            fileformat=FileFormat.AUTO,
        )

        assert response.status_code == status.HTTP_200_OK
        assert not self.sentry_events

    def test_successful_and_unchanged_uploads_do_not_report_errors(self) -> None:
        response: Response = self._do_upload()
        assert response.status_code == status.HTTP_200_OK
        unchanged = self.client.put(
            reverse(
                "api:v2:project-upload",
                kwargs={
                    "id": self.project.id,
                    "fileformat": FileFormat.ARIANE_TML.label.lower(),
                },
            ),
            {
                "artifact": SimpleUploadedFile(
                    "test_simple.tml",
                    (BASE_DIR / "test_simple.tml").read_bytes(),
                    content_type="application/octet-stream",
                ),
                "message": "unchanged upload",
            },
            format="multipart",
            headers={"authorization": f"Token {self.token.key}"},
        )

        assert unchanged.status_code == status.HTTP_304_NOT_MODIFIED
        assert not self.sentry_events


class ConstructGitHistorySavepointTests(TransactionTestCase):
    """A real foreign-key rejection must not poison the history transaction."""

    def test_integrity_error_does_not_break_transaction(self) -> None:
        assert connection.vendor == "postgresql", (
            "This regression exercises PostgreSQL immediate FK constraints"
        )
        with tempfile.TemporaryDirectory() as directory:
            repo: GitRepo = GitRepo.init(pathlib.Path(directory) / "history")
            actor: git.Actor = git.Actor("History Test", "history@example.test")
            repo.index.commit("History FK constraint", author=actor, committer=actor)
            stale_project: Project = ProjectFactory.create()
            Project.objects.filter(id=stale_project.id).delete()

            with transaction.atomic():
                with connection.cursor() as cursor:
                    cursor.execute("SET CONSTRAINTS ALL IMMEDIATE")
                with pytest.raises(IntegrityError), transaction.atomic():
                    ProjectCommit.get_or_create_from_commit(
                        stale_project, repo.head.commit
                    )

                stale_project.construct_git_history_from_project(repo)

                assert not connection.needs_rollback
                assert not ProjectCommit.objects.filter(
                    id=repo.head.commit.hexsha
                ).exists()
                surviving_project: Project = ProjectFactory.create()

            assert Project.objects.filter(id=surviving_project.id).exists()


class MiddlewareExceptionReportingTests(SentryEventTestCase):
    """Exercise v1/v2 routing with Django's real missing-file exception path."""

    def _middleware_and_request(
        self, route: str
    ) -> tuple[DRFWrapResponseMiddleware, Request]:
        temporary_directory = tempfile.TemporaryDirectory()
        self.addCleanup(temporary_directory.cleanup)
        directory: str = temporary_directory.name
        middleware: DRFWrapResponseMiddleware = DRFWrapResponseMiddleware(
            get_response=cast(
                "Callable[[HttpRequest], HttpResponse]",
                partial(
                    serve,
                    path="absent.txt",
                    document_root=directory,
                    show_indexes=False,
                ),
            )
        )
        request: Request = Request(RequestFactory().get(reverse(route)))
        return middleware, request

    def test_v1_middleware_captures_unhandled_exception(self) -> None:
        middleware: DRFWrapResponseMiddleware
        request: Request
        middleware, request = self._middleware_and_request("api:v1:projects")

        response = middleware(request)

        assert isinstance(response, Response)
        assert response.status_code == status.HTTP_500_INTERNAL_SERVER_ERROR
        exception: BaseException = self._reported_exception()
        assert isinstance(exception, Http404)
        assert "absent.txt" in str(exception)
        assert response.data["success"] is False
        assert "absent.txt" in response.data["error"]
        assert response.data["url"].endswith(request.path)

    def test_v2_path_bypasses_middleware_sentry_capture(self) -> None:
        middleware: DRFWrapResponseMiddleware
        request: Request
        middleware, request = self._middleware_and_request("api:v2:projects")

        with pytest.raises(Http404, match=r"absent\.txt"):
            middleware(request)

        assert not self.sentry_events
