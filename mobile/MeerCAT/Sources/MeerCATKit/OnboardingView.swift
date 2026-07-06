import SwiftUI

/// First-run onboarding — mirrors the desktop web flow: capture the exam date and
/// target/current score, which build the adaptive study plan. Saving a first-ever
/// profile clears any prior progress (clean slate), handled by the backend.
public struct OnboardingView: View {
    @EnvironmentObject var model: AppModel
    @State private var examDate = Calendar.current.date(byAdding: .day, value: 90, to: Date()) ?? Date()
    @State private var desired = 515
    @State private var current = ""
    @State private var busy = false

    public init() {}

    public var body: some View {
        NavigationStack {
            Form {
                Section {
                    Text("Two quick things to build your study plan. You can change these "
                         + "anytime.")
                        .font(.subheadline).foregroundStyle(.secondary)
                }
                Section("When is your MCAT?") {
                    DatePicker("Exam date", selection: $examDate,
                               in: Date()..., displayedComponents: .date)
                }
                Section("Target score") {
                    Stepper(value: $desired, in: 472...528) {
                        HStack {
                            Text("Target")
                            Spacer()
                            Text("\(desired)").bold().foregroundStyle(Theme.gold)
                        }
                    }
                }
                Section("Current / recent score (optional)") {
                    TextField("e.g. 505", text: $current)
                        #if os(iOS)
                        .keyboardType(.numberPad)
                        #endif
                }
                Section {
                    Button {
                        Task { await save() }
                    } label: {
                        HStack {
                            Spacer()
                            Text(busy ? "Saving…" : "Start my plan").bold()
                            Spacer()
                        }
                    }
                    .disabled(busy)
                }
            }
            .navigationTitle("Welcome to MeerCAT")
        }
    }

    private func save() async {
        busy = true
        let fmt = DateFormatter()
        fmt.locale = Locale(identifier: "en_US_POSIX")
        fmt.dateFormat = "yyyy-MM-dd"
        let iso = fmt.string(from: examDate)
        await model.saveProfile(examDate: iso, desired: desired, current: Int(current) ?? 0)
        busy = false
    }
}
