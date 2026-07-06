import SwiftUI
import WebKit

/// The daily "flashcards" stage — a native FSRS reviewer. Cards are rendered by
/// the Rust core (question/answer HTML + CSS, exactly like desktop) and shown in
/// a web view; each rating is applied through the real scheduler (FSRS + revlog),
/// so studying here moves Memory Elo and reschedules just like the desktop.
public struct FlashcardReviewView: View {
    @EnvironmentObject var model: AppModel
    @EnvironmentObject var sync: SyncManager
    @Environment(\.dismiss) private var dismiss

    let plan: StudyPlanState
    /// Called once the batch is completed (advances the day to the mini-test).
    let onFinish: () async -> Void

    @State private var cards: [Flashcard] = []
    @State private var index = 0
    @State private var showingAnswer = false
    @State private var loading = true
    @State private var busy = false

    private var focus: String {
        plan.currentFocus.isEmpty ? (plan.focusSubjects.first ?? "") : plan.currentFocus
    }

    /// The five self-report confidence options — identical to the desktop
    /// reviewer. Each maps to a 1-10 value the backend quantizes to an FSRS grade.
    private let confidenceOptions: [(label: String, value: Int, emoji: String)] = [
        ("Guess", 2, "🎲"), ("Unsure", 4, "🤔"), ("Fairly sure", 6, "🙂"),
        ("Confident", 8, "😎"), ("Certain", 10, "💯"),
    ]

    public init(plan: StudyPlanState, onFinish: @escaping () async -> Void) {
        self.plan = plan
        self.onFinish = onFinish
    }

    public var body: some View {
        NavigationStack {
            Group {
                if loading {
                    ProgressView("Loading flashcards…").padding(40)
                } else if index >= cards.count {
                    done
                } else {
                    reviewing(cards[index])
                }
            }
            .navigationTitle(focus.replacingOccurrences(of: "_", with: " ") + " flashcards")
            #if os(iOS)
            .navigationBarTitleDisplayMode(.inline)
            #endif
            .toolbar {
                ToolbarItem(placement: .cancellationAction) {
                    Button("Close") { dismiss() }
                }
            }
            .task { await load() }
        }
    }

    private var done: some View {
        VStack(spacing: 14) {
            Image(systemName: "checkmark.seal.fill").font(.system(size: 44)).foregroundStyle(.green)
            Text(cards.isEmpty ? "No flashcards due today" : "Flashcards done")
                .font(.title2.bold())
            Text("Next: today's mini-test.").foregroundStyle(.secondary)
            Button("Continue to mini-test") {
                Task { await onFinish(); dismiss() }
            }
            .buttonStyle(.borderedProminent).tint(Theme.gold)
        }.padding()
    }

    private func reviewing(_ card: Flashcard) -> some View {
        VStack(spacing: 0) {
            ProgressView(value: Double(index), total: Double(max(1, cards.count)))
                .padding(.horizontal).padding(.top, 4)
            CardWebView(html: page(showingAnswer ? card.answer : card.question, css: card.css),
                        baseURL: Self.mediaBase)
            controls
                .padding()
                .background(.thinMaterial)
        }
    }

    @ViewBuilder private var controls: some View {
        if !showingAnswer {
            Button { showingAnswer = true } label: {
                HStack { Spacer(); Text("Show answer").bold(); Spacer() }
            }
            .buttonStyle(.borderedProminent).tint(Theme.gold).controlSize(.large)
        } else {
            VStack(spacing: 8) {
                Text("How sure were you of your recall?")
                    .font(.subheadline).foregroundStyle(.secondary)
                HStack(spacing: 6) {
                    ForEach(confidenceOptions, id: \.value) { opt in
                        confidenceButton(opt.emoji, opt.label, opt.value)
                    }
                }
            }
        }
    }

    private func confidenceButton(_ emoji: String, _ label: String, _ value: Int) -> some View {
        Button { Task { await answer(value) } } label: {
            VStack(spacing: 4) {
                Text(emoji).font(.title3)
                Text(label).font(.caption.bold()).multilineTextAlignment(.center)
            }
            .frame(maxWidth: .infinity)
            .padding(.vertical, 10).padding(.horizontal, 4)
            .background(RoundedRectangle(cornerRadius: 11).fill(Color.gray.opacity(0.10)))
        }
        .buttonStyle(.plain).disabled(busy)
    }

    private func load() async {
        loading = true
        cards = (try? await model.backend.getFlashcards(
            focusSubject: focus, limit: plan.flashcards, weakSubtopics: plan.weakSubtopics,
            reviewLimit: plan.reviewCards, includeReview: plan.dayIndex > 1)) ?? []
        index = 0; showingAnswer = false; loading = false
    }

    private func answer(_ confidence: Int) async {
        guard index < cards.count else { return }
        busy = true
        try? await model.backend.answerFlashcard(cardId: cards[index].cardId, confidence: confidence)
        busy = false
        showingAnswer = false
        index += 1
        if index >= cards.count { await sync.sync() }
    }

    private func page(_ body: String, css: String) -> String {
        """
        <!doctype html><html><head>
        <meta name="viewport" content="width=device-width,initial-scale=1,maximum-scale=1">
        <style>
        \(css)
        :root{color-scheme:light dark;}
        body{font-family:-apple-system,system-ui;font-size:19px;line-height:1.5;margin:0;
             padding:20px;-webkit-text-size-adjust:100%;}
        img{max-width:100%;height:auto;}
        </style></head><body class="card">\(body)</body></html>
        """
    }

    /// The app opens its collection at Documents/collection.anki2, so media lives
    /// in Documents/collection.media — the base URL for <img> tags in cards.
    static var mediaBase: URL? {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first?
            .appendingPathComponent("collection.media")
    }
}

/// A WKWebView that renders a card's HTML. Cross-platform so MeerCATKit still
/// builds on macOS for verification.
struct CardWebView {
    let html: String
    let baseURL: URL?
}

#if os(iOS)
extension CardWebView: UIViewRepresentable {
    func makeUIView(context: Context) -> WKWebView {
        let web = WKWebView()
        web.isOpaque = false
        web.backgroundColor = .clear
        return web
    }
    func updateUIView(_ web: WKWebView, context: Context) {
        web.loadHTMLString(html, baseURL: baseURL)
    }
}
#elseif os(macOS)
extension CardWebView: NSViewRepresentable {
    func makeNSView(context: Context) -> WKWebView { WKWebView() }
    func updateNSView(_ web: WKWebView, context: Context) {
        web.loadHTMLString(html, baseURL: baseURL)
    }
}
#endif
