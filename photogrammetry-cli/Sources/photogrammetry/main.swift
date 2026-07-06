import Foundation
import RealityKit

// Sin buffer: que el progreso llegue línea a línea aunque stdout sea una tubería
setbuf(stdout, nil)

let usage = """
Uso: photogrammetry <carpeta-fotos> <salida.usdz|.obj> [detalle] [opciones]

  detalle: preview | reduced | medium | full | raw | custom   (por defecto: full)

Opciones de configuración:
  --ordering    unordered | sequential   (secuencial acelera si las fotos van en orden)
  --sensitivity normal | high            (high: objetos lisos/poca textura, más lento)
  --masking     on | off                 (separar objeto del fondo; off para escenas)

Opciones del detalle "custom" (macOS 14+):
  --max-polygons  N                      (límite de polígonos de la malla)
  --texture-size  1024|2048|4096|8192|16384
  --texture-maps  lista separada por comas: diffuse,normal,roughness,displacement,ao
"""

func fail(_ msg: String) -> Never {
    print(msg)
    exit(1)
}

// --- parseo de argumentos -------------------------------------------------
var positional: [String] = []
var opts: [String: String] = [:]
var rest = Array(CommandLine.arguments.dropFirst())
var i = 0
while i < rest.count {
    let a = rest[i]
    if a.hasPrefix("--") {
        let key = String(a.dropFirst(2))
        guard i + 1 < rest.count else { fail("Falta el valor de --\(key)\n\n\(usage)") }
        opts[key] = rest[i + 1]
        i += 2
    } else {
        positional.append(a)
        i += 1
    }
}
guard positional.count >= 2 else { fail(usage) }

let inputURL = URL(fileURLWithPath: positional[0], isDirectory: true)
let outputURL = URL(fileURLWithPath: positional[1])
let detailStr = positional.count > 2 ? positional[2] : (opts["detail"] ?? "full")

guard PhotogrammetrySession.isSupported else {
    fail("Error: este Mac no soporta Object Capture.")
}

// --- configuración de la sesión --------------------------------------------
var config = PhotogrammetrySession.Configuration()

switch opts["ordering"] ?? "unordered" {
case "sequential": config.sampleOrdering = .sequential
case "unordered":  config.sampleOrdering = .unordered
default: fail("--ordering debe ser unordered o sequential")
}

switch opts["sensitivity"] ?? "normal" {
case "high":   config.featureSensitivity = .high
case "normal": config.featureSensitivity = .normal
default: fail("--sensitivity debe ser normal o high")
}

switch opts["masking"] ?? "on" {
case "on":  config.isObjectMaskingEnabled = true
case "off": config.isObjectMaskingEnabled = false
default: fail("--masking debe ser on u off")
}

// --- nivel de detalle -------------------------------------------------------
let detailMap: [String: PhotogrammetrySession.Request.Detail] = [
    "preview": .preview, "reduced": .reduced, "medium": .medium,
    "full": .full, "raw": .raw,
]
var detail: PhotogrammetrySession.Request.Detail

if detailStr == "custom" {
    guard #available(macOS 14.0, *) else { fail("El detalle custom requiere macOS 14+") }
    var spec = PhotogrammetrySession.Configuration.CustomDetailSpecification()
    if let mp = opts["max-polygons"].flatMap({ UInt($0) }) {
        spec.maximumPolygonCount = mp
    }
    if let ts = opts["texture-size"] {
        let dims: [String: PhotogrammetrySession.Configuration.CustomDetailSpecification.TextureDimension] = [
            "1024": .oneK, "2048": .twoK, "4096": .fourK,
            "8192": .eightK, "16384": .sixteenK,
        ]
        guard let d = dims[ts] else { fail("--texture-size debe ser 1024/2048/4096/8192/16384") }
        spec.maximumTextureDimension = d
    }
    if let maps = opts["texture-maps"] {
        var set: PhotogrammetrySession.Configuration.CustomDetailSpecification.TextureMapOutputs = []
        for m in maps.split(separator: ",") {
            switch m {
            case "diffuse":      set.insert(.diffuseColor)
            case "normal":       set.insert(.normal)
            case "roughness":    set.insert(.roughness)
            case "displacement": set.insert(.displacement)
            case "ao":           set.insert(.ambientOcclusion)
            default: fail("Mapa de textura desconocido: \(m)")
            }
        }
        spec.outputTextureMaps = set
    }
    config.customDetailSpecification = spec
    detail = .custom
} else {
    guard let d = detailMap[detailStr] else { fail("Detalle no válido: \(detailStr)\n\n\(usage)") }
    detail = d
}

print("Configuración: detalle=\(detailStr) ordering=\(opts["ordering"] ?? "unordered") "
    + "sensitivity=\(opts["sensitivity"] ?? "normal") masking=\(opts["masking"] ?? "on")")

// --- sesión -----------------------------------------------------------------
let session = try PhotogrammetrySession(input: inputURL, configuration: config)

Task {
    do {
        for try await output in session.outputs {
            switch output {
            case .requestProgress(_, let fraction):
                print(String(format: "Progreso: %.0f%%", fraction * 100))
            case .requestComplete(_, .modelFile(let url)):
                print("✅ Modelo generado: \(url.path)")
                exit(0)
            case .requestError(_, let error):
                print("❌ Error: \(error)")
                exit(1)
            case .processingComplete:
                exit(0)
            default:
                break
            }
        }
    } catch {
        print("❌ Error: \(error)")
        exit(1)
    }
}

try session.process(requests: [.modelFile(url: outputURL, detail: detail)])
RunLoop.main.run()
