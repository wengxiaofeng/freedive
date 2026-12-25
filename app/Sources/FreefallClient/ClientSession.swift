import AppKit
import Foundation
import FreefallCore

public struct SessionConfig {
    public var brainURL = URL(string: Freefall.defaultBrainURL)!
    /// Background (acting, pointer untouched) by default; Dry-run on request.
    public var mode: InputMode = .background
    public var driveConsent = false
    /// The owner token of the brain the app started (BrainProcess), proved
    /// (never sent) in session.create so that brain honors the user's Drive
    /// consent, confirmations and Live provider, and required back from it
    /// before anything else leaves the app. nil for any other brain: there
    /// the brain's own settings decide and this client can only be stricter.
    public var ownerToken: String?
    public var targetApp: String?
    /// `screen` (default): stream the whole display. `app`: Private mode.
    public var captureMode: CaptureMode = .defaultMode
    /// Ask before sending, deleting, paying or entering credentials. Off: ask
    /// only before quitting an app or closing a window or tab.
    public var confirmations = true
    /// How long the confirmation pill waits before answering no. The brain's
    /// countdown is a backstop (it keeps the request open longer); Settings
    /// picks this shorter one. 10 matches the old hard cap.
    public var confirmCountdown: Double = 10
    public var capture = CaptureOptions()
    /// Private mode with a target app: frames, element tables, AX answers and
    /// the reported frontmost app stay limited to that app.
    public var isPrivate: Bool { captureMode.guardsFrames(targetApp: targetApp) }
    public var captureEnabled = true
    /// Without an overlay (freefall-client), confirmations are answered by this policy.
    public var autoConfirm: Bool? = nil
    public var staleMs: Double = 1500
    /// The companion flies to each pointer or element action. It flies
    /// alongside the action: the action never waits for it to land.
    public var flyToTargets = true
    /// Stop a running command when the user touches the mouse or keyboard.
    /// nil = by mode: on for drive and dry-run, off for background (the user
    /// keeps working while Freefall acts inside another app; Esc twice still
    /// stops everything).
    public var interruptOnUserInput: Bool? = nil
    /// Guide never acts, so the user's own clicks (following the pointer)
    /// never stop it.
    public var interruptsOnInput: Bool { interruptOnUserInput ?? (mode != .background && mode != .guide) }
    /// How much pointer motion counts as a takeover (Settings > Safety).
    /// Applies in Drive and Dry-run; Background keeps Standard.
    public var pointerTolerance: PointerTolerance = .standard
    public var takeoverTolerance: PointerTolerance { pointerTolerance.effective(for: mode) }
    /// Live mode: play the agent's voice (brain -> client PCM). Off for freefall-client.
    public var speakLive = false
    /// This client streams the microphone (the app). The command-line client
    /// streams none, so its overlay never shows Listening: Live sees the
    /// screen there but hears nothing (public #1182).
    public var sendsMicrophone = true
    /// Spoken `say` lines (Settings > Voice). nil = silent (freefall-client default).
    public var speech: SpeechSettings?
    /// The OpenAI key for the optional cloud voice, read only when it is picked.
    public var speechKey: () -> String? = { nil }
    /// Push to talk's last speech path (OnDeviceSpeech.swift): nil = none
    /// (freefall-client). The app passes Apple's on-device recognizer.
    public var onDeviceSpeech: OnDeviceRecognizer?
    /// The language Apple's on-device speech listens for.
    public var speechLocale: Locale = .current
    /// Install the listen-only takeover tap. Drive always installs it; only
    /// the app's `--self-test` (a dry run) turns it off, so the test never
    /// asks for Input Monitoring.
    public var inputTap = true
    /// With capture off: send a plain gray frame twice a second instead of
    /// the screen. Only the app's `--self-test` uses it, with the scripted
    /// Demo model (which never looks at the frame), so the test proves the
    /// brain and the session without recording anything.
    public var blankFrames = false
    /// The model sees its own drawings in the frames (Settings > Drawings,
    /// on by default). Full-screen capture only: Private mode frames never
    /// hold the drawing layer.
    public var drawingsVisible = true
    /// Only clients with an ephemeral preview and explicit approval UI opt in.
    public var reviewFollowups = false
    public init() {}
}

/// Where Guide showed something, in global points (for logs and tests).
public struct GuideMark: Equatable, Sendable {
    public var kind: String  // point | clear | a draw shape (box, circle, arrow, step, answer...)
    public var point: CGPoint?
    public var rect: CGRect?
    public var label: String?
    public init(kind: String, point: CGPoint? = nil, rect: CGRect? = nil, label: String? = nil) {
        self.kind = kind
        self.point = point
        self.rect = rect
        self.label = label
    }
}

/// What the UI (or freefall-client) hears about. All callbacks run on the main queue.
public struct SessionEvents {
    public var log: (String) -> Void = { _ in }
    public var connected: (SessionCreated) -> Void = { _ in }
    public var disconnected: (String) -> Void = { _ in }
    public var label: (LabelUpdated) -> Void = { _ in }
    public var task: (TaskUpdated) -> Void = { _ in }
    public var localTextWatch: (LocalTextWatchStatus) -> Void = { _ in }
    public var clock: (ClockReport) -> Void = { _ in }
    public var say: (String) -> Void = { _ in }
    public var error: (ErrorEvent) -> Void = { _ in }
    public var commandDone: (WireCommand, ExecOutcome) -> Void = { _, _ in }
    public var safety: (SafetyEvent, Bool) -> Void = { _, _ in }  // (event, finished)
    public var frame: (CapturedFrame) -> Void = { _ in }
    public var liveState: (LiveState) -> Void = { _ in }
    public var liveTranscript: (LiveTranscript) -> Void = { _ in }
    public var liveActivity: (LiveActivity) -> Void = { _ in }
    /// A Stop or disconnect cancels a held push to talk without submitting it.
    public var cancelTalk: () -> Void = {}
    public var axQuery: (AXQuery, Int, Double) -> Void = { _, _, _ in }  // (query, elements, ms)
    /// A point or ink line was shown on the overlay.
    public var guide: (GuideMark) -> Void = { _ in }
    public init() {}
}

/// The client half of PROTOCOL.md: streams frames up, runs commands down,
/// acknowledges every line, NACKs on user input, releases held input on stop.
public final class ClientSession {
    public let config: SessionConfig
    /// Pill timeout, copied from `config` so Settings can change it on the
    /// session that is already open.
    public var confirmCountdown: Double
    /// Live voice playback, copied from `config` so turning spoken replies off
    /// in Settings silences the session that is already open.
    public var speakLive: Bool { didSet { if oldValue, !speakLive { voice?.flush() } } }
    public var events = SessionEvents()
    public let clock = SessionClock()
    public let executor: Executor
    public let connection: BrainConnection
    public let overlay: OverlayController?
    public private(set) var sessionID: String?
    public private(set) var busy = false
    public private(set) var stopped = false
    /// `close()` ran. Unlike `stopped`, which the user's Stop and Escape set
    /// too, it never clears.
    private(set) var closed = false
    private var codexPlanner = false
    private var planning = false {
        didSet { if oldValue != planning { refreshCaptureRate() } }
    }
    private var watching = false {
        didSet { if oldValue != watching { refreshCaptureRate() } }
    }
    private var activeTaskID: String? {
        didSet {
            if oldValue != activeTaskID {
                visualWatch?.fail("watch_cancelled")
                shortcutHints = MenuShortcut.Cache()
                pointerAnchor = nil
                cancelTab()
                invalidateSpeech()
            }
        }
    }
    private var expectedTaskID: String? { codexPlanner && live == nil ? activeTaskID ?? "" : nil }
    private var fastCapture: Bool { live == nil && (watching || (codexPlanner && planning)) && !stopped }

    private func refreshCaptureRate() {
        capturer?.setCodexPlanning(fastCapture || visualWatch != nil)
    }
    private var visualWatch: VisualWatch? {
        didSet { refreshCaptureRate() }
    }
    private var watchTarget: VisualWatch.Target?
    private var frameWindows: [UInt32: UInt32] = [:]
    private var takeoverPending = false
    var acceptsTakeover: Bool {
        config.interruptsOnInput && !takeoverPending && !stopped &&
            (planning || busy || !executor.held.isEmpty)
    }
    var capturer: ScreenCapturer? {
        didSet {
            if oldValue !== capturer {
                shortcutHints = MenuShortcut.Cache()
                oldValue?.inputGate.stop()
                visualWatch?.fail("watch_cancelled")
            }
        }
    }
    var tap: UserInputTap?
    /// Replaced in tests, so no real input tap is needed.
    var makeTap: (SessionClock) -> UserInputTap = { UserInputTap(clock: $0) }
    private let historyLock = NSLock()
    private var history: FrameHistory
    var frames: [UInt32: Mapping] = [:]
    var latest: Mapping?
    /// A hold has no coordinates on the wire. Bind it to the last
    /// successful pointer destination on this backend, never a guessed
    /// location from the current display or another mode.
    struct PointerAnchor {
        let backend: ObjectIdentifier
        let seq: UInt32
        let x: Int
        let y: Int
        let global: CGPoint
    }
    private var pointerAnchor: PointerAnchor?
    /// Runs dry-run commands. Internal so tests can read what it recorded.
    let simulation = Executor(mode: .dryRun)
    /// Changes on every stop. A command checks it on the executor queue right
    /// before it runs, and `halt` changes it before it waits on that queue,
    /// so a command still queued when the user stops never posts input.
    private var generation: UUID {
        get { generationLock.withLock { _generation } }
        set { generationLock.withLock { _generation = newValue } }
    }
    private var _generation = UUID()
    private let generationLock = NSLock()

    func backend(for command: WireCommand) -> Executor? {
        guard !stopped else { return nil }
        if command.mode == InputMode.dryRun.rawValue { return simulation }
        guard command.mode == config.mode.rawValue,
              config.mode != .drive || config.driveConsent else { return nil }
        return executor
    }

    var queue: [WireCommand] = []
    private var staleSpeechCommands = Set<String>()
    var inFlight: WireCommand?
    /// Input this session started and has not finished: a command queued or
    /// running, or a key or mouse button still held. Stop clears all of it.
    public var inputUnfinished: Bool { inFlight != nil || !queue.isEmpty || !executor.held.isEmpty }
    let work = DispatchQueue(label: "freefall.exec")
    // Swap on the main queue. Only the serial work queue accesses the
    // contents, so late replies cannot populate the next task's cache.
    private var shortcutHints = MenuShortcut.Cache()
    let axWork = DispatchQueue(label: "freefall.ax")
    private let tabLock = NSLock()
    private var tabEpoch = UUID()
    private var tabLaunch: NativeTabs.Launch?
    private var switched: (tab: BrowserNavigation.Switched, speech: UInt64)?
    private var pendingTab: (id: String, seq: UInt32, speech: UInt64, expires: Double, match: NativeTabs.Match, target: String?)?
    public private(set) var live: LiveState?
    /// Whether the app's microphone is capturing right now (push to talk
    /// held, or Live on). The app owns the microphone, so it answers; nil
    /// counts Live alone. Read on the main thread, where brain events land.
    public var microphoneOpen: (() -> Bool)?
    /// Stopping an idle or text-only session must not initialize Core Audio.
    private var voice: VoicePlayer?
    var localTextWatch = LocalTextWatch()
    var lastState: ClientState?
    var lastFocus: (role: String, title: String, context: String)?
    var lastFocusAfter: String?  // the last command run when `lastFocus` was read
    var lastRanCmd: String?  // cmd_id of the last command this client finished
    var seenCmds = SeenCommands()  // each cmd_id runs once per session
    var readingFocus = false
    var stateTimer: Timer?
    /// The brain answered session.created and, for the brain the app
    /// started, proved it holds the owner token. Until then nothing leaves
    /// this client but session.create, and nothing the brain sends runs.
    var brainVerified = false
    /// The owner proof the brain must send back (nil: no owner token, any brain).
    var expectedBrainProof: String?
    /// Events, frames, audio and state may go to the brain, and its events
    /// run. With an owner token only once the brain proved it; a brain the
    /// user chose (no token) as before, though capture still waits for
    /// session.created.
    var mayTalk: Bool { brainVerified || config.ownerToken == nil }

    /// Speaks `say` lines; nil = silent. Replaceable (tests use a fake).
    public var speaker: SpeechEngine?

    /// For a drawing at a point: the window under it (the drawing follows it)
    /// and the password fields of the app to check (frames only). Tests
    /// replace it so they never read the real screen.
    public var drawLookup: (_ at: CGPoint, _ pid: pid_t?, _ window: Bool) -> (window: (id: UInt32, origin: CGPoint, pid: pid_t)?, fields: [CGRect]) = { p, pid, window in
        let win = window ? DrawOverlayController.window(at: p) : nil
        let owner = pid ?? win?.pid
        return (win, owner.map { SecureFields.rects(pid: $0) } ?? [])
    }

