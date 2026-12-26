// swift-tools-version:6.0
import PackageDescription

let package = Package(
    name: "speechcli",
    platforms: [.macOS("26.0")],
    targets: [
        .executableTarget(
            name: "speechcli",
            path: "Sources/speechcli",
            exclude: ["Info.plist"],
            linkerSettings: [
                // Embed an Info.plist so the Speech framework finds a usage description if it asks.
                .unsafeFlags(["-Xlinker", "-sectcreate", "-Xlinker", "__TEXT", "-Xlinker", "__info_plist",
                              "-Xlinker", "Sources/speechcli/Info.plist"]),
            ]
        ),
    ],
    swiftLanguageModes: [.v5]
)
