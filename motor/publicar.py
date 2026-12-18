"""Publicador de @ntmsinmenu (NTM Sin Menú). Clon del motor de SQC con las reglas del operador.

El repo guarda solo paquetes/<ID>/<rev>/agenda.json (espejo de la fila del calendario, lo escribe Claude).
Todo lo demás se baja de Drive en el momento por su ID (carpeta "04 Contenidos aprobados", compartida por enlace):
manifiesto (Publicacion.json), Copy.txt, imágenes, video y portada. Cada archivo se verifica contra el SHA-256
del manifiesto antes de publicar. Sin límite de tamaño: los videos se suben a Meta por subida reanudable.

Cada corrida (GitHub Actions, cada 15 min):
  1. config.json: activacion true y la cuenta de Meta debe ser exactamente @ntmsinmenu (por ID y usuario).
  2. Solo filas PENDIENTE, APROBADO/SI, con hora llegada y dentro de la ventana [hora, hora + VENTANA].
     Pasada la ventana: BLOQUEADO (vencida). Una sola publicación por corrida.
  3. Cruza fila, manifiesto, revisión, formato, fecha, carpeta y hashes. Cualquier diferencia: BLOQUEADO.
  4. Marca EN_CURSO y lo guarda en el repo antes de publicar: si la corrida muere, la siguiente marca INCIERTO.
     Revisa el perfil para no duplicar.
  5. Error temporal: un solo reintento, 10 min después como mínimo. Permisos/formato/cuenta: no reintenta.
  6. Escribe Publicacion_resultado.json junto a agenda.json (Claude lo copia al calendario y a Drive).

Modos: SECO=1 no llama a Meta ni escribe estados (sirve para probar descargas y validaciones).
        PRUEBA=1 valida y baja todos los PENDIENTE sin mirar la hora, sin publicar (diagnóstico).
Nunca imprime el token.
"""
import json, os, sys, time, glob, hashlib, subprocess, datetime, tempfile, shutil
import urllib.request, urllib.parse, urllib.error

API_VER = "v24.0"
API = f"https://graph.facebook.com/{API_VER}"
SECO = os.environ.get("SECO") == "1"
PRUEBA = os.environ.get("PRUEBA") == "1"
TOKEN = os.environ.get("TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "tommycarajo/ntm-sin-menu")
FORZAR_AHORA = os.environ.get("AHORA")
VENTANA = datetime.timedelta(minutes=40)
REINTENTO_ESPERA = datetime.timedelta(minutes=10)
TZ = datetime.timezone(datetime.timedelta(hours=-3))  # America/Argentina/Buenos_Aires
CERRADOS = {"PROGRAMADO", "PUBLICADO", "BLOQUEADO", "ERROR", "INCIERTO", "CANCELADO"}
TMP = tempfile.mkdtemp(prefix="ntm_")


class ErrorAPI(Exception):
    def __init__(self, msg, temporal, etapa):
        super().__init__(msg); self.temporal = temporal; self.etapa = etapa


class Bloqueo(Exception):
    pass


def ahora():
    return datetime.datetime.fromisoformat(FORZAR_AHORA) if FORZAR_AHORA else datetime.datetime.now(datetime.timezone.utc)


def sha256(ruta):
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def _abrir(req, etapa, timeout=300):
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        cuerpo = e.read().decode(errors="replace")[:800]
        try:
            err = json.loads(cuerpo).get("error", {})
        except Exception:
            err = {}
        codigo = err.get("code")
        temporal = e.code >= 500 or bool(err.get("is_transient")) or codigo in (1, 2, 4, 17, 32, 341, 613)
        raise ErrorAPI(f"HTTP {e.code} code={codigo} {err.get('message', cuerpo)}", temporal, etapa)
    except (urllib.error.URLError, TimeoutError) as e:
        raise ErrorAPI(f"red: {e}", True, etapa)


def call(method, url, data, etapa):
    data = dict(data, access_token=TOKEN)
    if method == "GET":
        req = urllib.request.Request(url + "?" + urllib.parse.urlencode(data))
    else:
        req = urllib.request.Request(url, data=urllib.parse.urlencode(data).encode(), method=method)
    return json.load(_abrir(req, etapa))


# ---------- Drive ----------
def bajar_drive(file_id, destino):
    """Baja un archivo de la carpeta compartida por enlace. Sin límite de tamaño."""
    url = "https://drive.usercontent.google.com/download?" + urllib.parse.urlencode(
        {"id": file_id, "export": "download", "confirm": "t"})
    for intento in range(3):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "ntm-publicador"}), timeout=600) as r, \
                    open(destino, "wb") as f:
                if "text/html" in (r.headers.get("Content-Type") or ""):
                    raise Bloqueo(f"Drive no entregó el archivo {file_id} (¿la carpeta dejó de estar compartida por enlace?)")
                shutil.copyfileobj(r, f, 1 << 20)
            return destino
        except Bloqueo:
            raise
        except Exception as e:
            if intento == 2:
                raise ErrorAPI(f"no se pudo bajar {file_id} de Drive: {e}", True, "bajar_drive")
            time.sleep(5)


