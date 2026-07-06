import Foundation
import Security
import SwiftUI

// MARK: - Sync value types

/// AnkiWeb (or self-hosted) auth. `hkey` is the long-lived sync key returned by
/// login — the password is never stored. `endpoint` is nil for AnkiWeb until the
/// server redirects us to a specific shard, which we then persist and reuse.
public struct SyncCredentials: Sendable, Equatable, Codable {
    public var hkey: String
    public var endpoint: String?
    public var username: String?

    public init(hkey: String, endpoint: String? = nil, username: String? = nil) {
        self.hkey = hkey
        self.endpoint = endpoint?.isEmpty == true ? nil : endpoint
        self.username = username
    }
}

/// How to resolve a `FULL_SYNC` conflict (schema divergence on both sides).
public enum SyncConflictChoice: Sendable {
    case uploadLocal
    case downloadRemote
    case cancel
}

/// What a sync round-trip actually did.
public enum SyncResult: Sendable, Equatable {
    case noChanges
    case merged
    case fullDownloaded
    case fullUploaded
    case cancelled
}

public struct SyncOutcome: Sendable, Equatable {
    public var result: SyncResult
    public var credentials: SyncCredentials
    public init(result: SyncResult, credentials: SyncCredentials) {
        self.result = result
        self.credentials = credentials
    }
}

public enum MeerCATSyncError: Error, LocalizedError {
    case unsupported
    case notLoggedIn
    case backend(String)

    public var errorDescription: String? {
        switch self {
        case .unsupported: return "Sync isn't available in this build."
        case .notLoggedIn: return "Sign in to AnkiWeb to sync."
        case .backend(let message): return message
        }
    }
}

// MARK: - Credential storage (Keychain)

/// Persists `SyncCredentials` in the Keychain (the `hkey` is a bearer token, so
/// it does not belong in UserDefaults). Falls back silently if the Keychain is
/// unavailable so the app still runs; you'll just be asked to sign in again.
public struct SyncCredentialStore: Sendable {
    private let service: String
    private let account: String

    public init(service: String = "com.meercat.mobile.sync", account: String = "ankiweb") {
        self.service = service
        self.account = account
    }

    private var baseQuery: [String: Any] {
        [kSecClass as String: kSecClassGenericPassword,
         kSecAttrService as String: service,
         kSecAttrAccount as String: account]
    }

    public func load() -> SyncCredentials? {
        var query = baseQuery
        query[kSecReturnData as String] = true
        query[kSecMatchLimit as String] = kSecMatchLimitOne
        var item: CFTypeRef?
        guard SecItemCopyMatching(query as CFDictionary, &item) == errSecSuccess,
              let data = item as? Data,
              let creds = try? JSONDecoder().decode(SyncCredentials.self, from: data)
        else { return nil }
        return creds
    }

    public func save(_ credentials: SyncCredentials) {
        guard let data = try? JSONEncoder().encode(credentials) else { return }
        SecItemDelete(baseQuery as CFDictionary)
        var query = baseQuery
        query[kSecValueData as String] = data
        query[kSecAttrAccessible as String] = kSecAttrAccessibleAfterFirstUnlock
        SecItemAdd(query as CFDictionary, nil)
    }

    public func clear() {
        SecItemDelete(baseQuery as CFDictionary)
    }
}

// MARK: - Sync orchestration

/// Owns the sync lifecycle for the app: holds credentials, drives the backend's
/// two-way sync, coalesces frequent triggers, and surfaces conflict prompts.
/// Auto-sync happens on launch, on foreground/background transitions, and after
/// practice answers — the practical equivalent of "real time" for Anki's
/// request/response sync.
@MainActor
public final class SyncManager: ObservableObject {
    public enum Status: Equatable {
        case idle
        case syncing
        case error(String)
    }

    @Published public private(set) var status: Status = .idle
    @Published public private(set) var credentials: SyncCredentials?
    @Published public private(set) var lastSyncedAt: Date?
    /// Increments after every successful sync so views can refresh their data.
    @Published public private(set) var syncGeneration: Int = 0
    /// True while a `FULL_SYNC` conflict is awaiting the user's choice.
    @Published public var conflictPending: Bool = false
    /// Drives presentation of the sign-in sheet from anywhere in the UI.
    @Published public var presentingLogin: Bool = false

    public var isAvailable: Bool { backend.supportsSync }
    public var isLoggedIn: Bool { credentials != nil }

