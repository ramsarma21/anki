import SwiftUI

// Text-field tweaks that only exist on iOS; kept behind a guard so MeerCATKit
// still builds on macOS for verification.
private extension View {
    @ViewBuilder func syncFieldStyle(email: Bool = false) -> some View {
        #if os(iOS)
        self.textInputAutocapitalization(.never)
            .autocorrectionDisabled(true)
            .keyboardType(email ? .emailAddress : .default)
        #else
        self.autocorrectionDisabled(true)
        #endif
    }
}

/// AnkiWeb sign-in. The password is exchanged for a sync key by the backend and
/// discarded; only the key is stored (in the Keychain).
public struct SyncLoginView: View {
    @EnvironmentObject var sync: SyncManager
    @Environment(\.dismiss) private var dismiss
    @State private var username = ""
    @State private var password = ""
    @State private var endpoint = ""
    @State private var busy = false
    @State private var error: String?

    public init() {}

    public var body: some View {
        NavigationStack {
            Form {
                Section {
                    TextField("AnkiWeb email", text: $username).syncFieldStyle(email: true)
                    SecureField("Password", text: $password)
                } header: {
                    Text("AnkiWeb")
                } footer: {
                    Text("Your password is exchanged for a sync key and never stored.")
                }
                Section {
                    TextField("Custom sync server (optional)", text: $endpoint).syncFieldStyle()
                } footer: {
                    Text("Leave blank to use AnkiWeb.")
                }
                if let error {
                    Text(error).font(.footnote).foregroundStyle(.red)
                }
            }
            .navigationTitle("Sign in to sync")
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Cancel") { dismiss() }
                }
                ToolbarItem(placement: .confirmationAction) {
                    Button("Sign in") { Task { await signIn() } }
                        .disabled(busy || username.isEmpty || password.isEmpty)
                }
            }
            .overlay { if busy { ProgressView().controlSize(.large) } }
        }
    }

    private func signIn() async {
        busy = true
        error = nil
        let ok = await sync.logIn(username: username, password: password,
                                  endpoint: endpoint.isEmpty ? nil : endpoint)
        busy = false
        if ok {
            dismiss()
        } else if case let .error(message) = sync.status {
            error = message
        }
    }
}

/// Compact sync control for a navigation bar: a spinner while syncing, a refresh
/// glyph when signed in, or a sign-in glyph when not.
public struct SyncStatusButton: View {
    @EnvironmentObject var sync: SyncManager

    public init() {}

    public var body: some View {
        if sync.isAvailable {
            Button(action: act) {
                switch sync.status {
                case .syncing: ProgressView()
                case .error: Image(systemName: "exclamationmark.arrow.triangle.2.circlepath")
                    .foregroundStyle(.red)
                case .idle: Image(systemName: sync.isLoggedIn
                    ? "arrow.triangle.2.circlepath" : "person.crop.circle.badge.plus")
                }
            }
            .disabled(sync.status == .syncing)
        }
    }

    private func act() {
        if sync.isLoggedIn {
            Task { await sync.sync() }
        } else {
            sync.presentingLogin = true
        }
    }
}

/// Full-width status/CTA shown atop the dashboard: prompts sign-in when logged
/// out, otherwise reports last-sync / syncing / error with a retry.
public struct SyncBanner: View {
    @EnvironmentObject var sync: SyncManager

    public init() {}

    public var body: some View {
        if sync.isAvailable {
            content
                .frame(maxWidth: .infinity, alignment: .leading)
                .padding(12)
                .background(RoundedRectangle(cornerRadius: 12).fill(background))
        }
    }

    @ViewBuilder private var content: some View {
        if !sync.isLoggedIn {
            HStack {
                Label("Not syncing", systemImage: "icloud.slash")
                    .font(.subheadline)
                Spacer()
                Button("Sign in") { sync.presentingLogin = true }
                    .font(.subheadline.bold())
            }
        } else {
            switch sync.status {
            case .syncing:
                Label { Text("Syncing…") } icon: { ProgressView() }
                    .font(.subheadline).foregroundStyle(.secondary)
            case .error(let message):
                HStack {
                    Label(message, systemImage: "exclamationmark.icloud")
                        .font(.footnote).foregroundStyle(.red).lineLimit(2)
                    Spacer()
                    Button("Retry") { Task { await sync.sync() } }.font(.footnote.bold())
                }
            case .idle:
                HStack(spacing: 8) {
                    LiveDot()
                    VStack(alignment: .leading, spacing: 1) {
                        Text("Live sync on").font(.subheadline.weight(.medium))
                        Text(lastSyncedText).font(.caption2).foregroundStyle(.secondary)
                    }
                    Spacer()
                    Button("Sync now") { Task { await sync.sync() } }.font(.subheadline)
                }
            }
        }
    }

    private var background: Color {
        if case .error = sync.status { return Color.red.opacity(0.08) }
        return Color.gray.opacity(0.08)
    }

    private var lastSyncedText: String {
        guard let date = sync.lastSyncedAt else { return "Connecting…" }
        let formatter = RelativeDateTimeFormatter()
        formatter.unitsStyle = .abbreviated
        return "Updated " + formatter.localizedString(for: date, relativeTo: Date())
    }
}

/// A small green dot that gently pulses to signal a live connection.
private struct LiveDot: View {
    @State private var on = false
    var body: some View {
        Circle()
            .fill(Color.green)
            .frame(width: 9, height: 9)
            .opacity(on ? 1 : 0.35)
            .animation(.easeInOut(duration: 1).repeatForever(autoreverses: true), value: on)
            .onAppear { on = true }
    }
}
