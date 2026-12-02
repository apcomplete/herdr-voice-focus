import unittest
from unittest.mock import patch
import io

from voice_focus import Controller, Herdr as HerdrClient


def pane(name):
    return {"pane_id": name, "terminal_id": name, "agent": "codex"}


class Herdr:
    def __init__(self):
        self.focus = "new"
        self.panes = [pane("old"), pane("new")]
        self.states = {"old": "live", "new": "muted"}
        self.keys = []
        self.stops = []
        self.starts = []
        self.speakers = {}
        self.notifications = []
        self.ignore_key = False
        self.change_focus = False

    def snapshot(self):
        return {"focused_pane_id": self.focus, "panes": self.panes}

    def read(self, target):
        state = self.states[target]
        if state == "off":
            return "› Ask Codex to do anything\n GPT-6 · project"
        if state == "unknown":
            return " voice ◌ connecting   /voice stop"
        hint = "unmute" if state == "muted" else "mute"
        return f" voice ◌ {state}       f9 {hint}   /voice stop\n› Ask Codex to do anything"

    def foreground(self, target):
        return True

    def toggle(self, target):
        self.keys.append(target)
        if not self.ignore_key:
            self.states[target] = "muted" if self.states[target] == "live" else "live"
        if self.change_focus:
            self.focus = "old"

    def stop_voice(self, target):
        self.stops.append(target)
        if not self.ignore_key:
            self.states[target] = "off"
        if self.change_focus:
            self.focus = "old"

    def start_voice(self, target):
        self.starts.append(target)
        if not self.ignore_key:
            self.states[target] = "live"

    def notify(self, message):
        self.notifications.append(message)

    def mute_output(self, target):
        self.speakers[target] = "muted"

    def release_output(self, target):
        self.speakers[target] = "released"

    def cleanup_output(self):
        pass


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.herdr = Herdr()
        self.state = {}
        self.controller = Controller(self.herdr, self.state, lambda: None, attempts=2, delay=0)

    def test_focus_switch_keeps_voice_connected_and_silences_background_output(self):
        self.controller.sync()
        self.assertEqual(self.herdr.stops, [])
        self.assertEqual(self.herdr.states, {"old": "muted", "new": "live"})
        self.assertEqual(self.herdr.speakers["old"], "muted")

    def test_returning_to_a_pane_restores_output_immediately(self):
        self.controller.sync()
        self.herdr.focus = "old"
        self.controller.sync()
        self.assertEqual(self.herdr.starts, [])
        self.assertEqual(self.herdr.states["old"], "live")
        self.assertEqual(self.herdr.speakers["old"], "released")

    def test_sync_preserves_manual_mute_on_duplicate_focus_events(self):
        self.controller.sync()
        self.herdr.states["new"] = "muted"
        self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old", "new"])
        self.assertEqual(self.herdr.states["new"], "muted")

    def test_sync_does_not_unmute_when_background_state_is_unknown(self):
        self.herdr.states["old"] = "unknown"
        with self.assertRaises(RuntimeError):
            self.controller.sync()
        self.assertEqual(self.herdr.keys, [])
        self.assertEqual(self.herdr.speakers, {})

    def test_sync_does_not_retry_an_unconfirmed_toggle(self):
        self.herdr.ignore_key = True
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old"])
        self.assertEqual(self.herdr.stops, [])

    def test_sync_accepts_a_late_toggle_acknowledgement(self):
        self.herdr.ignore_key = True
        with self.assertRaises(RuntimeError):
            self.controller.sync()
        self.herdr.states["old"] = "muted"
        self.herdr.ignore_key = False
        self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old", "new"])

    def test_sync_does_not_unmute_a_stale_focus_target(self):
        self.herdr.change_focus = True
        with self.assertRaises(RuntimeError):
            self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old"])
        self.assertNotIn("new", self.herdr.speakers)

    def test_sync_skips_panes_without_voice_mode(self):
        self.herdr.states["old"] = "off"
        self.controller.sync()
        self.assertEqual(self.herdr.keys, ["new"])

    def test_sync_rejects_voice_text_without_the_actual_footer(self):
        self.herdr.read = lambda _: "Here is an example: f9 unmute /voice stop"
        with self.assertRaises(RuntimeError):
            self.controller.sync()
        self.assertEqual(self.herdr.keys, [])

    def test_sync_rejects_a_retained_agent_without_a_foreground_process(self):
        self.herdr.foreground = lambda _: False
        with self.assertRaises(RuntimeError):
            self.controller.sync()
        self.assertEqual(self.herdr.keys, [])

    def test_sync_reads_the_voice_strip_beside_a_codex_sidebar(self):
        original = self.herdr.read
        self.herdr.read = lambda target: "\n".join(
            row + " │ sidebar content" for row in original(target).splitlines()
        )
        self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old", "new"])

    def test_status_reports_states_without_sending_keys(self):
        report = self.controller.status()
        self.assertEqual(report["panes"], [
            {"pane_id": "old", "voice": "live"},
            {"pane_id": "new", "voice": "muted"},
        ])
        self.assertEqual(self.herdr.keys, [])

    def test_toggle_auto_unmute_leaves_current_mic_muted_but_restores_speaker(self):
        self.assertFalse(self.controller.toggle_auto_unmute())
        self.controller.sync(force=True)
        self.assertEqual(self.herdr.keys, ["old"])
        self.assertEqual(self.herdr.states["new"], "muted")
        self.assertEqual(self.herdr.speakers["new"], "released")
        self.assertFalse(self.controller.status()["auto_unmute"])

    def test_toggle_auto_unmute_preserves_the_active_microphone_state(self):
        self.herdr.states["new"] = "live"
        self.controller.toggle_auto_unmute()
        self.controller.sync()
        self.assertEqual(self.herdr.states["new"], "live")
        self.assertEqual(self.herdr.keys, ["old"])

    def test_toggle_auto_unmute_saves_preference_for_later_hooks(self):
        saved = []
        self.controller.save = lambda: saved.append(dict(self.state))
        self.controller.toggle_auto_unmute()
        restored = Controller(self.herdr, saved[-1], lambda: None, delay=0)
        restored.sync()
        self.assertEqual(self.herdr.keys, ["old"])

    def test_toggle_auto_unmute_shows_the_new_setting_in_a_notification(self):
        self.controller.toggle_auto_unmute()
        self.controller.toggle_auto_unmute()
        self.assertEqual(self.herdr.notifications, [
            "Automatic unmute: OFF", "Automatic unmute: ON",
        ])
        self.assertEqual(self.herdr.keys, [])

    def test_sync_mutes_all_voice_panes_when_a_shell_is_selected(self):
        self.herdr.focus = "shell"
        self.herdr.states["new"] = "live"
        self.controller.sync()
        self.assertEqual(set(self.herdr.states.values()), {"muted"})
        self.assertEqual(self.herdr.speakers, {"old": "muted", "new": "muted"})
        self.assertEqual(self.herdr.stops, [])

    def test_sync_does_not_start_voice_in_a_pane_that_was_already_off(self):
        self.herdr.states["new"] = "off"
        self.controller.sync()
        self.assertEqual(self.herdr.starts, [])
        self.assertEqual(self.herdr.states["new"], "off")

    def test_sync_resumes_a_session_stopped_by_the_previous_plugin_version(self):
        self.state["resume_voice"] = {"new": "new"}
        self.herdr.states["new"] = "off"
        self.controller.sync()
        self.assertEqual(self.herdr.starts, ["new"])
        self.assertEqual(self.state["resume_voice"], {})

    def test_sync_does_not_restart_a_replaced_terminal(self):
        self.state["resume_voice"] = {"new": "old-terminal"}
        self.herdr.states["new"] = "off"
        self.controller.sync()
        self.assertEqual(self.herdr.starts, [])

    def test_sync_mutes_output_before_opening_the_focused_microphone(self):
        original = self.herdr.toggle
        def toggle(target):
            if target == "new":
                self.assertEqual(self.herdr.speakers["old"], "muted")
                self.assertEqual(self.herdr.states["old"], "muted")
            original(target)
        self.herdr.toggle = toggle
        self.controller.sync()

    def test_sync_does_not_unmute_when_the_speaker_helper_fails(self):
        def fail(target):
            raise RuntimeError("Audio permission denied")
        self.herdr.mute_output = fail
        with self.assertRaisesRegex(RuntimeError, "permission denied"):
            self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old"])
        self.assertEqual(self.herdr.states["old"], "muted")
        self.assertNotIn("new", self.herdr.speakers)

    def test_sync_recognizes_stopped_voice_with_voice_commands_in_the_composer(self):
        original = self.herdr.read
        self.herdr.states["old"] = "off"
        self.herdr.read = lambda target: (
            "• Use /voice to stop.\n› /voice settings" if target == "old" else original(target)
        )
        self.controller.sync()
        self.assertEqual(self.herdr.keys, ["new"])

    def test_notify_reports_a_suppressed_notification(self):
        client = HerdrClient()
        with patch.object(client, "_run", return_value={"shown": False, "reason": "busy"}):
            with patch("sys.stderr", new_callable=io.StringIO) as output:
                client.notify("Automatic unmute: OFF")
        self.assertIn("busy", output.getvalue())
        self.assertIn("setting was saved", output.getvalue())


if __name__ == "__main__":
    unittest.main()
