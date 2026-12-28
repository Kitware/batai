from __future__ import annotations

from datetime import timedelta
import sys
from unittest.mock import MagicMock
import uuid

from celery.exceptions import SoftTimeLimitExceeded
from django.conf import settings
from django.utils import timezone
import pytest

from bats_ai.core.errors import (
    FailureCode,
    NABatAuthError,
    NABatGraphQLError,
    NABatMissingDataError,
    SpectrogramGenerationError,
)
from bats_ai.core.models import ProcessingTask, ProcessingTaskType, Species
from bats_ai.core.models.nabat import NABatRecording, NABatRecordingAnnotation
from bats_ai.core.tasks.nabat import nabat_data_retrieval
from bats_ai.core.tasks.nabat import tasks as nabat_tasks
from bats_ai.core.tasks.nabat.nabat_data_retrieval import (
    STALE_TASK_ERROR,
    dispatch_nabat_recording_initialize,
    expire_stale_nabat_processing_tasks,
    has_exhausted_nabat_retries,
    is_nabat_recording_processed,
    nabat_recording_initialize,
)
from bats_ai.core.views.nabat import nabat_recording as nabat_recording_views
from bats_ai.core.views.nabat.nabat_recording import (
    NABatRecordingGenerateSchema,
    generate_nabat_recording,
)

RECORDING_ID = 12345
SURVEY_EVENT_ID = 678


def _queued_task() -> ProcessingTask:
    """Create the QUEUED row the views create when dispatching the task."""
    return ProcessingTask.objects.create(
        name=f"Processing Recording {RECORDING_ID}",
        status=ProcessingTask.Status.QUEUED,
        metadata={
            "type": ProcessingTaskType.NABAT_RECORDING_PROCESSING.value,
            "recordingId": RECORDING_ID,
        },
        celery_id=str(uuid.uuid4()),
    )


def _run(processing_task: ProcessingTask):
    # Must go through .apply() rather than calling the task directly, or Celery's
    # tracer (and so ProcessingTaskBase.on_failure) is skipped.
    result = nabat_recording_initialize.apply(
        args=(RECORDING_ID, SURVEY_EVENT_ID, "fake-token"),
        task_id=processing_task.celery_id,
    )
    processing_task.refresh_from_db()
    return result


def _mock_nabat_response(mocker, *, status_code=200, body=None) -> None:
    response = MagicMock(status_code=status_code, text="response body")
    response.json.return_value = body
    mocker.patch.object(nabat_data_retrieval.requests, "post", return_value=response)


def _response_body(
    *, presigned_url="https://example.com/recording.wav", errors=None, file_batches=None
) -> dict:
    batches = (
        [{"id": 1, "acousticFileBatchesByBatchId": {"nodes": file_batches}}]
        if file_batches is not None
        else []
    )
    body: dict = {
        "data": {
            "presignedUrlFromAcousticFile": (
                {"s3PresignedUrl": presigned_url} if presigned_url else None
            ),
            "surveyEventById": {
                "eventGeometryByEventGeometryId": None,
                "acousticBatchesBySurveyEventId": {"nodes": batches},
            },
            "acousticFileById": {"fileName": "recording.wav"},
        }
    }
    if errors is not None:
        body["errors"] = errors
    return body


@pytest.mark.django_db
def test_graphql_errors_are_stored(mocker):
    processing_task = _queued_task()
    _mock_nabat_response(
        mocker,
        body=_response_body(
            presigned_url=None, errors=[{"message": "permission denied for acoustic_file"}]
        ),
    )

    result = _run(processing_task)

    assert result.failed()
    assert isinstance(result.result, NABatGraphQLError)
    assert processing_task.status == ProcessingTask.Status.ERROR
    assert "permission denied for acoustic_file" in processing_task.error
    assert processing_task.output_metadata == {"failureCode": FailureCode.NABAT_GRAPHQL}
    assert not NABatRecording.objects.exists()


