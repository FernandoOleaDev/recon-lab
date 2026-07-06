# Setup: Reconstrucción 3D en Mac M4 Pro — Brush + Apple Object Capture

> **Instrucciones para Claude Code**: Este documento describe dos herramientas de
> reconstrucción 3D que hay que instalar y dejar funcionando en este Mac
> (Apple Silicon M4 Pro, macOS 15+). Sigue los pasos en orden, verifica cada
> parte antes de pasar a la siguiente, y al final deja un resumen de cómo usar
> cada herramienta. Todo se instala en la carpeta de este proyecto (o donde
> indique el usuario), NO requiere GPU NVIDIA ni CUDA.

---

## Contexto

- **Objetivo**: reconstruir escenas/objetos 3D a partir de fotos o vídeo.
- **Brush** → Gaussian Splatting: escenas 3D navegables foto-realistas (no malla).
- **Object Capture (Apple)** → Fotogrametría nativa de macOS: mallas 3D
  texturizadas (USDZ/OBJ) exportables a Blender, RealityKit, motores 3D, etc.
- Ambas corren nativamente en Apple Silicon (Metal / Neural Engine).

---

## Parte 1 — Brush (Gaussian Splatting)

Repo: https://github.com/ArthurBrussee/brush
Motor de reconstrucción 3D en Rust + WebGPU (Burn). Entrena y visualiza splats
nativamente en macOS con visor integrado en tiempo real.

### 1.1 Instalación

Opción A (preferida) — binario precompilado:
1. Ir a https://github.com/ArthurBrussee/brush/releases
2. Descargar el asset para macOS (aarch64/Apple Silicon) de la última release.
3. Descomprimir, mover el binario/app a la carpeta del proyecto (p. ej. `./brush/`).
4. Si macOS bloquea el binario por Gatekeeper: `xattr -dr com.apple.quarantine <ruta>`.

Opción B — compilar desde código (si no hay release para macOS ARM):
```bash
# Requiere Rust: instalar con rustup si no está (verificar con: cargo --version)
curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs | sh   # solo si falta
git clone https://github.com/ArthurBrussee/brush
cd brush
cargo build --release
# Binario en target/release/
```

### 1.2 Verificación

- Lanzar la app/binario: debe abrirse el visor.
- Probar con un dataset de ejemplo: Brush acepta datasets tipo COLMAP o
  Nerfstudio, y también archivos .ply de splats ya entrenados para visualizar.
  El README enlaza datasets de prueba (p. ej. escenas de MipNeRF-360).
- Confirmar que el entrenamiento arranca y se ve la escena refinándose en vivo.

### 1.3 Flujo de uso (documentarlo para el usuario)

1. Grabar vídeo o fotos de la escena (mucho solapamiento, movimiento lento).
2. Obtener poses de cámara con COLMAP (`brew install colmap`) si Brush no las
   calcula solo — revisar el README actual, la ingesta de datos evoluciona.
3. Cargar el dataset en Brush → entrenar → exportar/visualizar el .ply.

---

## Parte 2 — Object Capture CLI (fotogrametría nativa de Apple)

API: `PhotogrammetrySession` (RealityKit, macOS 12+; OBJ export desde macOS 14).
Convierte una carpeta de fotos en una malla 3D texturizada. No hay app oficial
de Apple con GUI: hay que compilar una CLI pequeña en Swift (~40 líneas).

### 2.1 Requisitos

- Xcode o Command Line Tools instalados (`xcode-select -p` para verificar;
  si falta: `xcode-select --install`).
- Swift 5.9+ (`swift --version`).

### 2.2 Crear la CLI

Crear un paquete Swift en la carpeta del proyecto:

```bash
mkdir photogrammetry-cli && cd photogrammetry-cli
swift package init --type executable --name photogrammetry
```

Contenido de `Sources/photogrammetry/main.swift`:

```swift
import Foundation
import RealityKit

// Uso: photogrammetry <carpeta-fotos> <salida.usdz|salida.obj> [detalle]
// detalle: preview | reduced | medium | full | raw  (por defecto: full)

let args = CommandLine.arguments
guard args.count >= 3 else {
    print("Uso: photogrammetry <carpeta-fotos> <salida.usdz|.obj> [preview|reduced|medium|full|raw]")
    exit(1)
}

let inputURL = URL(fileURLWithPath: args[1], isDirectory: true)
let outputURL = URL(fileURLWithPath: args[2])

let detailMap: [String: PhotogrammetrySession.Request.Detail] = [
    "preview": .preview, "reduced": .reduced, "medium": .medium,
    "full": .full, "raw": .raw
]
let detail = args.count > 3 ? (detailMap[args[3]] ?? .full) : .full

guard PhotogrammetrySession.isSupported else {
    print("Error: este Mac no soporta Object Capture.")
    exit(1)
}

let session = try PhotogrammetrySession(input: inputURL)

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
```

En `Package.swift`, asegurar plataforma mínima:

```swift
// dentro de Package(...)
platforms: [.macOS(.v14)],
```

### 2.3 Compilar y verificar

```bash
swift build -c release
# Binario en .build/release/photogrammetry
```

Prueba end-to-end:
1. Conseguir un set de fotos de prueba (30+ fotos de un objeto rodeándolo).
   Apple publica sets de ejemplo en la documentación de Object Capture
   (buscar "Object Capture sample data" en developer.apple.com), o pedir al
   usuario una carpeta de fotos propia.
2. `./.build/release/photogrammetry ./fotos ./modelo.usdz full`
3. Verificar que `modelo.usdz` se abre con QuickLook (`qlmanage -p modelo.usdz`
   o doble clic) y muestra la malla texturizada.
4. Probar también salida `.obj` si el usuario quiere editar en Blender.

### 2.4 Consejos de captura (incluir en el resumen final al usuario)

- 30–100+ fotos, solapamiento ~70%, varias alturas, rodeando el objeto.
- Luz difusa y uniforme; evitar reflejos, transparencias y superficies brillantes.
- El objeto quieto, se mueve la cámara. Fondo con textura ayuda.
- `detail full` = mejor calidad; `raw` para postproceso; `preview` para pruebas rápidas.

---

## Entregable final

Al terminar, dejar en el proyecto:
1. Brush instalado y verificado (anotar versión y ruta).
2. CLI `photogrammetry` compilada y verificada con un modelo de prueba.
3. Un `README.md` breve con los comandos de uso diario de ambas herramientas
   y los consejos de captura.