def bajar_y_verificar(file_id, nombre, sha_esperado, carpeta_tmp):
    ruta = bajar_drive(file_id, os.path.join(carpeta_tmp, nombre))
    if sha_esperado and sha256(ruta) != sha_esperado:
        raise Bloqueo(f"{nombre}: el archivo de Drive no coincide con el hash aprobado del manifiesto")
    if os.path.getsize(ruta) == 0:
        raise Bloqueo(f"{nombre}: archivo vacío")
    return ruta


def es_jpeg(ruta):
    with open(ruta, "rb") as f:
        return f.read(3) == b"\xff\xd8\xff"


def es_mp4_o_mov(ruta):
    with open(ruta, "rb") as f:
        cab = f.read(12)
    return cab[4:8] == b"ftyp"


# ---------- validación ----------
def normalizar(man):
    """Acepta los dos formatos de manifiesto del equipo creativo (Publicacion.json y manifest.json)."""
    m = dict(man)
    m["format"] = man.get("format") or man.get("formato")
    m["folder_id"] = man.get("folder_id") or man.get("carpeta_id")
    if "approved" not in man:
        m["approved"] = str(man.get("aprobado", "")).upper() == "SI" and \
            str(man.get("estado_creativo", "APROBADO")).upper() == "APROBADO"
    if not man.get("account_handle") and man.get("cuenta"):
        m["account_handle"] = man["cuenta"]
    cp = man.get("copy")
    if isinstance(cp, dict):
        m.setdefault("copy_file_id", cp.get("file_id")); m.setdefault("copy_sha256", cp.get("sha256"))
    media = []
    for it in man.get("media", []):
        it = dict(it); it.setdefault("nombre", it.get("archivo")); media.append(it)
    m["media"] = media
    cov = man.get("cover") or man.get("portada")
    if isinstance(cov, dict):
        m.setdefault("cover_file_id", cov.get("file_id")); m.setdefault("cover_sha256", cov.get("sha256"))
        m.setdefault("cover_nombre", cov.get("archivo") or cov.get("nombre"))
    return m


def validar_metadatos(ag, man, ig_id):
    p = []
    pares = (("id", "id"), ("revision", "revision"), ("formato", "format"), ("programar_at", "programar_at"), ("carpeta_id", "folder_id"))
    for k_ag, k_man in pares:
        if str(ag.get(k_ag)) != str(man.get(k_man)):
            p.append(f"{k_ag} distinto entre calendario ({ag.get(k_ag)}) y manifiesto ({man.get(k_man)})")
    if ag.get("estado_creativo") != "APROBADO": p.append("estado_creativo no es APROBADO")
    if ag.get("aprobado") != "SI": p.append("aprobado no es SI")
    if man.get("approved") is not True: p.append("el manifiesto no tiene approved=true")
    for campo in ("revision", "carpeta_id", "manifiesto_id"):
        if not ag.get(campo): p.append(f"{campo} vacío en el calendario")
    if man.get("account_id") and str(man["account_id"]) != str(ig_id): p.append("el manifiesto apunta a otra cuenta")
    if man.get("account_handle") and man["account_handle"].lstrip("@") != "ntmsinmenu": p.append("el manifiesto apunta a otra cuenta")
    if not man.get("copy_file_id"): p.append("el manifiesto no indica Copy.txt")
    items = sorted(man.get("media", []), key=lambda m: m["orden"])
    if [m["orden"] for m in items] != list(range(1, len(items) + 1)): p.append("orden de media con saltos o repetidos")
    if any(not m.get("file_id") for m in items): p.append("algún archivo del manifiesto no tiene file_id")
    fmt = man.get("format")
    if fmt == "POST" and len(items) != 1: p.append("POST con más o menos de una imagen")
    if fmt == "CARRUSEL" and not 2 <= len(items) <= 10: p.append("CARRUSEL fuera de 2–10 slides")
    if fmt == "REEL" and len(items) != 1: p.append("REEL sin un único video")
    if fmt not in ("POST", "CARRUSEL", "REEL"): p.append(f"formato no soportado: {fmt}")
    try:
        datetime.datetime.fromisoformat(ag["programar_at"])
    except Exception:
        p.append("programar_at inválido")
    return p