@pytest.mark.django_db
def test_null_field_without_graphql_errors(mocker):
    processing_task = _queued_task()
    _mock_nabat_response(mocker, body=_response_body(presigned_url=None))

    result = _run(processing_task)

    assert isinstance(result.result, NABatMissingDataError)
    assert processing_task.status == ProcessingTask.Status.ERROR
    assert "presignedUrlFromAcousticFile" in processing_task.error
    assert "may not have access" in processing_task.error
    assert processing_task.output_metadata == {"failureCode": FailureCode.NABAT_MISSING_DATA}
    assert not NABatRecording.objects.exists()


@pytest.mark.django_db
def test_rejected_credentials(mocker):
    processing_task = _queued_task()
    _mock_nabat_response(mocker, status_code=401)

    result = _run(processing_task)

    assert isinstance(result.result, NABatAuthError)
    assert processing_task.status == ProcessingTask.Status.ERROR
    assert processing_task.error == "NABat rejected this user's credentials (HTTP 401)"
    assert processing_task.output_metadata == {"failureCode": FailureCode.NABAT_AUTH}


@pytest.mark.django_db
def test_unexpected_error_stores_only_its_type(mocker):
    processing_task = _queued_task()
    _mock_nabat_response(mocker, body=_response_body())
    mocker.patch.object(
        nabat_data_retrieval,
        "create_nabat_recording_from_response",
        side_effect=RuntimeError("sensitive detail"),
    )

    result = _run(processing_task)

    assert isinstance(result.result, RuntimeError)
    assert processing_task.status == ProcessingTask.Status.ERROR
    assert processing_task.error == "Unexpected error (RuntimeError)"
    assert processing_task.output_metadata == {"failureCode": FailureCode.UNEXPECTED}


@pytest.mark.django_db
def test_annotations_skip_unvetted_and_unknown_species(mocker):
    processing_task = _queued_task()
    # Species rows are seeded by a data migration (with explicit pks, so creating new
    # ones collides with the sequence) - use one of those.
    species = Species.objects.order_by("pk").first()
    assert species is not None
    unknown_species_id = Species.objects.order_by("-pk").values_list("pk", flat=True)[0] + 1000
    _mock_nabat_response(
        mocker,
        body=_response_body(
            file_batches=[
                # Unvetted in NABat: no manual ID and no vetter.
                {"autoId": 1, "manualId": None, "vetter": None},
                # Vetted with a species that isn't in the local Species table.
                {"autoId": 1, "manualId": unknown_species_id, "vetter": "a@example.com"},
                {"autoId": 1, "manualId": species.pk, "vetter": "b@example.com"},
            ]
        ),
    )
    # Spectrogram generation is out of scope here.
    mocker.patch.object(nabat_data_retrieval, "generate_spectrograms")

    result = _run(processing_task)

    assert result.successful()
    recording = NABatRecording.objects.get(recording_id=RECORDING_ID)
    annotation = NABatRecordingAnnotation.objects.get(nabat_recording=recording)
    assert annotation.user_email == "b@example.com"
    assert list(annotation.species.all()) == [species]


@pytest.mark.django_db
def test_on_failure_leaves_terminal_tasks_alone():
    processing_task = _queued_task()
    processing_task.status = ProcessingTask.Status.COMPLETE
    processing_task.save()

    nabat_recording_initialize.on_failure(
        RuntimeError("late failure"), processing_task.celery_id, (), {}, None
    )

    processing_task.refresh_from_db()
    assert processing_task.status == ProcessingTask.Status.COMPLETE
    assert processing_task.error == ""
    assert processing_task.output_metadata is None


def _complete_task(task, nabat_recording, presigned_url, processing_task):
    """Stand-in for generate_spectrograms that just marks the task COMPLETE, as it does."""
    processing_task.status = ProcessingTask.Status.COMPLETE
    processing_task.save()


