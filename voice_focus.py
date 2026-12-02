"""Keep Codex voice connected while silencing background Herdr panes."""

import argparse
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time


class Herdr:
    def __init__(self, audio_root=None):
        self.audio_root = audio_root

    def _run(self, *args, json_output=True):
        result = subprocess.run(
            [os.environ.get("HERDR_BIN_PATH", "herdr"), *args],
            capture_output=True, text=True, timeout=5, check=True,
        )
        return json.loads(result.stdout)["result"] if json_output else result.stdout

    def snapshot(self):
        return self._run("api", "snapshot")["snapshot"]

    def read(self, target):
        return self._run("agent", "read", target, "--source", "visible", "--lines", "12", json_output=False)

    def foreground(self, target):
        info = self._run("pane", "process-info", "--pane", target)["process_info"]
        return any(p["name"] == "codex" for p in info.get("foreground_processes", []))

    def notify(self, message):
        result = self._run("notification", "show", message, "--body", "Background microphones and speakers stay muted.", "--sound", "none")
        if not result.get("shown"):
            print(f"voice-focus: setting was saved, but notification was not shown ({result.get('reason', 'unknown')}).", file=sys.stderr)

    def toggle(self, target):
        self._run("agent", "send-keys", target, "f9")

    def stop_voice(self, target):
        self._run("agent", "send-keys", target, "f8")

    def start_voice(self, target):
        self._run("agent", "send-keys", target, "f8")

    def _voice_pid(self, target):
        info = self._run("pane", "process-info", "--pane", target)["process_info"]
        parents = {p["pid"] for p in info.get("foreground_processes", []) if p["name"] == "codex"}
        result = subprocess.run(["ps", "-axo", "pid=,ppid=,comm="], capture_output=True, text=True, check=True, timeout=5)
        matches = []
        for line in result.stdout.splitlines():
            fields = line.split(None, 2)
            if len(fields) == 3 and int(fields[1]) in parents and Path(fields[2]).name == "codex-voice-host":
                matches.append(int(fields[0]))
        if len(matches) > 1:
            raise RuntimeError(f"Multiple voice processes for {target}; refusing ambiguous audio control.")
        return matches[0] if matches else None

    def _audio_status(self, directory):
        path = directory / "status.json"
        if not path.exists():
            path = directory / "launch.json"
            if not path.exists():
                return None
        status = json.loads(path.read_text())
        if status["mode"] == "released":
            return None
        result = subprocess.run(["ps", "-p", str(status["pid"]), "-o", "command="], capture_output=True, text=True, timeout=5)
        if str(directory) not in result.stdout or "voice-output" not in result.stdout:
            return None
        return status

    def _audio_command(self, directory, command):
        temporary = directory / "command.tmp"
        temporary.write_text(command)
        temporary.replace(directory / "command")

    def mute_output(self, target):
        pid = self._voice_pid(target)
        if pid is None:
            raise RuntimeError(f"No separate voice process found for {target}; speaker mute unavailable.")
        directory = self.audio_root / str(pid)
        directory.mkdir(parents=True, exist_ok=True)
        self._audio_command(directory, "mute")
        status = self._audio_status(directory)
        if status is not None and status["mode"] == "muted":
            return
        # A release may finish as focus changes. Wait for its acknowledgement
        # before deciding whether to replace the helper.
        for _ in range(20):
            if status is None or status["mode"] == "muted":
                break
            time.sleep(0.05)
            status = self._audio_status(directory)
        if status is not None:
            if status["mode"] != "muted":
                raise RuntimeError(f"Speaker mute for {target} was not acknowledged.")
            return
        (directory / "status.json").unlink(missing_ok=True)
        binary = Path(__file__).parent / "build" / "voice-output"
        with (directory / "helper.log").open("w") as log:
            process = subprocess.Popen([str(binary), str(pid), str(directory)], stdin=subprocess.DEVNULL,
                                       stdout=log, stderr=log, start_new_session=True, close_fds=True)
        (directory / "launch.json").write_text(json.dumps({"pid": process.pid, "mode": "starting"}))
        for _ in range(100):
            if process.poll() is not None:
                raise RuntimeError(f"Speaker helper failed for {target}: {(directory / 'helper.log').read_text().strip()}")
            status = self._audio_status(directory)
            if status is not None and status["mode"] == "muted":
                return
            time.sleep(0.05)
        # Removing the command also tells a late-starting helper to exit.
        (directory / "command").unlink(missing_ok=True)
        raise RuntimeError(f"Speaker helper did not become ready for {target}.")

    def release_output(self, target):
        pid = self._voice_pid(target)
        if pid is not None:
            directory = self.audio_root / str(pid)
            if directory.exists() and self._audio_status(directory) is not None:
                self._audio_command(directory, "release")
                for _ in range(40):
                    if self._audio_status(directory) is None:
                        return
                    time.sleep(0.05)
                raise RuntimeError(f"Speaker release for {target} was not acknowledged.")

    def cleanup_output(self):
        self.audio_root.mkdir(parents=True, exist_ok=True)
        for directory in self.audio_root.iterdir():
            if directory.is_dir() and self._audio_status(directory) is None:
                (directory / "command").unlink(missing_ok=True)

    def release_all_output(self):
        self.audio_root.mkdir(parents=True, exist_ok=True)
        for directory in self.audio_root.iterdir():
            if directory.is_dir():
                self._audio_command(directory, "release-now")
        for _ in range(100):
            if not any(self._audio_status(p) for p in self.audio_root.iterdir() if p.is_dir()):
                return
            time.sleep(0.05)
        raise RuntimeError("Some speaker helpers have not acknowledged release.")


