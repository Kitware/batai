from __future__ import annotations

import base64
import json
from typing import TYPE_CHECKING
from unittest.mock import MagicMock

import pytest

from bats_ai.core.models import ProcessingTask, ProcessingTaskType
from bats_ai.core.models.nabat import (
    NABatRecording,
    NABatRecordingAnnotation,
    NABatSpectrogram,
)
from bats_ai.core.tests.factories import SuperuserFactory, UserFactory
from bats_ai.core.views.nabat import nabat_recording as nabat_recording_views

if TYPE_CHECKING:
    from django.test import Client

RECORDING_ID = 12345
OTHER_RECORDING_ID = 67890
USER_EMAIL = "member@example.com"
SIGNED_URL = "https://s3.example.com/spectrogram.jpg?signature=abc"


def _auth_header(email: str = USER_EMAIL) -> dict[str, str]:
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).decode().rstrip("=")
    return {"Authorization": f"Bearer header.{payload}.signature"}


def _create_recording(recording_id: int, **kwargs) -> NABatRecording:
    return NABatRecording.objects.create(
        recording_id=recording_id, survey_event_id=1, name="recording.wav", **kwargs
    )


@pytest.fixture
def nabat_api(mocker) -> MagicMock:
    """Mock a NABat API which only grants access to RECORDING_ID."""

    def post(url, *, json, headers, timeout):
        allowed = f'acousticFileId: "{RECORDING_ID}"' in json["query"]
        presigned = {"s3PresignedUrl": "https://example.com/a.wav"} if allowed else None
        response = MagicMock(status_code=200)
        response.json.return_value = {"data": {"presignedUrlFromAcousticFile": presigned}}
        return response

    return mocker.patch.object(nabat_recording_views.requests, "post", side_effect=post)


@pytest.fixture
def image_urls(mocker) -> MagicMock:
    """Mock signed URL generation, to detect whether any URL was generated."""
    return mocker.patch.object(
        NABatSpectrogram,
        "image_url_list",
        new_callable=mocker.PropertyMock,
        return_value=[SIGNED_URL],
    )


def _spectrogram_url(recording_id: int) -> str:
    recording = _create_recording(recording_id)
    NABatSpectrogram.objects.create(
        nabat_recording=recording,
        width=100,
        height=50,
        duration=1000,
        frequency_min=0,
        frequency_max=100_000,
    )
    return f"/api/v1/nabat/recording/{recording.pk}/spectrogram"


@pytest.mark.django_db
def test_spectrogram_anonymous_denied(client: Client, nabat_api, image_urls):
    resp = client.get(_spectrogram_url(RECORDING_ID))

    assert resp.status_code == 400
    assert "urls" not in resp.json()
    image_urls.assert_not_called()


@pytest.mark.django_db
def test_spectrogram_without_recording_access_denied(client: Client, nabat_api, image_urls):
    resp = client.get(_spectrogram_url(OTHER_RECORDING_ID), headers=_auth_header())

    assert resp.status_code == 403
    assert "urls" not in resp.json()
    image_urls.assert_not_called()


@pytest.mark.django_db
def test_spectrogram_batai_login_is_not_enough(client: Client, nabat_api, image_urls):
    client.force_login(UserFactory.create())

    resp = client.get(_spectrogram_url(RECORDING_ID))

    assert resp.status_code == 400
    image_urls.assert_not_called()


@pytest.mark.django_db
def test_spectrogram_with_recording_access(client: Client, nabat_api, image_urls):
    resp = client.get(_spectrogram_url(RECORDING_ID), headers=_auth_header())

    assert resp.status_code == 200
    assert resp.json()["urls"] == [SIGNED_URL]


@pytest.mark.django_db
def test_spectrogram_superuser(client: Client, nabat_api, image_urls):
    client.force_login(SuperuserFactory.create())

    resp = client.get(_spectrogram_url(OTHER_RECORDING_ID))

    assert resp.status_code == 200
    nabat_api.assert_not_called()


# The bare annotation endpoint and its details variant must apply the same policy
annotation_suffixes = pytest.mark.parametrize("suffix", ["", "/details"])


def _annotation_url(annotation: NABatRecordingAnnotation, suffix: str) -> str:
    return f"/api/v1/nabat/recording/recording-annotation/{annotation.pk}{suffix}"