@pytest.mark.django_db
def test_retry_after_spectrogram_failure_reuses_recording(mocker):
    species = Species.objects.order_by("pk").first()
    assert species is not None
    _mock_nabat_response(
        mocker,
        body=_response_body(
            file_batches=[{"autoId": 1, "manualId": species.pk, "vetter": "a@example.com"}]
        ),
    )

    # First attempt imports the metadata, then fails generating spectrograms.
    first_task = _queued_task()
    mocker.patch.object(
        nabat_data_retrieval,
        "generate_spectrograms",
        side_effect=SpectrogramGenerationError("Spectrogram generation failed: ValueError"),
    )
    _run(first_task)

    assert first_task.status == ProcessingTask.Status.ERROR
    recording = NABatRecording.objects.get(recording_id=RECORDING_ID)
    assert not is_nabat_recording_processed(RECORDING_ID)

    # Second attempt reuses that recording instead of failing on its unique recording_id.
    second_task = _queued_task()
    generate_spectrograms = mocker.patch.object(
        nabat_data_retrieval, "generate_spectrograms", side_effect=_complete_task
    )
    result = _run(second_task)

    assert result.successful()
    assert second_task.status == ProcessingTask.Status.COMPLETE
    assert generate_spectrograms.call_args.args[1] == recording
    assert NABatRecording.objects.count() == 1
    assert NABatRecordingAnnotation.objects.filter(nabat_recording=recording).count() == 1
    assert is_nabat_recording_processed(RECORDING_ID)


@pytest.mark.django_db
def test_metadata_import_is_atomic(mocker):
    species = Species.objects.order_by("pk").first()
    assert species is not None
    processing_task = _queued_task()
    _mock_nabat_response(
        mocker,
        body=_response_body(
            file_batches=[{"autoId": 1, "manualId": species.pk, "vetter": "a@example.com"}]
        ),
    )
    mocker.patch.object(
        nabat_data_retrieval.NABatRecordingAnnotation.objects,
        "create",
        side_effect=RuntimeError("annotation import failed"),
    )

    _run(processing_task)

    assert processing_task.status == ProcessingTask.Status.ERROR
    # The recording was created before the failure, but rolled back with it.
    assert not NABatRecording.objects.exists()


@pytest.mark.parametrize(
    ("has_recording", "task_statuses", "expected"),
    [
        (False, [], False),
        (False, [ProcessingTask.Status.COMPLETE], False),
        (True, [], True),
        (True, [ProcessingTask.Status.COMPLETE], True),
        (True, [ProcessingTask.Status.ERROR], False),
        (True, [ProcessingTask.Status.RUNNING], False),
        (True, [ProcessingTask.Status.COMPLETE, ProcessingTask.Status.ERROR], False),
        (True, [ProcessingTask.Status.ERROR, ProcessingTask.Status.COMPLETE], True),
    ],
)
@pytest.mark.django_db
def test_is_nabat_recording_processed(has_recording, task_statuses, expected):
    if has_recording:
        NABatRecording.objects.create(
            recording_id=RECORDING_ID, survey_event_id=SURVEY_EVENT_ID, name="recording.wav"
        )
    # Created oldest first, so the last status is the most recent task's.
    for status in task_statuses:
        processing_task = _queued_task()
        processing_task.status = status
        processing_task.save()

    assert is_nabat_recording_processed(RECORDING_ID) is expected


def _task_with_status(
    status, *, recording_id=RECORDING_ID, age=timedelta(0), code: FailureCode | None = None
) -> ProcessingTask:
    processing_task = ProcessingTask.objects.create(
        status=status,
        output_metadata={"failureCode": code.value} if code else None,
        metadata={
            "type": ProcessingTaskType.NABAT_RECORDING_PROCESSING.value,
            "recordingId": recording_id,
        },
        celery_id=str(uuid.uuid4()),
    )
    # .update() rather than .save(), which would reset `modified` to now.
    ProcessingTask.objects.filter(pk=processing_task.pk).update(
        created=timezone.now() - age, modified=timezone.now() - age
    )
    return processing_task


def test_time_limits_follow_setting():
    soft_limit = settings.BATAI_NABAT_TASK_TIME_LIMIT
    assert nabat_recording_initialize.soft_time_limit == soft_limit
    assert nabat_recording_initialize.time_limit == soft_limit + 30