    public init(config: SessionConfig, overlay: OverlayController? = nil) {
        self.config = config
        confirmCountdown = config.confirmCountdown
        speakLive = config.speakLive
        self.overlay = overlay
        executor = Executor(mode: config.mode, targetApp: config.targetApp, clock: clock)
        executor.restrictClicksToTarget = config.captureMode.restrictsClicks(targetApp: config.targetApp)
        simulation.targetApp = config.targetApp  // element commands check the target even in dry-run
        connection = BrainConnection(url: config.brainURL)
        history = FrameHistory(staleMs: config.staleMs)
        let browser: () -> URL? = { [weak self] in
            guard let self, let target = self.config.targetApp else { return nil }
            let bound = self.capturer?.bound
            guard !self.config.isPrivate || bound != nil,
                  let bundle = AXSearch.app(target: target, bound: bound)?.bundleURL?.standardizedFileURL else { return nil }
            // Only an app registered for both web schemes, never an arbitrary URL handler.
            for scheme in ["https", "http"] {
                guard let sample = URL(string: "\(scheme)://example.com"),
                      NSWorkspace.shared.urlsForApplications(toOpen: sample).contains(where: { $0.standardizedFileURL == bundle })
                else { return nil }
            }
            return bundle
        }
        executor.targetBrowser = browser
        // Private Drive types only while the app capture is bound to is in front.
        executor.boundTarget = { [weak self] in
            guard let self, self.config.isPrivate else { return nil }
            return self.capturer?.bound
        }
        simulation.targetBrowser = browser
        if let s = config.speech { setSpeech(s, key: config.speechKey) }
    }

    /// Swap the voice (Settings > Voice changed): stops the old one first.
    public func setSpeech(_ settings: SpeechSettings?, key: () -> String?) {
        speaker?.stop()
        speaker = settings.flatMap { Speech.make($0, openAIKey: key) }
        if let cloud = speaker as? OpenAISpeech {
            cloud.onError = { [weak self] m in DispatchQueue.main.async { self?.events.log(m) } }
        }
    }

    /// Silence now (talk shortcut, Esc). Queued lines are dropped too.
    public func stopSpeaking() { speaker?.stop() }

    /// One Esc: stop talking and wipe the drawings (the brain hears it).
    /// Esc twice still stops everything.
    func escapePressed() {
        stopSpeaking()
        overlay?.model.clearInk()
        overlay?.drawing.store.clear(byUser: true)
    }

    /// What this client tells the brain it can do.
    var capabilities: [String] {
        var c = Freefall.capabilities
        if config.mode == .background || config.mode == .drive {
            c.append("ax.shortcut")
            if config.captureEnabled && !config.blankFrames { c.append("ax.shortcuts") }
        }
        if supportsTabs { c += ["ax.tab", "ax.tab.open", "browser.navigate"] }
        if supportsVisualWatch { c.append("watch.color") }
        if config.reviewFollowups { c.append("watch.review") }
        if overlay != nil {
            c.append("draw")
            if config.drawingsVisible && config.captureMode == .screen && !config.isPrivate { c.append("draw.visible") }
        }
        return c
    }

    // MARK: - Lifecycle

    public func start() {
        KeyboardLayout.shared.warmUp()
        connection.onOpen = { [weak self] in self?.opened() }
        connection.onEvent = { [weak self] in self?.handle($0) }
        connection.onMedia = { [weak self] m in
            guard let self, self.mayTalk, m.kind == .voice, self.speakLive, !self.stopped else { return }
            if self.voice == nil { self.voice = VoicePlayer() }
            self.voice?.play(m.payload)
        }
        connection.onClose = { [weak self] why in
            self?.events.disconnected(why)
            self?.close()
        }
        // Connect only after the takeover tap is installed in drive mode.
        if config.inputTap || config.mode == .drive {
            let t = makeTap(clock)
            t.tolerance = config.takeoverTolerance
            t.agentBusy = { [weak self] in self?.acceptsTakeover ?? false }
            t.onDecision = { [weak self] d, _ in
                DispatchQueue.main.async { self?.userInput(d) }
            }
            t.onEscape = { [weak self] in
                DispatchQueue.main.async { self?.escapePressed() }
            }
            if !t.start() {
                if config.mode == .drive {
                    events.disconnected("Drive requires Input Monitoring")
                    return
                }
                events.log("input tap unavailable; user takeover detection is off")
            }
            tap = t
        } else {
            events.log("input tap off for this session")
        }
        connection.connect()
        overlay?.model.onStop = { [weak self] in self?.userStop() }
        overlay?.model.onLog = { [weak self] line in self?.events.log(line) }
        overlay?.model.onConfirm = { [weak self] id, ok in
            self?.send(EventType.confirmReply, ConfirmReply(confirmID: id, approved: ok))
        }
        overlay?.drawing.store.onEvent = { [weak self] e in
            guard let self, !self.stopped else { return }
            self.send(EventType.drawEvent, e)
        }
        installCrashRelease()
    }

    public func close() {
        stopped = true
        closed = true
        connection.onEvent = nil
        connection.onOpen = nil
        connection.onClose = nil
        halt(nack: nil)
        (appObservers + screenObservers).forEach { NSWorkspace.shared.notificationCenter.removeObserver($0) }
        appObservers.removeAll()
        screenObservers.removeAll()
        lockObservers.forEach { DistributedNotificationCenter.default().removeObserver($0) }
        lockObservers.removeAll()
        capturing = true  // no more retries
        cancelCaptureRestart()
        capturer?.stop()
        // Electron apps and browsers asked for their accessibility tree go
        // back as they were: here, not on a capture restart inside the session.
        if capturer != nil { SecureFieldMask.restoreManualAccessibility() }
        tap?.stop()
        stateTimer?.invalidate()
        blankTimer?.invalidate()
        connection.close()
    }

    func opened() {
        let displays = Displays.all().map(Displays.info)
        let create = SessionCreate(displays: displays, mode: config.mode, inputBackend: executor.inputBackend, targetApp: config.targetApp,
                                   capture: config.captureMode, confirmations: config.confirmations, capabilities: capabilities)
        var data = (try? JSONValue.from(create)) ?? [:]
        if case .object(var o) = data {
            o["drive_consent"] = .bool(config.driveConsent)
            if let token = config.ownerToken {
                // Prove the token without sending it, and ask the brain to prove it too.
                let nonce = BrainLaunch.newOwnerToken()
                o["owner_nonce"] = .string(nonce)
                o["owner_proof"] = .string(BrainLaunch.ownerProof(token: token, role: .app, nonce: nonce))
                expectedBrainProof = BrainLaunch.ownerProof(token: token, role: .brain, nonce: nonce)
            }
            data = .object(o)
        }
        connection.send(Envelope(type: EventType.sessionCreate, ts: clock.now(), data: data))
        events.log("connected to brain, mode \(config.mode.rawValue)")
        // A listener that never answers session.created gets nothing either;
        // the session ends instead of waiting forever.
        DispatchQueue.main.asyncAfter(deadline: .now() + createdTimeout) { [weak self] in
            guard let self, !self.brainVerified, !self.stopped else { return }
            self.events.log("no session.created in time; closing")
            self.events.disconnected(Self.noAnswer)
            self.close()
        }
    }

    /// How long the brain has to answer session.create.
    var createdTimeout: Double = 10
    public static let noAnswer = "The brain did not answer in time, so nothing was sent to it."

    /// session.created arrived. The brain the app started must prove it holds
    /// the owner token first; anything else listening on its port gets no
    /// frame, no state and no input.
    func created(_ c: SessionCreated) -> Bool {
        if let expected = expectedBrainProof {
            guard let proof = c.owner_proof, BrainLaunch.proofsMatch(proof, expected) else {
                events.log("brain did not prove it is the one this app started; closing")
                overlay?.model.showError("Another program answered as the brain")
                events.disconnected(Self.unverifiedBrain)
                close()
                return false
            }
        }
        brainVerified = true
        let vendor = c.provider?.prefix { $0 != ":" }.trimmingCharacters(in: .whitespacesAndNewlines).lowercased()
        codexPlanner = vendor == "chatgpt" || vendor == "codex"
        talkTaskID = expectedTaskID  // the talk keys may already be down during connection
        if config.captureEnabled {
            startCapture()
        } else if config.blankFrames {
            startBlankFrames()
        }
        stateTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { [weak self] _ in self?.publishState() }
        return true
    }

    public static let unverifiedBrain = "Another program is answering on the brain's port and could not prove it is the brain Freefall started. Nothing was sent to it."

    /// A capturer for this session. A restart (Private mode retry) continues
    /// the numbering: the brain refuses a frame whose seq is not above the
    /// last one it has.
    func newCapturer() -> ScreenCapturer {
        let gate = CaptureInputGate()
        let c = ScreenCapturer(options: configCapture(), clock: clock, inputGate: gate) { [weak self] f in
            DispatchQueue.main.async {
                guard let self, self.capturer?.inputGate === gate, !self.screensAsleep else { return }
                self.noteScreenFrame()
                self.sendFrame(f)
            }
        }
        c.seq = max(c.seq, lastFrameSeq)
        if fastCapture { c.setCodexPlanning(true) }
        return c
    }

    func startCapture() {
        guard !sharingStoppedByUser else { return }  // the user stopped sharing: only a new session shares again
        localTextWatch.cancel()
        cancelTab()
        let c = newCapturer()
        c.onLog = { [weak self] m in DispatchQueue.main.async { self?.events.log(m) } }
        c.onHold = { [weak self, weak c] why, since in
            DispatchQueue.main.async {
                guard let self, let c, self.capturer === c else { return }
                self.heldFrames(why, since: since)
            }
        }
        c.onSuppressed = { [weak self, weak c] in
            DispatchQueue.main.async {
                guard let self, let c, self.capturer === c else { return }
                self.captureInterrupted()
            }
        }
        c.onError = { [weak self] e in
            DispatchQueue.main.async {
                self?.events.log(e)
                if e.contains("target app exited") { self?.capturing = false }
                if e == ScreenCapturer.needsAccessibility {
                    self?.overlay?.model.showError("Allow Accessibility to share the screen")
                    self?.events.error(ErrorEvent(code: "accessibility", message: e))
                }
            }
        }
        c.onStop = { [weak self, weak c] error in
            DispatchQueue.main.async {
                guard let self, let c else { return }
                self.captureStopped(c, error: error)
            }
        }
        cancelCaptureRestart()  // this start replaces it (Private mode's own retry)
        capturer = c
        capturing = true
        Task {
            do { try await c.start() } catch {
                await MainActor.run {
                    self.captureStartFailed(c, error: error, permitted: ScreenCapturer.hasPermission)
                }
            }
        }
        watchTargetApp()
        watchScreens()
    }

    /// Restarts since the system stopped capture, until a frame gets through;
    /// sets the next one's delay.
    var captureRestarts = 0
    var captureRestart: DispatchWorkItem?
    private var displaySleeping = false
    private var sessionLocked = false
    /// The displays sleep: a capture cannot start until they wake.
    var screensAsleep = false {
        didSet {
            guard oldValue != screensAsleep else { return }
            // A frame from the lock screen may finish encoding after wake.
            capturer?.inputGate.interrupt(at: clock.now())
            if screensAsleep { captureInterrupted() }
        }
    }

    private func captureInterrupted() {
        shortcutHints = MenuShortcut.Cache()
        cancelTab()
        pointerAnchor = nil
        localTextWatch.cancel()
        // An in-flight command may still be recording a key-down. Check
        // held input on the serial queue, after that command has finished.
        work.async { [executor] in executor.releaseAll() }
    }
    var screenObservers: [NSObjectProtocol] = []
    var lockObservers: [NSObjectProtocol] = []

    /// One second after the first stop in a row, doubling up to 30 seconds.
    static func captureRestartDelay(after restarts: Int) -> TimeInterval {
        min(30, pow(2, Double(min(restarts, 5))))
    }

    /// The system stopped a running capture: its display went to sleep, was
    /// unplugged, or was replaced (a closed MacBook puts a stand-in display in
    /// place of a sleeping monitor). Without a restart the brain keeps the
    /// last frame for good and the model acts on a picture of the lock
    /// screen.
    ///
    /// The user stopping the share (the menu bar's screen sharing menu) is not
    /// a system stop: sharing ends for this session, with no restart, and
    /// sleep, lock or unlock do not start it again. Sharing again takes a
    /// reconnect.
    func captureStopped(_ source: ScreenCapturer, error: Error? = nil) {
        guard capturer === source else { return }
        if let error, ScreenCapturer.stoppedByUser(error) {
            userStoppedSharing(source)
            return
        }
        source.inputGate.stop()
        captureInterrupted()
        guard restartsCapture(source), captureRestart == nil else { return }
        scheduleCaptureRestart(of: source, why: "capture: stopped by the system")
    }

