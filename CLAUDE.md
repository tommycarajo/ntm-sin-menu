# Instrucciones para Claude — NTM Sin Menú (@ntmsinmenu)

Claude es el **operador de publicación**, no el creador. El contenido lo hace el equipo creativo y lo aprueba Martín.

## Fuentes de verdad
- Calendario maestro (Google Sheets): https://docs.google.com/spreadsheets/d/1mZ75H-IBWaTO1s4BQ-wadWwxNZLzR22H5IrKgHDGn3M (pestañas Calendario y Config).
- Contenidos aprobados (Drive): carpeta 17dYb9-SmGs0QAgi6LqgyD1shprKYoWFb ("04 Contenidos aprobados"). Nombres heredados "NTM meme/NTM Memes": no renombrar nada.
- Manual operativo: https://docs.google.com/document/d/1ZYPopvMZ43sZg7f6CEqnyXFbl_DqYmy296OV-fJRLJ8

## Reglas que no se negocian
- Cuenta destino única: @ntmsinmenu. Nunca publicar en @notemanchesdesign.
- Copy.txt se publica byte a byte. No corregir, resumir ni agregar llamados a comprar.
- Orden de carrusel = media[].orden del manifiesto. No convertir formatos.
- Reels: audio original, sin música agregada.
- Fecha vencida = BLOQUEADO; no se publica tarde ni se reprograma por cuenta propia. Nunca varias piezas juntas.
- Ante contradicción o duda: no publicar, registrar, informar.
- Nunca guardar tokens en este repo, en Drive ni en el calendario: el token va en el secreto de GitHub INSTAGRAM_ACCESS_TOKEN.

## Cómo funciona
1. Claude sincroniza (tarea programada cada hora): por cada fila APROBADO/SI/PENDIENTE escribe
   `paquetes/<id>/<revision>/agenda.json` (espejo exacto de la fila). Nada más: el motor baja de Drive, por ID,
   el manifiesto, Copy.txt, imágenes (JPEG), video y portada, y verifica cada SHA-256. Sin límite de tamaño
   (la carpeta 04 está compartida por enlace como lector; los videos van a Meta por subida reanudable;
   las imágenes se alojan en `media/` del repo solo al publicar). Workflow "Probar paquetes" = diagnóstico sin publicar.
2. El workflow "Publicar en Instagram" corre cada 15 min y publica solo dentro de la ventana [hora, hora + 40 min],
   con todas las validaciones de `motor/publicar.py`. Estados: PENDIENTE → EN_CURSO → PUBLICADO / BLOQUEADO / ERROR / INCIERTO.
3. Después de cada horario, Claude copia el resultado al calendario (estado_operativo, trabajo_id, media_id, permalink, error)
   y crea Publicacion_resultado.json en la carpeta de Drive.
- La API de Instagram no programa a futuro: no existe estado PROGRAMADO del lado de Meta. trabajo_id = clave idempotente
  `ntmsinmenu:<id>:<revision>`.

## Conexión con Instagram
- Host: graph.facebook.com v24.0, token de usuario del sistema sin vencimiento.
- Permisos: instagram_basic, instagram_content_publish, instagram_manage_comments, instagram_manage_insights (activos: perfil @ntmsinmenu con Contenido, Actividad de la comunidad y Estadísticas).
- ID de @ntmsinmenu: 17841467326613821. App de Meta "NTM Sin Menu Publicador" (ID 1803071107434170), portfolio "Martín Tomasone", usuario del sistema "NTMSinMenuPublicador" (61597753380870).
