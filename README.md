# RECON·LAB — Reconstrucción 3D en Mac (Apple Silicon)

Suite local de reconstrucción 3D con web propia: **Object Capture** (fotos →
malla), **Brush** (fotos → gaussian splatting), **SHARP** (1 foto → splat con
IA) y **COLMAP** (poses), más visor 3D integrado, extracción de fotogramas de
vídeo y soporte RAW (CR3/ARW/NEF…). Todo corre en local, sin nube.

## Instalación (lo que este repo no incluye)

El repo trae el código (servidor web + CLIs Swift); los binarios y datos se
instalan aparte:

```bash
# 1. Brush (binario oficial aarch64) → carpeta ./brush/
#    https://github.com/ArthurBrussee/brush/releases  (descomprimir y renombrar a brush_app)
#    xattr -dr com.apple.quarantine brush/brush_app

# 2. CLIs de Object Capture (Xcode/CLT necesarios)
cd photogrammetry-cli && swift build -c release && cd ..

# 3. COLMAP y ffmpeg
brew install colmap ffmpeg

# 4. SHARP (opcional, ~3 GB con modelo) → carpeta ./sharp/
git clone --depth 1 https://github.com/apple/ml-sharp sharp
python3.13 -m venv sharp/venv && sharp/venv/bin/pip install -r sharp/requirements.txt

# 5. Arrancar la web
python3 webapp/server.py     # → http://127.0.0.1:8777
```

Opcional: servicio launchd con prioridad interactiva (arranque automático) —
crear `~/Library/LaunchAgents/com.reconlab.server.plist` apuntando a
`webapp/server.py` con `ProcessType: Interactive` y cargarlo con
`launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.reconlab.server.plist`.

## Créditos y licencias de terceros

Este repositorio solo contiene código propio (servidor web + CLIs Swift).
**No redistribuye** ninguno de los proyectos siguientes: cada uno se instala
desde su origen y conserva su licencia:

