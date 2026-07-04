#!/usr/bin/env bash
# Build the Anki Rust core (ankiffi) into Ankiffi.xcframework for the iOS app.
# The xcframework is gitignored (arch-specific, ~130MB), so run this once after
# cloning, and again whenever rslib/ankiffi change.
#
#   ./mobile/MeerCATApp/make_xcframework.sh
#
# Requires Xcode (not just Command Line Tools) + the iOS rust targets:
#   rustup target add aarch64-apple-ios-sim aarch64-apple-ios
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
cd "$REPO_ROOT"
export DEVELOPER_DIR="${DEVELOPER_DIR:-/Applications/Xcode.app/Contents/Developer}"
TARGET_DIR="${CARGO_TARGET_DIR:-$REPO_ROOT/target}"

echo "==> Cross-compiling ankiffi for the iOS simulator (arm64)"
cargo build -p ankiffi --target aarch64-apple-ios-sim

echo "==> Assembling headers"
mkdir -p mobile/ankiffi/include
cp mobile/MeerCAT/AnkiBridge/ankiffi.h mobile/ankiffi/include/
cp mobile/MeerCAT/AnkiBridge/module.modulemap mobile/ankiffi/include/

echo "==> Creating Ankiffi.xcframework"
rm -rf mobile/MeerCATApp/Ankiffi.xcframework
xcodebuild -create-xcframework \
  -library "$TARGET_DIR/aarch64-apple-ios-sim/debug/libankiffi.a" \
  -headers mobile/ankiffi/include \
  -output mobile/MeerCATApp/Ankiffi.xcframework

echo "==> Done. Next: (cd mobile/MeerCATApp && xcodegen generate) then open MeerCAT.xcodeproj"
# For a real device too, also build --target aarch64-apple-ios and pass a second
# -library ...aarch64-apple-ios/debug/libankiffi.a to create-xcframework.