class Controller:
    def __init__(self, herdr, state, save, attempts=15, delay=0.1):
        self.herdr = herdr
        self.state = state
        self.save = save
        self.attempts = attempts
        self.delay = delay
        self.state.setdefault("pending", {})
        self.state.setdefault("auto_unmute", True)
        self.state.setdefault("resume_voice", {})

    def toggle_auto_unmute(self):
        self.state["auto_unmute"] = not self.state["auto_unmute"]
        self.save()
        enabled = self.state["auto_unmute"]
        self.herdr.notify(f"Automatic unmute: {'ON' if enabled else 'OFF'}")
        return enabled

    def _voice(self, pane):
        target = pane["pane_id"]
        if not self.herdr.foreground(target):
            return "unknown"
        text = self.herdr.read(target)
        # Match the control strip, not transcript mentions of mute commands.
        rows = [row.split("│", 1)[0].rstrip() for row in text.splitlines()]
        strips = [row for row in rows if re.fullmatch(r"\s*voice\s+.*?/voice stop\s*", row)]
        if len(strips) == 1:
            match = re.search(r"\bf9 (unmute|mute)\s+/voice stop\s*$", strips[0])
            if match:
                return "muted" if match[1] == "unmute" else "live"
            return "unknown"
        # Absence alone is not enough: require a visible Codex composer.
        # Transcript messages and composer text can mention /voice after a
        # successful stop. Only the anchored control strip indicates voice.
        if not strips and any(
            row == "›" or row.startswith("› ") for row in rows
        ):
            return "off"
        return "unknown"

    def _check_focus(self, focus):
        snapshot = self.herdr.snapshot()
        if snapshot["focused_pane_id"] != focus:
            raise RuntimeError("Focus changed during synchronization; waiting for the next focus event.")
        return snapshot

    def _set(self, pane, desired, focus):
        snapshot = self._check_focus(focus)
        current = next((p for p in snapshot["panes"] if p["pane_id"] == pane["pane_id"]), None)
        if current is None or current.get("terminal_id") != pane.get("terminal_id") or current.get("agent") != "codex":
            raise RuntimeError("Pane occupant changed; no key sent.")
        observed = self._voice(current)
        expected = ("live", "muted") if desired == "running" else (desired,)
        if observed in expected or (observed == "off" and desired != "running"):
            return
        if observed not in ("live", "muted", "off"):
            raise RuntimeError(f"Cannot read voice state for {pane['pane_id']}; no key sent.")
        target = pane["pane_id"]
        # Persist before sending: a timeout or process crash must never cause a
        # second toggle that could undo a delayed first toggle.
        self.state["pending"][target] = {"terminal_id": pane["terminal_id"], "desired": desired}
        if desired == "off":
            self.state["resume_voice"][target] = pane["terminal_id"]
        self.save()
        if desired == "off":
            self.herdr.stop_voice(target)
        elif desired == "running":
            self.herdr.start_voice(target)
        else:
            self.herdr.toggle(target)
        # Opening voice needs a network handshake, unlike a microphone toggle.
        attempts = max(self.attempts, 100) if desired == "running" else self.attempts
        for _ in range(attempts):
            if self._voice(pane) in expected:
                del self.state["pending"][target]
                self.save()
                print(f"{target}: {desired}")
                return
            time.sleep(self.delay)
        raise RuntimeError(f"Voice control result for {target} is unconfirmed. No further toggle will be sent until it is confirmed.")

    def status(self):
        snapshot = self.herdr.snapshot()
        return {
            "auto_unmute": self.state["auto_unmute"],
            "focused_pane_id": snapshot["focused_pane_id"],
            "panes": [{"pane_id": p["pane_id"], "voice": self._voice(p)}
                      for p in snapshot["panes"] if p.get("agent") == "codex"],
            "pending": self.state["pending"],
            "resume_voice": self.state["resume_voice"],
        }

    def sync(self, force=False):
        snapshot = self.herdr.snapshot()
        focus = snapshot["focused_pane_id"]
        if not force and self.state.get("focus") == focus and not self.state["pending"]:
            return
        panes = [p for p in snapshot["panes"] if p.get("agent") == "codex"]
        for target, terminal in list(self.state["resume_voice"].items()):
            if not any(p["pane_id"] == target and p["terminal_id"] == terminal for p in panes):
                del self.state["resume_voice"][target]
        self.save()
        for target, pending in list(self.state["pending"].items()):
            pane = next((p for p in panes if p["pane_id"] == target), None)
            if pane is not None and pane["terminal_id"] == pending["terminal_id"]:
                expected = ("live", "muted") if pending["desired"] == "running" else (pending["desired"], "off")
                if self._voice(pane) not in expected:
                    raise RuntimeError(f"Unconfirmed earlier voice control for {target}; refusing another toggle.")
                if pending["desired"] == "off":
                    self.state["resume_voice"][target] = pane["terminal_id"]
            del self.state["pending"][target]
            self.save()
        self.herdr.cleanup_output()
        # Mute microphones first so a speaker-helper failure cannot leave the
        # pane we just left listening. Then silence output before foreground unmute.
        for pane in panes:
            if pane["pane_id"] != focus:
                self._set(pane, "muted", focus)
        for pane in panes:
            if pane["pane_id"] != focus and self._voice(pane) != "off":
                self._check_focus(focus)
                self.herdr.mute_output(pane["pane_id"])
        self._check_focus(focus)
        for pane in panes:
            if pane["pane_id"] == focus and self.state["auto_unmute"]:
                if self.state["resume_voice"].get(focus) == pane["terminal_id"]:
                    self._set(pane, "running", focus)
                    del self.state["resume_voice"][focus]
                    self.save()
                self._set(pane, "live", focus)
        self._check_focus(focus)
        for pane in panes:
            if pane["pane_id"] == focus:
                self.herdr.release_output(focus)
        self._check_focus(focus)
        self.state["focus"] = focus
        self.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["sync", "status", "toggle-auto-unmute", "release-output"])
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    if os.environ.get("HERDR_ENV") != "1":
        parser.error("Run inside Herdr or through its plugin action.")
    socket = os.environ.get("HERDR_SOCKET_PATH")
    root = os.environ.get("HERDR_PLUGIN_STATE_DIR")
    if not socket or not root:
        parser.error("HERDR_SOCKET_PATH and HERDR_PLUGIN_STATE_DIR are required.")
    directory = Path(root)
    directory.mkdir(parents=True, exist_ok=True)
    session = hashlib.sha256(socket.encode()).hexdigest()[:16]
    path = directory / f"{session}.json"
    # Event hooks may overlap. The OS releases this lock if a hook crashes.
    with (directory / f"{session}.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = json.loads(path.read_text()) if path.exists() else {}

        def save():
            temporary = path.with_suffix(".tmp")
            temporary.write_text(json.dumps(state))
            temporary.replace(path)

        herdr = Herdr(directory / f"{session}-audio")
        controller = Controller(herdr, state, save)
        if args.action == "status":
            print(json.dumps(controller.status(), indent=2))
        elif args.action == "toggle-auto-unmute":
            enabled = controller.toggle_auto_unmute()
            print(f"Automatic unmute: {'on' if enabled else 'off'}. Background microphones and speakers stay muted.")
        elif args.action == "release-output":
            herdr.release_all_output()
            state.pop("focus", None)
            save()
            print("All speaker output restored. Microphone states are unchanged.")
        else:
            controller.sync(force=args.force)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"voice-focus: {error}", file=sys.stderr)
        sys.exit(1)