    /// The user stopped this session's sharing. Never cleared: a new session
    /// shares again.
    private(set) var sharingStoppedByUser = false

    func userStoppedSharing(_ source: ScreenCapturer) {
        guard capturer === source, !closed, !sharingStoppedByUser else { return }
        sharingStoppedByUser = true
        cancelCaptureRestart()
        source.stop()
        events.log("capture: stopped by the user; not restarting")
        userStop()  // nothing runs on the last picture
        let message = "Screen capture stopped. Reconnect to share again."
        overlay?.model.showError(message)
        events.error(ErrorEvent(code: "capture_stopped", message: message))
    }

    /// A restart runs while the session is open and `source` is still its
    /// capture. The user's Stop pauses input, not capture: a restart goes
    /// ahead during it, so the user resumes onto the current screen. A
    /// capture that stopped itself (Private mode's shared app exited) stays
    /// stopped, even when a restart was already waiting.
    func restartsCapture(_ source: ScreenCapturer) -> Bool {
        !closed && !sharingStoppedByUser && capturer === source && !source.stopped
    }

    func cancelCaptureRestart() {
        captureRestart?.cancel()
        captureRestart = nil
    }

    /// A frame got through: the last interruption is over, and the next one
    /// starts from the shortest wait and may report its failure again. Not
    /// while a restart waits: that frame is the stopped stream's last one,
    /// and forgetting the stop would make a failed restart give up.
    func captureRecovered() {
        guard captureRestart == nil else { return }
        captureRestarts = 0
        lastCaptureFailure = nil
    }

    /// Start capture again once the display system has settled, on the display
    /// the user is on then. Each try in a row waits longer, unless `delay`
    /// says otherwise; a newer schedule replaces a waiting one.
    func scheduleCaptureRestart(of source: ScreenCapturer, after delay: TimeInterval? = nil, why: String) {
        guard !closed, !sharingStoppedByUser else { return }
        cancelCaptureRestart()
        let wait = delay ?? Self.captureRestartDelay(after: captureRestarts)
        captureRestarts += 1
        events.log("\(why); restarting in \(Int(wait)) s")
        let work = DispatchWorkItem { [weak self, weak source] in
            guard let self else { return }
            self.captureRestart = nil
            guard let source, self.connection.isOpen, self.restartsCapture(source) else { return }
            source.stop()
            self.startCapture()
        }
        captureRestart = work
        DispatchQueue.main.asyncAfter(deadline: .now() + wait, execute: work)
    }

    /// A restart while the displays sleep fails (there is nothing to capture),
    /// and the system stops no stream when they wake. So: know when they
    /// sleep, and restart as soon as they wake.
    func watchScreens() {
        guard screenObservers.isEmpty else { return }
        let ws = NSWorkspace.shared.notificationCenter
        screenObservers = [
            ws.addObserver(forName: NSWorkspace.screensDidSleepNotification, object: nil, queue: .main) { [weak self] _ in
                self?.screenState(displaySleeping: true)
            },
            ws.addObserver(forName: NSWorkspace.screensDidWakeNotification, object: nil, queue: .main) { [weak self] _ in
                self?.screenState(displaySleeping: false)
            },
        ]
        // Locking the Mac can stop capture without the displays sleeping
        // (#2351). Unlocking counts as a wake, so the picture is fresh within
        // a second instead of after the next wait (up to 30 s).
        let dc = DistributedNotificationCenter.default()
        lockObservers = [
            dc.addObserver(forName: Self.screenLocked, object: nil, queue: .main) { [weak self] _ in
                self?.screenState(locked: true)
            },
            dc.addObserver(forName: Self.screenUnlocked, object: nil, queue: .main) { [weak self] _ in
                self?.screenState(locked: false)
            },
        ]
    }

    static let screenLocked = Notification.Name("com.apple.screenIsLocked")
    static let screenUnlocked = Notification.Name("com.apple.screenIsUnlocked")

    /// Waking a monitor can just reveal the lock screen. Wait for both
    /// independent conditions to clear before accepting new capture frames.
    func screenState(displaySleeping: Bool? = nil, locked: Bool? = nil) {
        if let displaySleeping { self.displaySleeping = displaySleeping }
        if let locked { sessionLocked = locked }
        if self.displaySleeping || sessionLocked {
            screensAsleep = true
        } else if locked == false {
            screensWoke(why: "capture: the screen was unlocked")
        } else {
            screensWoke()
        }
    }

    /// The displays woke: a capture the system stopped, waiting or failed,
    /// starts again after a second, not after its next wait.
    func screensWoke(why: String = "capture: the displays woke") {
        screensAsleep = false
        guard !sharingStoppedByUser, captureRestarts > 0, captureRestart != nil || !capturing, let c = capturer else { return }
        scheduleCaptureRestart(of: c, after: 1, why: why)
    }

    private var lastCaptureFailure: String?

    /// The socket can be healthy even when capture never produced a frame.
    /// Keep system error text and private app names out of the overlay.
    func captureStartFailed(_ source: ScreenCapturer, error: Error, permitted: Bool) {
        guard capturer === source, !source.stopped else { return }
        capturing = false
        let cause = error as NSError
        let message: String
        if !permitted {
            message = "Check Screen Recording permission"
        } else if cause.domain == "Freefall", cause.code == 2 {
            message = source.options.targetApp == nil ? "Choose an app to share" : "Show the shared app's window"
        } else {
            message = "Screen capture failed. Try reconnecting."
        }
        events.log("capture failed: \(cause.domain) (\(cause.code))")
        if captureRestarts > 0, permitted, !closed, !sharingStoppedByUser {
            // Restarting after a system stop: the display may sleep or not be
            // back yet. Try again instead of reporting what the user cannot
            // fix, and report only after about a minute of tries.
            if screensAsleep {
                events.log("capture: waiting for the displays to wake")
                return
            }
            scheduleCaptureRestart(of: source, why: "capture: restart failed")
            guard captureRestarts > 6 else { return }
        }
        // Launching any app can trigger a retry in Private mode.
        guard lastCaptureFailure != message else { return }
        lastCaptureFailure = message
        overlay?.model.showError(message)
        events.error(ErrorEvent(code: "capture_start", message: message))
    }

    /// False when target-app capture refused (app not on screen yet) or the
    /// bound process exited.
    var capturing = false
    var appObservers: [NSObjectProtocol] = []

    /// Private mode: when the target app launches (or relaunches) after the
    /// session started, or the user switches Space, try capture again. Each
    /// start() binds to the new process instance (pid + start time) from scratch.
    func watchTargetApp() {
        guard config.isPrivate, appObservers.isEmpty else { return }
        let ws = NSWorkspace.shared.notificationCenter
        let retry: (Notification) -> Void = { [weak self] _ in
            DispatchQueue.main.asyncAfter(deadline: .now() + 0.5) {
                guard let self, self.connection.isOpen, !self.capturing, !self.sharingStoppedByUser else { return }
                self.capturer?.stop()
                self.events.log("capture: retrying target app")
                self.startCapture()
            }
        }
        appObservers = [
            ws.addObserver(forName: NSWorkspace.didLaunchApplicationNotification, object: nil, queue: .main, using: retry),
            ws.addObserver(forName: NSWorkspace.activeSpaceDidChangeNotification, object: nil, queue: .main, using: retry),
        ]
    }

    func configCapture() -> CaptureOptions {
        var o = config.capture
        if o.targetApp == nil { o.targetApp = config.targetApp }
        o.mode = config.captureMode
        // Screen mode: the display the user is working on (the pointer's).
        if o.mode == .screen, let d = Displays.containing(Displays.pointer) { o.displayID = d.id }
        return o
    }

    // MARK: - Outgoing

    func send<T: Encodable>(_ type: String, _ payload: T) {
        guard mayTalk, let data = try? JSONValue.from(payload) else { return }
        connection.send(Envelope(type: type, session: sessionID, ts: clock.now(), data: data))
    }

    public func resumeInput() {
        stopped = false
        tap?.resetKillSwitch()
    }

    /// `replay: true` (History's replay) asks the brain to start it as a
    /// model task: the title may be model text, so it is never remembered.
    public func sendText(_ text: String, replay: Bool = false) {
        cancelTab()
        localTextWatch.cancel()
        if !replay && !text.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty {
            // A typed correction supersedes an earlier on-device reply,
            // including one whose fallback request is still in transit.
            onDeviceTranscription?.cancel()
            onDeviceTranscription = nil
            talk.discardFallback()
        }
        resumeInput()
        send(EventType.inputTextAppend, InputTextAppend(text: text, replay: replay ? true : nil,
                                                       expectedTaskID: replay ? nil : expectedTaskID))
    }

    public func sendAudio(_ chunk: Data, seq: UInt32, pushToTalk: Bool = false) {
        guard mayTalk else { return }
        talk.forward(chunk, pushToTalk: pushToTalk) {
            connection.send(media: MediaFrame(kind: .pcm16, ts: clock.now(), seq: seq, payload: chunk))
        }
    }

    /// This push to talk's audio, kept on this Mac only for the on-device
    /// fallback; replaced by the next push to talk. The microphone's thread
    /// appends while the main thread starts, ends and takes it: one lock.
    final class TalkAudio: @unchecked Sendable {
        private let lock = NSLock()
        private var pcm = Data()
        private var keeping = false
        private enum Phase { case idle, recording, interrupted }
        private var phase = Phase.idle
        private var recordingID: String?
        private var paused = false
        private var epoch: UInt64 = 0

        /// nil blocks new work; a changed epoch also rejects work that was
        /// already on the executor queue when the talk key went down.
        var inputEpoch: UInt64? { lock.withLock { paused ? nil : epoch } }

        func begin(keeping on: Bool, pause: Bool = false) {
            lock.withLock {
                pcm = Data()
                recordingID = UUID().uuidString
                keeping = on
                paused = pause
                if pause { epoch &+= 1 }
                phase = .recording
            }
        }
        func end() -> (id: String, interrupted: Bool)? {
            lock.withLock {
                guard phase != .idle, let id = recordingID else { return nil }
                let interrupted = phase == .interrupted
                keeping = false
                paused = false
                phase = .idle
                if interrupted { recordingID = nil }
                return (id, interrupted)
            }
        }
        /// When the task changes under a held key, stop the microphone
        /// chunks here. Release still sends the original recording's end
        /// so the brain can drop its partial audio before the next press.
        func invalidate() {
            lock.withLock {
                pcm = Data()
                keeping = false
                if phase == .idle { recordingID = nil }
                else { phase = .interrupted }
            }
        }
        func forward(_ chunk: Data, pushToTalk: Bool, send: () -> Void) {
            lock.withLock {
                guard phase != .interrupted, !pushToTalk || phase == .recording else { return }
                if keeping, pcm.count + chunk.count <= SpeechFallback.maxBytes { pcm.append(chunk) }
                send()  // ordered before end or Stop, even on the microphone's thread
            }
        }
        /// A late error must never take a newer recording, even on the same task.
        func take(for id: String?) -> Data? {
            lock.withLock {
                guard phase == .idle, id == nil || id == recordingID else { return nil }
                defer { pcm = Data(); recordingID = nil }
                return pcm
            }
        }
        func discardFallback() {
            lock.withLock {
                guard phase == .idle else { return }  // do not interrupt a held talk key
                pcm = Data()
                recordingID = nil
            }
        }
        var copy: Data { lock.withLock { pcm } }
    }

    let talk = TalkAudio()
    /// The kept recording (tests).
    var talkPCM: Data { talk.copy }
    var saidOnDeviceNotice = false
    private(set) var onDeviceTranscription: Task<Void, Never>?
    private var talkTaskID: String?

    private func invalidateSpeech() {
        onDeviceTranscription?.cancel()
        onDeviceTranscription = nil
        talk.invalidate()
    }

