// Experimental macOS process-output mute. No audio is recorded or stored.
import CoreAudio
import AVFoundation
import Foundation
import Darwin

struct ProbeError: Error, CustomStringConvertible {
    let description: String
}

func check(_ status: OSStatus, _ operation: String) throws {
    if status != noErr {
        throw ProbeError(description: "\(operation) failed: OSStatus \(status)")
    }
}

func address(_ selector: AudioObjectPropertySelector) -> AudioObjectPropertyAddress {
    AudioObjectPropertyAddress(mSelector: selector,
                               mScope: kAudioObjectPropertyScopeGlobal,
                               mElement: kAudioObjectPropertyElementMain)
}

func number(_ object: AudioObjectID, _ selector: AudioObjectPropertySelector) throws -> UInt32 {
    var property = address(selector)
    var value: UInt32 = 0
    var size = UInt32(MemoryLayout<UInt32>.size)
    try check(AudioObjectGetPropertyData(object, &property, 0, nil, &size, &value), "read property")
    return value
}

func processes() throws -> [(object: AudioObjectID, pid: UInt32, output: UInt32)] {
    var property = address(kAudioHardwarePropertyProcessObjectList)
    var size: UInt32 = 0
    let system = AudioObjectID(kAudioObjectSystemObject)
    try check(AudioObjectGetPropertyDataSize(system, &property, 0, nil, &size), "list size")
    var objects = [AudioObjectID](repeating: 0, count: Int(size) / MemoryLayout<AudioObjectID>.size)
    try check(objects.withUnsafeMutableBytes {
        AudioObjectGetPropertyData(system, &property, 0, nil, &size, $0.baseAddress!)
    }, "list processes")
    return objects.compactMap { object in
        guard let pid = try? number(object, kAudioProcessPropertyPID),
              let output = try? number(object, kAudioProcessPropertyIsRunningOutput) else { return nil }
        return (object, pid, output)
    }
}

func run() throws {
    let args = CommandLine.arguments
    if args.count == 3 && args[1] == "play" {
        let player = try AVAudioPlayer(contentsOf: URL(fileURLWithPath: args[2]))
        player.volume = 0.35
        guard player.prepareToPlay(), player.play() else {
            throw ProbeError(description: "Could not start test playback")
        }
        print("TEST PLAYBACK STARTED pid=\(getpid()) duration=\(player.duration)")
        fflush(stdout)
        while player.isPlaying {
            print(String(format: "PLAYING %.1f / %.1f seconds", player.currentTime, player.duration))
            fflush(stdout)
            RunLoop.current.run(until: Date(timeIntervalSinceNow: 1))
        }
        print("TEST PLAYBACK FINISHED")
        return
    }
    if args.count == 2 && args[1] == "list" {
        for process in try processes() {
            print("pid=\(process.pid) object=\(process.object) outputRunning=\(process.output)")
        }
        return
    }
    guard args.count == 4, args[1] == "mute-for",
          let pid = UInt32(args[2]), let seconds = Double(args[3]),
          seconds >= 1, seconds <= 30 else {
        throw ProbeError(description: "Usage: audio-probe list | mute-for PID SECONDS (1–30)")
    }
    print("ARMED: output mute begins in 10 seconds, lasts \(seconds) seconds, then restores automatically.")
    fflush(stdout)
    Thread.sleep(forTimeInterval: 10)
    guard let process = try processes().first(where: { $0.pid == pid }) else {
        throw ProbeError(description: "PID \(pid) has no Core Audio process object")
    }
    let description = CATapDescription(stereoMixdownOfProcesses: [process.object])
    description.name = "Herdr Voice Focus temporary mute test"
    description.isPrivate = true
    description.muteBehavior = .muted
    var tap = AudioObjectID(kAudioObjectUnknown)
    try check(AudioHardwareCreateProcessTap(description, &tap), "create process mute tap")
    defer {
        let result = AudioHardwareDestroyProcessTap(tap)
        print("RESTORED pid=\(pid) destroyStatus=\(result)")
        fflush(stdout)
    }
    let aggregateDescription: [String: Any] = [
        kAudioAggregateDeviceNameKey: "Herdr temporary audio discard",
        kAudioAggregateDeviceUIDKey: UUID().uuidString,
        kAudioAggregateDeviceIsPrivateKey: true,
        kAudioAggregateDeviceTapAutoStartKey: true,
        kAudioAggregateDeviceTapListKey: [[kAudioSubTapUIDKey: description.uuid.uuidString]]
    ]
    var aggregate = AudioObjectID(kAudioObjectUnknown)
    try check(AudioHardwareCreateAggregateDevice(aggregateDescription as CFDictionary, &aggregate), "create tap consumer")
    defer { AudioHardwareDestroyAggregateDevice(aggregate) }
    var ioProc: AudioDeviceIOProcID?
    try check(AudioDeviceCreateIOProcIDWithBlock(&ioProc, aggregate, nil) { _, _, _, _, _ in
        // Consume and discard the selected process's output without recording it.
    }, "create discard callback")
    guard let ioProc else { throw ProbeError(description: "No discard callback created") }
    defer { AudioDeviceDestroyIOProcID(aggregate, ioProc) }
    try check(AudioDeviceStart(aggregate, ioProc), "start tap consumer")
    defer { AudioDeviceStop(aggregate, ioProc) }
    print("MUTE REQUEST ACTIVE pid=\(pid) tap=\(tap) consumer=\(aggregate) seconds=\(seconds)")
    fflush(stdout)
    Thread.sleep(forTimeInterval: seconds)
}

do {
    try run()
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(1)
}
