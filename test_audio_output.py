"""Opt-in macOS audio boundary tests. Run with VOICE_FOCUS_AUDIO_TEST=1.

These tests play an audible tone in a dedicated process, never in Codex.
"""
import json
import math
import os
from pathlib import Path
import struct
import subprocess
import tempfile
import time
import unittest
import wave

ROOT = Path(__file__).resolve().parent


@unittest.skipUnless(os.environ.get('VOICE_FOCUS_AUDIO_TEST') == '1', 'requires macOS audio access; plays a test tone')
class AudioOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory(prefix='voice-focus-player-')
        cls.player_binary = Path(cls.build.name) / 'player'
        subprocess.run([
            'swiftc', '-module-cache-path', '/tmp/herdr-voice-swift-cache',
            str(ROOT / 'experiments/audio_probe.swift'), '-o', str(cls.player_binary),
            '-framework', 'CoreAudio', '-framework', 'AVFoundation',
        ], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.build.cleanup()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='voice-focus-audio-')
        self.directory = Path(self.temp.name)
        self.player = None
        self.helper = None
        self.log = (self.directory / 'helper.log').open('w')

    def tearDown(self):
        if self.helper is not None and self.helper.poll() is None:
            self.command('release-now')
            try:
                self.helper.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.helper.kill()
                self.helper.wait()
        if self.player is not None:
            self.player.terminate()
            self.player.wait()
        self.log.close()
        self.temp.cleanup()

    def command(self, text):
        path = self.directory / 'command.tmp'
        path.write_text(text)
        path.replace(self.directory / 'command')

    def mode(self):
        path = self.directory / 'status.json'
        return json.loads(path.read_text())['mode'] if path.exists() else None

    def wait_mode(self, expected, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.mode() == expected:
                return
            if self.helper.poll() is not None:
                self.fail((self.directory / 'helper.log').read_text())
            time.sleep(.05)
        self.fail(f'Expected {expected}; got {self.mode()}')

    def start(self, segments):
        audio = self.directory / 'tone.wav'
        with wave.open(str(audio), 'wb') as output:
            output.setparams((1, 2, 44100, 0, 'NONE', 'not compressed'))
            for seconds, audible in segments:
                output.writeframes(b''.join(struct.pack('<h', int(4000 * math.sin(2 * math.pi * 440 * i / 44100)) if audible else 0)
                                           for i in range(int(44100 * seconds))))
        self.player = subprocess.Popen([str(self.player_binary), 'play', str(audio)], stdout=subprocess.DEVNULL)
        time.sleep(.3)
        self.command('mute')
        self.helper = subprocess.Popen([str(ROOT / 'build/voice-output'), str(self.player.pid), str(self.directory)], stdout=self.log, stderr=self.log)
        self.wait_mode('muted')

    def test_output_release_is_immediate_while_playback_continues(self):
        self.start([(10, True)])
        self.command('release')
        self.helper.wait(timeout=2)
        self.assertEqual(self.mode(), 'released')
        self.assertIsNone(self.player.poll(), 'playback must remain running')
        self.assertEqual(self.helper.returncode, 0)

    def test_output_stays_muted_until_release_is_requested(self):
        self.start([(1, True), (5, False), (4, True)])
        time.sleep(3)
        self.assertEqual(self.mode(), 'muted')
        self.command('release-now')
        self.helper.wait(timeout=2)
        self.assertEqual(self.mode(), 'released')
        self.assertIsNone(self.player.poll())

    def test_audio_helper_exits_when_the_target_process_exits(self):
        self.start([(10, True)])
        self.player.terminate()
        self.player.wait()
        self.helper.wait(timeout=5)
        self.assertEqual(self.mode(), 'released')
        self.assertEqual(self.helper.returncode, 0)


if __name__ == '__main__':
    unittest.main()