    /// The brain could not transcribe this recording (`speech_fallback`):
    /// Apple's on-device speech tries the copy kept on this Mac. The text goes
    /// to the brain like a typed request; when nothing on this Mac can
    /// transcribe it, the brain's message (which says what to set up) shows.
    @MainActor func transcribeOnDevice(_ pcm: Data, after e: ErrorEvent) async {
        guard !Task.isCancelled else { return }
        let recognizer = config.onDeviceSpeech
        let locale = config.speechLocale
        let choice = await SpeechFallback.choose(brainAsked: e.speech_fallback == true, recognizer: recognizer,
                                                 locale: locale, hasAudio: !pcm.isEmpty)
        var text: String?
        if !Task.isCancelled, choice == .appleOnDevice, let recognizer {
            text = try? await recognizer.transcribe(pcm, locale: locale)
        }
        // Apple's recognition callback can finish after cancellation or a
        // newer recording. It must never resume a stopped task.
        guard !Task.isCancelled, !closed, !stopped, live == nil else { return }
        onDeviceTranscription = nil
        finishOnDevice(text?.trimmingCharacters(in: .whitespacesAndNewlines) ?? "", after: e)
    }

    func finishOnDevice(_ text: String, after e: ErrorEvent) {
        guard !text.isEmpty else {
            overlay?.model.showError(CompanionNotice.error(code: e.code, message: e.message).short)
            events.error(e)
            return
        }
        events.log("push to talk: transcribed with Apple's on-device speech (\(e.message))")
        if saidOnDeviceNotice {
            overlay?.model.transcript(text)
        } else {
            saidOnDeviceNotice = true
            overlay?.model.say(SpeechFallback.notice)
        }
        send(EventType.inputTextAppend, InputTextAppend(text: text, spoken: true, expectedTaskID: talkTaskID,
                                                       recordingID: e.recording_id))
    }

    /// Push to talk pressed (not Live, which streams continuously).
    public func beginTalk() {
        localTextWatch.cancel()
        pointerAnchor = nil
        invalidateSpeech()
        talkTaskID = expectedTaskID
        let freeze = codexPlanner && live == nil && activeTaskID != nil
        talk.begin(keeping: config.onDeviceSpeech != nil, pause: freeze)
        if freeze {
            overlay?.model.cancelPreview()
            // A key or button held across command lines must never stay
            // down while the user speaks. Already posted actions stay posted.
            work.async { [weak self] in
                self?.simulation.releaseAll()
                self?.executor.releaseAll()
            }
        }
    }

    /// A failed microphone cannot produce the correction or even an end
    /// packet. Do not let the old operation through on a failed interruption.
    public func talkStartFailed() {
        if talk.inputEpoch == nil {
            userStop()
        } else {
            _ = talk.end()
            invalidateSpeech()
        }
    }

    /// Push to talk released. Carries the pointer at that moment, so a spoken
    /// "click" (an instant command) lands where the user points. Typed text
    /// carries none: the pointer is then on the popover, not on the app.
    @discardableResult
    public func endAudio() -> Bool {
        if talk.inputEpoch == nil {
            // A batched command can still be behind a wait or an in-flight
            // operation at key-up. Reject it when its turn comes, in order.
            staleSpeechCommands.formUnion(queue.map(\.cmd_id))
        }
        guard let recording = talk.end() else { return false }
        let p = Displays.pointer
        let point = ClientState.Point(x: Double(p.x).rounded(), y: Double(p.y).rounded())
        send(EventType.inputAudioEnd, InputAudioEnd(pointer: point, expectedTaskID: talkTaskID, recordingID: recording.id))
        return !recording.interrupted && talkTaskID == expectedTaskID
    }

    public func taskAction(_ type: String, id: String) { send(type, ["task_id": id]) }

    /// Planner context from the local memory ("" clears it on the brain).
    public func setMemory(_ text: String) {
        send(EventType.memorySet, ["text": text.prefixScalars(WireLimits.memoryChars)])  // the brain refuses longer
    }

    /// Ask the brain to type `text` into the focused field. It runs as a
    /// `type` command through the safety gate in the session's mode, and
    /// comes back down as a normal command. False when there is nothing to type.
    @discardableResult
    public func insertAnswer(_ text: String) -> Bool {
        guard let t = AnswerText.forInsert(text) else { return false }
        resumeInput()
        insertPending = true
        send(EventType.answerInsert, ["text": t])
        return true
    }

    /// Set while an Insert waits for its `type` line (the brain refuses an
    /// Insert while anything else runs, so the next `type` is the Insert's).
    var insertPending = false

    /// Tests replace this; the app asks macOS which app is frontmost.
    var targetFrontmostCheck: (() -> Bool)?

    func targetFrontmost() -> Bool {
        if let check = targetFrontmostCheck { return check() }
        guard let t = config.targetApp, let pid = Apps.find(t)?.processIdentifier else { return false }
        return Apps.frontmost?.processIdentifier == pid
    }

    /// Private mode: Insert types only into the shared app. Background mode
    /// already types into that app's process alone; Drive types into the
    /// frontmost app, so there the shared app must be frontmost. Nil = allowed.
    static func insertRefusal(mode: InputMode, targetApp: String?, targetFrontmost: Bool) -> String? {
        guard let app = targetApp, !app.isEmpty, mode == .drive, !targetFrontmost else { return nil }
        return "off_target_app: Private mode inserts only into \(app); switch to it and try again"
    }

    /// Start the always-on live session (voice + screen). Audio then goes to
    /// the live model continuously via `sendAudio`; no `endAudio` needed.
    public func startLive(provider: String? = nil) {
        localTextWatch.cancel()
        invalidateSpeech()
        stopped = false
        tap?.resetKillSwitch()
        send(EventType.liveStart, LiveStart(provider: provider, speak: speakLive))
    }

    public func stopLive() {
        send(EventType.liveStop, [String: String]())
        voice?.flush()
    }

    func answerAX(_ q: AXQuery) {
        if q.shortcuts != nil { return answerShortcuts(q) }
        if q.tab_label != nil || q.frame_seq != nil || q.open_cmd_id != nil { return answerTab(q) }
        // A session with a target app answers about that target only (in
        // Private mode, the process the capture is bound to); the query's own
        // `app` is ignored.
        let target = config.targetApp ?? q.app
        let bound = config.isPrivate ? capturer?.bound : nil
        let mapping = latest
        let t0 = Date()
        axWork.async { [weak self] in
            let app = AXSearch.app(target: target, bound: bound)
            let (name, els) = AXSearch.elements(of: app, mapping: mapping)
            let wins = AXSearch.windowRects(of: app, mapping: mapping)
            DispatchQueue.main.async {
                guard let self else { return }
                self.send(EventType.axResult, AXResult(queryID: q.query_id, app: name, elements: els, windows: wins,
                                                          frame: mapping.map { [$0.shotW, $0.shotH] }))
                self.events.axQuery(q, els.count, Date().timeIntervalSince(t0) * 1000)
            }
        }
    }

    /// Read the keyboard recipient, never a process chosen in a query.
    /// No result is authority to post a key. Executor checks again at use.
    private func answerShortcuts(_ q: AXQuery) {
        func answer(_ items: [String: String] = [:]) {
            send(EventType.axResult, AXResult(queryID: q.query_id, app: nil, elements: [], shortcuts: items))
        }
        guard q.shortcuts == true, q.app == nil, q.tab_label == nil, q.open_cmd_id == nil,
              let seq = q.frame_seq, let mapping = frames[seq], latest == mapping,
              capabilities.contains("ax.shortcuts"), !closed, !stopped, !takeoverPending,
              !sharingStoppedByUser, !screensAsleep, framesHeld == nil, capturer?.stopped == false,
              let task = activeTaskID, live == nil, let speech = talk.inputEpoch
        else { return answer() }
        let bound = config.isPrivate ? capturer?.bound : nil
        guard !config.isPrivate || bound != nil else { return answer() }
        let allowed = inputGuard(ticket: generation, speech: speech, seq: seq)
        let backend = executor
        work.async { [weak self, shortcutHints] in
            func recipient() -> pid_t? {
                if backend.mode == .drive && backend.targetApp == nil { return backend.frontmostPID() }
                return backend.targetPID(at: nil)
            }
            var items = [String: String]()
            if allowed(), let pid = recipient(), bound == nil || bound?.pid == pid {
                let local = shortcutHints.hints(pid: pid)
                if allowed(), recipient() == pid { items = local }
                else { shortcutHints.reset() }
            }
            let result = items
            DispatchQueue.main.async {
                guard let self else { return }
                let current = allowed() && self.activeTaskID == task && self.framesHeld == nil && !self.stopped &&
                    self.latest == mapping && !self.takeoverPending && (bound == nil || self.capturer?.bound == bound)
                answer(current ? result : [:])
            }
        }
    }

    private var supportsTabs: Bool {
        config.ownerToken != nil && BrainLaunch.localEndpoint(config.brainURL.absoluteString) != nil &&
            config.mode == .background && config.captureEnabled && !config.blankFrames && config.capture.hidePasswordManagers
    }

    private var maySelectTab: Bool {
        supportsTabs && brainVerified && !closed && !stopped && !takeoverPending && !sharingStoppedByUser &&
            !screensAsleep && framesHeld == nil && capturer?.stopped == false && activeTaskID != nil &&
            (!config.isPrivate || capturer?.bound != nil) && live == nil && executor.held.isEmpty
    }

    /// Freeze the command's capture, task and speech context on the main
    /// queue. Only thread-safe checks run on the AX and input queues.
    private func inputGuard(ticket: UUID, speech: UInt64?, seq: UInt32?, tab: UUID? = nil) -> () -> Bool {
        let gate = capturer?.inputGate
        return { [weak self] in
            guard let self, self.generation == ticket, let speech, self.talk.inputEpoch == speech,
                  gate?.allows(seq) ?? true else { return false }
            return tab == nil || self.tabLock.withLock { self.tabEpoch == tab }
        }
    }

    var lookupTab = NativeTabs.lookup
    var pressTab = NativeTabs.press
    var browserNavigation = BrowserNavigation()

    /// Invalidate both an outstanding lookup and a click waiting on the
    /// input queue. Only the epoch is read from outside the main thread.
    private func cancelTab(keepingLaunch: Bool = false) {
        tabLock.withLock { tabEpoch = UUID() }
        switched = nil
        pendingTab = nil
        if !keepingLaunch { tabLaunch = nil }
    }

    func tabTargetCurrent(_ element: AXElementInfo, seq: UInt32) -> Bool {
        targetCurrent(.click(x: element.x + element.w / 2, y: element.y + element.h / 2,
                             button: .left, count: 1), seq: seq)
    }

    private func answerTab(_ q: AXQuery) {
        cancelTab(keepingLaunch: q.open_cmd_id != nil)
        let epoch = tabEpoch, start = clock.now()
        func unavailable() {
            send(EventType.axResult, AXResult(queryID: q.query_id, app: nil, elements: [], tabStatus: "unavailable"))
        }
        guard maySelectTab, let label = q.tab_label, !label.isEmpty, label.count <= 64,
              let seq = q.frame_seq, let mapping = frames[seq], latest == mapping, let speech = talk.inputEpoch else {
            return unavailable()
        }
        let allowed = inputGuard(ticket: generation, speech: speech, seq: seq, tab: epoch)
        guard allowed() else { return unavailable() }
        let launch: NativeTabs.Launch?
        if q.open_cmd_id != nil || q.app != nil {
            let captured = historyLock.withLock { history.entries.first { $0.seq == seq }?.ts }
            guard tabLaunch?.bind(q, lastCommand: lastRanCmd, captured: captured, now: start, speech: speech,
                                  privateProcess: config.isPrivate ? capturer?.bound : nil) == true
            else { return unavailable() }
            launch = tabLaunch
        } else { launch = nil }
        let target = launch?.app ?? config.targetApp
        let bound = launch?.process ?? (config.isPrivate ? capturer?.bound : nil)
        let expires = min(start + 3, launch?.expires ?? .infinity)
        axWork.async { [weak self, lookupTab] in
            guard let self else { return }
            let result = allowed() ? lookupTab(label, mapping, target, bound) : .unavailable
            DispatchQueue.main.async {
                guard self.tabEpoch == epoch, !self.closed else { return }
                let valid = self.maySelectTab && self.latest == mapping && self.frames[seq] == mapping &&
                    allowed() && self.clock.now() < expires &&
                    (!self.config.isPrivate || self.capturer?.bound == bound)
                func answer(_ response: AXResult) {
                    self.send(EventType.axResult, response)
                    self.events.axQuery(q, response.elements.count, (self.clock.now() - start) * 1000)
                }
                var reply = AXResult(queryID: q.query_id, app: nil, elements: [],
                                     frame: [mapping.shotW, mapping.shotH], tabStatus: valid ? result.status : "unavailable")
                if valid, launch != nil, case .match(let match) = result,
                   !self.tabTargetCurrent(match.element, seq: seq) {
                    // The sidebar moved while AX was reading the window. Keep
                    // the launch for a read-only retry instead of issuing a
                    // ticket that would already fail the input motion check.
                    reply.tab_status = "unavailable"
                    self.capturer?.requestPostOpenFrame(after: self.clock.now())
                } else if valid, case .match(let match) = result {
                    self.tabLaunch = nil
                    reply.elements = [match.element]
                    if match.selected {
                        // No click will follow this reply. Commit the target
                        // before acknowledging it, in order with other input.
                        self.work.async { [reply] in
                            let routed = self.executor.followTab(match.process) {
                                self.clock.now() < expires && self.tabTargetCurrent(match.element, seq: seq) && allowed()
                            }
                            DispatchQueue.main.async {
                                guard self.tabEpoch == epoch, !self.closed else { return }
                                if routed && allowed() && self.maySelectTab { answer(reply) } else { unavailable() }
                            }
                        }
                        return
                    }
                    self.pendingTab = (q.query_id, seq, speech, expires, match, target)
                } else if valid, launch != nil, result.status == "missing" || result.status == "unavailable" {
                    self.capturer?.requestPostOpenFrame(after: self.clock.now())
                } else {
                    self.tabLaunch = nil
                }
                answer(reply)
            }
        }
    }

