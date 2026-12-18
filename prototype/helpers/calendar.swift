// va-calendar: read and add Calendar events through EventKit.
//
// AppleScript's Calendar dictionary does not expand repeating events, so a weekly
// meeting would be missing from "what's on my calendar today". EventKit does.
// Every value arrives as an argv item and leaves as JSON: no string is ever
// evaluated as code.
//
//   va-calendar status       permission state, without asking
//   va-calendar perm <calendar|reminders|contacts|finder|accessibility>
//   va-calendar ask-accessibility   macOS's Accessibility prompt for this app
//       allowed, denied, undecided or restricted, without asking (for the setup screen)
//   va-calendar list <start ISO> <end ISO>
//       one JSON object per line: title, start, end, all_day, calendar, location
//   va-calendar add <title> <start ISO> <end ISO> <calendar name or ""> <all day 0|1>
//       prints the calendar the event went into
//   va-calendar windows
//       one JSON object per line for each app window, on every desktop: app, process,
//       on_screen, minimized-or-other-desktop windows have on_screen false. Read only;
//       needs no permission (titles stay empty without Screen Recording access).
//
// Exit codes: 0 ok, 2 usage, 3 no permission, 4 bad date, 5 save failed.
import AppKit
import Contacts
import CoreGraphics
import CoreServices
import EventKit
import Foundation

let store = EKEventStore()

func fail(_ msg: String, _ code: Int32) -> Never {
    FileHandle.standardError.write((msg + "\n").data(using: .utf8)!)
    exit(code)
}

func requestAccess() {
    let done = DispatchSemaphore(value: 0)
    var granted = false
    if #available(macOS 14.0, *) {
        store.requestFullAccessToEvents { ok, _ in granted = ok; done.signal() }
    } else {
        store.requestAccess(to: .event) { ok, _ in granted = ok; done.signal() }
    }
    if done.wait(timeout: .now() + 90) == .timedOut || !granted {
        fail("Calendar access is off. Turn it on in System Settings > Privacy & Security > Calendars.", 3)
    }
}

let local: DateFormatter = {
    let f = DateFormatter()
    f.locale = Locale(identifier: "en_US_POSIX")
    f.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"
    return f
}()

func parse(_ s: String) -> Date {
    for fmt in ["yyyy-MM-dd'T'HH:mm:ss", "yyyy-MM-dd'T'HH:mm", "yyyy-MM-dd"] {
        local.dateFormat = fmt
        if let d = local.date(from: s) { local.dateFormat = "yyyy-MM-dd'T'HH:mm:ss"; return d }
    }
    fail("bad date: \(s)", 4)
}

func json(_ obj: [String: Any]) -> String {
    let data = try! JSONSerialization.data(withJSONObject: obj, options: [.sortedKeys])
    return String(data: data, encoding: .utf8)!
}

let args = CommandLine.arguments
guard args.count >= 2 else { fail("usage: va-calendar list|add ...", 2) }

