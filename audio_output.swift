// Experimental macOS process-output mute. No audio is recorded or stored.
import CoreAudio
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
    guard args.count == 3, let pid = UInt32(args[1]), pid > 0 else {
        throw ProbeError(description: "Usage: audio-output PID CONTROL_DIRECTORY")
    }
    let directory = URL(fileURLWithPath: args[2])
    let control = directory.appendingPathComponent("command")
    let status = directory.appendingPathComponent("status.json")
    func report(_ mode: String) throws {
        let data = try JSONSerialization.data(withJSONObject: ["pid": getpid(), "mode": mode])
        try data.write(to: status, options: .atomic)
    }
    guard let process = try processes().first(where: { $0.pid == pid }) else {
        throw ProbeError(description: "PID \(pid) has no Core Audio process object")
    }
    let description = CATapDescription(stereoMixdownOfProcesses: [process.object])
    description.name = "Herdr Voice Focus"
    description.isPrivate = true
    description.muteBehavior = .muted
    var tap = AudioObjectID(kAudioObjectUnknown)
    try check(AudioHardwareCreateProcessTap(description, &tap), "create process mute tap")
    defer { AudioHardwareDestroyProcessTap(tap) }

    let aggregateDescription: [String: Any] = [
        kAudioAggregateDeviceNameKey: "Herdr Voice Focus discard",
        kAudioAggregateDeviceUIDKey: UUID().uuidString,
        kAudioAggregateDeviceIsPrivateKey: true,
        kAudioAggregateDeviceTapAutoStartKey: true,
        kAudioAggregateDeviceTapListKey: [[kAudioSubTapUIDKey: description.uuid.uuidString]]
    ]
    var aggregate = AudioObjectID(kAudioObjectUnknown)
    try check(AudioHardwareCreateAggregateDevice(aggregateDescription as CFDictionary, &aggregate), "create tap consumer")
    defer { AudioHardwareDestroyAggregateDevice(aggregate) }
    var callback: AudioDeviceIOProcID?
    try check(AudioDeviceCreateIOProcIDWithBlock(&callback, aggregate, nil) { _, _, _, _, _ in
        // Consume and discard output so the tap remains active.
    }, "create discard callback")
    guard let callback else { throw ProbeError(description: "No discard callback created") }
    defer { AudioDeviceDestroyIOProcID(aggregate, callback) }
    try check(AudioDeviceStart(aggregate, callback), "start tap consumer")
    defer { AudioDeviceStop(aggregate, callback) }
    try report("muted")
    while kill(pid_t(pid), 0) == 0 {
        guard let command = try? String(contentsOf: control, encoding: .utf8) else { break }
        if command == "release" || command == "release-now" { break }
        guard command == "mute" else {
            throw ProbeError(description: "Invalid audio control command")
        }
        Thread.sleep(forTimeInterval: 0.05)
    }
}

do {
    try run()
    // All audio resources are destroyed before acknowledging restored output.
    let status = URL(fileURLWithPath: CommandLine.arguments[2]).appendingPathComponent("status.json")
    try JSONSerialization.data(withJSONObject: ["pid": getpid(), "mode": "released"])
        .write(to: status, options: .atomic)
} catch {
    FileHandle.standardError.write(Data("\(error)\n".utf8))
    exit(1)
}
