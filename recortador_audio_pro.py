import csv
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk


# En un .exe compilado con --noconsole, stdout/stderr pueden ser None.
class _Nulo:
    def write(self, *args, **kwargs):
        pass

    def flush(self, *args, **kwargs):
        pass

    def isatty(self):
        return False


if sys.stdout is None:
    sys.stdout = _Nulo()
if sys.stderr is None:
    sys.stderr = _Nulo()

try:
    import pygame
    from pygame import mixer
except ImportError:
    pygame = None
    mixer = None

try:
    import imageio_ffmpeg
except ImportError:
    imageio_ffmpeg = None

try:
    from mutagen import File as MutagenFile
except ImportError:
    MutagenFile = None

EXTENSIONES_AUDIO = {
    ".mp3", ".wav", ".ogg", ".flac", ".m4a",
    ".aac", ".wma", ".opus", ".aiff", ".alac"
}

FORMATOS_SALIDA = ["original", "mp3", "wav", "ogg", "m4a"]
MODOS_SALIDA = ["Recortes individuales", "Recortes + audio unido", "Solo audio unido"]
CARACTERES_INVALIDOS_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def obtener_ffmpeg_exe() -> str | None:
    if imageio_ffmpeg is not None:
        try:
            exe = imageio_ffmpeg.get_ffmpeg_exe()
            if exe and Path(exe).is_file():
                return exe
        except Exception:
            pass
    return None


def sanear_nombre(texto: str, respaldo: str = "clip") -> str:
    limpio = CARACTERES_INVALIDOS_RE.sub("_", texto).strip().strip(".")
    limpio = re.sub(r"\s+", "_", limpio)
    return limpio if limpio else respaldo


def _escapar_ruta_concat(ruta: Path) -> str:
    posix = ruta.resolve().as_posix()
    return posix.replace("'", "'\\''")


def parsear_tiempo(texto: str) -> float | None:
    """
    Acepta:
      - Segundos: '90' o '125.5'
      - MM:SS o MM:SS.ms: '12:34' o '01:05.5'
      - HH:MM:SS o HH:MM:SS.ms: '01:15:20' o '1:05:10.250'
    Retorna segundos (float) o None si es inválido.
    """
    s = texto.strip().replace(",", ".")
    if not s:
        return None
    partes = s.split(":")
    try:
        if len(partes) == 1:
            val = float(partes[0])
            return val if val >= 0 else None
        if len(partes) == 2:
            mins = int(partes[0])
            secs = float(partes[1])
            if mins < 0 or secs < 0 or secs >= 60:
                return None
            return mins * 60 + secs
        if len(partes) == 3:
            hrs = int(partes[0])
            mins = int(partes[1])
            secs = float(partes[2])
            if hrs < 0 or mins < 0 or mins >= 60 or secs < 0 or secs >= 60:
                return None
            return hrs * 3600 + mins * 60 + secs
    except ValueError:
        return None
    return None


def formatear_tiempo(segundos: float | None, incluir_ms: bool = True) -> str:
    if segundos is None or segundos < 0:
        return "00:00:00.000" if incluir_ms else "00:00:00"
    if incluir_ms:
        total_ms = round(segundos * 1000)
        total_seg, ms = divmod(total_ms, 1000)
    else:
        total_seg = round(segundos)
        ms = 0

    hrs, resto = divmod(total_seg, 3600)
    mins, secs = divmod(resto, 60)

    if incluir_ms:
        return f"{hrs:02d}:{mins:02d}:{secs:02d}.{ms:03d}"
    return f"{hrs:02d}:{mins:02d}:{secs:02d}"


def obtener_duracion_audio(ruta: Path) -> float | None:
    if MutagenFile is not None:
        try:
            obj = MutagenFile(ruta)
            if obj is not None and getattr(obj, "info", None) is not None:
                length = getattr(obj.info, "length", None)
                if length is not None and length > 0:
                    return float(length)
        except Exception:
            pass

    ffmpeg_exe = obtener_ffmpeg_exe()
    if ffmpeg_exe:
        try:
            cmd = [ffmpeg_exe, "-i", str(ruta)]
            proc = subprocess.run(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
            )
            match = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
            if match:
                h = int(match.group(1))
                m = int(match.group(2))
                s = float(match.group(3))
                return h * 3600 + m * 60 + s
        except Exception:
            pass

    return None


def _args_codec_audio(ext_salida: str) -> list[str]:
    if ext_salida == "mp3":
        return ["-c:a", "libmp3lame", "-b:a", "192k"]
    if ext_salida == "ogg":
        return ["-c:a", "libvorbis", "-q:a", "4"]
    if ext_salida == "m4a":
        return ["-c:a", "aac", "-b:a", "192k"]
    if ext_salida == "wav":
        return ["-c:a", "pcm_s16le"]
    return []