@pytest.mark.django_db
@annotation_suffixes
def test_annotation_checks_its_own_recording(client: Client, nabat_api, suffix: str):
    annotation = NABatRecordingAnnotation.objects.create(
        pk=1000,
        nabat_recording=_create_recording(OTHER_RECORDING_ID, pk=2000),
        additional_data={"secret": True},
    )
    # An accessible recording, whose pk is the same as the inaccessible annotation's pk
    _create_recording(RECORDING_ID, pk=annotation.pk)

    resp = client.get(_annotation_url(annotation, suffix), headers=_auth_header())

    assert resp.status_code == 403


@pytest.mark.django_db
@annotation_suffixes
@pytest.mark.parametrize("owner", [None, USER_EMAIL])
def test_annotation_with_recording_access(
    client: Client, nabat_api, suffix: str, owner: str | None
):
    annotation = NABatRecordingAnnotation.objects.create(
        nabat_recording=_create_recording(RECORDING_ID), user_email=owner, additional_data={"a": 1}
    )

    resp = client.get(_annotation_url(annotation, suffix), headers=_auth_header())

    assert resp.status_code == 200
    assert resp.json()["id"] == annotation.pk


@pytest.mark.django_db
@annotation_suffixes
def test_annotation_of_another_user_not_found(client: Client, nabat_api, suffix: str):
    annotation = NABatRecordingAnnotation.objects.create(
        nabat_recording=_create_recording(RECORDING_ID),
        user_email="other@example.com",
        additional_data={"a": 1},
    )

    resp = client.get(_annotation_url(annotation, suffix), headers=_auth_header())

    assert resp.status_code == 404


GENERATE_URL = "/api/v1/nabat/recording/"


@pytest.fixture
def dispatch(mocker) -> MagicMock:
    return mocker.patch.object(
        nabat_recording_views, "dispatch_nabat_recording_initialize", return_value="new-task"
    )


def _create_running_task(recording_id: int) -> None:
    ProcessingTask.objects.create(
        status=ProcessingTask.Status.RUNNING,
        metadata={
            "type": ProcessingTaskType.NABAT_RECORDING_PROCESSING.value,
            "recordingId": recording_id,
        },
        celery_id="running-task",
    )


@pytest.mark.django_db
@pytest.mark.parametrize("task_running", [True, False])
@pytest.mark.parametrize(
    ("headers", "recording_id", "status_code"),
    [
        ({}, RECORDING_ID, 401),
        ({"Authorization": "Bearer junk"}, RECORDING_ID, 400),
        (_auth_header(), OTHER_RECORDING_ID, 403),
    ],
    ids=["anonymous", "junk-token", "no-recording-access"],
)
def test_generate_denied(
    client: Client,
    nabat_api,
    dispatch,
    *,
    headers: dict[str, str],
    recording_id: int,
    status_code: int,
    task_running: bool,
):
    if task_running:
        _create_running_task(recording_id)

    resp = client.post(
        GENERATE_URL, {"recordingId": recording_id, "surveyEventId": 1}, headers=headers
    )

    assert resp.status_code == status_code
    assert "taskId" not in resp.json()
    dispatch.assert_not_called()


@pytest.mark.django_db
def test_generate_with_recording_access(client: Client, nabat_api, dispatch):
    data = {"recordingId": RECORDING_ID, "surveyEventId": 1}

    resp = client.post(GENERATE_URL, data, headers=_auth_header())
    assert resp.status_code == 200
    assert resp.json() == {"taskId": "new-task"}

    _create_running_task(RECORDING_ID)
    resp = client.post(GENERATE_URL, data, headers=_auth_header())
    assert resp.status_code == 409
    assert resp.json()["taskId"] == "running-task"


@pytest.mark.django_db
def test_generate_already_processed(client: Client, nabat_api, dispatch, mocker):
    recording = _create_recording(RECORDING_ID)
    mocker.patch.object(nabat_recording_views, "is_nabat_recording_processed", return_value=True)

    resp = client.post(
        GENERATE_URL, {"recordingId": RECORDING_ID, "surveyEventId": 1}, headers=_auth_header()
    )

    assert resp.status_code == 200
    assert resp.json() == {"recordingId": recording.pk}
    dispatch.assert_not_called()