def preparar_archivos(ag, man):
    """Baja Copy.txt y todos los archivos; verifica hashes y tipos. Devuelve dict con rutas locales."""
    d = os.path.join(TMP, ag["id"], ag["revision"]); os.makedirs(d, exist_ok=True)
    copy = bajar_y_verificar(man["copy_file_id"], "Copy.txt", man.get("copy_sha256"), d)
    texto = open(copy, encoding="utf-8").read()  # exacto, sin tocar
    if not texto.strip():
        raise Bloqueo("Copy.txt vacío")
    items = sorted(man["media"], key=lambda m: m["orden"])
    rutas = []
    for m in items:
        r = bajar_y_verificar(m["file_id"], m["nombre"], m.get("sha256"), d)
        if man["format"] in ("POST", "CARRUSEL") and not es_jpeg(r):
            raise Bloqueo(f"{m['nombre']} no es JPEG (la API de Instagram solo acepta JPEG)")
        if man["format"] == "REEL" and not es_mp4_o_mov(r):
            raise Bloqueo(f"{m['nombre']} no es MP4/MOV")
        rutas.append((m, r))
    portada = None
    if man.get("cover_file_id"):
        portada = bajar_y_verificar(man["cover_file_id"], "Cover" + os.path.splitext(man.get("cover_nombre", "Cover.jpg"))[1],
                                    man.get("cover_sha256"), d)
        if not es_jpeg(portada):
            portada = None  # Instagram exige JPEG para la portada: se usa el primer cuadro y se informa
    return {"texto": texto, "rutas": rutas, "portada": portada, "dir": d}


# ---------- repo ----------
def guardar(msg, rutas=("paquetes",)):
    if SECO or PRUEBA or os.environ.get("GIT_PUSH") != "1":
        return
    subprocess.run(["git", "add", *rutas], check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode != 0:
        subprocess.run(["git", "commit", "-q", "-m", msg], check=True)
        for _ in range(3):
            if subprocess.run(["git", "pull", "--rebase", "-q", "origin", "main"]).returncode == 0 and \
                    subprocess.run(["git", "push", "-q", "origin", "HEAD:main"]).returncode == 0:
                return
            time.sleep(5)
        raise RuntimeError("no se pudo guardar el estado en el repo")


def escribir(ruta, datos):
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2); f.write("\n")


def alojar(archivos, ag):
    """Sube las imágenes (JPEG ya verificados) al repo para que Instagram las lea por URL pública."""
    dest = os.path.join("media", ag["id"], ag["revision"]); os.makedirs(dest, exist_ok=True)
    urls = []
    for nombre, ruta in archivos:
        shutil.copyfile(ruta, os.path.join(dest, nombre))
        urls.append(f"https://raw.githubusercontent.com/{REPO}/main/{dest}/{urllib.parse.quote(nombre)}")
    guardar(f"{ag['id']}: imágenes para publicar", rutas=(dest,))
    for u in urls:  # esperar a que el CDN de GitHub las sirva
        for _ in range(12):
            try:
                with urllib.request.urlopen(urllib.request.Request(u, method="HEAD"), timeout=30) as r:
                    if r.status == 200: break
            except Exception:
                pass
            time.sleep(5)
    return urls


# ---------- Meta ----------
def esperar(cid, etapa):
    for _ in range(90):
        st = call("GET", f"{API}/{cid}", {"fields": "status_code,status"}, etapa)
        if st.get("status_code") == "FINISHED": return
        if st.get("status_code") in ("ERROR", "EXPIRED"): raise ErrorAPI(f"contenedor {cid}: {st}", False, etapa)
        time.sleep(10)
    raise ErrorAPI(f"contenedor {cid} no terminó de procesarse", True, etapa)


