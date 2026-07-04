// swift-tools-version:5.9
import PackageDescription

// MeerCAT mobile (iOS) frontend. Same data + screens as the desktop dashboard,
// rendered in SwiftUI over the SAME backend contract (the Rust `confidence`
// service). MeerCATKit is UI + models + a backend protocol with a Mock impl
// (renders real-shaped data now) and an Anki impl (wired to rslib on device,
// see README_iOS.md). Builds on macOS for verification; ship as an iOS app target.
let package = Package(
    name: "MeerCAT",
    platforms: [.macOS(.v14), .iOS(.v16)],
    products: [
        .library(name: "MeerCATKit", targets: ["MeerCATKit"]),
    ],
    targets: [
        .target(name: "MeerCATKit"),
    ]
)
