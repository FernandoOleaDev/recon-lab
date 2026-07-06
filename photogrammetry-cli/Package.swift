// swift-tools-version:6.0
import PackageDescription

let package = Package(
    name: "photogrammetry",
    platforms: [.macOS(.v15)],
    targets: [
        .executableTarget(name: "photogrammetry"),
        .executableTarget(name: "usdz2obj")
    ]
)
