from __future__ import annotations

import logging

from celery.result import AsyncResult
from django.db import transaction
from django.shortcuts import get_object_or_404
from ninja import Router, Status
from ninja.errors import HttpError

from bats_ai.core.models import ProcessingTask

logger = logging.getLogger(__name__)

router = Router()


# Auth is None
@router.get("/{task_id}/details", auth=None)
def task_details(request, task_id: str):
    task = get_object_or_404(ProcessingTask, celery_id=task_id)
    celery_task = AsyncResult(task.celery_id)
    celery_data = {
        "state": celery_task.state,
        "status": task.status,
        "info": celery_task.info if not isinstance(celery_task.info, Exception) else None,
        "error": task.error
        or (str(celery_task.info) if isinstance(celery_task.info, Exception) else None),
    }
    return {"task": task.name, "celery_data": celery_data}


@router.post("/{task_id}/cancel", response={202: dict})
def cancel_task(request, task_id: int):
    # Tasks don't record who started them, so only admins can cancel them
    if not request.user.is_superuser:
        raise HttpError(403, "Permission denied.")
    task = get_object_or_404(ProcessingTask, pk=task_id)
    with transaction.atomic():
        task.delete()
        celery_task = AsyncResult(task.celery_id)
        if celery_task:
            celery_task.revoke(terminate=True)
        return Status(202, {"message": "Task successfully canceled."})
