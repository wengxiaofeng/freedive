import AppKit
import FreefallCore

/// Two observations of a Workspace launch must agree. LaunchServices dates
/// and kernel start times describe different events, so compare each with its own
/// source. A reused pid, even for the same bundle, cannot inherit an open.
struct WorkspaceApplication {
    let process: ProcessIdentity
    let launchDate: Date
    let path: String
    let identifier: String

    static func read(_ app: NSRunningApplication) -> Self? {
        let pid = app.processIdentifier
        guard pid > 0, pid != getpid(), !app.isTerminated,
              let process = ProcessIdentity.of(pid), let date = app.launchDate,
              let url = app.bundleURL, url.isFileURL,
              let identifier = app.bundleIdentifier, !identifier.isEmpty else { return nil }
        return Self(process: process, launchDate: date,
                    path: url.standardizedFileURL.resolvingSymlinksInPath().path, identifier: identifier)
    }

    func verified(path expectedPath: String, identifier expectedID: String?, current: Self?) -> ProcessIdentity? {
        guard path == expectedPath, identifier == expectedID, let current,
              current.path == path, current.identifier == identifier, current.launchDate == launchDate,
              ProcessIdentity.stillBound(process, current: current.process) else { return nil }
        return process
    }
}
