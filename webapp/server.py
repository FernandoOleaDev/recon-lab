#!/usr/bin/env python3
"""Servidor local para lanzar trabajos de reconstrucción 3D.

Sin dependencias: solo stdlib. Sirve webapp/index.html y expone una API
JSON para subir fotos, lanzar Object Capture / COLMAP+Brush y consultar
el estado de los trabajos.
"""

import json
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.parse
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
WEBAPP = Path(__file__).resolve().parent
CAPTURES = BASE / "captures"
BRUSH = BASE / "brush" / "brush_app"
PHOTOGRAMMETRY = BASE / "photogrammetry-cli" / ".build" / "release" / "photogrammetry"
USDZ2OBJ = BASE / "photogrammetry-cli" / ".build" / "release" / "usdz2obj"
SHARP = BASE / "sharp" / "venv" / "bin" / "sharp"

MIME = {
    ".ply": "application/octet-stream", ".obj": "text/plain",
    ".mtl": "text/plain", ".usdz": "model/vnd.usdz+zip",
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
}

PORT = 8777
DEMOS = {
    # kind -> (nombre de proyecto, carpeta de fotos origen, sparse COLMAP opcional)
    "objeto": ("demo-objeto-roca", BASE / "datasets" / "rock36", None),
    "habitacion": ("demo-habitacion", BASE / "demos" / "habitacion" / "photos",
                   BASE / "demos" / "habitacion" / "sparse"),
    "peluche": ("demo-juguete-peluche", BASE / "demos" / "juguete-peluche", None),
    "figura": ("demo-figura-witcher", BASE / "demos" / "figura-witcher", None),
    "buda": ("demo-estatua-buda", BASE / "demos" / "estatua-buda", None),
    "cocina": ("demo-habitacion-cocina", BASE / "demos" / "habitacion-kitchen" / "photos",
               BASE / "demos" / "habitacion-kitchen" / "sparse"),
    "encimera": ("demo-habitacion-encimera", BASE / "demos" / "habitacion-counter" / "photos",
                 BASE / "demos" / "habitacion-counter" / "sparse"),
}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".tif", ".tiff", ".dng", ".bmp",
              ".cr3", ".cr2", ".arw", ".nef", ".raf", ".orf", ".rw2"}  # RAW vía Image I/O
# formatos que COLMAP/SHARP no leen: se convierten a JPG con sips
CONVERT_EXTS = {".heic", ".heif", ".dng", ".cr3", ".cr2", ".arw", ".nef", ".raf", ".orf", ".rw2"}
# RAW de cámara: Object Capture tampoco los acepta (solo JPEG/HEIC/PNG/TIFF)
RAW_EXTS = {".dng", ".cr3", ".cr2", ".arw", ".nef", ".raf", ".orf", ".rw2"}
VIDEO_EXTS = {".mp4", ".mov", ".m4v", ".avi", ".mkv", ".webm"}
RESULT_EXTS = {".usdz", ".obj", ".ply"}

jobs = {}       # id -> dict
jobs_lock = threading.Lock()

# Registro persistente: numeración incremental de trabajos y qué trabajo
# generó cada modelo (sobrevive a reinicios del servidor).
REGISTRY = CAPTURES / ".registry.json"
reg_lock = threading.Lock()


def _load_reg():
    try:
        return json.loads(REGISTRY.read_text())
    except Exception:
        return {"counter": 0, "results": {}}


# Preferencias del visor por modelo (orientación + centro de rotación)
VIEWPREFS = CAPTURES / ".viewprefs.json"
prefs_lock = threading.Lock()


def _load_prefs():
    try:
        return json.loads(VIEWPREFS.read_text())
    except Exception:
        return {}


def save_viewpref(path, pref):
    with prefs_lock:
        prefs = _load_prefs()
        prefs[path] = pref
        VIEWPREFS.write_text(json.dumps(prefs, indent=1))


def next_job_num():
    with reg_lock:
        reg = _load_reg()
        reg["counter"] += 1
        REGISTRY.write_text(json.dumps(reg, indent=1))
        return reg["counter"]