    /// How often the app pulls from the server while in the foreground. Short
    /// enough that changes made elsewhere (desktop/web) appear ~live.
    public var pollInterval: Duration = .seconds(3)

    private let backend: MeerCATBackend
    private let store: SyncCredentialStore
    private var inFlight = false
    private var resyncRequested = false
    private var conflictContinuation: CheckedContinuation<SyncConflictChoice, Never>?
    private var autoSyncTask: Task<Void, Never>?

    public init(backend: MeerCATBackend, store: SyncCredentialStore = SyncCredentialStore()) {
        self.backend = backend
        self.store = store
        self.credentials = backend.supportsSync ? store.load() : nil
    }

    // MARK: Auth

    public func logIn(username: String, password: String, endpoint: String?) async -> Bool {
        status = .syncing
        do {
            let creds = try await backend.syncLogin(
                username: username, password: password, endpoint: endpoint)
            persist(creds)
            status = .idle
            await sync()
            return true
        } catch {
            status = .error(message(for: error))
            return false
        }
    }

    public func logOut() {
        store.clear()
        credentials = nil
        status = .idle
        lastSyncedAt = nil
    }

    // MARK: Continuous auto-sync

    /// Begin polling the server on `pollInterval` (call when the app becomes
    /// active). Local writes still push immediately via `sync()`; this loop is
    /// what pulls in changes made on other devices without user action.
    public func startAutoSync() {
        guard isAvailable, autoSyncTask == nil else { return }
        autoSyncTask = Task { [weak self] in
            var backoff = 1
            while !Task.isCancelled {
                let ok = await self?.sync(quiet: true) ?? false
                // Exponential backoff on failure (e.g. AnkiWeb's "only one copy
                // can sync" while the other device is mid-sync), plus jitter on
                // every tick so two devices don't poll in lock-step and collide.
                backoff = ok ? 1 : min(backoff * 2, 16)
                guard let base = self?.pollInterval else { break }
                let baseSecs = Double(base.components.seconds)
                let delay = baseSecs * Double(backoff) + Double.random(in: 0...1.5)
                try? await Task.sleep(for: .seconds(delay))
            }
        }
    }

    /// Stop polling (call when the app resigns active / goes to background).
    public func stopAutoSync() {
        autoSyncTask?.cancel()
        autoSyncTask = nil
    }

    // MARK: Sync

    /// Trigger a sync. Safe to call from many places at once: a sync already in
    /// flight is coalesced into a single follow-up run when it finishes.
    /// `quiet` syncs (the background poll) don't flip the visible status or
    /// surface transient network errors, so the UI doesn't flicker every tick.
    @discardableResult
    public func sync(quiet: Bool = false) async -> Bool {
        guard isAvailable, credentials != nil else { return false }
        if inFlight {
            resyncRequested = true
            return false
        }
        inFlight = true
        defer { inFlight = false }

        var succeeded = true
        repeat {
            resyncRequested = false
            guard let creds = credentials else { break }
            if !quiet { status = .syncing }
            do {
                let outcome = try await backend.syncCollection(
                    credentials: creds, resolveConflict: { [weak self] in
                        await self?.awaitConflictChoice() ?? .cancel
                    })
                persist(outcome.credentials)
                if outcome.result != .cancelled {
                    lastSyncedAt = Date()
                    syncGeneration += 1
                }
                status = .idle
                succeeded = true
            } catch {
                // Swallow transient failures during background polling; only a
                // user-initiated sync surfaces the error banner. Report failure
                // so the auto-sync loop can back off instead of hammering.
                if !quiet { status = .error(message(for: error)) }
                resyncRequested = false
                succeeded = false
            }
        } while resyncRequested
        return succeeded
    }

    // MARK: Conflict handling

    private func awaitConflictChoice() async -> SyncConflictChoice {
        await withCheckedContinuation { continuation in
            conflictContinuation = continuation
            conflictPending = true
        }
    }

    public func resolveConflict(_ choice: SyncConflictChoice) {
        conflictPending = false
        conflictContinuation?.resume(returning: choice)
        conflictContinuation = nil
    }

    // MARK: Helpers

    private func persist(_ creds: SyncCredentials) {
        credentials = creds
        store.save(creds)
    }

    private func message(for error: Error) -> String {
        (error as? LocalizedError)?.errorDescription ?? String(describing: error)
    }
}