    /// This command can only use the exact handle returned by the lookup.
    /// Any mismatch consumes the grant and cannot become a coordinate click.
    private func runTab(_ cmd: WireCommand, _ command: Command, backend: Executor, ticket: UUID) {
        let pending = pendingTab, epoch = tabEpoch
        pendingTab = nil
        guard maySelectTab, backend === executor, backend.mode == .background, let p = pending,
              let seq = cmd.frame_seq, seq >= p.seq, frames[p.seq] == p.match.mapping,
              frames[seq] == p.match.mapping, latest == p.match.mapping,
              !config.isPrivate || capturer?.bound == p.match.process,
              NativeTabs.accepts(cmd, command, id: p.id, element: p.match.element) else {
            cancelTab()
            finish(cmd, ExecOutcome(ok: false, error: "stale_target", via: "none"))
            return
        }
        let allowed = inputGuard(ticket: ticket, speech: p.speech, seq: p.seq, tab: epoch)
        work.async { [weak self, pressTab] in
            guard let self, self.generation == ticket else { return }
            let result = pressTab(p.match, p.target) {
                self.targetCurrent(command, seq: p.seq) && self.clock.now() < p.expires && allowed()
            }
            let out = result.ok && !backend.followTab(p.match.process, allowed: allowed)
                ? ExecOutcome(ok: false, error: "stale_target", via: result.via) : result
            DispatchQueue.main.async {
                guard self.generation == ticket else { return }
                self.finish(cmd, out)
            }
        }
    }

    private func runBrowser(_ cmd: WireCommand, _ command: Command, backend: Executor, ticket: UUID) {
        let previous = switched
        cancelTab()
        let epoch = tabEpoch
        guard maySelectTab, backend === executor, let speech = talk.inputEpoch,
              let seq = cmd.frame_seq, let mapping = frames[seq], latest == mapping,
              BrowserNavigation.accepts(cmd, command),
              cmd.browser?.after == nil || (lastRanCmd == cmd.browser?.after && previous?.speech == speech)
        else {
            finish(cmd, ExecOutcome(ok: false, error: "browser_unavailable", via: "none"))
            return
        }
        let allowed = inputGuard(ticket: ticket, speech: speech, seq: seq, tab: epoch)
        work.async { [weak self, browserNavigation] in
            guard let self, self.generation == ticket else { return }
            let (out, selection) = browserNavigation.run(cmd, command, backend: backend, previous: previous?.tab,
                                                         allowed: allowed)
            DispatchQueue.main.async {
                guard self.generation == ticket else { return }
                if let selection, allowed(), self.maySelectTab {
                    self.switched = (selection, speech)
                }
                self.finish(cmd, out)
            }
        }
    }

    var blankTimer: Timer?

    /// Gray frames shaped like the main display (no pixels from the screen).
    /// With no active display (screen locked and asleep, or a headless
    /// machine) they take a fixed 1440 x 900 point shape instead.
    func startBlankFrames() {
        let display = Displays.all().first
            ?? DisplayGeometry(id: CGMainDisplayID(), x: 0, y: 0, widthPt: 1440, heightPt: 900, scale: 2)
        let map = Displays.mapping(for: display)
        guard let jpeg = Self.grayJPEG(width: map.shotW, height: map.shotH) else { return }
        var seq: UInt32 = 0
        let tick = { [weak self] in
            guard let self, !self.stopped else { return }
            seq &+= 1
            self.sendFrame(CapturedFrame(jpeg: jpeg, seq: seq, ts: self.clock.now(), width: map.shotW, height: map.shotH,
                                         display: display))
        }
        tick()
        blankTimer = Timer.scheduledTimer(withTimeInterval: 0.5, repeats: true) { _ in tick() }
    }

    static func grayJPEG(width: Int, height: Int) -> Data? {
        guard width > 0, height > 0,
              let ctx = CGContext(data: nil, width: width, height: height, bitsPerComponent: 8, bytesPerRow: 0,
                                  space: CGColorSpaceCreateDeviceRGB(),
                                  bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue) else { return nil }
        ctx.setFillColor(CGColor(gray: 0.85, alpha: 1))
        ctx.fill(CGRect(x: 0, y: 0, width: width, height: height))
        guard let img = ctx.makeImage() else { return nil }
        return NSBitmapImageRep(cgImage: img).representation(using: .jpeg, properties: [.compressionFactor: 0.7])
    }

    /// An observation never resumes input, changes the sharing policy or
    /// requests extra frames. Only an idle, already shared local session
    /// with the app's own windows excluded can run this command.
    @discardableResult public func watchLocalText(_ text: String) -> Bool {
        guard brainVerified, !closed, !sharingStoppedByUser, !screensAsleep,
              BrainLaunch.localEndpoint(config.brainURL.absoluteString) != nil,
              config.captureEnabled, !config.blankFrames, !config.capture.includeOwnWindows,
              config.capture.hidePasswordManagers, framesHeld == nil, capturer?.stopped == false,
              !planning, !watching, activeTaskID == nil, live == nil, !microphoneCapturing,
              !busy, !inputUnfinished, overlay?.model.state != .waiting else { return false }
        localTextWatch.onStatus = { [weak self] status in
            guard let self else { return }
            self.events.localTextWatch(status)
            guard let model = self.overlay?.model, model.state != .waiting else { return }
            switch status {
            case .watching: model.set(state: .watching, text: "Looking for text on this Mac")
            case .found: model.set(state: .done, text: "Text found")
            case .timedOut: model.set(state: .idle, text: "No match in two minutes")
            case .failed: model.showError("Local text recognition failed")
            case .cancelled: if model.state == .watching { model.set(state: .idle) }
            case .missingTerm, .unavailable: break
            }
        }
        localTextWatch.start(text)
        return localTextWatch.running
    }

    public func stopLocalTextWatch() { localTextWatch.cancel() }

    func observeLocalText(_ frame: CapturedFrame) {
        guard localTextWatch.running else { return }
        localTextWatch.sample(frame) { [weak self, seq = frame.seq, ts = frame.captured ?? frame.ts] x, y in
            guard let self, !self.closed, !self.screensAsleep, !self.sharingStoppedByUser,
                  self.framesHeld == nil, self.clock.now() - ts <= 2,
                  let m = self.frames[seq],
                  self.targetCurrent(.click(x: x, y: y, button: .left, count: 1), seq: seq) else { return false }
            // Point through the overlay only. No input executor or wire command.
            let p = m.toGlobal(Double(x), Double(y))
            self.overlay?.model.point(to: CGPoint(x: p.x, y: p.y))
            return true
        }
    }

    func sendFrame(_ f: CapturedFrame) {
        guard connection.isOpen, mayTalk, !screensAsleep,
              capturer?.inputGate.accept(f) ?? true else { return }
        captureRecovered()
        lastFrameSeq = max(lastFrameSeq, f.seq)
        // A frame goes out: whatever held frames before (even a capture that
        // was restarted while holding) is over.
        if framesHeld != nil { heldFrames(nil, since: 0) }
        connection.send(media: MediaFrame(kind: .jpeg, ts: f.ts, seq: f.seq, payload: f.jpeg))
        send(EventType.mediaFrameMeta, f.meta)
        recordFrame(f)
        if let watch = visualWatch {
            switch watchTarget?.check(f, bound: capturer?.bound) {
            case .sample: watch.sample(f.jpeg)
            case .skip: break
            case .cancel, nil: watch.fail("watch_target_changed")
            }
        }
        observeLocalText(f)
        events.frame(f)
        refreshElements(seq: f.seq, mapping: f.mapping)
    }

    func recordFrame(_ f: CapturedFrame) {
        historyLock.withLock {
            history.record(seq: f.seq, ts: min(f.ts, f.captured ?? f.ts), changedRect: f.changedRect, mapping: f.mapping, changes: f.changes)
        }
        frames[f.seq] = f.mapping
        frameWindows[f.seq] = f.soleWindow
        if frames.count > 64, let oldest = frames.keys.min() {
            frames[oldest] = nil
            frameWindows[oldest] = nil
        }
        latest = f.mapping
    }

    /// Safe to ask again from the executor queue after focus/AX waits.
    /// Inspect is cut from its original frame and element commands reread AX.
    func targetCurrent(_ command: Command, seq: UInt32?, anchor: PointerAnchor? = nil) -> Bool {
        if case .holdMouse = command {
            guard let anchor else { return false }
            let point = Command.move(x: anchor.x, y: anchor.y)
            // Even a hold naming the newest frame must not authorize a
            // press on a control that moved since the preceding move.
            return targetCurrent(point, seq: anchor.seq) &&
                (seq == anchor.seq || targetCurrent(point, seq: seq))
        }
        guard let seq, let point = command.point else { return true }
        let checkMotion: Bool
        switch command {
        case .inspect: return true
        case .move, .click, .double, .drag: checkMotion = true
        default: checkMotion = false
        }
        let now = clock.now()
        return historyLock.withLock {
            if history.isStale(seq: seq, now: now, point: point, checkMotion: checkMotion) { return false }
            if case .drag(_, _, let x, let y) = command {
                return !history.isStale(seq: seq, now: now, point: (x, y), checkMotion: true)
            }
            return true
        }
    }

    // MARK: element tables (ax.elements)

    var tables = ElementTableStore<AXNode>()
    var lastTable: (id: String, entries: [ElementEntry<AXNode>], size: [Int], truncated: Bool)?
    var readingElements = false
    var pendingElements: (seq: UInt32, mapping: Mapping)?
    public private(set) var elementReads: [Double] = []  // ms per table read, for logs and benches

    /// After each frame, read the target app's element table for it and send
    /// it when it changed (else a short `unchanged` note, so the brain knows
    /// the table it has still holds for this frame). Only with a target app:
    /// the table holds that app's elements and nothing else (in Private mode,
    /// of the process instance the capture is bound to). One read at a time;
    /// the newest frame waiting goes next.
    func refreshElements(seq: UInt32, mapping: Mapping) {
        guard config.targetApp != nil, !stopped else { return }
        let bound = capturer?.bound
        if config.isPrivate && bound == nil { return }
        if readingElements {
            pendingElements = (seq, mapping)
            return
        }
        readingElements = true
        let target = config.targetApp
        axWork.async { [weak self] in
            let t0 = Date()
            let app = AXSearch.app(target: target, bound: bound)
            let (entries, truncated) = ElementReader.table(of: app, mapping: mapping)
            let ms = Date().timeIntervalSince(t0) * 1000
            DispatchQueue.main.async {
                guard let self else { return }
                self.readingElements = false
                self.elementReads.append(ms)
                if self.elementReads.count > 200 { self.elementReads.removeFirst(100) }
                self.publishTable(seq: seq, mapping: mapping, entries: entries, truncated: truncated)
                if let next = self.pendingElements {
                    self.pendingElements = nil
                    self.refreshElements(seq: next.seq, mapping: next.mapping)
                }
            }
        }
    }

    func publishTable(seq: UInt32, mapping: Mapping, entries: [ElementEntry<AXNode>], truncated: Bool) {
        guard connection.isOpen else { return }
        let update = tableUpdate(seq: seq, size: [mapping.shotW, mapping.shotH], entries: entries, truncated: truncated)
        send(EventType.axElements, update)
    }