def ya_publicado(ig_id, texto, desde):
    r = call("GET", f"{API}/{ig_id}/media", {"fields": "id,caption,timestamp,permalink", "limit": "25"}, "verificar_perfil")
    for m in r.get("data", []):
        t = datetime.datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00"))
        if t >= desde and (m.get("caption") or "").strip() == texto.strip():
            return m
    return None


def subir_video(ig_id, ruta, texto, portada_url):
    d = {"media_type": "REELS", "upload_type": "resumable", "caption": texto, "share_to_feed": "true"}
    if portada_url:
        d["cover_url"] = portada_url
    c = call("POST", f"{API}/{ig_id}/media", d, "crear_contenedor")
    tam = os.path.getsize(ruta)
    with open(ruta, "rb") as f:
        req = urllib.request.Request(f"https://rupload.facebook.com/ig-api-upload/{API_VER}/{c['id']}", data=f.read(), method="POST",
                                     headers={"Authorization": f"OAuth {TOKEN}", "offset": "0", "file_size": str(tam)})
    json.load(_abrir(req, "subir_video", timeout=1800))
    esperar(c["id"], "procesar_video")
    return c["id"]


def publicar(ig_id, ag, man, arch):
    fmt = man["format"]; texto = arch["texto"]
    if fmt == "POST":
        (m, r), = arch["rutas"]
        url, = alojar([(m["nombre"], r)], ag)
        c = call("POST", f"{API}/{ig_id}/media", {"image_url": url, "caption": texto}, "crear_contenedor"); esperar(c["id"], "procesar")
        cid = c["id"]
    elif fmt == "CARRUSEL":
        urls = alojar([(m["nombre"], r) for m, r in arch["rutas"]], ag)
        hijos = []
        for u in urls:
            h = call("POST", f"{API}/{ig_id}/media", {"image_url": u, "is_carousel_item": "true"}, "crear_slide")
            esperar(h["id"], "procesar_slide"); hijos.append(h["id"])
        c = call("POST", f"{API}/{ig_id}/media", {"media_type": "CAROUSEL", "children": ",".join(hijos), "caption": texto}, "crear_contenedor")
        esperar(c["id"], "procesar"); cid = c["id"]
    else:  # REEL: audio original, sin música agregada
        portada_url = alojar([("Cover.jpg", arch["portada"])], ag)[0] if arch["portada"] else None
        cid = subir_video(ig_id, arch["rutas"][0][1], texto, portada_url)
    pub = call("POST", f"{API}/{ig_id}/media_publish", {"creation_id": cid}, "media_publish")
    info = call("GET", f"{API}/{pub['id']}", {"fields": "permalink,timestamp"}, "confirmar")
    return pub["id"], info.get("permalink")