class RecortadorClasesApp:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("Recortador de Clases y Audios por Fragmentos")
        self.root.geometry("1020x710")
        self.root.minsize(880, 600)

        self.ruta_audio: Path | None = None
        self.duracion_total: float = 0.0
        self.fragmentos: list[dict] = []

        # Estado de reproducción
        self.mixer_listo = False
        self.reproduciendo = False
        self.pausado = False
        self.posicion_base = 0.0
        self.velocidad = 1.0
        self.arrastrando_slider = False
        self.fin_preescucha: float | None = None
        self._after_id: str | None = None

        # Variables UI
        self.base_nombre_var = tk.StringVar(value="clase")
        self.destino_var = tk.StringVar()
        self.inicio_var = tk.StringVar(value="00:00:00.000")
        self.fin_var = tk.StringVar(value="00:01:00.000")
        self.etiqueta_var = tk.StringVar()
        self.formato_salida_var = tk.StringVar(value="mp3")
        self.modo_salida_var = tk.StringVar(value=MODOS_SALIDA[0])
        self.copia_rapida_var = tk.BooleanVar(value=False)
        self.fade_ms_var = tk.IntVar(value=40)
        self.generar_indice_var = tk.BooleanVar(value=True)
        self.lbl_info_audio_var = tk.StringVar(value="Sin audio cargado")
        self.lbl_tiempo_var = tk.StringVar(value="00:00:00.000 / 00:00:00.000")
        self.titulo_lista_var = tk.StringVar(value="3. Fragmentos marcados (0)")

        self._inicializar_mixer()
        self._construir_interfaz()
        self.root.protocol("WM_DELETE_WINDOW", self._al_cerrar)
        self._programar_tick()

    def _inicializar_mixer(self):
        if mixer is None:
            return
        try:
            if not mixer.get_init():
                mixer.init(frequency=44100, size=-16, channels=2, buffer=2048)
            self.mixer_listo = True
        except Exception:
            self.mixer_listo = False

    def _construir_interfaz(self):
        pad = {"padx": 10, "pady": 4}

        # 1. Archivo y destino
        frame_archivos = ttk.LabelFrame(self.root, text="1. Audio de origen y carpeta de exportación", padding=8)
        frame_archivos.pack(fill="x", **pad)

        ttk.Label(frame_archivos, text="Audio:").grid(row=0, column=0, sticky="w", pady=2)
        self.entry_audio = ttk.Entry(frame_archivos, state="readonly")
        self.entry_audio.grid(row=0, column=1, sticky="ew", padx=6, pady=2)
        ttk.Button(frame_archivos, text="Cargar audio...", command=self._cargar_audio).grid(row=0, column=2, pady=2)

        ttk.Label(frame_archivos, text="Destino:").grid(row=1, column=0, sticky="w", pady=2)
        ttk.Entry(frame_archivos, textvariable=self.destino_var).grid(row=1, column=1, sticky="ew", padx=6, pady=2)
        ttk.Button(frame_archivos, text="Carpeta...", command=self._seleccionar_destino).grid(row=1, column=2, pady=2)

        ttk.Label(frame_archivos, textvariable=self.lbl_info_audio_var).grid(
            row=2, column=0, columnspan=3, sticky="w", pady=(4, 0)
        )
        frame_archivos.columnconfigure(1, weight=1)

        # 2. Reproductor y marcación rápida
        frame_repro = ttk.LabelFrame(self.root, text="2. Reproductor y marcación de tramos", padding=8)
        frame_repro.pack(fill="x", **pad)

        fila_slider = ttk.Frame(frame_repro)
        fila_slider.pack(fill="x", pady=(0, 4))

        self.slider_pos = ttk.Scale(
            fila_slider,
            from_=0.0,
            to=100.0,
            orient="horizontal",
            command=self._al_mover_slider
        )
        self.slider_pos.pack(side="left", fill="x", expand=True)
        self.slider_pos.bind("<ButtonPress-1>", self._inicio_arrastre)
        self.slider_pos.bind("<ButtonRelease-1>", self._fin_arrastre)

        ttk.Label(fila_slider, textvariable=self.lbl_tiempo_var, width=28, anchor="e").pack(side="left", padx=(8, 0))

        fila_controles = ttk.Frame(frame_repro)
        fila_controles.pack(fill="x", pady=2)

        ttk.Button(fila_controles, text="▶ / ⏸", width=7, command=self._toggle_play_pause).pack(side="left")
        ttk.Button(fila_controles, text="⏹", width=4, command=self._detener_reproduccion).pack(side="left", padx=(4, 0))
        ttk.Button(fila_controles, text="-15s", width=6, command=lambda: self._saltar_relativo(-15)).pack(side="left", padx=(10, 0))
        ttk.Button(fila_controles, text="-5s", width=5, command=lambda: self._saltar_relativo(-5)).pack(side="left", padx=(4, 0))
        ttk.Button(fila_controles, text="+5s", width=5, command=lambda: self._saltar_relativo(5)).pack(side="left", padx=(4, 0))
        ttk.Button(fila_controles, text="+15s", width=6, command=lambda: self._saltar_relativo(15)).pack(side="left", padx=(4, 0))

        ttk.Label(fila_controles, text="Vel:").pack(side="left", padx=(14, 2))
        self.combo_vel = ttk.Combobox(
            fila_controles,
            values=["1.0", "1.25", "1.5", "2.0"],
            width=5,
            state="readonly"
        )
        self.combo_vel.set("1.0")
        self.combo_vel.pack(side="left")
        self.combo_vel.bind("<<ComboboxSelected>>", self._cambiar_velocidad)

        ttk.Button(fila_controles, text="Marcar INICIO", command=self._marcar_inicio).pack(side="right", padx=(6, 0))
        ttk.Button(fila_controles, text="Marcar FIN", command=self._marcar_fin).pack(side="right")

        fila_tramo = ttk.Frame(frame_repro)
        fila_tramo.pack(fill="x", pady=(6, 0))

        ttk.Label(fila_tramo, text="Inicio:").pack(side="left")
        ttk.Entry(fila_tramo, textvariable=self.inicio_var, width=15).pack(side="left", padx=(4, 8))

        ttk.Label(fila_tramo, text="Fin:").pack(side="left")
        ttk.Entry(fila_tramo, textvariable=self.fin_var, width=15).pack(side="left", padx=(4, 8))

        ttk.Label(fila_tramo, text="Tema / Etiqueta:").pack(side="left")
        entry_etiqueta = ttk.Entry(fila_tramo, textvariable=self.etiqueta_var)
        entry_etiqueta.pack(side="left", fill="x", expand=True, padx=(4, 8))
        entry_etiqueta.bind("<Return>", lambda _e: self._agregar_tramo())

        ttk.Button(fila_tramo, text="+ Agregar tramo", command=self._agregar_tramo).pack(side="left")
        self.btn_actualizar = ttk.Button(
            fila_tramo,
            text="Actualizar tramo",
            command=self._actualizar_tramo_seleccionado,
            state="disabled"
        )
        self.btn_actualizar.pack(side="left", padx=(6, 0))
        ttk.Button(fila_tramo, text="Limpiar / Nuevo", command=self._limpiar_seleccion_y_nuevo).pack(side="left", padx=(6, 0))

        # 3. Lista de fragmentos
        frame_lista = ttk.LabelFrame(self.root, labelwidget=ttk.Label(self.root, textvariable=self.titulo_lista_var), padding=8)
        frame_lista.pack(fill="both", expand=True, **pad)

        columnas = ("num", "inicio", "fin", "duracion", "etiqueta")
        self.tree = ttk.Treeview(frame_lista, columns=columnas, show="headings", height=7)
        self.tree.heading("num", text="#")
        self.tree.heading("inicio", text="Inicio")
        self.tree.heading("fin", text="Fin")
        self.tree.heading("duracion", text="Duración")
        self.tree.heading("etiqueta", text="Tema / Etiqueta")

        self.tree.column("num", width=42, anchor="center", stretch=False)
        self.tree.column("inicio", width=115, anchor="center", stretch=False)
        self.tree.column("fin", width=115, anchor="center", stretch=False)
        self.tree.column("duracion", width=115, anchor="center", stretch=False)
        self.tree.column("etiqueta", width=340, anchor="w", stretch=True)

        scroll_tree = ttk.Scrollbar(frame_lista, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll_tree.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll_tree.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._al_seleccionar_tramo)

        panel_btns_lista = ttk.Frame(frame_lista)
        panel_btns_lista.pack(side="left", fill="y", padx=(8, 0))

        ttk.Button(panel_btns_lista, text="Escuchar tramo", command=self._escuchar_tramo_seleccionado).pack(fill="x", pady=2)
        ttk.Button(panel_btns_lista, text="Subir", command=lambda: self._mover_tramo(-1)).pack(fill="x", pady=2)
        ttk.Button(panel_btns_lista, text="Bajar", command=lambda: self._mover_tramo(1)).pack(fill="x", pady=2)
        ttk.Button(panel_btns_lista, text="Quitar", command=self._quitar_tramo).pack(fill="x", pady=2)
        ttk.Separator(panel_btns_lista, orient="horizontal").pack(fill="x", pady=6)
        ttk.Button(panel_btns_lista, text="Guardar marcas...", command=self._guardar_marcas).pack(fill="x", pady=2)
        ttk.Button(panel_btns_lista, text="Cargar marcas...", command=self._cargar_marcas).pack(fill="x", pady=2)

        # 4. Exportación en lote y log
        frame_export = ttk.LabelFrame(self.root, text="4. Exportación en lote", padding=8)
        frame_export.pack(fill="x", **pad)

        ttk.Label(frame_export, text="Prefijo:").grid(row=0, column=0, sticky="w", pady=2)
        ttk.Entry(frame_export, textvariable=self.base_nombre_var, width=14).grid(row=0, column=1, sticky="w", padx=(4, 10), pady=2)

        ttk.Label(frame_export, text="Formato:").grid(row=0, column=2, sticky="w", pady=2)
        ttk.Combobox(
            frame_export,
            textvariable=self.formato_salida_var,
            values=FORMATOS_SALIDA,
            width=8,
            state="readonly"
        ).grid(row=0, column=3, sticky="w", padx=(4, 10), pady=2)

        ttk.Label(frame_export, text="Salida:").grid(row=0, column=4, sticky="w", pady=2)
        ttk.Combobox(
            frame_export,
            textvariable=self.modo_salida_var,
            values=MODOS_SALIDA,
            width=20,
            state="readonly"
        ).grid(row=0, column=5, sticky="w", padx=(4, 10), pady=2)

        ttk.Label(frame_export, text="Fade (ms):").grid(row=0, column=6, sticky="w", pady=2)
        ttk.Spinbox(frame_export, from_=0, to=2000, increment=10, textvariable=self.fade_ms_var, width=6).grid(
            row=0, column=7, sticky="w", padx=(4, 8), pady=2
        )

        fila_opc = ttk.Frame(frame_export)
        fila_opc.grid(row=1, column=0, columnspan=8, sticky="ew", pady=(4, 2))

        ttk.Checkbutton(
            fila_opc,
            text="Corte rápido clips (-c copy)",
            variable=self.copia_rapida_var
        ).pack(side="left", padx=(0, 14))

        ttk.Checkbutton(
            fila_opc,
            text="Generar índice CSV",
            variable=self.generar_indice_var
        ).pack(side="left")

        fila_ejecutar = ttk.Frame(frame_export)
        fila_ejecutar.grid(row=2, column=0, columnspan=8, sticky="ew", pady=(6, 2))

        self.btn_exportar = ttk.Button(fila_ejecutar, text="Exportar", command=self._iniciar_exportacion)
        self.btn_exportar.pack(side="left")

        self.lbl_estado_export = ttk.Label(fila_ejecutar, text="Listo")
        self.lbl_estado_export.pack(side="left", padx=12)

        self.barra = ttk.Progressbar(frame_export, mode="determinate")
        self.barra.grid(row=3, column=0, columnspan=8, sticky="ew", pady=(4, 2))
        frame_export.columnconfigure(7, weight=1)

        self.log_area = scrolledtext.ScrolledText(self.root, height=5, state="disabled", font=("Consolas", 9))
        self.log_area.pack(fill="x", padx=10, pady=(0, 8))

    def _log(self, msg: str):
        self.root.after(0, self._append_log, msg)

    def _append_log(self, msg: str):
        self.log_area.configure(state="normal")
        self.log_area.insert("end", msg + "\n")
        self.log_area.see("end")
        self.log_area.configure(state="disabled")

    def _set_texto_readonly(self, entry: ttk.Entry, valor: str):
        entry.configure(state="normal")
        entry.delete(0, "end")
        entry.insert(0, valor)
        entry.configure(state="readonly")

    def _cargar_audio(self):
        ext_patron = " ".join(f"*{ext}" for ext in sorted(EXTENSIONES_AUDIO))
        archivo = filedialog.askopenfilename(
            title="Selecciona el archivo de audio",
            filetypes=[("Archivos de audio", ext_patron), ("Todos los archivos", "*.*")]
        )
        if not archivo:
            return

        ruta = Path(archivo).resolve()
        self._detener_reproduccion()

        dur = obtener_duracion_audio(ruta) or 0.0
        self.ruta_audio = ruta
        self.duracion_total = dur
        self.base_nombre_var.set(sanear_nombre(ruta.stem, "clase"))

        if not self.destino_var.get().strip():
            self.destino_var.set(str(ruta.parent / f"{ruta.stem}_recortes"))

        self._set_texto_readonly(self.entry_audio, str(ruta))
        tam_mb = ruta.stat().st_size / (1024 * 1024)
        self.lbl_info_audio_var.set(
            f"Duración: {formatear_tiempo(dur, incluir_ms=True)}  |  Tamaño: {tam_mb:.1f} MB  |  Formato: {ruta.suffix.lower()}"
        )

        self.slider_pos.configure(to=max(dur, 1.0))
        self.slider_pos.set(0.0)
        self.lbl_tiempo_var.set(f"00:00:00.000 / {formatear_tiempo(dur, incluir_ms=True)}")
        self.inicio_var.set("00:00:00.000")
        self.fin_var.set(formatear_tiempo(min(60.0, dur), incluir_ms=True) if dur > 0 else "00:01:00.000")

        if self.mixer_listo:
            try:
                mixer.music.load(str(ruta))
            except Exception as exc:
                self._log(f"Aviso reproductor: no se pudo cargar vista previa ({exc}). El recorte igual funciona con ffmpeg.")
        self._log(f"Audio cargado: {ruta.name} ({formatear_tiempo(dur, incluir_ms=True)})")

    def _seleccionar_destino(self):
        carpeta = filedialog.askdirectory(title="Selecciona carpeta destino para los clips")
        if carpeta:
            self.destino_var.set(carpeta)

    def _posicion_actual(self) -> float:
        if not self.reproduciendo or self.pausado:
            return self.posicion_base
        if self.mixer_listo and mixer.music.get_busy():
            pos_ms = mixer.music.get_pos()
            if pos_ms >= 0:
                return min(self.duracion_total, self.posicion_base + (pos_ms / 1000.0) * self.velocidad)
        return self.posicion_base

    def _toggle_play_pause(self):
        if not self.ruta_audio:
            messagebox.showwarning("Sin audio", "Primero carga un archivo de audio.")
            return
        if not self.mixer_listo:
            messagebox.showwarning("Reproductor no disponible", "Instala 'pygame' para preescuchar dentro de la app.")
            return

        if not self.reproduciendo:
            self._reproducir_desde(self.posicion_base, hasta=None)
        elif not self.pausado:
            self.posicion_base = self._posicion_actual()
            mixer.music.pause()
            self.pausado = True
        else:
            mixer.music.unpause()
            self.pausado = False

    def _reproducir_desde(self, segundos: float, hasta: float | None = None):
        if not self.ruta_audio or not self.mixer_listo:
            return
        try:
            segundos = max(0.0, min(segundos, self.duracion_total))
            mixer.music.stop()
            mixer.music.load(str(self.ruta_audio))
            mixer.music.play(loops=0, start=segundos)
            self.posicion_base = segundos
            self.fin_preescucha = hasta
            self.reproduciendo = True
            self.pausado = False
            self.slider_pos.set(segundos)
            self.lbl_tiempo_var.set(
                f"{formatear_tiempo(segundos, incluir_ms=True)} / {formatear_tiempo(self.duracion_total, incluir_ms=True)}"
            )
        except Exception as exc:
            self._log(f"Error al reproducir: {exc}")

    def _detener_reproduccion(self):
        if self.mixer_listo:
            try:
                mixer.music.stop()
            except Exception:
                pass
        self.reproduciendo = False
        self.pausado = False
        self.fin_preescucha = None
        self.posicion_base = 0.0
        self.slider_pos.set(0.0)
        self.lbl_tiempo_var.set(f"00:00:00.000 / {formatear_tiempo(self.duracion_total, incluir_ms=True)}")

    def _saltar_relativo(self, delta_seg: float):
        if not self.ruta_audio or self.duracion_total <= 0:
            return
        actual = self._posicion_actual()
        nueva = max(0.0, min(self.duracion_total, actual + delta_seg))
        self.posicion_base = nueva
        self.slider_pos.set(nueva)
        self.lbl_tiempo_var.set(
            f"{formatear_tiempo(nueva, incluir_ms=True)} / {formatear_tiempo(self.duracion_total, incluir_ms=True)}"
        )
        if self.reproduciendo and not self.pausado:
            self._reproducir_desde(nueva, hasta=self.fin_preescucha)

    def _cambiar_velocidad(self, _event=None):
        try:
            self.velocidad = float(self.combo_vel.get())
        except ValueError:
            self.velocidad = 1.0
        if self.velocidad != 1.0:
            self._log("Nota: la vista previa interna reproduce a velocidad normal (1.0x); el recorte exporta a velocidad real.")

    def _inicio_arrastre(self, _event):
        self.arrastrando_slider = True

    def _fin_arrastre(self, _event):
        self.arrastrando_slider = False
        nueva = float(self.slider_pos.get())
        self.posicion_base = nueva
        self.lbl_tiempo_var.set(
            f"{formatear_tiempo(nueva, incluir_ms=True)} / {formatear_tiempo(self.duracion_total, incluir_ms=True)}"
        )
        if self.reproduciendo and not self.pausado:
            self._reproducir_desde(nueva, hasta=self.fin_preescucha)

    def _al_mover_slider(self, valor_str: str):
        if self.arrastrando_slider:
            val = float(valor_str)
            self.lbl_tiempo_var.set(
                f"{formatear_tiempo(val, incluir_ms=True)} / {formatear_tiempo(self.duracion_total, incluir_ms=True)}"
            )

    def _programar_tick(self):
        if not self.arrastrando_slider and self.reproduciendo and not self.pausado:
            actual = self._posicion_actual()
            if self.fin_preescucha is not None and actual >= self.fin_preescucha:
                self._detener_reproduccion()
            elif self.duracion_total > 0 and actual >= self.duracion_total:
                self._detener_reproduccion()
            else:
                self.slider_pos.set(actual)
                self.lbl_tiempo_var.set(
                    f"{formatear_tiempo(actual, incluir_ms=True)} / {formatear_tiempo(self.duracion_total, incluir_ms=True)}"
                )
        self._after_id = self.root.after(200, self._programar_tick)

    def _marcar_inicio(self):
        if not self.ruta_audio:
            messagebox.showwarning("Sin audio", "Carga un audio primero.")
            return
        self.inicio_var.set(formatear_tiempo(self._posicion_actual(), incluir_ms=True))

    def _marcar_fin(self):
        if not self.ruta_audio:
            messagebox.showwarning("Sin audio", "Carga un audio primero.")
            return
        self.fin_var.set(formatear_tiempo(self._posicion_actual(), incluir_ms=True))

    def _refrescar_tabla(self, seleccionar_idx: int | None = None):
        for item in self.tree.get_children():
            self.tree.delete(item)
        for idx, frag in enumerate(self.fragmentos, start=1):
            dur = frag["fin"] - frag["inicio"]
            self.tree.insert(
                "",
                "end",
                values=(
                    idx,
                    formatear_tiempo(frag["inicio"], incluir_ms=True),
                    formatear_tiempo(frag["fin"], incluir_ms=True),
                    formatear_tiempo(dur, incluir_ms=True),
                    frag["etiqueta"]
                )
            )
        self.titulo_lista_var.set(f"3. Fragmentos marcados ({len(self.fragmentos)})")
        if seleccionar_idx is not None and 0 <= seleccionar_idx < len(self.fragmentos):
            item_id = self.tree.get_children()[seleccionar_idx]
            self.tree.selection_set(item_id)
            self.btn_actualizar.configure(state="normal")
        else:
            self.btn_actualizar.configure(state="disabled")

    def _validar_tramo_inputs(self) -> tuple[float, float, str] | None:
        ini = parsear_tiempo(self.inicio_var.get())
        fin = parsear_tiempo(self.fin_var.get())
        etiqueta = self.etiqueta_var.get().strip()

        if ini is None or fin is None:
            messagebox.showwarning(
                "Tiempo inválido",
                "Usa formatos como HH:MM:SS.mmm, MM:SS.ms o segundos (ej. 00:12:30.450)."
            )
            return None
        if fin <= ini:
            messagebox.showwarning("Rango inválido", "El tiempo de FIN debe ser mayor que el de INICIO.")
            return None
        if self.duracion_total > 0 and fin > self.duracion_total + 0.5:
            messagebox.showwarning(
                "Fuera de rango",
                f"El FIN supera la duración total ({formatear_tiempo(self.duracion_total, incluir_ms=True)})."
            )
            return None
        return ini, fin, etiqueta

    def _agregar_tramo(self):
        validado = self._validar_tramo_inputs()
        if validado is None:
            return
        ini, fin, etiqueta = validado

        # Deseleccionar para evitar confusión visual con una fila anterior.
        seleccion = self.tree.selection()
        if seleccion:
            self.tree.selection_remove(seleccion)

        self.fragmentos.append({"inicio": ini, "fin": fin, "etiqueta": etiqueta})
        self._log(
            f"Tramo #{len(self.fragmentos)} agregado: "
            f"{formatear_tiempo(ini, incluir_ms=True)} -> {formatear_tiempo(fin, incluir_ms=True)} "
            f"({etiqueta or 'sin etiqueta'})"
        )
        self.inicio_var.set(formatear_tiempo(fin, incluir_ms=True))
        self.etiqueta_var.set("")
        self._refrescar_tabla()

    def _actualizar_tramo_seleccionado(self):
        seleccion = self.tree.selection()
        if not seleccion:
            messagebox.showinfo("Sin selección", "Selecciona un tramo en la tabla para actualizarlo.")
            return
        validado = self._validar_tramo_inputs()
        if validado is None:
            return
        ini, fin, etiqueta = validado

        indice = self.tree.index(seleccion[0])
        self.fragmentos[indice] = {"inicio": ini, "fin": fin, "etiqueta": etiqueta}
        self._log(
            f"Tramo #{indice + 1} actualizado: "
            f"{formatear_tiempo(ini, incluir_ms=True)} -> {formatear_tiempo(fin, incluir_ms=True)}"
        )
        self._refrescar_tabla(seleccionar_idx=indice)

    def _limpiar_seleccion_y_nuevo(self):
        seleccion = self.tree.selection()
        if seleccion:
            self.tree.selection_remove(seleccion)
        self.etiqueta_var.set("")
        self.btn_actualizar.configure(state="disabled")
        self._log("Selección limpiada: listo para agregar un tramo nuevo.")

    def _al_seleccionar_tramo(self, _event):
        seleccion = self.tree.selection()
        if not seleccion:
            self.btn_actualizar.configure(state="disabled")
            return
        frag = self.fragmentos[self.tree.index(seleccion[0])]
        self.inicio_var.set(formatear_tiempo(frag["inicio"], incluir_ms=True))
        self.fin_var.set(formatear_tiempo(frag["fin"], incluir_ms=True))
        self.etiqueta_var.set(frag["etiqueta"])
        self.btn_actualizar.configure(state="normal")

    def _escuchar_tramo_seleccionado(self):
        seleccion = self.tree.selection()
        if not seleccion:
            messagebox.showinfo("Seleccionar tramo", "Selecciona un fragmento en la tabla para escucharlo.")
            return
        frag = self.fragmentos[self.tree.index(seleccion[0])]
        self._reproducir_desde(frag["inicio"], hasta=frag["fin"])

    def _mover_tramo(self, delta: int):
        seleccion = self.tree.selection()
        if not seleccion:
            return
        idx = self.tree.index(seleccion[0])
        nuevo_idx = idx + delta
        if not (0 <= nuevo_idx < len(self.fragmentos)):
            return
        self.fragmentos[idx], self.fragmentos[nuevo_idx] = self.fragmentos[nuevo_idx], self.fragmentos[idx]
        self._refrescar_tabla(seleccionar_idx=nuevo_idx)

    def _quitar_tramo(self):
        seleccion = self.tree.selection()
        if not seleccion:
            return
        idx = self.tree.index(seleccion[0])
        del self.fragmentos[idx]
        self._refrescar_tabla()

    def _guardar_marcas(self):
        if not self.fragmentos:
            messagebox.showinfo("Sin marcas", "No hay fragmentos para guardar.")
            return
        archivo = filedialog.asksaveasfilename(
            title="Guardar marcas de fragmentos",
            defaultextension=".json",
            filetypes=[("JSON", "*.json")]
        )
        if not archivo:
            return
        payload = {
            "audio_origen": str(self.ruta_audio) if self.ruta_audio else "",
            "prefijo": self.base_nombre_var.get(),
            "fragmentos": self.fragmentos
        }
        with open(archivo, "w", encoding="utf-8") as f:
            json.dump(payload, f, ensure_ascii=False, indent=2)
        self._log(f"Marcas guardadas en: {archivo}")

    def _cargar_marcas(self):
        archivo = filedialog.askopenfilename(
            title="Cargar marcas de fragmentos",
            filetypes=[("JSON", "*.json"), ("Todos los archivos", "*.*")]
        )
        if not archivo:
            return
        try:
            with open(archivo, "r", encoding="utf-8") as f:
                data = json.load(f)
            cargados = []
            for item in data.get("fragmentos", []):
                ini = float(item["inicio"])
                fin = float(item["fin"])
                if fin > ini >= 0:
                    cargados.append({
                        "inicio": ini,
                        "fin": fin,
                        "etiqueta": str(item.get("etiqueta", ""))
                    })
            self.fragmentos = cargados
            if data.get("prefijo"):
                self.base_nombre_var.set(str(data["prefijo"]))
            self._refrescar_tabla()
            self._log(f"Cargados {len(self.fragmentos)} fragmentos desde: {Path(archivo).name}")
        except Exception as exc:
            messagebox.showerror("Error al cargar", f"No se pudo leer el archivo JSON:\n{exc}")

    def _iniciar_exportacion(self):
        if not self.ruta_audio or not self.ruta_audio.is_file():
            messagebox.showwarning("Sin audio", "Carga un archivo de audio válido primero.")
            return
        if not self.fragmentos:
            messagebox.showwarning("Sin fragmentos", "Agrega al menos un fragmento a la lista.")
            return

        destino_str = self.destino_var.get().strip()
        if not destino_str:
            messagebox.showwarning("Carpeta destino", "Elige una carpeta de destino para exportar.")
            return

        ffmpeg_exe = obtener_ffmpeg_exe()
        if not ffmpeg_exe:
            messagebox.showerror(
                "FFmpeg no encontrado",
                "No se encontró el binario de FFmpeg.\nInstala 'imageio-ffmpeg' (pip install imageio-ffmpeg)."
            )
            return

        try:
            fade_ms = max(0, int(self.fade_ms_var.get()))
        except (tk.TclError, ValueError):
            messagebox.showwarning("Fade", "Ingresa un valor numérico en milisegundos para el fade.")
            return

        destino = Path(destino_str).resolve()
        try:
            destino.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("Error de carpeta", f"No se pudo crear la carpeta destino:\n{exc}")
            return

        prefijo = sanear_nombre(self.base_nombre_var.get().strip(), "clip")
        formato_sel = self.formato_salida_var.get()
        modo_salida = self.modo_salida_var.get()
        copia_rapida = self.copia_rapida_var.get()
        crear_indice = self.generar_indice_var.get()

        unir_clips = modo_salida in ("Recortes + audio unido", "Solo audio unido")
        conservar_clips = modo_salida in ("Recortes individuales", "Recortes + audio unido")
        pasos_totales = len(self.fragmentos) + (1 if unir_clips else 0)

        self._detener_reproduccion()
        self.btn_exportar.configure(state="disabled")
        self.lbl_estado_export.configure(text="Exportando...")
        self.barra["value"] = 0
        self.barra.configure(maximum=pasos_totales)

        hilo = threading.Thread(
            target=self._exportar_lote,
            args=(
                ffmpeg_exe, destino, prefijo, formato_sel,
                unir_clips, conservar_clips, copia_rapida, fade_ms, crear_indice
            ),
            daemon=True
        )
        hilo.start()

    def _exportar_lote(
        self,
        ffmpeg_exe: str,
        destino: Path,
        prefijo: str,
        formato_sel: str,
        unir_clips: bool,
        conservar_clips: bool,
        copia_rapida: bool,
        fade_ms: int,
        crear_indice: bool
    ):
        total = len(self.fragmentos)
        ext_salida = self.ruta_audio.suffix.lower().lstrip(".") if formato_sel == "original" else formato_sel
        if not ext_salida:
            ext_salida = "mp3"

        digitos = max(2, len(str(total)))
        filas_csv: list[list[str | float]] = []
        clips_generados: list[Path] = []
        exitos = 0
        fallos = 0
        ruta_unido: Path | None = None

        self._log(f"Iniciando exportación de {total} fragmento(s) a {destino}...")

        temp_ctx = tempfile.TemporaryDirectory(prefix="recortador_audio_")
        try:
            carpeta_clips = destino if conservar_clips else Path(temp_ctx.name)

            for idx, frag in enumerate(self.fragmentos, start=1):
                ini = frag["inicio"]
                fin = frag["fin"]
                dur = fin - ini
                etiqueta_limpia = sanear_nombre(frag["etiqueta"], "") if frag["etiqueta"].strip() else ""
                sufijo_etiqueta = f"_{etiqueta_limpia}" if etiqueta_limpia else ""
                nombre_archivo = f"{prefijo}_{str(idx).zfill(digitos)}{sufijo_etiqueta}.{ext_salida}"
                ruta_salida = carpeta_clips / nombre_archivo

                cmd = [
                    ffmpeg_exe,
                    "-y",
                    "-ss", f"{ini:.3f}",
                    "-t", f"{dur:.3f}",
                    "-i", str(self.ruta_audio)
                ]

                if copia_rapida and formato_sel == "original" and fade_ms == 0:
                    cmd += ["-c", "copy"]
                else:
                    if fade_ms > 0:
                        fade_seg = fade_ms / 1000.0
                        fade_out_inicio = max(0.0, dur - fade_seg)
                        filtro = (
                            f"afade=t=in:st=0:d={fade_seg:.3f},"
                            f"afade=t=out:st={fade_out_inicio:.3f}:d={fade_seg:.3f}"
                        )
                        cmd += ["-af", filtro]
                    cmd += _args_codec_audio(ext_salida)

                cmd.append(str(ruta_salida))

                try:
                    proc = subprocess.run(
                        cmd,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                    )
                    if proc.returncode == 0 and ruta_salida.is_file():
                        exitos += 1
                        clips_generados.append(ruta_salida)
                        self._log(f"[{idx}/{total}] OK -> {nombre_archivo} ({formatear_tiempo(dur, incluir_ms=True)})")
                        filas_csv.append([
                            idx,
                            nombre_archivo if conservar_clips else "(temporal)",
                            formatear_tiempo(ini, incluir_ms=True),
                            formatear_tiempo(fin, incluir_ms=True),
                            round(dur, 3),
                            formatear_tiempo(dur, incluir_ms=True),
                            frag["etiqueta"]
                        ])
                    else:
                        fallos += 1
                        self._log(f"[{idx}/{total}] ERROR en {nombre_archivo}")
                except Exception as exc:
                    fallos += 1
                    self._log(f"[{idx}/{total}] ERROR en {nombre_archivo}: {exc}")

                self.root.after(
                    0,
                    lambda v=idx: (
                        self.barra.configure(value=v),
                        self.lbl_estado_export.configure(text=f"Recortando {v} de {total}...")
                    )
                )

            if unir_clips:
                self.root.after(0, lambda: self.lbl_estado_export.configure(text="Uniendo audio final..."))
                if len(clips_generados) >= 1:
                    lista_concat = Path(temp_ctx.name) / "concat_list.txt"
                    with open(lista_concat, "w", encoding="utf-8") as f:
                        for clip_path in clips_generados:
                            f.write(f"file '{_escapar_ruta_concat(clip_path)}'\n")

                    ruta_unido = destino / f"{prefijo}_unido.{ext_salida}"
                    cmd_union = [
                        ffmpeg_exe,
                        "-y",
                        "-f", "concat",
                        "-safe", "0",
                        "-i", str(lista_concat),
                    ]
                    cmd_union += _args_codec_audio(ext_salida) or ["-c:a", "copy"]
                    cmd_union.append(str(ruta_unido))

                    try:
                        proc_union = subprocess.run(
                            cmd_union,
                            stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE,
                            text=True,
                            encoding="utf-8",
                            errors="replace",
                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
                        )
                        if proc_union.returncode == 0 and ruta_unido.is_file():
                            self._log(f"[UNIÓN] OK -> {ruta_unido.name}")
                            dur_total_union = sum(f["fin"] - f["inicio"] for f in self.fragmentos)
                            filas_csv.append([
                                "UNIDO",
                                ruta_unido.name,
                                "",
                                "",
                                round(dur_total_union, 3),
                                formatear_tiempo(dur_total_union, incluir_ms=True),
                                "Audio unido"
                            ])
                        else:
                            fallos += 1
                            ruta_unido = None
                            self._log("[UNIÓN] ERROR al concatenar los fragmentos.")
                    except Exception as exc:
                        fallos += 1
                        ruta_unido = None
                        self._log(f"[UNIÓN] ERROR: {exc}")
                else:
                    fallos += 1
                    self._log("[UNIÓN] Omitida: no hay fragmentos válidos para unir.")

                self.root.after(0, lambda v=total + 1: self.barra.configure(value=v))
        finally:
            try:
                temp_ctx.cleanup()
            except Exception:
                pass

        ruta_csv = None
        if crear_indice and filas_csv:
            ruta_csv = destino / f"{prefijo}_indice_fragmentos.csv"
            with open(ruta_csv, "w", newline="", encoding="utf-8-sig") as f:
                writer = csv.writer(f)
                writer.writerow([
                    "orden",
                    "archivo_clip",
                    "inicio",
                    "fin",
                    "duracion_segundos",
                    "duracion_formato",
                    "etiqueta"
                ])
                writer.writerows(filas_csv)
            self._log(f"Índice CSV generado: {ruta_csv}")

        resumen = f"Clips OK: {exitos} | Fallos: {fallos}\nCarpeta:\n{destino}"
        if ruta_unido:
            resumen += f"\n\nAudio unido:\n{ruta_unido.name}"
        if ruta_csv:
            resumen += f"\n\nÍndice CSV:\n{ruta_csv.name}"

        self._log(f"Finalizado: {exitos} clips OK, {fallos} fallos.")
        self.root.after(
            0,
            lambda msg=resumen: (
                self.btn_exportar.configure(state="normal"),
                self.lbl_estado_export.configure(text="Completado"),
                messagebox.showinfo("Exportación finalizada", msg)
            )
        )

    def _al_cerrar(self):
        if self._after_id is not None:
            try:
                self.root.after_cancel(self._after_id)
            except Exception:
                pass
        self._detener_reproduccion()
        if self.mixer_listo:
            try:
                mixer.quit()
            except Exception:
                pass
        self.root.destroy()


if __name__ == "__main__":
    root_app = tk.Tk()
    RecortadorClasesApp(root_app)
    root_app.mainloop()