    func tableUpdate(seq: UInt32, size: [Int], entries: [ElementEntry<AXNode>], truncated: Bool) -> AXElements {
        // An identical prefix no longer proves a unique target if the AX read hit its limit.
        if let last = lastTable, last.size == size, last.truncated == truncated,
           ElementOrdering.sameTable(last.entries, entries) {
            return AXElements(table: last.id, frameSeq: seq, frame: size, elements: nil, unchanged: true)
        }
        let id = tables.add(entries)
        lastTable = (id, entries, size, truncated)
        return AXElements(table: id, frameSeq: seq, frame: size, elements: entries.map(\.info),
                          truncated: truncated ? true : nil)
    }

    /// The label the overlay shows for the brain's `label`. "Listening" is
    /// the brain's resting label: it sends it between tasks whether or not
    /// anything is heard. It shows only while this client's microphone is
    /// capturing, and as idle otherwise (public #1242). A client that
    /// streams no microphone never shows it (public #1182).
    static func shownLabel(_ label: String, microphoneOpen: Bool) -> String {
        !microphoneOpen && label == AgentLabel.listening.rawValue ? AgentLabel.idle.rawValue : label
    }

    /// This client's microphone is capturing now: the app's answer
    /// (`microphoneOpen`) when it gives one, else whether Live is on.
    var microphoneCapturing: Bool {
        config.sendsMicrophone && (microphoneOpen?() ?? (live != nil))
    }

    /// The frontmost app name the brain may see (it goes into the planner's
    /// context): in Private mode only the target's own name, never another
    /// app's; on the whole screen, whichever app is in front.
    static func reportedFrontmost(name: String?, pid: pid_t?, hasTarget: Bool, targetPID: pid_t?) -> String? {
        guard hasTarget else { return name }
        guard let pid, let targetPID, pid == targetPID else { return nil }
        return name
    }

    /// The front app's bundle id for client.state, only while a key line
    /// would go to that same app (`keysPID`: `Executor.targetPID(at: nil)`).
    /// In Background mode keys go to the app last acted on, which need not be
    /// in front: a Return for a chat window behind must not borrow the
    /// exemption of the editor in front. Unknown or over 255 characters: nil.
    static func reportedBundle(_ bundle: String?, frontPID: pid_t?, keysPID: pid_t?) -> String? {
        guard let bundle, bundle.count <= 255, let frontPID, let keysPID, frontPID == keysPID else { return nil }
        return bundle
    }

    /// Frames held for a while (SecureFieldMask): the brain pauses until they
    /// flow again, and the user sees why.
    var framesHeld: (why: SecureFieldMask.Hold, since: Double)?
    /// The last frame seq sent this session, across capture restarts.
    var lastFrameSeq: UInt32 = 0

    /// When ScreenCaptureKit last delivered a real frame (never the gray
    /// self-test frames). Proof that Screen Recording works even when
    /// `CGPreflightScreenCaptureAccess()` says it does not.
    public private(set) var lastScreenFrameAt: Date?

    /// Called on the main queue for every captured screen frame.
    public func noteScreenFrame(at date: Date = Date()) {
        lastScreenFrameAt = date
    }

    func heldFrames(_ why: SecureFieldMask.Hold?, since: Double) {
        framesHeld = why.map { ($0, since) }
        if let why {
            visualWatch?.fail("watch_cancelled")
            shortcutHints = MenuShortcut.Cache()
            cancelTab()
            events.log("frames held for \(Int(clock.now() - since)) s: \(why.rawValue)")
            overlay?.model.showError(why.overlayText)
        } else {
            events.log("frames flow again")
        }
        lastState = nil  // report the change now
        publishState(force: true)
    }

    func publishState(force: Bool = false) {
        guard mayTalk else { return }
        let front = Apps.frontmost
        let p = Displays.pointer
        guard !busy || force else { return }
        let targetPID = config.targetApp.flatMap { t in capturer?.bound?.pid ?? ScreenCapturer.targetProcess(t)?.processIdentifier }
        let frontName = Self.reportedFrontmost(name: front?.localizedName, pid: front?.processIdentifier,
                                               hasTarget: config.isPrivate, targetPID: targetPID)
        // What Space or Return would press, for the brain's safety gate: read
        // only from the app AX may read (the target, else the frontmost app),
        // off the main thread so an app that hangs cannot stall the client;
        // the next report carries it.
        // Each read carries the last command that had run when it started
        // (`after_cmd`): the brain discards a read that a later focus-moving
        // command may have made stale, however late the read arrives.
        if AXPermission.trusted, !readingFocus {
            readingFocus = true
            let app = AXSearch.app(target: config.targetApp, bound: capturer?.bound)
            let after = lastRanCmd
            DispatchQueue.global(qos: .utility).async { [weak self] in
                let f = AXSearch.focus(of: app)
                DispatchQueue.main.async {
                    self?.lastFocus = f
                    self?.lastFocusAfter = after
                    self?.readingFocus = false
                }
            }
        }
        let focus = lastFocus
        var s = ClientState(held: executor.held.names, frontmostApp: frontName, pointerX: p.x.rounded(), pointerY: p.y.rounded(),
                            axFocus: focus.map { ($0.role, $0.title) }, focusContext: focus?.context,
                            focusAfterCmd: lastFocusAfter)
        // Its bundle id under the same rule, and only while keys go to it:
        // the safety gate lets Return in a text area run only in a short list
        // of editor apps it names.
        s.frontmost_bundle = Self.reportedBundle(
            Self.reportedFrontmost(name: front?.bundleIdentifier, pid: front?.processIdentifier,
                                   hasTarget: config.isPrivate, targetPID: targetPID),
            frontPID: front?.processIdentifier, keysPID: executor.targetPID(at: nil))
        s.frames_held = framesHeld?.why.rawValue
        s.frames_held_since = framesHeld?.since
        // Only on change, and the pointer only coarsely, to keep traffic low.
        var coarse = s
        coarse.pointer = .init(x: (p.x / 50).rounded() * 50, y: (p.y / 50).rounded() * 50)
        guard coarse != lastState else { return }
        lastState = coarse
        var data = (try? JSONValue.from(s)) ?? [:]
        if case .object(var o) = data {
            o["drive_consent"] = .bool(config.driveConsent)
            data = .object(o)
        }
        connection.send(Envelope(type: EventType.clientState, session: sessionID, ts: clock.now(), data: data))
    }

    // MARK: - Incoming

    func handle(_ env: Envelope) {
        // Before the brain is verified only session.created counts: no
        // command, AX query or confirmation from it runs.
        guard mayTalk || env.type == EventType.sessionCreated else { return }
        switch env.type {
        case EventType.sessionCreated:
            guard !brainVerified else { return }  // one per session
            if let c = try? env.payload(SessionCreated.self), created(c) {
                sessionID = c.session
                seenCmds.reset()  // a new session numbers its commands from 1 again
                events.connected(c)
            }
        case EventType.labelUpdated:
            if let l = try? env.payload(LabelUpdated.self) {
                localTextWatch.cancel()
                // The first response can take seconds. A confirmation
                // is waiting for the user to click or type.
                planning = l.label == "Thinking" || l.label == "Working"
                // A read-only watch samples color changes, but ordinary
                // typing or pointer movement shouldn't stop observation.
                watching = l.label == "Watching"
                if l.label == "Paused" || l.label == "Listening" {
                    if l.label == "Paused" { activeTaskID = nil }
                    takeoverPending = false
                    halt(nack: nil)
                }
                overlay?.model.setLabel(Self.shownLabel(l.label, microphoneOpen: microphoneCapturing), detail: l.detail)
                events.label(l)
            }
        case EventType.watchCancel:
            if let cancel = try? env.payload(WatchCancel.self), inFlight?.cmd_id == cancel.cmd_id {
                visualWatch?.fail("watch_cancelled")
            }
        case EventType.commands:
            localTextWatch.cancel()
            guard !takeoverPending else { return }  // old commands may still be in flight
            if let c = try? env.payload(CommandsEvent.self) {
                // A command delivered again never runs twice; the brain
                // already has (or will get) the first run's result.
                let fresh = c.cmds.filter { cmd in
                    if seenCmds.take(cmd.cmd_id) { return true }
                    events.log("cmd \(cmd.cmd_id): delivered again, not run")
                    return false
                }
                queue += fresh.map {
                    var cmd = $0
                    if cmd.frame_seq == nil, cmd.shortcut_title == nil { cmd.frame_seq = c.frame_seq }
                    // Bind legacy input before a wait can borrow a frame
                    // from after an interruption. Native shortcuts always
                    // require an explicit frame from the brain.
                    if cmd.frame_seq == nil, cmd.browser == nil, cmd.tab_query_id == nil, cmd.shortcut_title == nil, capturer != nil {
                        cmd.frame_seq = lastFrameSeq
                    }
                    return cmd
                }
                pump()
            }
        case EventType.safetyStarted, EventType.safetyFinished:
            if let s = try? env.payload(SafetyEvent.self) {
                if env.type == EventType.safetyStarted { preview(s) }
                events.safety(s, env.type == EventType.safetyFinished)
                // Blocked, or allowed and then not sent after all (stale target,
                // repeat guard): no click comes, so the Drop goes back now.
                if s.outcome == "block" || s.withdrawn == true { overlay?.model.cancelPreview() }
                if s.outcome == "block" { overlay?.model.showError(s.reason ?? "Blocked for safety") }  // showError fits it in 40
            }
        case EventType.confirmRequest:
            localTextWatch.cancel()
            guard !takeoverPending else { return }
            if let r = try? env.payload(ConfirmRequest.self) { confirm(r) }
        case EventType.inkDraw:
            if let i = try? env.payload(InkDraw.self) { ink(i) }
        case EventType.say:
            if let s = try? env.payload(SayEvent.self) { say(s.text) }
        case EventType.taskUpdated:
            if let t = try? env.payload(TaskUpdated.self) {
                if t.state == "active" {
                    localTextWatch.cancel()
                    activeTaskID = t.task_id
                }
                else if activeTaskID == t.task_id { activeTaskID = nil }
                if t.state == "done", overlay?.model.state != .error { overlay?.model.set(state: .done) }
                events.task(t)
            }
        case EventType.axQuery:
            if let q = try? env.payload(AXQuery.self) { answerAX(q) }
        case EventType.liveState:
            if let l = try? env.payload(LiveState.self) {
                if l.on { cancelTab() }
                live = l.on ? l : nil
                refreshCaptureRate()
                if !l.on { voice?.flush() }
                overlay?.model.set(state: l.on && config.sendsMicrophone ? .listening : .idle)
                if let e = l.error { overlay?.model.showError(e) }
                events.liveState(l)
            }
        case EventType.liveTranscript:
            if let t = try? env.payload(LiveTranscript.self) {
                if t.role == "user" { overlay?.model.transcript(t.text) } else { overlay?.model.say(t.text) }
                events.liveTranscript(t)
            }
        case EventType.liveActivity:
            if let a = try? env.payload(LiveActivity.self) {
                if a.interrupted == true { voice?.flush() }
                if a.who == "user", a.active, !busy { overlay?.model.set(state: .listening) }
                events.liveActivity(a)
            }
        case EventType.clockReport:
            if let c = try? env.payload(ClockReport.self) { events.clock(c) }
        case EventType.error:
            if let e = try? env.payload(ErrorEvent.self) {
                if e.code == "audio", e.speech_fallback == true, config.onDeviceSpeech != nil {
                    guard let pcm = talk.take(for: e.recording_id) else { return }
                    if !pcm.isEmpty {
                        onDeviceTranscription = Task { await self.transcribeOnDevice(pcm, after: e) }
                        return
                    }
                }
                if e.code == "insert" || e.code == "bad_event" { insertPending = false }  // that Insert will not come down
                // A plain line that fits; the app puts the whole reason in the answer card.
                overlay?.model.showError(CompanionNotice.error(code: e.code, message: e.message).short)
                events.error(e)
            }
        default:
            events.log("unhandled event \(env.type)")
        }
    }

    /// The gate is deciding a line that acts at a point: fly the Drop there
    /// now, so the user sees where it will act before the decision lands.
    /// Feedback only: nothing is posted until the line itself arrives, and
    /// the preview lands with no click ripple. A block, a declined or timed
    /// out confirmation, a withdrawn line or Stop takes it back
    /// (`BuddyModel.cancelPreview`).
    func preview(_ s: SafetyEvent) {
        guard !takeoverPending, !stopped, config.flyToTargets, let o = overlay,
              let p = Self.previewPoint(s, mapping: s.frame_seq.flatMap { frames[$0] } ?? latest) else { return }
        o.model.preview(to: p)
    }

    /// The global point a `computer.safety.started` target names, or nil.
    static func previewPoint(_ s: SafetyEvent, mapping: Mapping?) -> CGPoint? {
        guard let t = s.target, let m = mapping, t.x.isFinite, t.y.isFinite else { return nil }
        let g = m.toGlobal(t.x, t.y)
        return CGPoint(x: g.x, y: g.y)
    }