def record_result(job):
    if not job.get("result"):
        return
    with reg_lock:
        reg = _load_reg()
        reg["results"][job["result"]] = {
            "num": job["num"], "title": job["title"], "project": job["project"],
        }
        REGISTRY.write_text(json.dumps(reg, indent=1))


# Estado del sistema (CPU/RAM/disco), refrescado por un hilo cada ~3 s
SYS = {"cpu": None, "mem_used": None, "mem_total": None, "disk_free": None}


def _to_mb(num, unit):
    return int(num) * (1024 if unit == "G" else 1)


def sys_monitor():
    while True:
        try:
            out = subprocess.run(
                ["top", "-l", "1", "-n", "0"],
                capture_output=True, text=True, timeout=15,
            ).stdout
            m = re.search(r"CPU usage:.*?([\d.]+)% idle", out)
            if m:
                SYS["cpu"] = round(100 - float(m.group(1)), 1)
            # RAM real (estilo Monitor de Actividad): total menos libre+caché
            # recuperable. El "used" de top cuenta la caché de archivos y por
            # eso siempre parece llena.
            vm = subprocess.run(["vm_stat"], capture_output=True, text=True,
                                timeout=10).stdout
            mp = re.search(r"page size of (\d+)", vm)
            page = int(mp.group(1)) if mp else 16384
            pages = {}
            for l in vm.splitlines():
                mp2 = re.match(r'"?([A-Za-z][\w -]*?)"?:\s+(\d+)\.?\s*$', l)
                if mp2:
                    pages[mp2.group(1)] = int(mp2.group(2))
            total = int(subprocess.run(["sysctl", "-n", "hw.memsize"],
                                       capture_output=True, text=True,
                                       timeout=10).stdout)
            reclaimable = (pages.get("Pages free", 0)
                           + pages.get("Pages inactive", 0)
                           + pages.get("Pages purgeable", 0)
                           + pages.get("Pages speculative", 0)) * page
            SYS["mem_total"] = total // (1024 * 1024)
            SYS["mem_used"] = max(0, total - reclaimable) // (1024 * 1024)
            SYS["disk_free"] = shutil.disk_usage(str(BASE)).free
        except Exception:
            pass
        time.sleep(3)


def _brew_bin(name):
    p = shutil.which(name)
    if p:
        return p
    hb = Path("/opt/homebrew/bin") / name
    return str(hb) if hb.exists() else None


def colmap_bin():
    return _brew_bin("colmap")


def new_job(title, project):
    job = {
        "id": uuid.uuid4().hex[:8],
        "num": next_job_num(),
        "title": title,
        "project": project,
        "status": "running",
        "stage": "",
        "progress": None,
        "eta": None,
        "log": [],
        "result": None,
        "started": time.time(),
        "finished": None,
    }
    with jobs_lock:
        jobs[job["id"]] = job
    return job


def set_progress(job, p):
    """Actualiza % (nunca retrocede) y estima el tiempo restante."""
    p = max(0.0, min(100.0, float(p)))
    if job.get("progress") and p <= job["progress"]:
        return
    job["progress"] = round(p, 1)
    job["progress_at"] = time.time()
    hist = job.setdefault("_hist", [])
    hist.append((time.time(), p))
    if len(hist) > 40:
        del hist[: len(hist) - 40]
    if len(hist) >= 2:
        (t0, p0), (t1, p1) = hist[0], hist[-1]
        if p1 > p0 and t1 > t0:
            rate = (p1 - p0) / (t1 - t0)
            job["eta"] = int((100 - p1) / rate)


def log(job, line):
    line = line.rstrip()
    if not line:
        return
    job["log"].append(line)
    if len(job["log"]) > 400:
        del job["log"][: len(job["log"]) - 400]
    m = re.search(r"Progreso:\s*(\d+)%", line)
    if m:
        set_progress(job, int(m.group(1)))
        return
    if job.get("engine") != "brush":
        return
    # sub-progreso de COLMAP dentro del pipeline de Brush (fase 3-45%)
    m = re.search(r"Processed file \[(\d+)/(\d+)\]", line)       # extracción SIFT
    if m:
        set_progress(job, 3 + 12 * int(m.group(1)) / max(1, int(m.group(2))))
        return
    m = re.search(r"Processing block \[(\d+)/(\d+), (\d+)/(\d+)\]", line)  # matching
    if m:
        i, n, k, _ = (int(g) for g in m.groups())
        done = (i - 1) * n + k
        set_progress(job, 15 + 15 * done / max(1, n * n))
        return
    m = re.search(r"num_reg_frames=(\d+)", line)                  # mapper
    if m and job.get("_nimg"):
        set_progress(job, 30 + 15 * int(m.group(1)) / job["_nimg"])