# ---------- ciclo ----------
def main():
    cfg = json.load(open("config.json", encoding="utf-8"))
    ig_id = cfg.get("ig_id")
    if not PRUEBA and not cfg.get("activacion"):
        print("activacion OFF: no se publica nada."); return
    if not ig_id or cfg.get("usuario") != "ntmsinmenu":
        sys.exit("config incompleta: falta ig_id o la cuenta no es ntmsinmenu")
    if not SECO:
        if not TOKEN: sys.exit("falta el secreto INSTAGRAM_ACCESS_TOKEN")
        yo = call("GET", f"{API}/{ig_id}", {"fields": "id,username"}, "verificar_cuenta")
        if yo.get("username") != "ntmsinmenu" or str(yo.get("id")) != str(ig_id):
            sys.exit(f"CUENTA INCORRECTA: {yo.get('username')} ({yo.get('id')}). No se publica nada.")
        print("Cuenta verificada: @ntmsinmenu", ig_id)
    t0 = ahora(); hechos = 0
    for f in sorted(glob.glob("paquetes/*/r*/agenda.json")):
        carpeta = os.path.dirname(f)
        ag = json.load(open(f, encoding="utf-8"))
        est = ag.get("estado_operativo")
        res_ruta = os.path.join(carpeta, "Publicacion_resultado.json")
        res = {"id": ag["id"], "revision": ag["revision"], "cuenta": "@ntmsinmenu", "fecha_programada": ag["programar_at"],
               "fecha_publicada": None, "formato": ag["formato"], "trabajo_id": ag.get("trabajo_id"), "media_id": None,
               "permalink": None, "resultado": None, "error": None}

        def cerrar(estado, error=None, **extra):
            ag.update(estado_operativo=estado, error=error, **extra)
            res.update(resultado=estado, error=error)
            if not (SECO or PRUEBA):
                escribir(f, ag); escribir(res_ruta, res); guardar(f"{ag['id']}: {estado}")
            print(estado, ag["id"], error or "")

        if est == "EN_CURSO" and not PRUEBA:
            cerrar("INCIERTO", "La corrida anterior se cortó durante la publicación: requiere verificación humana. No se vuelve a publicar.")
            continue
        reintento = est == "ERROR" and ag.get("reintentar_desde") and ag.get("intentos", 0) == 1
        if est != "PENDIENTE" and not reintento:
            continue
        t = datetime.datetime.fromisoformat(ag["programar_at"])
        if not PRUEBA:
            if t0 < t: continue
            if reintento and t0 < datetime.datetime.fromisoformat(ag["reintentar_desde"]): continue
            if t0 > t + VENTANA:
                cerrar("BLOQUEADO", "Fecha vencida: necesita una nueva fecha en el calendario."); continue
        try:
            d = os.path.join(TMP, ag["id"]); os.makedirs(d, exist_ok=True)
            man_ruta = bajar_drive(ag["manifiesto_id"], os.path.join(d, "Publicacion.json"))
            try:
                man = normalizar(json.load(open(man_ruta, encoding="utf-8")))
            except Exception:
                raise Bloqueo("Publicacion.json no es un JSON válido")
            problemas = validar_metadatos(ag, man, ig_id)
            if problemas: raise Bloqueo("; ".join(problemas))
            arch = preparar_archivos(ag, man)
        except Bloqueo as e:
            cerrar("BLOQUEADO", str(e)); continue
        except ErrorAPI as e:
            print("ERROR TEMPORAL al bajar", ag["id"], e)
            if PRUEBA: continue
            if ag.get("intentos", 0) == 0:
                cerrar("ERROR", f"[{e.etapa}] {e}", intentos=1, reintentar_desde=(ahora() + REINTENTO_ESPERA).isoformat())
            else:
                cerrar("ERROR", f"[{e.etapa}] {e}", intentos=ag.get("intentos", 0) + 1, reintentar_desde=None)
            break
        if PRUEBA:
            print("OK (prueba, no se publica)", ag["id"], ag["revision"], man["format"], f"{len(arch['rutas'])} archivo(s) verificados",
                  "portada OK" if arch["portada"] else ("portada no JPEG: se usará el primer cuadro" if man.get("cover_file_id") else ""))
            continue
        if not SECO:
            previo = ya_publicado(ig_id, arch["texto"], t - datetime.timedelta(hours=1))
            if previo:
                res.update(media_id=previo["id"], permalink=previo.get("permalink"), fecha_publicada=previo["timestamp"])
                cerrar("PUBLICADO", "Ya estaba en el perfil: no se volvió a publicar.", media_id=previo["id"], permalink=previo.get("permalink"))
                continue
        ag.update(estado_operativo="EN_CURSO", trabajo_id=f"ntmsinmenu:{ag['id']}:{ag['revision']}"); res["trabajo_id"] = ag["trabajo_id"]
        if not SECO:
            escribir(f, ag); guardar(f"{ag['id']}: publicando")
        try:
            mid, link = ("SECO-" + ag["id"], None) if SECO else publicar(ig_id, ag, man, arch)
            res.update(media_id=mid, permalink=link, fecha_publicada=ahora().astimezone(TZ).isoformat())
            nota = None if arch["portada"] or not man.get("cover_file_id") else "La portada no era JPEG: se usó el primer cuadro del video."
            cerrar("PUBLICADO", nota, media_id=mid, permalink=link, reintentar_desde=None)
            hechos += 1
        except ErrorAPI as e:
            msg = f"[{e.etapa}] {e}"
            if e.etapa in ("media_publish", "confirmar"):
                cerrar("INCIERTO", "No se pudo confirmar si se publicó: requiere verificación humana. " + msg)
            elif e.temporal and ag.get("intentos", 0) == 0:
                cerrar("ERROR", msg, intentos=1, reintentar_desde=(ahora() + REINTENTO_ESPERA).isoformat())
            else:
                cerrar("ERROR", msg, intentos=ag.get("intentos", 0) + 1, reintentar_desde=None)
        break  # una sola publicación por corrida: nunca varias juntas
    print("listo,", hechos, "publicaciones")


if __name__ == "__main__":
    main()
