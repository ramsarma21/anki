// swift-tools-version: 5.9
// One-click iOS app wrapper around MeerCATKit. Open this folder in Xcode
// (File > Open > select MeerCATApp.swiftpm), choose an iOS Simulator in the
// scheme bar, and press Run (Cmd-R). Runs on MockBackend (real-shaped data);
// no Rust/xcframework needed to see the UI.
import AppleProductTypes
import PackageDescription

let package = Package(
    name: "MeerCATMobile",
    platforms: [
        .iOS("16.0")
    ],
    products: [
        .iOSApplication(
            name: "MeerCAT",
            targets: ["AppModule"],
            bundleIdentifier: "com.meercat.mobile",
            teamIdentifier: "",
            displayVersion: "1.0",
            bundleVersion: "1",
            appIcon: .placeholder(icon: .book),
            accentColor: .presetColor(.teal),
            supportedDeviceFamilies: [
                .pad,
                .phone
            ],
            supportedInterfaceOrientations: [
                .portrait,
                .landscapeRight,
                .landscapeLeft
            ]
        )
    ],
    dependencies: [
        .package(path: "../MeerCAT")
    ],
    targets: [
        .executableTarget(
            name: "AppModule",
            dependencies: [
                .product(name: "MeerCATKit", package: "MeerCAT")
            ],
            path: "Sources"
        )
    ]
)