@pytest.mark.django_db
def test_expire_stale_nabat_processing_tasks():
    # Defaults: 300s time limit, 2h queue timeout.
    stale = _task_with_status(ProcessingTask.Status.RUNNING, age=timedelta(hours=1))
    recent = _task_with_status(ProcessingTask.Status.RUNNING, age=timedelta(seconds=10))
    stale_queued = _task_with_status(ProcessingTask.Status.QUEUED, age=timedelta(hours=3))
    # Older than the time limit, but a QUEUED task may wait up to the queue timeout.
    waiting_queued = _task_with_status(ProcessingTask.Status.QUEUED, age=timedelta(hours=1))
    other_recording = _task_with_status(
        ProcessingTask.Status.RUNNING, recording_id=RECORDING_ID + 1, age=timedelta(hours=1)
    )
    finished = _task_with_status(ProcessingTask.Status.COMPLETE, age=timedelta(hours=3))

    assert expire_stale_nabat_processing_tasks([RECORDING_ID]) == 2

    for processing_task in (stale, recent, stale_queued, waiting_queued, other_recording, finished):
        processing_task.refresh_from_db()
    assert stale.status == ProcessingTask.Status.ERROR
    assert stale.error == STALE_TASK_ERROR
    assert stale.output_metadata == {"failureCode": FailureCode.WORKER_LOST}
    assert recent.status == ProcessingTask.Status.RUNNING
    assert stale_queued.status == ProcessingTask.Status.ERROR
    assert stale_queued.error == "Processing was not started within 7200 seconds of being queued"
    assert stale_queued.output_metadata == {"failureCode": FailureCode.QUEUE_TIMEOUT}
    assert waiting_queued.status == ProcessingTask.Status.QUEUED
    assert other_recording.status == ProcessingTask.Status.RUNNING
    assert finished.status == ProcessingTask.Status.COMPLETE


@pytest.mark.django_db
def test_soft_time_limit_is_reported(mocker):
    processing_task = _queued_task()
    _mock_nabat_response(mocker, body=_response_body())
    download = MagicMock()
    download.iter_content.return_value = [b"audio"]
    mocker.patch.object(nabat_tasks.requests, "get", return_value=download)
    # generate_spectrograms imports this lazily, and the real module needs BatBot,
    # which the test environment doesn't install.
    batbot_metadata = MagicMock()
    batbot_metadata.generate_spectrogram_assets.side_effect = SoftTimeLimitExceeded()
    mocker.patch.dict(sys.modules, {"bats_ai.core.utils.batbot_metadata": batbot_metadata})

    result = _run(processing_task)

    assert isinstance(result.result, SoftTimeLimitExceeded)
    assert processing_task.status == ProcessingTask.Status.ERROR
    assert processing_task.error == (
        f"Processing exceeded its time limit of {settings.BATAI_NABAT_TASK_TIME_LIMIT} seconds"
    )
    assert processing_task.output_metadata == {"failureCode": FailureCode.TIME_LIMIT}


@pytest.mark.django_db
def test_dispatch_creates_row_before_sending_task(mocker, django_capture_on_commit_callbacks):
    def assert_row_committed(*, args, task_id, expires):
        # By the time the task is sent, its row must already exist for it to find.
        processing_task = ProcessingTask.objects.get(celery_id=task_id)
        assert processing_task.status == ProcessingTask.Status.QUEUED
        assert processing_task.metadata == {
            "type": ProcessingTaskType.NABAT_RECORDING_PROCESSING.value,
            "recordingId": RECORDING_ID,
        }

    apply_async = mocker.patch.object(
        nabat_recording_initialize, "apply_async", side_effect=assert_row_committed
    )

    with django_capture_on_commit_callbacks(execute=False) as callbacks:
        task_id = dispatch_nabat_recording_initialize(RECORDING_ID, SURVEY_EVENT_ID, "fake-token")
        # Nothing is sent until the row's transaction commits.
        apply_async.assert_not_called()
    for callback in callbacks:
        callback()

    apply_async.assert_called_once_with(
        args=(RECORDING_ID, SURVEY_EVENT_ID, "fake-token"),
        task_id=task_id,
        expires=settings.BATAI_NABAT_TASK_QUEUE_TIMEOUT,
    )


