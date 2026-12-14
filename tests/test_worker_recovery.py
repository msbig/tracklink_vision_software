"""Run without cameras or PLC: python -m unittest discover -s tests."""
from dataclasses import replace
from functools import partial
import multiprocessing as mp
import os
from pathlib import Path
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from vision_core.config import load_config, _supervisor
from vision_core.plc import RESULT_IDLE, RESULT_NG, RESULT_OK
from vision_core.supervisor import Supervisor, decide_vision_result
from vision_core.types import LineState
from vision_core.worker_manager import WorkerManager
from vision_core.worker_progress import NG_GENERATION


DEFAULTS = Path(__file__).resolve().parents[1] / "backend" / "default_settings.json"
ACCESS_VIOLATION = 0xC0000005
FAST_FAIL = 0xC0000409


def result(name="line1", when=100, *, passed=True, healthy=True, generation=1):
    return LineState(name, passed, healthy, when, updated_mono=when, generation=generation)


def simulated_worker(crash, line, base, writer, stop, permit, generation, progress, turn):
    first = not crash.is_set()
    writer.send(result(line.line_id, time.monotonic(), generation=generation.value))
    if first and crash.wait(10):
        # 模拟现场的 Windows 退出码，进程本身不执行非法内存操作。
        code = ACCESS_VIOLATION if line.line_id == "line1" else FAST_FAIL
        os._exit(code - (1 << 32))
    stop.wait(10)


