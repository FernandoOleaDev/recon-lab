import Foundation
import ModelIO

// Uso: usdz2obj <entrada.usdz> <salida.obj>
// Conversión con ModelIO para poder ver mallas USDZ en el visor web.

let args = CommandLine.arguments
guard args.count == 3 else {
    print("Uso: usdz2obj <entrada.usdz> <salida.obj>")
    exit(1)
}

let input = URL(fileURLWithPath: args[1])
let output = URL(fileURLWithPath: args[2])

guard MDLAsset.canImportFileExtension(input.pathExtension) else {
    print("❌ ModelIO no puede importar .\(input.pathExtension)")
    exit(1)
}

let asset = MDLAsset(url: input)
asset.loadTextures()

do {
    try asset.export(to: output)
    print("✅ \(output.path)")
} catch {
    print("❌ Error: \(error)")
    exit(1)
}
