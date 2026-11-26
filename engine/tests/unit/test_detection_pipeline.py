"""Check detection-to-parser orchestration without opening evidence databases."""

from contextlib import contextmanager
from types import ModuleType, SimpleNamespace
from threading import Event
import unittest
from unittest.mock import Mock, patch
from uuid import uuid4

from cerberus_engine.parsing.errors import Diagnostic
from cerberus_engine.parsing.handoff import TargetOutcome
from cerberus_engine.parsing.pipeline import detect_and_parse_inputs
from cerberus_engine.parsing.runner import ParserRunner
from cerberus_engine.plugin_runtime import PluginRegistry
from cerberus_engine.plugin_runtime.contracts import ExtractionDefinition, PluginSpec


@contextmanager
def detection_stub():
    package = ModuleType("cerberus_engine.detection")
    package.__path__ = []
    service = ModuleType("cerberus_engine.detection.service")
    service.detect_and_prepare_inputs = Mock()
    with patch.dict("sys.modules", {
        package.__name__: package,
        service.__name__: service,
    }):
        yield service.detect_and_prepare_inputs


class DetectionPipelineTests(unittest.TestCase):
    def setUp(self):
        self.case = Mock(case_id=uuid4())
        self.registry = PluginRegistry()
        for key, reader in (("test.fixture.aircraft.csv", "csv-v1"), ("test.fixture.aircraft.unavailable", "missing-reader-v1")):
            self.registry.register(PluginSpec(
                "test.pipeline", "1", key, "1", "test-pipeline-v1",
                "cerberus-parsed-record-draft-v1",
                (ExtractionDefinition("primary", reader, "test_record"),),
            ))
        self.runner = ParserRunner(self.registry)
        self.input_ids = (uuid4(), uuid4())
        self.consumer = Mock()

    def prepared(self, target_id=None):
        return SimpleNamespace(case_id=self.case.case_id, input_source_id=self.input_ids[0],
                               targets=(SimpleNamespace(target_id=target_id or uuid4()),))

    def respond(self, detector, *, first_prepared=None, second_prepared=None):
        inputs = self.input_ids
        for input_id, prepared in zip(inputs, (first_prepared, second_prepared)):
            if prepared is not None:
                prepared.input_source_id = input_id
        detected = (
            SimpleNamespace(input_source_id=inputs[0]),
            SimpleNamespace(input_source_id=inputs[1]),
        )
        detector.side_effect = [
            ((detected[0], first_prepared),),
            ((detected[1], second_prepared),),
        ]
        return detected

    def test_forwards_only_loadable_profiles_and_explicit_detection_definitions(self):
        prepared = self.prepared()
        rules, profiles = (object(),), (object(),)
        parse_outcome = TargetOutcome(prepared.targets[0].target_id,
                                      result=SimpleNamespace(status="SUCCEEDED", diagnostics=()))
        with detection_stub() as detect, patch(
                "cerberus_engine.parsing.pipeline.run_prepared_input", return_value=(parse_outcome,)) as parse:
            detected = self.respond(detect, first_prepared=prepared)
            result, = detect_and_parse_inputs(
                self.case, self.input_ids[:1], self.registry, self.consumer,
                rules=rules, parser_profiles=profiles, runner=self.runner,
            )
        self.case.require_open.assert_called_once_with()
        detect.assert_called_once_with(
            self.case, self.input_ids[:1], rules=rules, parser_profiles=profiles,
            available_profiles=frozenset({("test.fixture.aircraft.csv", "1")}),
        )
        parse.assert_called_once_with(prepared, self.registry, self.consumer,
                                      runner=self.runner, cancel=None)
        self.assertEqual(result.input_source_id, self.input_ids[0])
        self.assertIs(result.detection, detected[0])
        self.assertEqual(result.prepared_target_ids, (prepared.targets[0].target_id,))
        self.assertEqual(result.targets, (parse_outcome,))

    def test_none_prepared_result_does_not_start_parser_stream(self):
        with detection_stub() as detect, patch.object(
                self.runner, "stream", side_effect=AssertionError("No prepared target may run")) as stream:
            detected = self.respond(detect)
            outcomes = detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                              self.consumer, runner=self.runner)
        self.assertEqual(len(outcomes), 2)
        self.assertEqual([r.input_source_id for r in outcomes], list(self.input_ids))
        self.assertEqual([r.detection for r in outcomes], list(detected))
        self.assertTrue(all(r.prepared_target_ids == () and r.targets == () for r in outcomes))
        stream.assert_not_called()
        self.consumer.assert_not_called()

    def test_cancelled_or_interrupted_target_stops_before_detecting_next_input(self):
        for status in ("CANCELLED", "INTERRUPTED"):
            with self.subTest(status=status), detection_stub() as detect, patch(
                    "cerberus_engine.parsing.pipeline.run_prepared_input") as parse:
                prepared = self.prepared()
                self.respond(detect, first_prepared=prepared, second_prepared=self.prepared())
                parse.return_value = (TargetOutcome(
                    prepared.targets[0].target_id,
                    result=SimpleNamespace(status=status, diagnostics=()),
                ),)
                outcomes = detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                                  self.consumer, runner=self.runner)
                self.assertEqual(len(outcomes), 1)
                self.assertEqual(detect.call_count, 1)
                self.assertEqual(parse.call_count, 1)

    def test_storage_errors_stop_before_detecting_next_input(self):
        target_id = uuid4()
        cases = (
            TargetOutcome(target_id, error=Diagnostic("STORE_READ_FAILED", "Read failed", "test")),
            TargetOutcome(target_id, result=SimpleNamespace(
                status="FAILED", diagnostics=(Diagnostic("STORE_WRITE_FAILED", "Write failed", "test"),))),
            TargetOutcome(target_id, error=Diagnostic("PARSE_CANCELLED", "Cancelled", "test")),
        )
        for target_outcome in cases:
            with self.subTest(outcome=target_outcome), detection_stub() as detect, patch(
                    "cerberus_engine.parsing.pipeline.run_prepared_input", return_value=(target_outcome,)) as parse:
                self.respond(detect, first_prepared=self.prepared(target_id))
                outcomes = detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                                  self.consumer, runner=self.runner)
                self.assertEqual(len(outcomes), 1)
                self.assertEqual(detect.call_count, 1)
                self.assertEqual(parse.call_count, 1)

    def test_non_storage_target_failure_allows_next_input_detection(self):
        first = self.prepared()
        failed = TargetOutcome(first.targets[0].target_id, result=SimpleNamespace(
            status="FAILED", diagnostics=(Diagnostic("PARSE_INVALID_JSON", "Invalid JSON", "test"),)))
        with detection_stub() as detect, patch(
                "cerberus_engine.parsing.pipeline.run_prepared_input", side_effect=[(failed,), ()]) as parse:
            self.respond(detect, first_prepared=first)
            outcomes = detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                              self.consumer, runner=self.runner)
        self.assertEqual(len(outcomes), 2)
        self.assertEqual(detect.call_count, 2)
        self.assertEqual(parse.call_count, 2)

    def test_preexisting_cancellation_does_not_detect_any_input(self):
        cancel = Event()
        cancel.set()
        with detection_stub() as detect, patch("cerberus_engine.parsing.pipeline.run_prepared_input") as parse:
            outcomes = detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                              self.consumer, runner=self.runner, cancel=cancel)
        self.assertEqual(outcomes, ())
        detect.assert_not_called()
        parse.assert_not_called()

    def test_cancellation_set_by_consumer_path_stops_next_input(self):
        cancel = Event()
        def parse_first(*args, **kwargs):
            self.assertIs(kwargs["cancel"], cancel)
            cancel.set()
            return ()
        with detection_stub() as detect, patch(
                "cerberus_engine.parsing.pipeline.run_prepared_input", side_effect=parse_first) as parse:
            self.respond(detect, first_prepared=self.prepared())
            outcomes = detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                              self.consumer, runner=self.runner, cancel=cancel)
        self.assertEqual(len(outcomes), 1)
        self.assertEqual(detect.call_count, 1)
        self.assertEqual(parse.call_count, 1)

    def test_invalid_consumers_are_rejected_before_detection(self):
        async def asynchronous_consumer(record):
            return None
        for consumer in (None, asynchronous_consumer):
            with self.subTest(consumer=consumer), detection_stub() as detect:
                with self.assertRaises(TypeError):
                    detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                            consumer, runner=self.runner)
                detect.assert_not_called()

    def test_mismatched_registry_is_rejected_before_detection(self):
        unrelated = ParserRunner(PluginRegistry())
        with detection_stub() as detect:
            with self.assertRaises(ValueError):
                detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                        self.consumer, runner=unrelated)
            detect.assert_not_called()

    def test_consumer_failure_propagates_without_detecting_next_input(self):
        with detection_stub() as detect, patch(
                "cerberus_engine.parsing.pipeline.run_prepared_input", side_effect=RuntimeError("Consumer failed")):
            self.respond(detect, first_prepared=self.prepared())
            with self.assertRaisesRegex(RuntimeError, "Consumer failed"):
                detect_and_parse_inputs(self.case, self.input_ids, self.registry,
                                        self.consumer, runner=self.runner)
            self.assertEqual(detect.call_count, 1)
