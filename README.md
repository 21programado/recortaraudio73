# Recortador de Clases y Audios por Fragmentos

Aplicación de escritorio en Python (Tkinter) pensada para escuchar audios largos —como clases, charlas o grabaciones— y marcar, ordenar, guardar y exportar múltiples fragmentos en lote con etiquetas e índice CSV, utilizando ffmpeg (vía imageio-ffmpeg) y pygame para la vista previa.

## Características principales

- Marcación rápida de tramos: reproducí el audio, saltá hacia adelante o atrás (-15s, -5s, +5s, +15s), marcá Inicio y Fin y asigná una etiqueta o tema a cada fragmento.
- Gestión de fragmentos: editá tiempos (HH:MM:SS, MM:SS o segundos), escuchá un tramo específico antes de exportar, reordená la lista (Subir / Bajar) o quitá tramos.
- Guardar y cargar marcas (.json): guardá tus puntos de corte para continuar después o reutilizarlos.
- Exportación en lote: generá todos los clips de una vez con prefijo, numeración automática y etiqueta limpia en el nombre de archivo.
- Formatos, fade y corte rápido: elegí formato de salida (original, mp3, wav, ogg, m4a), aplicá fade in / fade out en milisegundos o usá corte rápido (-c copy) cuando corresponda.
- Índice CSV opcional: genera un archivo _indice_fragmentos.csv en UTF-8 con BOM con inicio, fin, duración y etiqueta de cada clip.

## Formatos de audio soportados

.mp3, .wav, .ogg, .flac, .m4a, .aac, .wma, .opus, .aiff, .alac

## Uso desde código fuente

bash
pip install pygame imageio-ffmpeg mutagen
python recortador_audio.py