def run_cmd(job, argv, cwd=None):
    log(job, f"$ {' '.join(str(a) for a in argv)}")
    env = os.environ.copy()
    # COLMAP enlaza contra qtbase de Homebrew: sin esto no encuentra el plugin de plataforma
    qt_plugins = "/opt/homebrew/opt/qtbase/share/qt/plugins/platforms"
    if Path(qt_plugins).exists():
        # cocoa (no offscreen): la extracción SIFT por GPU necesita un contexto OpenGL
        env.setdefault("QT_QPA_PLATFORM_PLUGIN_PATH", qt_plugins)
    proc = subprocess.Popen(
        [str(a) for a in argv],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        cwd=cwd,
        env=env,
    )
    job["_proc"] = proc
    for line in proc.stdout:
        log(job, line)
    proc.wait()
    job["_proc"] = None
    if job.get("_stop"):
        raise RuntimeError("detenido por el usuario")
    if proc.returncode != 0:
        raise RuntimeError(f"El comando terminó con código {proc.returncode}")


def job_thread(job, fn):
    def run():
        try:
            fn(job)
            job["status"] = "done"
            job["progress"] = 100
            record_result(job)
        except Exception as e:
            if job.get("_stop"):
                log(job, "■ Detenido por el usuario")
                job["status"] = "stopped"
            else:
                log(job, f"ERROR: {e}")
                job["status"] = "error"
        finally:
            job["finished"] = time.time()
            job["eta"] = None

    threading.Thread(target=run, daemon=True).start()


def photos_dir(project):
    return CAPTURES / project / "photos"


def output_dir(project):
    d = CAPTURES / project / "output"
    d.mkdir(parents=True, exist_ok=True)
    return d


def safe_project(name):
    name = re.sub(r"[^\w\-. ]", "_", name).strip()
    if not name or name.startswith("."):
        raise ValueError("nombre de proyecto no válido")
    return name


# ---------------------------------------------------------------- pipelines

