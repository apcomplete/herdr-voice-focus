"""Best-effort Codex microphone switching through Herdr's public CLI."""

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
        result = self._run("notification", "show", message, "--body", "Background muting stays on.", "--sound", "none")
        if not result.get("shown"):
            print(f"voice-focus: setting was saved, but notification was not shown ({result.get('reason', 'unknown')}).", file=sys.stderr)

    def toggle(self, target):
        self._run("agent", "send-keys", target, "f9")


class Controller:
    def __init__(self, herdr, state, save, attempts=15, delay=0.1):
        self.herdr = herdr
        self.state = state
        self.save = save
        self.attempts = attempts
        self.delay = delay
        self.state.setdefault("pending", {})
        self.state.setdefault("auto_unmute", True)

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
        if not strips and not re.search(r"/voice|\bvoice\b", "\n".join(rows)) and any(
            row.startswith("› ") for row in rows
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
        if observed == desired or observed == "off":
            return
        if observed not in ("live", "muted"):
            raise RuntimeError(f"Cannot read voice state for {pane['pane_id']}; no key sent.")
        target = pane["pane_id"]
        # Persist before sending: a timeout or process crash must never cause a
        # second toggle that could undo a delayed first toggle.
        self.state["pending"][target] = {"terminal_id": pane["terminal_id"], "desired": desired}
        self.save()
        self.herdr.toggle(target)
        for _ in range(self.attempts):
            if self._voice(pane) == desired:
                del self.state["pending"][target]
                self.save()
                print(f"{target}: {desired}")
                return
            time.sleep(self.delay)
        raise RuntimeError(f"F9 result for {target} is unconfirmed. No further toggle will be sent until it is confirmed.")

    def status(self):
        snapshot = self.herdr.snapshot()
        return {
            "auto_unmute": self.state["auto_unmute"],
            "focused_pane_id": snapshot["focused_pane_id"],
            "panes": [{"pane_id": p["pane_id"], "voice": self._voice(p)}
                      for p in snapshot["panes"] if p.get("agent") == "codex"],
            "pending": self.state["pending"],
        }

    def sync(self, force=False):
        snapshot = self.herdr.snapshot()
        focus = snapshot["focused_pane_id"]
        if not force and self.state.get("focus") == focus and not self.state["pending"]:
            return
        panes = [p for p in snapshot["panes"] if p.get("agent") == "codex"]
        for target, pending in list(self.state["pending"].items()):
            pane = next((p for p in panes if p["pane_id"] == target), None)
            if pane is not None and pane["terminal_id"] == pending["terminal_id"]:
                if self._voice(pane) not in (pending["desired"], "off"):
                    raise RuntimeError(f"Unconfirmed earlier F9 for {target}; refusing another toggle.")
            del self.state["pending"][target]
            self.save()
        # Mute every readable background voice session before enabling the target.
        for pane in panes:
            if pane["pane_id"] != focus:
                self._set(pane, "muted", focus)
        self._check_focus(focus)
        for pane in panes:
            if pane["pane_id"] == focus and self.state["auto_unmute"]:
                self._set(pane, "live", focus)
        self._check_focus(focus)
        self.state["focus"] = focus
        self.save()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["sync", "status", "toggle-auto-unmute"])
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

        controller = Controller(Herdr(), state, save)
        if args.action == "status":
            print(json.dumps(controller.status(), indent=2))
        elif args.action == "toggle-auto-unmute":
            enabled = controller.toggle_auto_unmute()
            print(f"Automatic unmute: {'on' if enabled else 'off'}. Background muting stays on.")
        else:
            controller.sync(force=args.force)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        print(f"voice-focus: {error}", file=sys.stderr)
        sys.exit(1)