| Componente | Autor | Licencia | Uso aquí |
|---|---|---|---|
| [Brush](https://github.com/ArthurBrussee/brush) | Arthur Brussee | Apache 2.0 | entrenamiento y visor de gaussian splatting |
| [SHARP](https://github.com/apple/ml-sharp) (código) | Apple Inc. | Apple Sample Code License | splat monofoto |
| [SHARP](https://github.com/apple/ml-sharp) (pesos del modelo) | Apple Inc. | **Apple ML Research Model License — solo investigación, no uso comercial** | descargados en el primer uso |
| [COLMAP](https://colmap.github.io/) | Schönberger et al. | BSD | cálculo de poses de cámara |
| [ffmpeg](https://ffmpeg.org/) | FFmpeg team | LGPL/GPL | vídeo → fotogramas |
| Object Capture / RealityKit y ModelIO | Apple Inc. | frameworks del sistema macOS | fotogrametría y conversión USDZ |
| [three.js](https://threejs.org/) | mrdoob et al. | MIT | visor de mallas (CDN) |
| [gaussian-splats-3d](https://github.com/mkkellogg/GaussianSplats3D) | Mark Kellogg | MIT | visor de splats (CDN) |

Los datasets de demo (Apple Rock36, AliceVision monstree/buddha, Agisoft
Witcher, MipNeRF-360) se descargan de sus fuentes originales y son para
uso de prueba/investigación según los términos de cada autor.

## 🌐 Web local (la forma fácil)

```bash
python3 webapp/server.py
# → abrir http://127.0.0.1:8777
```

**RECON·LAB**: crea un proyecto, arrastra tus propias fotos (JPG/PNG/HEIC) y
lanza cualquiera de los dos flujos con un clic:

- **Object Capture → malla** (`.usdz`/`.obj`), con todas las opciones de la API
  (detalle custom, orden, sensibilidad, máscara).
- **Brush → splats** (`.ply`): convierte HEIC automáticamente, calcula poses
  con COLMAP y entrena en Metal, todo en cadena.
- **SHARP → splat desde 1 foto** (`.ply`): la IA open source de Apple
  (instalada en `sharp/`, PyTorch/MPS); elige la foto visualmente en la galería.

Incluye además:

- **Visor 3D integrado**: mallas (`.obj`/`.usdz`, con conversión automática
  USDZ→OBJ vía ModelIO) con three.js, y splats `.ply` renderizados como
  Gaussian Splatting real en el navegador. Órbita con el ratón y **vuelo estilo
  Unity** (botón derecho + WASD, Q/E baja/sube, Shift turbo).
- **Galería de fotos** por proyecto (miniaturas vía `sips`, HEIC incluido),
  **trabajos numerados** (#N) enlazados a sus modelos, ejecución de ambos
  motores **en paralelo** y botón **■ detener** por trabajo.
- **Botones de preset demo** (fotos en `demos/`): *roca* (36, Apple), *peluche*
  (41, AliceVision), *figura witcher* (80, Agisoft, plato giratorio), *estatua
  buda* (68, AliceVision) y tres habitaciones de MipNeRF-360 con poses COLMAP
  precalculadas (*sala* 311, *cocina* 279, *encimera* 240 — Brush entrena
  directo sin COLMAP).
- **Página de ayuda** (botón `?`): guía completa de uso y consejos de captura.

La página muestra progreso y log en vivo, y cada modelo generado tiene botones
de *ver 3D*, *vista previa* (QuickLook), *abrir en Brush* y *Finder*. Las fotos
y resultados quedan en `captures/<proyecto>/`.

---

Dos herramientas instaladas y verificadas en este proyecto:

| Herramienta | Qué produce | Cuándo usarla |
|---|---|---|
| **Brush** (`./brush/brush_app`) | Gaussian Splatting (`.ply` de splats) | Escenas navegables foto-realistas |
| **photogrammetry** (`./photogrammetry-cli/.build/release/photogrammetry`) | Malla texturizada (`.usdz` / `.obj`) | Objetos para Blender, RealityKit, motores 3D |

---

## Brush v0.3.0 (Gaussian Splatting)

Binario: `./brush/brush_app` (release oficial aarch64-apple-darwin).

### Uso

```bash
# GUI: abrir el visor y cargar dataset desde la interfaz
./brush/brush_app

# Entrenar desde terminal con visor en vivo
./brush/brush_app --with-viewer ./datasets/mi_escena

# Entrenar headless y exportar splat .ply
./brush/brush_app --total-steps 30000 \
    --export-every 5000 --export-path ./salida ./datasets/mi_escena

# Ver un .ply de splats ya entrenado
./brush/brush_app ./salida/export_30000.ply
```

`--help` lista todas las opciones (learning rates, resolución máxima, etc.).

### Preparar un dataset propio

Brush necesita imágenes **con poses de cámara**: formato COLMAP o Nerfstudio
(`transforms.json`). Para fotos/vídeo propios, generar poses con COLMAP:

```bash
brew install colmap
# flujo típico: feature extraction → matching → mapper → carpeta sparse/ + images/
colmap automatic_reconstructor --workspace_path ./mi_escena --image_path ./mi_escena/images
```

Luego pasar la carpeta del workspace a Brush.

Dataset de prueba incluido: `./datasets/hotdog` (NeRF synthetic, formato
Nerfstudio). Verificado con 300 pasos → `./datasets/hotdog_out/export_300.ply`.

---

## photogrammetry (Apple Object Capture)

CLI en Swift sobre `PhotogrammetrySession` (RealityKit). Fuente en
`./photogrammetry-cli/`.

### Uso

```bash
# photogrammetry <carpeta-fotos> <salida.usdz|.obj> [preview|reduced|medium|full|raw]
./photogrammetry-cli/.build/release/photogrammetry ./fotos ./modelo.usdz full

# Salida OBJ para editar en Blender
./photogrammetry-cli/.build/release/photogrammetry ./fotos ./modelo.obj full

# Ver el resultado
qlmanage -p modelo.usdz    # o doble clic en Finder
```

Niveles de detalle: `preview` (rápido, para probar) < `reduced` < `medium` <
`full` (mejor calidad) < `raw` (máxima geometría, para postproceso).

Recompilar si se edita el código:

```bash
cd photogrammetry-cli && swift build -c release
```

Set de fotos de prueba incluido: `./datasets/rock36` (36 HEIC del sample
oficial de Apple). Modelo verificado: `./datasets/rock36_model.usdz`.

### Consejos de captura

- 30–100+ fotos rodeando el objeto, solapamiento ~70%, varias alturas.
- Luz difusa y uniforme; evitar reflejos, transparencias y superficies brillantes.
- El objeto quieto, se mueve la cámara. Fondo con textura ayuda.
- Acepta JPG/PNG/HEIC; las fotos de iPhone con profundidad mejoran la escala.

### Flujo recomendado

1. Fotografiar el objeto/escena (mismos consejos para ambas herramientas).
2. **Objeto → malla**: `photogrammetry` directo sobre la carpeta de fotos.
3. **Escena → splats**: COLMAP para poses → Brush para entrenar → `.ply`.