switch args[1] {
case "status":  // never prompts: full, write, denied, restricted or undecided
    switch EKEventStore.authorizationStatus(for: .event) {
    case .notDetermined: print("undecided")
    case .restricted: print("restricted")
    case .denied: print("denied")
    case .writeOnly: print("write")
    default: print("full")
    }
case "perm":  // never prompts
    guard args.count == 3 else { fail("usage: va-calendar perm <calendar|reminders|contacts|finder>", 2) }
    func ek(_ s: EKAuthorizationStatus) -> String {
        switch s {
        case .notDetermined: return "undecided"
        case .restricted: return "restricted"
        case .denied: return "denied"
        case .writeOnly: return "undecided"  // write-only is not enough to read the calendar
        default: return "allowed"
        }
    }
    switch args[2] {
    case "calendar": print(ek(EKEventStore.authorizationStatus(for: .event)))
    case "reminders": print(ek(EKEventStore.authorizationStatus(for: .reminder)))
    case "contacts":
        switch CNContactStore.authorizationStatus(for: .contacts) {
        case .notDetermined: print("undecided")
        case .restricted: print("restricted")
        case .denied: print("denied")
        default: print("allowed")
        }
    case "accessibility":  // using other apps through their accessibility tree (mac-cua)
        print(AXIsProcessTrusted() ? "allowed" : "undecided")
    case "finder":
        var addr = AEAddressDesc()
        let bid = "com.apple.finder"
        _ = bid.withCString { AECreateDesc(typeApplicationBundleID, $0, bid.utf8.count, &addr) }
        let st = AEDeterminePermissionToAutomateTarget(&addr, typeWildCard, typeWildCard, false)
        AEDisposeDesc(&addr)
        print(st == noErr ? "allowed" : st == OSStatus(errAEEventWouldRequireUserConsent) ? "undecided"
              : st == OSStatus(errAEEventNotPermitted) ? "denied" : "undecided")
    default: fail("unknown permission \(args[2])", 2)
    }
case "list":
    guard args.count == 4 else { fail("usage: va-calendar list <start> <end>", 2) }
    let start = parse(args[2]), end = parse(args[3])
    requestAccess()
    let pred = store.predicateForEvents(withStart: start, end: end, calendars: nil)
    let events = store.events(matching: pred).sorted { $0.startDate < $1.startDate }
    for e in events.prefix(50) {
        print(json([
            "title": e.title ?? "",
            "start": local.string(from: e.startDate),
            "end": local.string(from: e.endDate),
            "all_day": e.isAllDay,
            "calendar": e.calendar?.title ?? "",
            "location": e.location ?? "",
        ]))
    }
case "add":
    guard args.count == 7 else { fail("usage: va-calendar add <title> <start> <end> <calendar> <allday>", 2) }
    let start = parse(args[3]), end = parse(args[4])
    requestAccess()
    let event = EKEvent(eventStore: store)
    event.title = args[2]
    event.startDate = start
    event.endDate = end > start ? end : start.addingTimeInterval(3600)
    event.isAllDay = args[6] == "1"
    let wanted = args[5].lowercased()
    let writable = store.calendars(for: .event).filter { $0.allowsContentModifications }
    event.calendar = writable.first { $0.title.lowercased() == wanted } ?? store.defaultCalendarForNewEvents ?? writable.first
    if event.calendar == nil { fail("No calendar you can add events to.", 5) }
    do {
        try store.save(event, span: .thisEvent, commit: true)
    } catch {
        fail("Couldn't save the event: \(error.localizedDescription)", 5)
    }
    print(event.calendar.title)
case "ask-accessibility":  // shows macOS's own prompt, which opens the Accessibility list
    let opts = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true] as CFDictionary
    print(AXIsProcessTrustedWithOptions(opts) ? "allowed" : "undecided")
case "windows":
    let all = (CGWindowListCopyWindowInfo([.optionAll, .excludeDesktopElements], kCGNullWindowID) as? [[String: Any]]) ?? []
    for w in all {
        // Normal document windows only: layer 0, visible size, owned by an app with a Dock icon.
        guard (w[kCGWindowLayer as String] as? Int) == 0,
              let pid = w[kCGWindowOwnerPID as String] as? Int32,
              let b = w[kCGWindowBounds as String] as? [String: Any],
              let wd = b["Width"] as? Double, let ht = b["Height"] as? Double, wd >= 120, ht >= 80,
              (w[kCGWindowAlpha as String] as? Double ?? 1) > 0,
              let app = NSRunningApplication(processIdentifier: pid), app.activationPolicy == .regular
        else { continue }
        let process = w[kCGWindowOwnerName as String] as? String ?? ""
        print(json([
            "app": app.bundleURL?.deletingPathExtension().lastPathComponent ?? process,
            "process": process,
            "on_screen": w[kCGWindowIsOnscreen as String] as? Bool ?? false,
            "title": w[kCGWindowName as String] as? String ?? "",
        ]))
    }
default:
    fail("usage: va-calendar list|add|windows ...", 2)
}
