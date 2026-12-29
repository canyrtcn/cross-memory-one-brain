"""Simulate Hermes local control traffic. Never contact or launch an installed gateway."""
from pathlib import Path
import json
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from cm1b_install.desktop import gateway_restart as g
from tests.filesystem import TemporaryDirectory


class GatewayRestart(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="cm1b gateway ")
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.peer = Mock(pid=412)
        self.launcher = self.home / "hermes" / "bin" / "hermes.exe"
        self.launcher.parent.mkdir(parents=True)
        self.launcher.touch()
        self.worker = self.home / "hermes/hermes-agent/.venv/Scripts/python.exe"
        self.worker.parent.mkdir(parents=True)
        self.worker.touch()
        self.info = dict(kind="hermes-gateway", pid=412, protocol=1, state="ready",
                         launch_supervisor="systemd", instance_id="old", hermes_home=str(self.home),
                         served_profiles=[{"home": str(self.home)}])
        self.replace(g, "_supervised", side_effect=lambda name: name == "systemd")
        self.state = dict(answering_pid=412, pid=412, restart_requested=False)
        self.work = dict(active_agents=0, active_work=[], pid=412)
        self.pause = dict(pid=412, pausing=True, force=False)
        self.requests = []
        self.transport = self.replace(g, "_pipe" if os.name == "nt" else "_unix", side_effect=self.answer)
        self.popen = self.replace(g.subprocess, "Popen")
        self.replace(g.time, "sleep")
        env = patch.dict(os.environ, LOCALAPPDATA=str(self.home))
        env.start()
        self.addCleanup(env.stop)

    def replace(self, obj, name, **kwargs):
        override = patch.object(obj, name, **kwargs)
        self.addCleanup(override.stop)
        return override.start()

    def answer(self, home, raw, expected):
        self.assertEqual(home, self.home)
        payload = json.loads(raw)
        verb = payload["verb"]
        self.assertEqual(payload, {"protocol": 1, "id": 1, "verb": verb})
        if verb != "identify":
            self.assertIs(expected, self.peer)
        self.requests.append(verb)
        data = {"identify": self.info, "status": self.state, "active-work": self.work,
                "pause-for-update": self.pause}[verb]
        response = {"protocol": 1, "id": 1, "ok": True, "result": data}
        return self.peer, json.dumps(response).encode() + b"\n"

    def test_only_explicit_consent_can_reach_the_gateway(self):
        for answer in (False, None, 1, "yes"):
            self.assertEqual(g.restart_gateway(self.home, consent=answer), "cancelled")
        self.transport.assert_not_called()
        self.popen.assert_not_called()

    def test_absent_or_legacy_gateway_does_not_start_anything(self):
        self.transport.side_effect = g._Absent()
        self.assertEqual(g.restart_gateway(self.home, consent=True), "stopped")
        (self.home / "gateway.pid").touch()
        self.assertEqual(g.restart_gateway(self.home, consent=True), "unsupported")
        self.popen.assert_not_called()

    def test_shared_gateway_consent_is_bound_to_instance_and_all_profiles(self):
        members = [{"home": str(self.home if i == 0 else self.home / str(i)), "profile_id": str(i)}
                   for i in range(6)]
        self.info["served_profiles"] = members
        ticket = g.restart_gateway(self.home, consent=True)
        self.assertEqual(ticket.count, 6)
        self.assertEqual(g._handoff(self.home, "old"), "busy")
        self.work["active_work"] = [{"kind": "delegation"}]
        self.assertEqual(g.restart_gateway(self.home, consent=True, shared_scope=ticket.scope), "busy")
        self.work["active_work"] = []
        members[-1]["profile_id"] = "different"
        self.assertEqual(g._handoff(self.home, "old", ticket.scope), "busy")
        self.assertEqual(g.restart_gateway(self.home, consent=True, shared_scope=ticket.scope), "busy")
        self.popen.assert_not_called()
        self.assertNotIn("pause-for-update", self.requests)
        members[-1]["profile_id"] = "5"
        self.popen.return_value.wait.return_value = 0
        self.assertEqual(g.restart_gateway(self.home, consent=True, shared_scope=ticket.scope), "restarted")
        self.assertEqual(self.popen.call_args.args[0][-1], ticket.scope)

    def test_unknown_and_ambiguous_owners_cannot_be_paused(self):
        for field, value in (("served_profiles", []), ("served_profiles", self.info["served_profiles"] * 2),
                             ("served_profiles", [{"home": str(self.home.parent)}]), ("hermes_home", "other"),
                             ("pid", 442), ("protocol", 2), ("sessions_only", True), ("kind", "other"),
                             ("instance_id", ""), ("launch_supervisor", "none"), ("launch_supervisor", "external")):
            with self.subTest(field=field), patch.dict(self.info, {field: value}):
                self.assertEqual(g.restart_gateway(self.home, consent=True), "unsupported")
        self.popen.assert_not_called()
        self.assertNotIn("pause-for-update", self.requests)

    def test_live_work_or_restart_already_underway(self):
        self.assertEqual(g.gateway_status(self.home), "running")
        for record, change in ((self.info, {"state": "starting"}), (self.state, {"restart_requested": True}),
                               (self.work, {"active_agents": 1}), (self.work, {"active_work": [{"kind": "cron"}]})):
            with self.subTest(change=change), patch.dict(record, change):
                self.assertEqual(g.restart_gateway(self.home, consent=True), "busy")
                self.assertEqual(g._handoff(self.home, "old"), "busy")
        self.popen.assert_not_called()
        self.assertNotIn("pause-for-update", self.requests)

    def test_invalid_or_unavailable_protocol_is_not_an_idle_answer(self):
        self.work.clear()
        self.assertEqual(g.restart_gateway(self.home, consent=True), "unsupported")
        for answer in (b"{}", b"[]\n", b"invalid\n", b'{"ok":false}\n', b"x" * (g._LIMIT + 1)):
            self.transport.side_effect = None
            self.transport.return_value = self.peer, answer
            self.assertEqual(g.gateway_status(self.home), "unsupported")
        self.transport.side_effect = TimeoutError
        self.assertEqual(g.gateway_status(self.home), "unsupported")
        self.popen.assert_not_called()

    def test_gateway_changed_after_consent_is_never_paused(self):
        self.assertEqual(g._handoff(self.home, "different"), "busy")
        self.assertNotIn("pause-for-update", self.requests)
        process = self.replace(g.psutil, "Process")
        outsider = Mock()
        outsider.username.return_value = "other"
        process.side_effect = [outsider, self.peer]
        with self.assertRaises(PermissionError):
            g._peer(123, None)
        process.side_effect = [self.peer, self.peer]
        with self.assertRaises(PermissionError):
            g._peer(412, outsider)
        self.peer.cmdline.return_value = ["python", "-m", "hermes_cli.main", "gateway", "run"]
        process.side_effect = [self.peer, self.peer]
        self.assertIs(g._peer(412, None), self.peer)
        self.peer.cmdline.return_value = ["python", "other.py", "gateway", "run"]
        process.side_effect = [self.peer, self.peer]
        with self.assertRaises(PermissionError):
            g._peer(412, None)

    def test_waiting_does_not_escalate_on_timeout_or_run_a_shell(self):
        watcher = self.popen.return_value
        watcher.wait.side_effect = subprocess.TimeoutExpired("watcher", 45)
        self.assertEqual(g.restart_gateway(self.home, consent=True), "pending")
        args, kw = self.popen.call_args
        self.assertEqual(args[0], [str(g._worker_python()), "-I", "-B", str(Path(g.__file__).resolve()),
                                   "--confirmed-restart", str(self.home), "old"])
        self.assertFalse(kw["shell"])
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        watcher.terminate.assert_not_called()
        watcher.kill.assert_not_called()

    def test_supervisor_owns_relaunch_and_new_process_must_be_ready(self):
        prior = g._Target(self.peer, "old", None)
        self.replace(g, "_inspect", side_effect=[
            ("running", prior), ("running", prior), ("busy", None),
            ("running", g._Target(Mock(pid=413), "new", None)),
        ])
        self.assertEqual(g._handoff(self.home, "old"), "restarted")
        self.assertEqual(self.requests, ["pause-for-update"])
        self.popen.assert_not_called()

    def test_unaccepted_pause_never_starts_a_replacement(self):
        self.pause["pausing"] = False
        self.assertEqual(g._handoff(self.home, "old"), "failed")
        self.peer.wait.assert_not_called()
        self.popen.assert_not_called()

    def test_lost_acknowledgement_never_relaunches_after_normal_user_stop(self):
        self.replace(g, "_inspect", return_value=("running", g._Target(self.peer, "old", self.launcher)))
        self.transport.side_effect = TimeoutError
        self.peer.wait.return_value = 0
        self.assertEqual(g._handoff(self.home, "old"), "failed")
        self.transport.assert_called_once()
        self.popen.assert_not_called()

    def test_lost_acknowledgement_and_confirmed_planned_exit_relaunch_once(self):
        prior = g._Target(self.peer, "old", self.launcher)
        successor = g._Target(Mock(pid=413), "new", self.launcher)
        self.replace(g, "_inspect", side_effect=[("running", prior), ("running", successor)])
        self.transport.side_effect = [ConnectionError, g._Absent()]
        self.peer.wait.return_value = 75
        self.assertEqual(g._handoff(self.home, "old"), "restarted")
        self.popen.assert_called_once()

    def test_windows_manual_relaunch_pins_profile_and_uses_only_known_launcher(self):
        prior = g._Target(self.peer, "old", self.launcher)
        successor = g._Target(Mock(pid=413), "new", self.launcher)
        self.replace(g, "_inspect", side_effect=[("running", prior), ("running", successor)])
        self.transport.side_effect = lambda *a: self.answer(*a) if not self.requests else self.absent()
        with patch.dict(os.environ, HERMES_HOME="unrelated", PYTHONPATH="untrusted"):
            self.assertEqual(g._handoff(self.home, "old"), "restarted")
        self.peer.wait.assert_called_once_with(timeout=120)
        args, kw = self.popen.call_args
        self.assertEqual(args[0], [str(self.launcher), "gateway", "run"])
        self.assertFalse(kw["shell"])
        self.assertEqual(kw["env"]["HERMES_HOME"], str(self.home))
        self.assertEqual(kw["env"]["HERMES_SUPERVISED_CHILD"], "1")
        self.assertNotIn("PYTHONPATH", kw["env"])

    @staticmethod
    def absent():
        raise g._Absent

    def test_dont_start_a_second_gateway_if_another_owner_already_relaunched(self):
        prior = g._Target(self.peer, "old", self.launcher)
        successor = g._Target(Mock(pid=413), "new", self.launcher)
        self.replace(g, "_inspect", side_effect=[("running", prior), ("running", successor)])
        self.assertEqual(g._handoff(self.home, "old"), "restarted")
        self.popen.assert_not_called()

    def test_unknown_launcher_cannot_be_selected_via_a_profile(self):
        with patch.dict(os.environ, LOCALAPPDATA=""):
            with self.assertRaises(ValueError):
                g._windows_binary("bin/hermes.exe")
        if os.name == "nt":
            self.info.update(launch_supervisor="manual")
            self.assertEqual(g.gateway_status(self.home), "running")
            self.assertEqual(g._worker_python(), self.worker)
            self.worker.unlink()
            self.assertEqual(g.gateway_status(self.home), "unsupported")
            self.worker.touch()
            self.launcher.unlink()
            self.assertEqual(g.gateway_status(self.home), "unsupported")

    def test_manual_gateway_delayed_by_new_work_withdraws_pause_without_stopping(self):
        self.peer.wait.side_effect = g.psutil.TimeoutExpired(120)
        query = self.replace(g, "_query", return_value=(self.peer, {"pid": 412, "cancelled": True}))
        self.assertEqual(g._wait_for_exit(self.home, self.peer), "busy")
        query.assert_called_once_with(self.home, "cancel-update-pause", self.peer)
        self.popen.assert_not_called()

    def test_late_exit_and_unresponsive_shutdown_are_bounded(self):
        self.peer.wait.side_effect = [g.psutil.TimeoutExpired(120), None]
        self.replace(g, "_query", side_effect=g._Absent())
        self.assertIsNone(g._wait_for_exit(self.home, self.peer))
        self.peer.wait.side_effect = g.psutil.TimeoutExpired(120)
        self.assertEqual(g._wait_for_exit(self.home, self.peer), "pending")
        self.popen.assert_not_called()
