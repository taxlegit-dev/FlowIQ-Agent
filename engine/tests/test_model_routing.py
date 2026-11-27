"""Each AI task is sent to its assigned model; the output rules (schema, allowed values) are the same for every model."""
import pytest

from flowiq_engine.ai import tasks
from flowiq_engine.settings import SETTINGS


class Stop(Exception):
    pass


class Recorder:
    def __init__(self):
        self.calls = []

    def run(self, task, payload, out, model, **kw):
        self.calls.append((task, model))
        raise Stop


CASES = [
    (lambda c: tasks.classify_document(c, {}, {}), "document_classification", "documents"),
    (lambda c: tasks.review_applicability(c, {}), "applicability", "documents"),
    (lambda c: tasks.classify_reply(c, {}, None), "reply_classification", "light"),
    (lambda c: tasks.classify_penalty_ledgers(c, {}), "penalty_ledgers", "light"),
    (lambda c: tasks.map_columns(c, {}, [], []), "column_mapping", "light"),
]


@pytest.mark.parametrize("call,task,kind", CASES)
def test_task_uses_its_model(call, task, kind):
    c = Recorder()
    with pytest.raises(Stop):
        call(c)
    assert c.calls == [(task, getattr(SETTINGS, "model_" + kind))]


def test_default_models():
    assert SETTINGS.model_review.startswith("claude-opus")          # finding review is never downgraded
    assert SETTINGS.model_documents.startswith("claude-sonnet")
    assert SETTINGS.model_light.startswith("claude-haiku")
