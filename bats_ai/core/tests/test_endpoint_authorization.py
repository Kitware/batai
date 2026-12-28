from __future__ import annotations

from datetime import date, time, timedelta
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

from django.utils import timezone
from oauth2_provider.models import AccessToken
import pytest

from bats_ai.core.models import (
    CompressedSpectrogram,
    ExportedAnnotationFile,
    ProcessingTask,
    Recording,
    Spectrogram,
)
from bats_ai.core.tests.factories import SuperuserFactory, UserFactory
from bats_ai.core.views import processing_tasks
from bats_ai.core.views import recording as recording_views
from bats_ai.core.views.nabat import nabat_configuration

if TYPE_CHECKING:
    from django.contrib.auth.models import User
    from django.test import Client

SIGNED_URL = "https://s3.example.com/object?signature=abc"


@pytest.fixture
def signed_urls(mocker) -> MagicMock:
    """Mock everything which generates signed URLs for recordings."""
    storage = MagicMock()
    storage.url.return_value = SIGNED_URL
    mocker.patch.object(recording_views, "default_storage", new=storage)
    for model, attribute in [
        (Spectrogram, "image_url_list"),
        (CompressedSpectrogram, "image_url_list"),
        (CompressedSpectrogram, "mask_url_list"),
        (CompressedSpectrogram, "waveplot_url_list"),
    ]:
        mocker.patch.object(model, attribute, new=[SIGNED_URL])
    return storage


def _create_recording(owner: User, *, public: bool) -> Recording:
    recording = Recording.objects.create(
        name="recording.wav",
        owner=owner,
        audio_file="recording.wav",
        recorded_date=date(2025, 1, 1),
        recorded_time=time(1),
        public=public,
    )
    spectrogram = Spectrogram.objects.create(
        recording=recording,
        width=100,
        height=50,
        duration=1000,
        frequency_min=0,
        frequency_max=100_000,
    )
    CompressedSpectrogram.objects.create(
        recording=recording,
        spectrogram=spectrogram,
        length=10,
        starts=[0],
        stops=[10],
        widths=[10],
    )
    return recording


recording_suffixes = pytest.mark.parametrize(
    "suffix", ["/", "/spectrogram", "/spectrogram/compressed"]
)


@pytest.mark.django_db
@recording_suffixes
def test_private_recording_denied(client: Client, signed_urls, suffix: str):
    recording = _create_recording(UserFactory.create(), public=False)
    client.force_login(UserFactory.create())

    resp = client.get(f"/api/v1/recording/{recording.pk}{suffix}")

    assert resp.status_code == 403
    assert SIGNED_URL not in resp.text
    signed_urls.url.assert_not_called()


@pytest.mark.django_db
@recording_suffixes
@pytest.mark.parametrize("access", ["owner", "public", "superuser"])
def test_recording_allowed(client: Client, signed_urls, suffix: str, access: str):
    owner = UserFactory.create()
    recording = _create_recording(owner, public=access == "public")
    users = {"owner": owner, "public": UserFactory.create(), "superuser": SuperuserFactory.create()}
    client.force_login(users[access])

    resp = client.get(f"/api/v1/recording/{recording.pk}{suffix}")

    assert resp.status_code == 200
    assert SIGNED_URL in resp.text


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("user_factory", "status_code"), [(UserFactory, 403), (SuperuserFactory, 200)]
)
def test_nabat_export_requires_superuser(client: Client, mocker, user_factory, status_code: int):
    task = mocker.patch.object(nabat_configuration, "export_nabat_annotations_task")
    client.force_login(user_factory.create())

    resp = client.post(
        "/api/v1/nabat/configuration/export", data={}, content_type="application/json"
    )

    assert resp.status_code == status_code
    assert task.delay.called == (status_code == 200)
    assert ExportedAnnotationFile.objects.exists() == (status_code == 200)


@pytest.mark.django_db
def test_nabat_export_download_requires_superuser(client: Client):
    # NABat exports store only the filters, without a "type"
    export = ExportedAnnotationFile.objects.create(
        filters_applied={"usernames": None},
        status="complete",
        download_url=SIGNED_URL,
        expires_at=timezone.now() + timedelta(hours=1),
    )
    detail_url = f"/api/v1/export-annotation/{export.pk}"

    client.force_login(UserFactory.create())
    assert client.get(detail_url).status_code == 403
    assert client.delete(detail_url).status_code == 403
    assert client.get("/api/v1/export-annotation/").json() == []

    client.force_login(SuperuserFactory.create())
    assert client.get(detail_url).json()["downloadUrl"] == SIGNED_URL
    assert len(client.get("/api/v1/export-annotation/").json()) == 1


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("expires_in", "is_active", "status_code"),
    [
        (timedelta(hours=1), True, 200),
        (timedelta(hours=-1), True, 401),
        (timedelta(hours=1), False, 401),
    ],
    ids=["valid", "expired", "inactive-user"],
)
def test_access_token_validity(
    client: Client, *, expires_in: timedelta, is_active: bool, status_code: int
):
    AccessToken.objects.create(
        user=UserFactory.create(is_active=is_active),
        token="test-token",
        expires=timezone.now() + expires_in,
    )

    resp = client.get("/api/v1/configuration/me", headers={"Authorization": "Bearer test-token"})

    assert resp.status_code == status_code


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("user_factory", "status_code"), [(UserFactory, 403), (SuperuserFactory, 202)]
)
def test_cancel_task_requires_superuser(client: Client, mocker, user_factory, status_code: int):
    async_result = mocker.patch.object(processing_tasks, "AsyncResult")
    task = ProcessingTask.objects.create(
        name="task", status=ProcessingTask.Status.RUNNING, metadata={}, celery_id="celery-id"
    )
    client.force_login(user_factory.create())

    resp = client.post(f"/api/v1/processing-task/{task.pk}/cancel")

    assert resp.status_code == status_code
    assert async_result.return_value.revoke.called == (status_code == 202)
    assert ProcessingTask.objects.filter(pk=task.pk).exists() == (status_code == 403)