class WorkerRecoveryTest(unittest.TestCase):
    def setup_station(self, **options):
        cfg = load_config(DEFAULTS)
        cfg = replace(cfg, supervisor=replace(cfg.supervisor, **options))
        stop, permit = threading.Event(), threading.Event()
        generation = SimpleNamespace(value=0)
        self.manager = WorkerManager(None, cfg, stop, permit, generation, None)
        self.manager._start = self.start_worker
        self.sup = Supervisor(cfg, None, stop, permit, generation, worker_manager=self.manager)
        self.sup.link_ok = self.sup.permit = True
        self.sup._new_generation(99, reset_ng=True)
        self.manager.start()
        self.a, self.b = self.manager.slots.values()
        self.send(self.a, result())
        self.send(self.b, result("line2"))
        self.assertEqual(self.tick(100), RESULT_OK)

    @staticmethod
    def start_worker(slot):
        slot.process = Mock(exitcode=None)
        slot.process.is_alive.side_effect = lambda: slot.process.exitcode is None
        slot.progress = [0.0] * 5
        slot.reader = Mock()
        slot.reader.poll.return_value = False

    @staticmethod
    def send(slot, *states):
        pending = list(states)
        slot.reader.poll.side_effect = lambda: bool(pending)
        slot.reader.recv.side_effect = lambda: pending.pop(0)

    def tick(self, now):
        sup = self.sup
        sup._poll_workers(now)
        verdict, sup.hold_ng, self.reasons = decide_vision_result(
            permit=sup.permit, hold_ng=sup.hold_ng, generation=sup.generation,
            permit_since=sup.permit_since, now=now, line_ids=sup.line_ids, states=sup.states,
            state_timeout=10, first_result_timeout=30,
        )
        return verdict

    def test_pipe_then_both_exit_and_return_in_different_order(self):
        self.setup_station()
        self.a.reader.poll.side_effect = BrokenPipeError()
        self.assertEqual(self.tick(101), RESULT_IDLE)
        self.assertFalse(self.sup.hold_ng)
        self.assertEqual(self.sup._line_state(self.sup.states["line1"], True, 101), "recovering")
        self.a.process.exitcode = ACCESS_VIOLATION
        self.b.process.exitcode = FAST_FAIL
        self.assertEqual(self.tick(101.5), RESULT_IDLE)
        self.assertEqual(self.a.recovery_until, 113)
        self.assertEqual(self.tick(104.5), RESULT_IDLE)
        self.send(self.b, result("line2", 109))
        self.assertEqual(self.tick(109), RESULT_IDLE)
        self.send(self.a, result(when=109.5))
        self.assertEqual(self.tick(109.5), RESULT_OK)
        self.assertFalse(self.sup.hold_ng)

    def test_repeated_crash_does_not_extend_deadline(self):
        self.setup_station()
        self.a.process.exitcode = ACCESS_VIOLATION
        self.tick(101)
        self.tick(104)
        self.a.process.exitcode = FAST_FAIL
        self.send(self.b, result("line2", 109))
        self.assertEqual(self.tick(109), RESULT_IDLE)
        self.assertEqual(self.tick(112), RESULT_IDLE)
        self.assertEqual(self.tick(113), RESULT_NG)
        self.assertIn("超时", self.reasons["line1"])
        self.send(self.a, result(when=114))
        self.assertEqual(self.tick(114), RESULT_NG)

    def test_late_result_between_polls_latches(self):
        self.setup_station(worker_recovery_seconds=6)
        self.a.process.exitcode = ACCESS_VIOLATION
        self.tick(101)
        self.tick(104)
        self.assertEqual(self.tick(106.9), RESULT_IDLE)
        self.send(self.a, result(when=107.1))
        self.assertEqual(self.tick(107.4), RESULT_NG)

    def test_budget_and_strict_mode(self):
        for options in (dict(worker_restart_enabled=False), dict(worker_restart_max=0),
                        dict(worker_recovery_seconds=0)):
            with self.subTest(options=options):
                self.setup_station(**options)
                self.a.process.exitcode = ACCESS_VIOLATION
                self.assertEqual(self.tick(101), RESULT_NG)
        self.setup_station(worker_restart_max=1)
        self.a.process.exitcode = ACCESS_VIOLATION
        self.tick(101)
        self.assertEqual(self.tick(104), RESULT_IDLE)
        self.a.process.exitcode = ACCESS_VIOLATION
        self.assertEqual(self.tick(105), RESULT_NG)
        self.tick(108)
        self.assertTrue(self.a.exhausted)

    def test_ng_before_pipe_closed_survives_restart(self):
        for mode in ("queued", "shared", "other_line", "latched"):
            with self.subTest(mode=mode):
                self.setup_station()
                if mode == "shared":
                    self.a.progress[NG_GENERATION] = self.sup.generation
                elif mode == "other_line":
                    self.send(self.b, result("line2", 101, passed=False))
                else:
                    self.send(self.a, result(when=100.5, passed=False), result(when=100.6))
                    if mode == "latched":
                        self.assertEqual(self.tick(100.7), RESULT_NG)
                self.a.process.exitcode = ACCESS_VIOLATION
                self.assertEqual(self.tick(101), RESULT_NG)
                self.tick(104)
                self.send(self.a, result(when=108))
                self.send(self.b, result("line2", 108))
                self.assertEqual(self.tick(108), RESULT_NG)
                self.assertTrue(self.sup.hold_ng)

    def test_reset_rejects_old_results_and_preserves_new_ng(self):
        self.setup_station()
        self.a.progress[NG_GENERATION] = 1
        self.a.process.exitcode = ACCESS_VIOLATION
        self.assertEqual(self.tick(101), RESULT_NG)
        self.sup._new_generation(102, reset_ng=True)
        self.assertEqual(self.tick(104), RESULT_IDLE)
        self.send(self.a, result(when=105, generation=1))
        self.send(self.b, result("line2", 105, generation=2))
        self.assertEqual(self.tick(105), RESULT_IDLE)
        self.assertTrue(self.sup.states["line1"].recovering)
        self.send(self.a, result(when=106, generation=2, passed=False))
        self.assertEqual(self.tick(106), RESULT_NG)

    def test_non_native_exit_camera_error_start_failure_and_stale_peer(self):
        self.setup_station()
        self.a.process.exitcode = 1
        self.assertEqual(self.tick(101), RESULT_NG)
        self.setup_station()
        self.send(self.a, result(when=101, healthy=False, passed=False))
        self.assertEqual(self.tick(101), RESULT_NG)
        self.setup_station()
        self.a.process.exitcode = ACCESS_VIOLATION
        self.tick(101)
        self.manager._start = Mock(side_effect=RuntimeError("cannot start"))
        self.assertEqual(self.tick(104), RESULT_NG)
        self.setup_station()
        self.a.process.exitcode = ACCESS_VIOLATION
        self.tick(101)
        self.assertEqual(self.tick(111), RESULT_NG)
        self.assertIn("状态超时", self.reasons["line2"])

    def test_config(self):
        self.assertEqual(_supervisor({}).worker_recovery_seconds, 12)
        self.assertEqual(_supervisor({"worker_recovery_seconds": 0}).worker_recovery_seconds, 0)
        for value in (True, -1, float("inf"), float("nan"), "10"):
            with self.assertRaises(ValueError):
                _supervisor({"worker_recovery_seconds": value})

    @unittest.skipUnless(os.name == "nt", "Windows process exit codes")
    def test_windows_process_restart(self):
        ctx = mp.get_context("spawn")
        stop, permit, crash = ctx.Event(), ctx.Event(), ctx.Event()
        generation = ctx.RawValue("i", 0)
        cfg = load_config(DEFAULTS)
        cfg = replace(cfg, supervisor=replace(cfg.supervisor, worker_restart_delay_seconds=0.15))
        self.manager = WorkerManager(ctx, cfg, stop, permit, generation, partial(simulated_worker, crash))
        self.sup = Supervisor(cfg, None, stop, permit, generation, worker_manager=self.manager)
        self.sup.link_ok = self.sup.permit = True
        self.sup._new_generation(time.monotonic(), reset_ng=True)
        self.manager.start()
        try:
            original = [slot.process.pid for slot in self.manager.slots.values()]
            for expected in (RESULT_OK, RESULT_IDLE, RESULT_OK):
                deadline = time.monotonic() + 10
                while True:
                    verdict = self.tick(time.monotonic())
                    self.assertNotEqual(verdict, RESULT_NG)
                    if verdict == expected:
                        break
                    self.assertLess(time.monotonic(), deadline, self.reasons)
                    time.sleep(.02)
                if not crash.is_set():
                    crash.set()
                    for slot in self.manager.slots.values():
                        slot.process.join(5)
            for slot in self.manager.slots.values():
                self.assertNotIn(slot.process.pid, original)
                self.assertEqual(len(slot.restarts), 1)
        finally:
            self.manager.close()
