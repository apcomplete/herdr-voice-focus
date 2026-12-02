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

    def notify(self, message):
        self.notifications.append(message)


class FocusTests(unittest.TestCase):
    def setUp(self):
        self.herdr = Herdr()
        self.state = {}
        self.controller = Controller(self.herdr, self.state, lambda: None, attempts=2, delay=0)

    def test_sync_mutes_previous_pane_before_unmuting_current_pane(self):
        self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old", "new"])
        self.assertEqual(self.herdr.states, {"old": "muted", "new": "live"})

    def test_sync_preserves_manual_mute_on_duplicate_focus_events(self):
        self.controller.sync()
        self.herdr.states["new"] = "muted"
        self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old", "new"])

    def test_sync_does_not_unmute_when_background_state_is_unknown(self):
        self.herdr.states["old"] = "unknown"
        with self.assertRaises(RuntimeError):
            self.controller.sync()
        self.assertEqual(self.herdr.keys, [])

    def test_sync_does_not_retry_an_unconfirmed_toggle(self):
        self.herdr.ignore_key = True
        for _ in range(2):
            with self.assertRaises(RuntimeError):
                self.controller.sync()
        self.assertEqual(self.herdr.keys, ["old"])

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

    def test_toggle_auto_unmute_disables_unmuting_but_keeps_background_muting(self):
        self.assertFalse(self.controller.toggle_auto_unmute())
        self.assertEqual(self.herdr.keys, [])
        self.controller.sync(force=True)
        self.assertEqual(self.herdr.keys, ["old"])
        self.assertEqual(self.herdr.states["new"], "muted")
        self.assertFalse(self.controller.status()["auto_unmute"])

    def test_toggle_auto_unmute_preserves_the_active_microphone_state(self):
        self.herdr.states["new"] = "live"
        self.controller.toggle_auto_unmute()
        self.controller.sync()
        self.assertEqual(self.herdr.states["new"], "live")
        self.assertEqual(self.herdr.keys, ["old"])

    def test_toggle_auto_unmute_restores_unmuting_on_the_next_focus_change(self):
        self.controller.toggle_auto_unmute()
        self.controller.sync()
        self.assertTrue(self.controller.toggle_auto_unmute())
        self.assertEqual(self.herdr.keys, ["old"])
        self.herdr.focus = "old"
        self.controller.sync()
        self.assertEqual(self.herdr.states["old"], "live")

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
        self.assertEqual(self.herdr.keys, ["old", "new"])
        self.assertEqual(set(self.herdr.states.values()), {"muted"})

    def test_notify_reports_a_suppressed_notification(self):
        client = HerdrClient()
        with patch.object(client, "_run", return_value={"shown": False, "reason": "busy"}):
            with patch("sys.stderr", new_callable=io.StringIO) as output:
                client.notify("Automatic unmute: OFF")
        self.assertIn("busy", output.getvalue())
        self.assertIn("setting was saved", output.getvalue())


if __name__ == "__main__":
    unittest.main()
