"""Quality window and production logging checks."""

import json
import logging
from time import perf_counter

from app.logging_config import JsonFormatter
from app.quality import Observation, QualityWindow


def test_window_evicts_oldest_before_transport_filtering():
    window = QualityWindow(capacity=1)
    window.record(Observation("json"), perf_counter())
    window.record(Observation("sse"), perf_counter())
    assert window.summary()["requests"] == 1
    assert window.summary("json")["requests"] == 0


def test_production_log_contains_structured_quality(caplog):
    with caplog.at_level(logging.INFO, logger="app.quality"):
        row = Observation("sse")
        QualityWindow().record(row, perf_counter())
    event = json.loads(JsonFormatter().format(caplog.records[-1]))
    assert event["msg"] == "chat_quality"
    assert event["quality"]["request_id"] == row.request_id
    assert event["quality"]["outcome"] == "interrupted"