    /// The pill waits the shorter of the brain's countdown and Settings.
    /// A missing or nonsense value falls back to the 10 s cap.
    static func confirmWait(requested: Double, limit: Double) -> Double {
        let cap = limit.isFinite && limit > 0 ? limit : 10
        let asked = requested.isFinite && requested > 0 ? requested : cap
        return min(asked, cap)
    }

    func confirm(_ r: ConfirmRequest) {
        let skill = BuddyModel.Confirm.isSkillPreview(r.summary)
        if let o = overlay, !stopped, !closed {
            o.model.requestConfirm(id: r.confirm_id, summary: r.summary,
                                   countdown: Self.confirmWait(requested: r.countdown_s, limit: skill ? 60 : confirmCountdown))
        } else {
            let ok = !skill && !stopped && !closed && config.autoConfirm == true
            events.log("confirmation \(ok ? "approved" : "denied") by --confirm policy")
            send(EventType.confirmReply, ConfirmReply(confirmID: r.confirm_id, approved: ok))
        }
    }

    func ink(_ i: InkDraw) {
        guard let o = overlay, let m = latest else { return }
        let x = i.params["x"]?.double ?? 0, y = i.params["y"]?.double ?? 0
        let w = i.params["w"]?.double ?? i.params["r"].map { ($0.double ?? 10) * 2 } ?? 40
        let h = i.params["h"]?.double ?? w
        let a = m.toGlobal(x, y), b = m.toGlobal(x + w, y + h)
        let color = Theme.Palette.canopy
        o.model.draw(.init(shape: i.shape, rect: CGRect(x: a.x, y: a.y, width: b.x - a.x, height: b.y - a.y), color: color,
                           until: BuddyModel.now + Double(i.ttl_ms ?? 1200) / 1000, text: i.params["text"]?.string,
                           clip: inkClip(m)))
    }

    /// A `say` line: the bubble, and the voice unless Live is talking itself.
    func say(_ text: String) {
        overlay?.model.say(text)
        if live == nil, !stopped { speaker?.speak(text) }
        events.say(text)
    }

    /// Where ink may land: the target app's windows (the process the capture
    /// is bound to), else the frame's area. Global points.
    func inkClip(_ m: Mapping?) -> [CGRect]? {
        if config.targetApp != nil {
            guard let pid = capturer?.bound?.pid else { return m.map { [Self.area($0)] } ?? [] }
            return ScreenCapturer.windowBounds(pid: pid).map { CGRect(x: $0.x, y: $0.y, width: $0.w, height: $0.h) }
        }
        return m.map { [Self.area($0)] }
    }

    static func area(_ m: Mapping) -> CGRect {
        CGRect(x: m.display.x, y: m.display.y, width: m.display.widthPt, height: m.display.heightPt)
    }

    /// Point and draw lines: what they show, in global points (pure, testable).
    /// `area`: the element's frame for `#N` lines; `bounds`: its display.
    static func mark(for c: Command, mapping m: Mapping?, area: CGRect? = nil, at center: CGPoint? = nil,
                     bounds: CGRect? = nil) -> GuideMark? {
        func g(_ x: Int, _ y: Int) -> CGPoint? { m.map { let p = $0.toGlobal(Double(x), Double(y)); return CGPoint(x: p.x, y: p.y) } }
        switch c {
        case .pointAt(let x, let y, let label):
            guard let p = g(x, y) else { return nil }
            return GuideMark(kind: "point", point: p, rect: CGRect(origin: p, size: .zero), label: label)
        case .pointElement(_, let label):
            guard let p = center else { return nil }
            return GuideMark(kind: "point", point: p, rect: area ?? CGRect(origin: p, size: .zero), label: label)
        case .draw(let d):
            guard let place = DrawGeometry.place(d, mapping: m, element: d.element != nil ? area : nil, bounds: bounds) else {
                return d.shape == .answer || d.shape == .erase ? GuideMark(kind: d.shape.rawValue, label: d.text ?? d.id) : nil
            }
            let point = d.shape == .arrow || d.shape == .line ? place.points.last : place.anchor
            return GuideMark(kind: d.shape.rawValue, point: point, rect: place.rect, label: d.text)
        case .clearInk:
            return GuideMark(kind: "clear")
        default:
            return nil
        }
    }

    /// Show a point or `clear`. The overlay flies, the real pointer never moves.
    /// Draw lines go through `runDraw`, which can refuse them.
    func show(_ c: Command, mapping: Mapping?, outcome out: ExecOutcome) {
        guard let mark = Self.mark(for: c, mapping: mapping, area: out.area, at: out.cursor) else { return }
        events.guide(mark)
        guard let o = overlay else { return }
        let store = o.drawing.store
        let now = BuddyModel.now
        switch mark.kind {
        case "clear":
            o.model.clearInk()
            store.clear(byUser: false)
        case "point":
            guard let p = mark.point else { return }
            o.model.point(to: p)
            var below = p.y + 34  // under the companion, which lands on the point
            if let r = mark.rect, r.width > 2, r.height > 2 {  // an element: outline it too
                try? store.add(DrawItem(spec: DrawSpec(shape: .box), place: DrawPlacement(rect: r.insetBy(dx: -4, dy: -4)), start: now))
                below = max(below, r.maxY + 8)
            }
            if let label = mark.label, !label.isEmpty {
                try? store.add(DrawItem(spec: DrawSpec(shape: .label, text: label),
                                        place: DrawPlacement(rect: CGRect(origin: p, size: .zero), anchor: CGPoint(x: p.x, y: below)),
                                        start: now))
            }
        default:
            break
        }
    }

    /// A draw line: place it, check it (drawing paused, password fields,
    /// limits), show it, then acknowledge. A refusal is an ordinary error
    /// (draw_secure_field, draw_limit, draw_paused); the brain only tells the
    /// model, the run goes on.
    func runDraw(_ cmd: WireCommand, _ spec: DrawSpec, mapping: Mapping?, element: (node: AXNode, frame: CGRect)?, ticket: UUID) {
        func done(_ out: ExecOutcome) { if generation == ticket { finish(cmd, out) } }
        guard let o = overlay else {
            done(ExecOutcome(ok: true, via: "overlay", postedAt: clock.now()))
            return
        }
        let store = o.drawing.store
        if spec.shape == .erase {
            if let name = spec.id {
                store.erase(name: name)
            } else if let place = DrawGeometry.place(spec, mapping: mapping) {
                store.erase(touching: place.rect)
            }
            events.guide(GuideMark(kind: "erase", label: spec.id))
            done(ExecOutcome(ok: true, via: "overlay", postedAt: clock.now()))
            return
        }
        let pointer = Displays.pointer
        let displays = Displays.all()
        var guess = pointer
        if let e = element {
            guess = CGPoint(x: e.frame.midX, y: e.frame.midY)
        } else if let m = mapping, spec.nums.count >= 2 {
            let g = m.toGlobal(Double(spec.nums[0]), Double(spec.nums[1]))
            guess = CGPoint(x: g.x, y: g.y)
        }
        let bounds = OverlayGeometry.display(for: guess, in: displays).map(OverlayGeometry.frame(of:))
        let placed = DrawGeometry.place(spec, mapping: mapping, element: element?.frame, bounds: bounds)
            ?? (spec.shape == .answer ? DrawPlacement(rect: CGRect(origin: pointer, size: .zero), anchor: pointer) : nil)
        guard let place = placed else {
            done(ExecOutcome(ok: false, error: "no_frame_mapping", via: "none"))
            return
        }
        if store.paused {
            done(ExecOutcome(ok: false, error: "draw_paused: the user turned drawing off", via: "none"))
            return
        }
        let target = config.targetApp
        let free = spec.shape == .answer && spec.nums.isEmpty && element == nil
        let center = CGPoint(x: place.rect.midX, y: place.rect.midY)
        axWork.async { [weak self] in
            // The window it sits on (it follows that window), and that app's
            // password fields: frames only, never values, never sent.
            guard let self else { return }
            let pid = target.flatMap { Apps.find($0)?.processIdentifier } ?? element?.node.pid
            let found = free ? (window: nil, fields: []) : self.drawLookup(center, pid, element == nil)
            let win = found.window
            let covers = SecureFields.covers(place, shape: spec.shape, fields: found.fields)
            DispatchQueue.main.async {
                guard self.generation == ticket else { return }
                if covers {
                    done(ExecOutcome(ok: false, error: "draw_secure_field: never drawn over a password field", via: "none"))
                    return
                }
                var start = BuddyModel.now
                var drawTime = 0.45
                if spec.shape.isInk || spec.shape == .stroke {
                    let speed = Double(spec.speed ?? (spec.shape == .marker ? 900 : spec.shape == .stroke ? 1400 : 700))
                    drawTime = Polyline.duration(place.points, speed: speed)
                    if spec.shape.isInk { start += o.model.trace(place.points, duration: drawTime) }
                }
                let item = DrawItem(spec: spec, place: place, start: start, drawTime: drawTime, window: win?.id,
                                    onElement: element != nil)
                do {
                    try store.add(item, element: element?.node)
                } catch DrawError.limit(let why) {
                    done(ExecOutcome(ok: false, error: why, via: "none"))
                    return
                } catch {
                    done(ExecOutcome(ok: false, error: "draw_limit", via: "none"))
                    return
                }
                if let w = win { o.drawing.anchor(window: w.id, origin: w.origin) }
                self.events.guide(GuideMark(kind: spec.shape.rawValue,
                                            point: spec.shape == .arrow || spec.shape == .line ? place.points.last : place.anchor,
                                            rect: place.rect, label: spec.text))
                done(ExecOutcome(ok: true, via: "overlay", postedAt: self.clock.now(), cursor: place.anchor))
            }
        }
    }

    // MARK: - Commands

    /// A condition is not a general-purpose automation hook. Restrict it to
    /// the shared app of a local background session, never a desktop capture.
    private var supportsVisualWatch: Bool {
        config.mode == .background && config.isPrivate && config.captureEnabled &&
            !config.blankFrames && config.capture.hidePasswordManagers &&
            BrainLaunch.localEndpoint(config.brainURL.absoluteString) != nil
    }

    private func startVisualWatch(_ cmd: WireCommand, backend: Executor, ticket: UUID, stale: Bool) {
        guard let spec = VisualTrigger(line: cmd.line), supportsVisualWatch, brainVerified,
              !stale, !closed, !stopped, !takeoverPending, !sharingStoppedByUser, !screensAsleep,
              activeTaskID != nil, planning, live == nil, framesHeld == nil, !insertPending,
              let capture = capturer, !capture.stopped, let process = capture.bound,
              backend.mode == .background, backend.held.isEmpty, queue.isEmpty,
              cmd.element == nil, cmd.image == nil, cmd.target == nil, cmd.ax_only == nil,
              cmd.shortcut_title == nil, cmd.tab_query_id == nil, cmd.browser == nil,
              let seq = cmd.frame_seq, let mapping = frames[seq], latest == mapping,
              let window = frameWindows[seq], frameWindows[lastFrameSeq] == window,
              let speech = talk.inputEpoch else {
            finish(cmd, ExecOutcome(ok: false, error: "watch_unavailable", via: "none"))
            return
        }
        pointerAnchor = nil
        cancelTab()
        let allowed = inputGuard(ticket: ticket, speech: speech, seq: seq)
        guard allowed() else { return staleInput(cmd) }
        watchTarget = VisualWatch.Target(process: process, window: window, mapping: mapping)
        // This binding is created and used exclusively on the serial input queue.
        var player: MediaPlayback?
        visualWatch = VisualWatch(spec, queue: work, allowed: allowed, prepare: {
            guard allowed(), ProcessIdentity.of(process.pid) == process else { return false }
            player = MediaPlayback(pid: process.pid)
            return player?.state() != nil
        }, control: { playing, valid in
            backend.guardedInput(allowed: valid) {
                guard valid(), ProcessIdentity.of(process.pid) == process else {
                    return ExecOutcome(ok: false, error: "watch_target_changed", via: "none")
                }
                let ok = player?.setPlaying(playing, allowed: valid) == true
                return ExecOutcome(ok: ok, via: "media")
            }.ok
        }, completion: { [weak self] result in
            guard let self, self.generation == ticket else { return }
            self.visualWatch = nil
            self.watchTarget = nil
            if result.ok { self.capturer?.requestPostOpenFrame(after: self.clock.now()) }
            self.finish(cmd, result)
        })
        capture.requestPostOpenFrame(after: clock.now())
    }

