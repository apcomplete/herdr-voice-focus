# Herdr Voice Focus

Move the Codex microphone to the selected Herdr pane. Background voice sessions
are muted first. The selected voice session is then unmuted. Coding tasks keep
running. This plugin does not start or stop voice sessions.

This is a best-effort integration for Codex with F9 bound to microphone mute.
It reads the visible `f9 mute` or `f9 unmute` control strip before sending F9,
then checks the resulting strip. It checks that Codex is in the foreground.
It never sends slash commands or replaces composer text.

## Requirements

- Herdr 0.9.5 or later on macOS or Linux.
- Python 3.9 or later, with no additional packages.
- Codex with the visible F9 voice control strip. Tested against the installed
  Codex 0.172.0 footer.
- One controlling Herdr client per session. Multiple clients with different
  focus selections are not supported.

## Setup

Run inside Herdr:

```sh
herdr plugin link /absolute/path/to/herdr-voice-focus --enabled
herdr plugin action invoke apcomplete.voice-focus.status
herdr plugin action invoke apcomplete.voice-focus.sync
```

Bind the toggle to any available key command in Herdr's `config.toml`.
For example, Ctrl+B, then Shift+V (use your configured prefix if different):

```toml
[[keys.command]]
key = "prefix+shift+v"
type = "plugin_action"
command = "apcomplete.voice-focus.toggle-auto-unmute"
description = "toggle automatic unmute"
```

Run `herdr server reload-config` after changing the binding. Each toggle shows
a silent Herdr notification: **Automatic unmute: ON** or **Automatic unmute: OFF**.
The plugin does not install or overwrite keybindings itself.

To show toggle messages inside Herdr, configure its notification delivery:

```toml
[ui.toast]
delivery = "herdr"

[ui.toast.herdr]
position = "top-right"
```

Reload the config afterward. This affects all Herdr notifications. Terminal
or system delivery depends on the outer terminal or OS notification settings.
Herdr can suppress a notification when another toast is already displayed or
notifications are rate limited. The plugin logs the reason; the toggle remains
saved. Check `herdr plugin log list --plugin apcomplete.voice-focus` if needed.

Workspace, tab, and pane focus changes run the plugin. Repeated events for the
same selected pane do nothing after a successful synchronization. A manual mute
therefore stays set until focus moves away and returns. With automatic unmute
enabled, the `sync` action forces a check and unmutes the selected voice session,
including a manually muted one.
Selecting a shell or a pane without voice mode mutes background voice sessions.

Starting voice while a pane is already selected does not trigger a focus event.
Run the `sync` action or select another pane and return to synchronize it.

To toggle automatic unmute:

```sh
herdr plugin action invoke apcomplete.voice-focus.toggle-auto-unmute
```

When automatic unmute is off, switching panes still mutes background voice
sessions. The selected pane keeps its microphone state. Press F9 there to
unmute manually. Even the forced `sync` action respects this setting.
The toggle itself does not change any microphone state. Run it again to restore
automatic unmute on later focus changes. The setting is saved per Herdr session
and appears as `auto_unmute` in the `status` action output. It defaults to on.

Inspect or disable the plugin:

```sh
herdr plugin log list --plugin apcomplete.voice-focus
herdr plugin disable apcomplete.voice-focus
herdr plugin unlink apcomplete.voice-focus
```

Disabling or unlinking does not change the current microphone states. Use F9
in Codex to adjust them afterward.

## Failure handling and limits

Event handlers share a session-specific OS file lock. They read current focus,
not the focus recorded in a possibly old event. They check focus again before
each key. State files live in Herdr's plugin state directory, not this checkout.

If a voice strip is hidden, too narrow, or not recognized, the plugin stops
without unmuting the selected pane. A missing voice strip counts as voice off
only when the Codex composer is visible and no voice controls are visible.
This screen-based inference is not proof of microphone state. Stale screens,
manual input, rapid switching, or a process replacement can race with a key.
Focus hooks run after selection, so a short transition period is unavoidable.
This plugin does not guarantee exclusive microphone access.

If an F9 result is not confirmed, the plugin records the pending result before
sending any more keys. It will not resend F9 automatically. Inspect that pane,
use F9 manually to reach the state named in the plugin log, then invoke `sync`.
This avoids accidentally reversing a delayed toggle. Closing the affected pane
also removes its pending result at the next synchronization.

Switching operating-system windows, detaching Herdr, and switching remote
machines are not covered by workspace focus hooks. The plugin only controls
Codex processes in the Herdr session that invokes it.

## Delayed speech

Delayed reply playback is not implemented. Muting the microphone does not mute
the speaker. Codex can still speak from a background pane. Stopping voice ends
the audio session; it does not provide a playback queue.

A complete implementation needs Codex to expose explicit microphone state and
a command to hold and release pending speech. Its current TUI keeps these
controls internal. Relevant upstream implementation:

- [Voice control strip](https://github.com/openai/codex/blob/main/codex-rs/tui/src/bottom_pane/voice_strip.rs)
- [Microphone and speaker controls](https://github.com/openai/codex/blob/main/codex-rs/tui/src/chatwidget/realtime/recording_controls.rs)
- [Speech queue and voice lifecycle](https://github.com/openai/codex/blob/main/codex-rs/tui/src/chatwidget/realtime.rs)

## Tests

```sh
python3 -m unittest -v
```

Tests use a simulated Herdr boundary. They cover mute order, duplicate events,
manual mute preservation, uncertain state, delayed acknowledgement, changing
focus, foreground checks, sidebar layout, and switching to a shell. Live checks
are still needed after changes to Codex's footer or keybindings.
