# Herdr Voice Focus

Keep Codex voice connected while you switch Herdr panes. Background microphones
are muted with F9. A native macOS helper silences each background Codex voice
process without changing the system output device or Codex's saved settings.

When you return, speaker output resumes immediately. If Codex is halfway through
a reply, you hear the remainder. Background speech is discarded, never queued or
replayed. The microphone unmutes if automatic unmute is on. No audio samples are
stored. There is no quiet-gap or message-boundary detection.

Version `0.1.0` is the first experimental release. Local edits do not need a
version bump. Use patch versions for released fixes and minor versions for
released features before `1.0.0`.

## Requirements

- macOS 14.2 or later with Core Audio process tap support. Tested on macOS 26.6.2.
- Herdr 0.9.5 or later and Python 3.9 or later.
- Swift compiler from Xcode or its command-line tools to build the helper.
- Codex with F9 bound to microphone mute and a visible voice control strip.
  Tested with Codex 0.172.0 and its separate `codex-voice-host` process.
- One controlling Herdr client per session.

macOS can request audio capture permission for the helper. The helper consumes
only the selected voice process's output and discards it. Linux is not supported
by this version.

## Setup

Build the native helper, then link the checkout inside Herdr:

```sh
sh build.sh
herdr plugin link /absolute/path/to/herdr-voice-focus
herdr plugin enable apcomplete.voice-focus
herdr plugin action invoke apcomplete.voice-focus.sync
```

Rebuild with `sh build.sh` after updating native source. Do not replace the
binary while helpers are running; first disable the plugin and restore output
as described below.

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

## Focus and microphone behavior

Workspace, tab, and pane focus events synchronize voice. Background speakers
are silenced before the selected microphone is opened. Selecting a shell mutes
all Codex microphones and speakers. Voice sessions stay connected and tasks
continue normally. The plugin does not send task cancellation commands.

Repeated events for the same selected pane preserve a manual microphone mute.
The forced `sync` action unmutes the selected microphone when automatic unmute
is on. Starting voice in an already selected pane does not emit a focus event;
invoke `sync` or switch away and return.

The automatic-unmute toggle controls only the microphone. When off, the selected
microphone keeps its state; press F9 to unmute it manually. Speaker output still
returns immediately. The toggle itself does not change audio state. Its saved
value is per Herdr session and defaults to on.

```sh
herdr plugin action invoke apcomplete.voice-focus.toggle-auto-unmute
herdr plugin action invoke apcomplete.voice-focus.status
herdr plugin log list --plugin apcomplete.voice-focus
```

Voice sessions that are off stay off. As a migration from the previous plugin
version, sessions recorded as stopped by that version can restart once on focus
when automatic unmute is on. Subsequent focus changes use mute instead of stop.

## Disable and restore output

Native helpers stay alive between focus events to keep background speakers muted.
Restore output before disabling the plugin. Do not switch panes between these
commands, since a focus event would apply background muting again:

```sh
herdr plugin action invoke apcomplete.voice-focus.release-output
herdr plugin log list --plugin apcomplete.voice-focus --limit 1
# Wait for the release action to report success, then:
herdr plugin disable apcomplete.voice-focus
herdr plugin unlink apcomplete.voice-focus
```

Release restores all managed speakers immediately. Microphone mute states remain
unchanged. Stopping a voice session with F8 also makes its helper exit. Helpers
exit when their target process exits. They do not change system volume or device
routing. If already disabled, enable the plugin to run its release action, then
disable it again without switching panes.

## Failure handling and limits

Focus hooks run after selection, so a short transition period is unavoidable.
The plugin serializes hooks with a per-session file lock and checks current focus
before controls. It verifies that Codex is in the foreground and that each audio
helper belongs to its separate voice process. Multiple voice processes under one
Codex instance are rejected as ambiguous.

A hidden or unrecognized voice strip blocks microphone changes. If an F9 result
is not confirmed, the plugin saves the pending result and does not repeat the
key. Inspect the pane, use F9 to reach the requested state, then invoke `sync`.
A missing audio helper or denied audio permission blocks foreground unmute.
State and helper logs live in Herdr's plugin state directory.

The plugin does not guarantee exclusive microphone access. Rapid switching,
manual keys, stale UI snapshots, and process replacement can race with controls.
Switching OS windows, detaching Herdr, selecting remote machines, or switching
threads within a Codex TUI is not covered by these focus hooks.

A helper crash restores normal output through macOS. The next focus
synchronization can create a replacement.

## Validation

```sh
python3 -m unittest -v
# Requires macOS audio access and plays brief test tones:
VOICE_FOCUS_AUDIO_TEST=1 python3 -m unittest -v test_audio_output
```

Unit tests cover focus changes, microphone preferences, stale or unknown state,
and helper errors. Audio tests use an isolated player to check immediate release,
persistent muting, target exit, and preservation of playback. They do not control Codex.
A live Codex test confirmed that process muting silences speech and restores it
while the same voice process remains connected. Live pane switching should be
checked after Codex footer or keybinding changes.

Relevant upstream implementation:

- [Voice control strip](https://github.com/openai/codex/blob/main/codex-rs/tui/src/bottom_pane/voice_strip.rs)
- [Microphone and speaker controls](https://github.com/openai/codex/blob/main/codex-rs/tui/src/chatwidget/realtime/recording_controls.rs)