def run_photogrammetry(project, detail, fmt, extra=None):
    extra = extra or {}
    tags = [detail, f".{fmt}"]
    if extra.get("ordering") == "sequential":
        tags.append("secuencial")
    if extra.get("sensitivity") == "high":
        tags.append("sens.alta")
    if extra.get("masking") == "off":
        tags.append("sin máscara")
    if detail == "custom":
        if extra.get("maxPolygons"):
            tags.append(f"{extra['maxPolygons']}pol")
        if extra.get("textureSize"):
            tags.append(f"tex{extra['textureSize']}")
    job = new_job("Object Capture · " + " · ".join(tags), project)
    job["engine"] = "oc"

    def fn(job):
        # Object Capture no lee RAW: convertir a JPG máxima calidad (con caché)
        src_dir = photos_dir(project)
        photos = [p for p in sorted(src_dir.iterdir()) if p.suffix.lower() in IMAGE_EXTS]
        raws = [p for p in photos if p.suffix.lower() in RAW_EXTS]
        input_dir = src_dir
        if raws:
            job["stage"] = f"Convirtiendo {len(raws)} RAW → JPG"
            conv = CAPTURES / project / "oc_input"
            conv.mkdir(parents=True, exist_ok=True)
            for i, p in enumerate(photos):
                if p.suffix.lower() in RAW_EXTS:
                    dst = conv / (p.stem + ".jpg")
                    if not dst.exists() or dst.stat().st_mtime < p.stat().st_mtime:
                        r = subprocess.run(
                            ["sips", "-s", "format", "jpeg", "-s", "formatOptions", "best",
                             str(p), "--out", str(dst)],
                            capture_output=True, text=True, timeout=120)
                        if r.returncode != 0:
                            raise RuntimeError(f"no se pudo convertir {p.name}")
                else:
                    dst = conv / p.name
                    if not dst.exists():
                        try:
                            os.link(p, dst)
                        except OSError:
                            shutil.copy2(p, dst)
                set_progress(job, 5 * (i + 1) / len(photos))
            log(job, f"{len(raws)} RAW convertidos en {conv}")
            input_dir = conv

        job["stage"] = "Fotogrametría (Object Capture)"
        if fmt == "obj":
            # el export OBJ escribe .mtl y texturas sueltas junto al .obj:
            # carpeta propia por modelo para que no se pisen entre trabajos
            odir = output_dir(project) / f"{project}_{detail}_obj"
            if odir.exists():
                shutil.rmtree(odir)
                log(job, f"Salida anterior eliminada: {odir.name}/")
            odir.mkdir(parents=True)
            out = odir / f"{project}_{detail}.obj"
        else:
            out = output_dir(project) / f"{project}_{detail}.{fmt}"
            if out.exists():
                # RealityKit no sobreescribe (error invalidOutput): regenerar = reemplazar
                out.unlink()
                log(job, f"Salida anterior eliminada: {out.name}")
        argv = [PHOTOGRAMMETRY, input_dir, out, detail]
        argv += ["--ordering", extra.get("ordering", "unordered")]
        argv += ["--sensitivity", extra.get("sensitivity", "normal")]
        argv += ["--masking", extra.get("masking", "on")]
        if detail == "custom":
            if extra.get("maxPolygons"):
                argv += ["--max-polygons", str(int(extra["maxPolygons"]))]
            if extra.get("textureSize"):
                argv += ["--texture-size", str(int(extra["textureSize"]))]
            if extra.get("textureMaps"):
                argv += ["--texture-maps", str(extra["textureMaps"])]
        run_cmd(job, argv)
        if not out.exists():
            # salida .obj: RealityKit escribe dentro de una carpeta
            found = list(output_dir(project).rglob(f"*.{fmt}"))
            if found:
                out = found[0]
        job["result"] = str(out)
        log(job, f"Listo: {out}")

    job_thread(job, fn)
    return job