@pytest.mark.django_db
def test_dispatch_failure_marks_row_as_error(mocker, django_capture_on_commit_callbacks):
    mocker.patch.object(
        nabat_recording_initialize, "apply_async", side_effect=ConnectionError("broker down")
    )

    with (
        pytest.raises(ConnectionError),
        django_capture_on_commit_callbacks(execute=True),
    ):
        dispatch_nabat_recording_initialize(RECORDING_ID, SURVEY_EVENT_ID, "fake-token")

    processing_task = ProcessingTask.objects.get(metadata__recordingId=RECORDING_ID)
    assert processing_task.status == ProcessingTask.Status.ERROR
    assert processing_task.error == "Processing could not be queued"
    assert processing_task.output_metadata == {"failureCode": FailureCode.DISPATCH_FAILED}


ERROR = ProcessingTask.Status.ERROR
COMPLETE = ProcessingTask.Status.COMPLETE


@pytest.mark.parametrize(
    ("history", "exhausted"),
    [
        pytest.param([], False, id="no-tasks"),
        pytest.param([(ERROR, FailureCode.TIME_LIMIT)] * 2, False, id="under-cap"),
        pytest.param(
            [
                (ERROR, FailureCode.TIME_LIMIT),
                (ERROR, FailureCode.WORKER_LOST),
                (ERROR, FailureCode.SPECTROGRAM_GENERATION),
            ],
            True,
            id="at-cap",
        ),
        pytest.param(
            [
                (ERROR, FailureCode.TIME_LIMIT),
                (ERROR, FailureCode.NABAT_AUTH),
                (ERROR, FailureCode.QUEUE_TIMEOUT),
                (ERROR, FailureCode.NABAT_MISSING_DATA),
                (ERROR, FailureCode.TIME_LIMIT),
            ],
            False,
            id="uncapped-codes-dont-count",
        ),
        pytest.param([(ERROR, None)] * 3, False, id="errors-without-code-dont-count"),
        pytest.param(
            [(ERROR, FailureCode.TIME_LIMIT)] * 3 + [(COMPLETE, None)],
            False,
            id="reset-by-success",
        ),
        pytest.param(
            [(ERROR, FailureCode.TIME_LIMIT)] * 2
            + [(COMPLETE, None)]
            + [(ERROR, FailureCode.TIME_LIMIT)] * 3,
            True,
            id="at-cap-since-success",
        ),
    ],
)
@pytest.mark.django_db
def test_has_exhausted_nabat_retries(history, exhausted):
    # Oldest first, an hour apart.
    for index, (status, code) in enumerate(history):
        _task_with_status(status, code=code, age=timedelta(hours=len(history) - index))

    assert has_exhausted_nabat_retries(RECORDING_ID) is exhausted


@pytest.mark.django_db
def test_has_exhausted_nabat_retries_follows_setting(settings):
    settings.BATAI_NABAT_TASK_MAX_FAILURES = 1
    _task_with_status(ERROR, code=FailureCode.TIME_LIMIT)

    assert has_exhausted_nabat_retries(RECORDING_ID)


@pytest.mark.django_db
def test_opening_recording_bypasses_retry_cap(rf, mocker, django_capture_on_commit_callbacks):
    NABatRecording.objects.create(
        recording_id=RECORDING_ID, survey_event_id=SURVEY_EVENT_ID, name="recording.wav"
    )
    for _ in range(3):
        _task_with_status(ERROR, code=FailureCode.TIME_LIMIT, age=timedelta(hours=1))
    assert has_exhausted_nabat_retries(RECORDING_ID)
    apply_async = mocker.patch.object(nabat_recording_initialize, "apply_async")
    # Access to the recording is covered by test_nabat_recording_access
    mocker.patch.object(
        nabat_recording_views, "get_email_if_authorized", return_value="member@example.com"
    )
    request = rf.post("/", HTTP_AUTHORIZATION="Bearer fake-token")

    with django_capture_on_commit_callbacks(execute=True):
        response = generate_nabat_recording(
            request,
            NABatRecordingGenerateSchema(recordingId=RECORDING_ID, surveyEventId=SURVEY_EVENT_ID),
        )

    assert isinstance(response, dict)
    apply_async.assert_called_once()
    assert apply_async.call_args.kwargs["task_id"] == response["taskId"]
