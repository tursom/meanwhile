from collections import Counter
from threading import Lock

from meanwhile.apps.ports import InferencePort
from meanwhile.contracts import ErrorCode
from meanwhile.contracts.protocol import BarrierRequest, BarrierReplies, Value

from .workspace import MeanwhileError


class MeteredInferenceAdapter:
    """Reserve before dispatch. A failed upstream request may still incur costs."""
    def __init__(self, delegate: InferencePort, *, max_calls: int, concurrent: int = 1):
        self.delegate = delegate
        self.max_calls = max_calls
        self.concurrent = concurrent
        self.calls, self.active = Counter(), Counter()
        self.lock = Lock()

    def invoke(self, *, principal: str, purpose: str, prompt_slice: dict, schema: dict) -> dict:
        with self.lock:
            if self.calls[principal] >= self.max_calls or self.active[principal] >= self.concurrent:
                raise MeanwhileError(ErrorCode.BUDGET_EXCEEDED, 'inference limit reached')
            self.calls[principal] += 1
            self.active[principal] += 1
        try:
            return self.delegate.invoke(principal=principal, purpose=purpose,
                                        prompt_slice=prompt_slice, schema=schema)
        finally:
            with self.lock:
                self.active[principal] -= 1


class OrchestrationService:
    def __init__(self, inference: InferencePort):
        self.inference = inference

    def answer(self, principal: str, tasks: list[BarrierRequest]) -> BarrierReplies:
        """Only pass tasks explicitly selected for inference by the host."""
        replies = {}
        for task in tasks:
            result = self.inference.invoke(principal=principal, purpose=task.reason,
                                           prompt_slice=task.input_slice.model_dump(),
                                           schema=Value.model_json_schema())
            replies[task.task_id] = Value.model_validate(result)
        return BarrierReplies(replies=replies)