def run_brush(project, steps):
    job = new_job(f"Brush · {steps} pasos", project)
    job["engine"] = "brush"

    def fn(job):
        pdir = CAPTURES / project
        work = pdir / "brush"
        images = work / "images"

        src_photos = sorted(
            p for p in photos_dir(project).iterdir()
            if p.suffix.lower() in IMAGE_EXTS
        )
        if len(src_photos) < 10:
            raise RuntimeError("hacen falta al menos ~10 fotos (recomendado 30+)")
        job["_nimg"] = len(src_photos)

        # 1. Preparar imágenes (COLMAP no lee HEIC: convertir con sips)
        job["stage"] = "1/3 Preparando imágenes"
        images.mkdir(parents=True, exist_ok=True)
        for i, p in enumerate(src_photos):
            if p.suffix.lower() in CONVERT_EXTS:
                dst = images / (p.stem + ".jpg")
                if not dst.exists():
                    run_cmd(job, ["sips", "-s", "format", "jpeg", p, "--out", dst])
            else:
                dst = images / p.name
                if not dst.exists():
                    shutil.copy2(p, dst)
        log(job, f"{len(src_photos)} imágenes preparadas en {images}")

        # 2. Poses de cámara con COLMAP (si no existen ya)
        sparse = work / "sparse"
        if not (sparse / "0").exists():
            cm = colmap_bin()
            if not cm:
                raise RuntimeError(
                    "COLMAP no está instalado todavía (brew install colmap)"
                )
            job["stage"] = "2/3 Calculando poses (COLMAP)"
            run_cmd(job, [
                cm, "automatic_reconstructor",
                "--workspace_path", work,
                "--image_path", images,
                "--quality", "medium",
                "--sparse", "1",
                "--dense", "0",
                "--single_camera", "1",
            ])
        else:
            log(job, "Poses ya calculadas, reutilizando sparse/0")

        # 3. Entrenar splats con Brush. Brush no informa por stdout: exportamos
        # checkpoints intermedios y los vigilamos para calcular % y ETA.
        job["stage"] = "3/3 Entrenando splats (Brush)"
        set_progress(job, 45)
        total = int(steps)
        every = max(200, total // 5)
        exports = work / "exports"
        exports.mkdir(exist_ok=True)
        for old in exports.glob("*.ply"):
            old.unlink()

        stop_watch = threading.Event()

        def watch_exports():
            seen = set()
            while not stop_watch.is_set():
                for f in exports.glob("*.ply"):
                    if f.name in seen:
                        continue
                    seen.add(f.name)
                    m = re.search(r"_(\d+)\.ply$", f.name)
                    if m:
                        it = int(m.group(1))
                        set_progress(job, 45 + 54 * min(it, total) / total)
                        log(job, f"checkpoint: paso {it}/{total}")
                stop_watch.wait(2)

        watcher = threading.Thread(target=watch_exports, daemon=True)
        watcher.start()
        try:
            run_cmd(job, [
                BRUSH, work,
                "--total-steps", steps,
                "--export-every", str(every),
                "--export-path", exports,
                "--export-name", f"{project}_splat_{{iter}}.ply",
            ])
        finally:
            stop_watch.set()
            watcher.join(timeout=3)

        plys = sorted(
            exports.glob(f"{project}_splat_*.ply"),
            key=lambda p: int(re.search(r"_(\d+)\.ply$", p.name).group(1)),
        )
        if not plys:
            raise RuntimeError("Brush no exportó ningún .ply")
        final = output_dir(project) / plys[-1].name
        shutil.copy2(plys[-1], final)
        job["result"] = str(final)
        log(job, f"Listo: {final}")

    job_thread(job, fn)
    return job


def run_frames(project, video, count):
    job = new_job(f"Vídeo → {count} fotos · {video}", project)
    job["engine"] = "frames"

    def fn(job):
        job["stage"] = "Extrayendo fotogramas (ffmpeg)"
        src = CAPTURES / project / "video" / Path(video).name
        if not src.exists():
            raise RuntimeError(f"no existe el vídeo {video}")
        ffmpeg, ffprobe = _brew_bin("ffmpeg"), _brew_bin("ffprobe")
        if not ffmpeg or not ffprobe:
            raise RuntimeError("ffmpeg no está instalado (brew install ffmpeg)")
        dur = float(subprocess.run(
            [ffprobe, "-v", "error", "-show_entries", "format=duration",
             "-of", "csv=p=0", str(src)],
            capture_output=True, text=True, timeout=60).stdout.strip() or 0)
        if dur <= 0:
            raise RuntimeError("no se pudo leer la duración del vídeo")
        fps = count / dur
        log(job, f"duración {dur:.1f}s → {count} fotogramas ({fps:.2f} fps)")
        out = photos_dir(project)
        out.mkdir(parents=True, exist_ok=True)
        stem = re.sub(r"[^\w-]", "_", src.stem)

        # progreso: ffmpeg informa "frame=  N" por stderr
        env = os.environ.copy()
        proc = subprocess.Popen(
            [ffmpeg, "-y", "-i", str(src), "-vf", f"fps={fps:.6f}",
             "-q:v", "2", str(out / f"{stem}_%04d.jpg")],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env)
        job["_proc"] = proc
        for line in proc.stdout:
            m = re.search(r"frame=\s*(\d+)", line)
            if m:
                set_progress(job, min(99, 100 * int(m.group(1)) / count))
            elif line.strip():
                log(job, line.strip()[:200])
        proc.wait()
        job["_proc"] = None
        if job.get("_stop"):
            raise RuntimeError("detenido por el usuario")
        if proc.returncode != 0:
            raise RuntimeError(f"ffmpeg terminó con código {proc.returncode}")
        n = len(list(out.glob(f"{stem}_*.jpg")))
        log(job, f"Listo: {n} fotogramas en {out}")

    job_thread(job, fn)
    return job


def run_sharp(project, photo):
    job = new_job(f"SHARP · {photo}", project)
    job["engine"] = "sharp"

    def fn(job):
        job["stage"] = "SHARP (splat desde 1 foto)"
        src = photos_dir(project) / Path(photo).name
        if not src.exists():
            raise RuntimeError(f"no existe la foto {photo}")
        # SHARP procesa carpetas: aislar la foto elegida en un dir temporal
        work = CAPTURES / project / "sharp_tmp"
        if work.exists():
            shutil.rmtree(work)
        work.mkdir(parents=True)
        if src.suffix.lower() in CONVERT_EXTS:
            run_cmd(job, ["sips", "-s", "format", "jpeg", src,
                          "--out", work / (src.stem + ".jpg")])
        else:
            shutil.copy2(src, work / src.name)
        out_tmp = work / "out"
        run_cmd(job, [SHARP, "predict", "-i", work, "-o", out_tmp])
        plys = list(out_tmp.glob("*.ply"))
        if not plys:
            raise RuntimeError("SHARP no generó ningún .ply")
        final = output_dir(project) / f"{project}_sharp_{src.stem}.ply"
        shutil.copy2(plys[0], final)
        shutil.rmtree(work)
        job["result"] = str(final)
        log(job, f"Listo: {final}")

    job_thread(job, fn)
    return job


# ---------------------------------------------------------------- estado

def project_state():
    out = []
    if CAPTURES.exists():
        for pdir in sorted(CAPTURES.iterdir()):
            if not pdir.is_dir():
                continue
            ph = pdir / "photos"
            photos = [
                p.name for p in sorted(ph.iterdir())
                if p.suffix.lower() in IMAGE_EXTS
            ] if ph.exists() else []
            vdir = pdir / "video"
            videos = [
                v.name for v in sorted(vdir.iterdir())
                if v.suffix.lower() in VIDEO_EXTS
            ] if vdir.exists() else []
            results = []
            odir = pdir / "output"
            if odir.exists():
                reg = _load_reg()["results"]
                for r in sorted(odir.rglob("*")):
                    if "_viewer" in r.parts:   # caché interna del visor 3D
                        continue
                    if r.suffix.lower() in RESULT_EXTS and r.is_file():
                        results.append({
                            "name": r.name,
                            "path": str(r),
                            "size": r.stat().st_size,
                            "kind": r.suffix.lower().lstrip("."),
                            "job": reg.get(str(r)),
                        })
            out.append({"name": pdir.name, "photos": photos, "videos": videos,
                        "results": results})
    return out


def full_state():
    with jobs_lock:
        job_list = sorted(jobs.values(), key=lambda j: -j["started"])
    return {
        "sys": SYS,
        "now": time.time(),
        "tools": {
            "brush": BRUSH.exists(),
            "object_capture": PHOTOGRAMMETRY.exists(),
            "colmap": colmap_bin() is not None,
            "sharp": SHARP.exists(),
        },
        "projects": project_state(),
        "jobs": [
            {k: v for k, v in j.items() if k != "log" and not k.startswith("_")}
            | {"log": j["log"][-60:]}
            for j in job_list[:10]
        ],
    }


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, obj, code=200):
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length", 0))
        return json.loads(self.rfile.read(n) or b"{}")

    def do_GET(self):
        url = urllib.parse.urlparse(self.path)
        if url.path in ("/", "/index.html"):
            body = (WEBAPP / "index.html").read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        elif url.path == "/api/state":
            self._json(full_state())
        elif url.path == "/api/thumb":
            # Miniatura JPEG de cualquier foto (HEIC incluido) con caché en disco
            q = dict(urllib.parse.parse_qsl(url.query))
            try:
                src = Path(q["path"])
                if not src.is_absolute():
                    src = BASE / src
                src = src.resolve()
                size = min(int(q.get("size", 320)), 2048)
                if not str(src).startswith(str(BASE)) or not src.is_file():
                    raise ValueError("ruta no válida")
                cache = src.parent.parent / ".thumbs" / f"{size}_{src.stem}.jpg"
                if not cache.exists() or cache.stat().st_mtime < src.stat().st_mtime:
                    cache.parent.mkdir(parents=True, exist_ok=True)
                    subprocess.run(
                        ["sips", "-Z", str(size), "-s", "format", "jpeg",
                         str(src), "--out", str(cache)],
                        capture_output=True, timeout=30)
                if not cache.exists():
                    raise ValueError("no se pudo generar la miniatura")
                body = cache.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "max-age=3600")
                self.end_headers()
                self.wfile.write(body)
            except Exception as e:
                self._json({"error": str(e)}, 400)
        elif url.path.startswith("/files/"):
            rel = urllib.parse.unquote(url.path[len("/files/"):])
            f = (BASE / rel).resolve()
            if not str(f).startswith(str(BASE)) or not f.is_file():
                self._json({"error": "not found"}, 404)
                return
            body = f.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type",
                             MIME.get(f.suffix.lower(), "application/octet-stream"))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self._json({"error": "not found"}, 404)

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        try:
            if url.path == "/api/project":
                name = safe_project(self._read_json().get("name", ""))
                photos_dir(name).mkdir(parents=True, exist_ok=True)
                self._json({"ok": True, "name": name})

            elif url.path == "/api/run/photogrammetry":
                d = self._read_json()
                detail = d.get("detail", "full")
                fmt = d.get("format", "usdz")
                if detail not in {"preview", "reduced", "medium", "full", "raw", "custom"}:
                    raise ValueError("detalle no válido")
                if fmt not in {"usdz", "obj"}:
                    raise ValueError("formato no válido")
                if d.get("ordering", "unordered") not in {"unordered", "sequential"}:
                    raise ValueError("ordering no válido")
                if d.get("sensitivity", "normal") not in {"normal", "high"}:
                    raise ValueError("sensitivity no válido")
                if d.get("masking", "on") not in {"on", "off"}:
                    raise ValueError("masking no válido")
                if d.get("textureMaps") and not re.fullmatch(
                        r"(diffuse|normal|roughness|displacement|ao)(,(diffuse|normal|roughness|displacement|ao))*",
                        d["textureMaps"]):
                    raise ValueError("textureMaps no válido")
                job = run_photogrammetry(safe_project(d["project"]), detail, fmt, d)
                self._json({"ok": True, "job": job["id"]})

            elif url.path == "/api/run/frames":
                d = self._read_json()
                count = max(10, min(500, int(d.get("count", 80))))
                job = run_frames(safe_project(d["project"]), d["video"], count)
                self._json({"ok": True, "job": job["id"]})

            elif url.path == "/api/run/sharp":
                d = self._read_json()
                if not SHARP.exists():
                    raise ValueError("SHARP no está instalado")
                job = run_sharp(safe_project(d["project"]), d["photo"])
                self._json({"ok": True, "job": job["id"]})

            elif url.path == "/api/run/brush":
                d = self._read_json()
                steps = str(int(d.get("steps", 30000)))
                job = run_brush(safe_project(d["project"]), steps)
                self._json({"ok": True, "job": job["id"]})

            elif url.path == "/api/stop":
                jid = self._read_json().get("job", "")
                with jobs_lock:
                    job = jobs.get(jid)
                if not job or job["status"] != "running":
                    raise ValueError("no hay un trabajo en curso con ese id")
                job["_stop"] = True
                proc = job.get("_proc")
                if proc and proc.poll() is None:
                    proc.terminate()

                    def hard_kill(p=proc):
                        time.sleep(4)
                        if p.poll() is None:
                            p.kill()
                    threading.Thread(target=hard_kill, daemon=True).start()
                else:
                    job["status"] = "stopped"
                    log(job, "■ Detenido por el usuario")
                self._json({"ok": True})

            elif url.path == "/api/demo":
                kind = self._read_json().get("kind", "")
                if kind not in DEMOS:
                    raise ValueError("demo desconocida")
                name, src, sparse = DEMOS[kind]
                if not src.exists():
                    raise ValueError("las fotos de esta demo no están descargadas")
                dst = photos_dir(name)
                dst.mkdir(parents=True, exist_ok=True)
                for f in src.iterdir():
                    if f.suffix.lower() in IMAGE_EXTS and not (dst / f.name).exists():
                        try:
                            os.link(f, dst / f.name)   # hardlink: sin duplicar disco
                        except OSError:
                            shutil.copy2(f, dst / f.name)
                if sparse and sparse.exists():
                    # poses COLMAP precalculadas → el pipeline de Brush se salta COLMAP
                    tgt = CAPTURES / name / "brush" / "sparse"
                    if not tgt.exists():
                        tgt.parent.mkdir(parents=True, exist_ok=True)
                        shutil.copytree(sparse, tgt)
                self._json({"ok": True, "name": name})

            elif url.path == "/api/viewerprep":
                # Prepara un archivo para el visor 3D del navegador.
                # usdz → obj (ModelIO, con caché); obj/ply se sirven directos.
                d = self._read_json()
                path = Path(d["path"]).resolve()
                if not str(path).startswith(str(BASE)) or not path.exists():
                    raise ValueError("ruta no válida")
                kind = path.suffix.lower().lstrip(".")
                pref = _load_prefs().get(str(path))
                if kind in ("obj", "ply"):
                    self._json({"ok": True, "kind": kind, "pref": pref,
                                "url": "/files/" + str(path.relative_to(BASE))})
                elif kind == "usdz":
                    # subcarpeta por modelo: ModelIO repite nombres de textura
                    # (Texture_diffuseColor.png) y en carpeta compartida se pisan
                    cache = path.parent / "_viewer" / path.stem / (path.stem + ".obj")
                    if not cache.exists() or cache.stat().st_mtime < path.stat().st_mtime:
                        cache.parent.mkdir(parents=True, exist_ok=True)
                        r = subprocess.run(
                            [str(USDZ2OBJ), str(path), str(cache)],
                            capture_output=True, text=True, timeout=120)
                        if r.returncode != 0 or not cache.exists():
                            raise ValueError("no se pudo convertir el usdz: "
                                             + (r.stdout + r.stderr).strip()[:200])
                    self._json({"ok": True, "kind": "obj", "pref": pref,
                                "url": "/files/" + str(cache.relative_to(BASE))})
                else:
                    raise ValueError(f"formato no soportado en el visor: {kind}")

            elif url.path == "/api/viewpref":
                d = self._read_json()
                path = Path(d["path"]).resolve()
                if not str(path).startswith(str(BASE)) or not path.exists():
                    raise ValueError("ruta no válida")
                rot = [float(x) for x in d.get("rot", [0, 0, 0])][:3]
                target = [float(x) for x in d.get("target", [0, 0, 0])][:3]
                save_viewpref(str(path), {"rot": rot, "target": target})
                self._json({"ok": True})

            elif url.path == "/api/open":
                d = self._read_json()
                path = Path(d["path"]).resolve()
                if not str(path).startswith(str(BASE)) or not path.exists():
                    raise ValueError("ruta no válida")
                mode = d.get("mode", "reveal")
                if mode == "quicklook":
                    subprocess.Popen(["qlmanage", "-p", str(path)],
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                elif mode == "brush":
                    subprocess.Popen([str(BRUSH), str(path)],
                                     stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL)
                else:
                    subprocess.Popen(["open", "-R", str(path)])
                self._json({"ok": True})

            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 400)

    def do_PUT(self):
        url = urllib.parse.urlparse(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        try:
            if url.path == "/api/upload":
                project = safe_project(q["project"])
                name = Path(q["name"]).name
                ext = Path(name).suffix.lower()
                is_video = ext in VIDEO_EXTS
                if not is_video and ext not in IMAGE_EXTS:
                    raise ValueError(f"extensión no soportada: {name}")
                n = int(self.headers.get("Content-Length", 0))
                if n > (4096 if is_video else 200) * 1024 * 1024:
                    raise ValueError("archivo demasiado grande")
                dst = (CAPTURES / project / "video") if is_video else photos_dir(project)
                dst.mkdir(parents=True, exist_ok=True)
                with open(dst / name, "wb") as f:
                    remaining = n
                    while remaining > 0:
                        chunk = self.rfile.read(min(remaining, 1 << 20))
                        if not chunk:
                            break
                        f.write(chunk)
                        remaining -= len(chunk)
                self._json({"ok": True, "video": is_video, "name": name})
            else:
                self._json({"error": "not found"}, 404)
        except Exception as e:
            self._json({"error": str(e)}, 400)


if __name__ == "__main__":
    CAPTURES.mkdir(exist_ok=True)
    threading.Thread(target=sys_monitor, daemon=True).start()
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"Recon Lab → http://127.0.0.1:{PORT}")
    server.serve_forever()