    /// A correction or loss of capture requires a new observation.
    private func staleInput(_ cmd: WireCommand) {
        finish(cmd, ExecOutcome(ok: false, error: "stale_target", via: "none"))
    }

    /// Run queued commands one at a time; acknowledge each.
    func pump() {
        guard inFlight == nil, !queue.isEmpty else { return }
        let cmd = queue.removeFirst()
        let staleForSpeech = staleSpeechCommands.remove(cmd.cmd_id) != nil
        inFlight = cmd
        busy = true
        // An Insert's `type` line, checked before any backend is picked.
        if insertPending, case .type? = CommandParser.parse(cmd.line)?.command {
            insertPending = false
            let mode = cmd.mode.flatMap(InputMode.init(rawValue:)) ?? config.mode
            if let refusal = Self.insertRefusal(mode: mode, targetApp: config.targetApp, targetFrontmost: targetFrontmost()) {
                finish(cmd, ExecOutcome(ok: false, error: refusal, via: "none"))
                return
            }
        }
        guard let backend = backend(for: cmd) else {
            finish(cmd, ExecOutcome(ok: false, error: "mode_unavailable", via: "none"))
            return
        }
        let ticket = generation
        if cmd.line.hasPrefix("watch_until ") {
            startVisualWatch(cmd, backend: backend, ticket: ticket, stale: staleForSpeech)
            return
        }
        let mapping = cmd.frame_seq == nil ? latest : cmd.frame_seq.flatMap { frames[$0] }
        let parsed = CommandParser.parse(cmd.line, width: mapping?.shotW, height: mapping?.shotH)
        guard let p = parsed, let command = p.command else {
            pointerAnchor = nil
            var reason = "unparsed"
            if case .rejected(let r)? = parsed?.result { reason = r }
            finish(cmd, ExecOutcome(ok: false, error: "bad_command: \(reason)", via: "none"))
            return
        }
        if cmd.shortcut_title != nil {
            guard case .press(let keys) = command, keys.count >= 2, mapping != nil, cmd.frame_seq != nil,
                  backend.mode == .background || backend.mode == .drive,
                  cmd.target == nil, cmd.image == nil, cmd.element == nil, cmd.ax_only == nil,
                  cmd.tab_query_id == nil, cmd.browser == nil else {
                finish(cmd, Executor.shortcutUnavailable)
                return
            }
        }
        let inputEpoch = talk.inputEpoch
        if (inputEpoch == nil || staleForSpeech) && command.verb != "release" {
            staleInput(cmd)
            return
        }
        if cmd.browser != nil {
            pointerAnchor = nil
            runBrowser(cmd, command, backend: backend, ticket: ticket)
            return
        }
        if cmd.tab_query_id != nil {
            pointerAnchor = nil
            runTab(cmd, command, backend: backend, ticket: ticket)
            return
        }
        cancelTab()
        let launchEpoch = tabEpoch
        let reference = cmd.frame_seq ?? frames.keys.max()
        let allowed = inputGuard(ticket: ticket, speech: inputEpoch, seq: reference)
        if command.verb != "release" && !allowed() {
            staleInput(cmd)
            return
        }
        if command.element != nil {
            if !command.isShow { pointerAnchor = nil }
            runElement(cmd, command, backend: backend, ticket: ticket, allowed: allowed)
            return
        }
        if case .copyRegion = command {
            // No screen point to act on, so no stale check: the picture is the
            // frame region the model chose, cut by the brain.
            finish(cmd, backend.copyPicture(cmd.image.flatMap { Data(base64Encoded: $0.png) }))
            return
        }
        // inspect posts no input, and the brain cuts its zoom from the turn's
        // own frame: a screen that changed since is not a reason to fail it
        // (public #938).
        let anchor = pointerAnchor?.backend == ObjectIdentifier(backend) ? pointerAnchor : nil
        let destination: (x: Int, y: Int)?
        switch command {
        case .move, .click, .double, .scroll: destination = command.point
        case .drag(_, _, let x, let y): destination = (x, y)
        default: destination = nil
        }
        if destination != nil { pointerAnchor = nil }
        if !targetCurrent(command, seq: reference, anchor: anchor) {
            pointerAnchor = nil
            if !backend.held.isEmpty { work.async { backend.releaseAll() } }
            finish(cmd, ExecOutcome(ok: false, error: "stale_target", via: "none"))
            return
        }
        // Never block the serial input queue (and therefore Stop) on a wait.
        if case .wait(let ms) = command {
            DispatchQueue.main.asyncAfter(deadline: .now() + .milliseconds(ms)) { [weak self] in
                guard let self, self.generation == ticket else { return }
                self.finish(cmd, ExecOutcome(ok: true, via: "noop", postedAt: self.clock.now()))
            }
            return
        }
        // The action runs now; the Drop flies to the target alongside it.
        if !command.isShow, let pt = command.point, let m = mapping, let o = overlay, config.flyToTargets {
            let g = m.toGlobal(Double(pt.x), Double(pt.y))
            o.model.fly(to: CGPoint(x: g.x, y: g.y))
        }
        work.async { [weak self, shortcutHints] in
            // Stopped while this waited on the queue: post nothing.
            guard let self, self.generation == ticket else { return }
            let out = backend.guardedInput(allowed: {
                command.verb == "release" ? self.generation == ticket : allowed()
            }, target: {
                self.targetCurrent(command, seq: reference, anchor: anchor)
            }, holdAt: anchor?.global) {
                backend.execute(command, mapping: mapping, confirmed: cmd.confirmed == true, browser: nil,
                                shortcutTitle: cmd.shortcut_title)
            }
            if let title = cmd.shortcut_title { shortcutHints.didUse(title, ok: out.ok) }
            DispatchQueue.main.async {
                guard self.generation == ticket else { return }
                if case .open(let app) = command, out.ok, let process = out.openedProcess,
                   let at = out.postedAt, let inputEpoch, allowed(),
                   self.tabEpoch == launchEpoch, self.maySelectTab, backend === self.executor,
                   !self.config.isPrivate || self.capturer?.bound == process {
                    let now = self.clock.now()
                    self.tabLaunch = NativeTabs.Launch(commandID: cmd.cmd_id, app: app, process: process,
                                                      postedAt: at, expires: now + 5, speech: inputEpoch)
                    self.capturer?.requestPostOpenFrame(after: now)
                }
                if out.ok, allowed(), let point = destination, let reference, let mapping {
                    let global = mapping.toGlobal(Double(point.x), Double(point.y))
                    self.pointerAnchor = PointerAnchor(backend: ObjectIdentifier(backend), seq: reference,
                                                       x: point.x, y: point.y, global: CGPoint(x: global.x, y: global.y))
                }
                // Even a show command consumes any previous AX selection.
                // Keep that state on the same serial queue as input cleanup.
                if out.ok, case .draw(let d) = command {
                    self.runDraw(cmd, d, mapping: mapping, element: nil, ticket: ticket)
                    return
                }
                if out.ok, command.isShow { self.show(command, mapping: mapping, outcome: out) }
                self.finish(cmd, out)
            }
        }
    }

    /// What the brain gets for one command: `error` and `observed` only,
    /// never `localNote`.
    /// `press #N` and friends: resolve N in the table the brain named, then
    /// re-read and act on the executor's queue (never on the main thread).
    func runElement(_ cmd: WireCommand, _ command: Command, backend: Executor, ticket: UUID,
                    allowed: @escaping () -> Bool) {
        guard let ref = cmd.element, ref.n == command.element, let entry = tables.lookup(table: ref.table, n: ref.n) else {
            // An unknown or dropped table: the brain replans on a newer one.
            finish(cmd, ExecOutcome(ok: false, error: "stale_target", via: "none"))
            return
        }
        let mapping = latest
        if let o = overlay, let c = entry.snapshot.center, config.flyToTargets, !command.isShow {
            o.model.fly(to: CGPoint(x: c.x, y: c.y))
        }
        work.async { [weak self] in
            // Stopped while this waited on the queue: post nothing.
            guard let self, self.generation == ticket else { return }
            let out = backend.guardedInput(allowed: allowed) {
                backend.executeElement(command, node: entry.ref, expected: entry.snapshot, mapping: mapping,
                                       axOnly: cmd.ax_only == true, confirmed: cmd.confirmed == true)
            }
            DispatchQueue.main.async {
                guard self.generation == ticket else { return }
                if out.ok, case .draw(let d) = command, let area = out.area {
                    self.runDraw(cmd, d, mapping: mapping, element: (entry.ref, area), ticket: ticket)
                    return
                }
                if out.ok, command.isShow { self.show(command, mapping: mapping, outcome: out) }
                self.finish(cmd, out)
            }
        }
    }

    func commandResult(_ cmd: WireCommand, _ out: ExecOutcome) -> CommandResult {
        var obs = out.observedJSON
        if case .object(var o) = obs, !out.planned.isEmpty, config.mode == .dryRun {
            o["planned"] = .array(out.planned.prefix(12).map { .string($0.describe) })
            obs = .object(o)
        }
        return CommandResult(cmdID: cmd.cmd_id, ok: out.ok, at: out.postedAt ?? clock.now(), error: out.error, observed: obs)
    }

    func finish(_ cmd: WireCommand, _ out: ExecOutcome) {
        guard inFlight?.cmd_id == cmd.cmd_id else { return }  // NACKed meanwhile
        inFlight = nil
        busy = !queue.isEmpty
        lastRanCmd = cmd.cmd_id
        send(EventType.commandResults, CommandResults(results: [commandResult(cmd, out)]))
        // The local note may name another app: log and show it, never send it.
        // While the model may see Freefall the pill can land in a frame, so
        // it then shows the error without the name.
        if let note = out.localNote {
            events.log("cmd \(cmd.cmd_id): \(note)")
            if let o = overlay { o.model.showError(o.visibleToCapture ? "Blocked by another app" : note) }
        }
        events.commandDone(cmd, out)
        if !queue.isEmpty {
            DispatchQueue.main.async { [weak self] in self?.pump() }
        }
    }

    // MARK: - Stop paths

    func userInput(_ d: InputArbiter.Decision) {
        switch d {
        case .ignore: return
        case .interrupt: halt(nack: .userInput)
        case .killAll:
            halt(nack: .escape)
            stopped = true
            overlay?.model.set(state: .paused, text: "Stopped")
        }
    }

    public func userStop() {
        stopped = true
        halt(nack: .escape)
    }

    /// Cancel pending work, release held input, tell the brain.
    func halt(nack scope: NackScope?) {
        // Invalidate before any UI callbacks or audio flush can block.
        generation = UUID()
        visualWatch?.cancel()
        visualWatch = nil
        watchTarget = nil
        shortcutHints = MenuShortcut.Cache()
        cancelTab()
        pointerAnchor = nil
        localTextWatch.cancel()
        overlay?.model.answerConfirm(false)
        let interruptPlan = scope == .userInput && config.interruptsOnInput && planning && !takeoverPending
        planning = false
        watching = false
        overlay?.model.cancelPreview()  // nothing previewed runs after a stop
        let ids = ([inFlight] + queue.map { Optional($0) }).compactMap { $0?.cmd_id }
        queue.removeAll()
        staleSpeechCommands.removeAll()
        insertPending = false
        if scope == .escape || closed {
            let wasTalking = talk.end() != nil
            activeTaskID = nil
            invalidateSpeech()
            if wasTalking { events.cancelTalk() }
        }
        if scope == .escape {
            voice?.flush()
            escapePressed()
        }
        inFlight = nil
        busy = false
        // Do not block the UI or the Stop notification on an AX request or
        // application launch. Cleanup remains ordered before any new input.
        var completed: [String] = []
        let cleanup = DispatchWorkItem { [simulation, executor] in
            simulation.releaseAll()
            completed = executor.releaseAll()
        }
        work.async(execute: cleanup)
        let released = cleanup.wait(timeout: .now() + .milliseconds(8)) == .success ? completed : []
        guard let scope else { return }
        if interruptPlan || !ids.isEmpty || scope == .escape || !released.isEmpty {
            if scope == .userInput { takeoverPending = true }
            send(EventType.inputNack, InputNack(scope: scope, cmdIDs: ids, released: released))
            events.log("nack \(scope.rawValue) cmds=\(ids) released=\(released)")
        }
    }

    /// Release held keys and buttons if the process dies with them down.
    func installCrashRelease() {
        ClientSession.current = self
        atexit { ClientSession.current?.executor.releaseAll() }
        for sig in [SIGINT, SIGTERM, SIGHUP] {
            signal(sig) { s in
                ClientSession.current?.executor.releaseAll()
                signal(s, SIG_DFL)
                raise(s)
            }
        }
    }

    nonisolated(unsafe) static weak var current: ClientSession?
}
