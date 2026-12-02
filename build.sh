#!/bin/sh
set -eu
cd "$(dirname "$0")"
mkdir -p build
swiftc -module-cache-path "${TMPDIR:-/tmp}/herdr-voice-swift-cache" \
    audio_output.swift -o build/voice-output -framework CoreAudio \
    -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist \
    -Xlinker AudioOutput-Info.plist
