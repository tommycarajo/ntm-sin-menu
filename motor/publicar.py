"""Publicador de @ntmsinmenu (NTM Sin Menú). Clon del motor de SQC con las reglas del operador.

Cada corrida (GitHub Actions, cada 15 min):
  1. config.json: activacion debe ser true y la cuenta de Meta debe ser exactamente @ntmsinmenu.
  2. Recorre paquetes/NTMM-XXXX/rNN/: agenda.json (espejo de la fila del calendario maestro),
     Publicacion.json (manifiesto), Copy.txt, archivos y derivados.json (JPEG para la API).
  3. Cruza todo; ante cualquier contradicción no publica y marca BLOQUEADO.
  4. Publica solo dentro de la ventana [programar_at, programar_at + VENTANA]. Pasada la ventana: BLOQUEADO (vencida).
  5. Antes de publicar marca EN_CURSO y lo guarda en el repo: si la corrida muere, la siguiente marca INCIERTO
     y no vuelve a publicar. Revisa el perfil para no duplicar.
  6. Error temporal: un solo reintento, 10 min después como mínimo. Permisos/formato/cuenta: no reintenta.
  7. Escribe Publicacion_resultado.json en la carpeta del paquete.
Nunca imprime el token. SECO=1 simula sin llamar a la API.
"""
import json, os, sys, time, glob, hashlib, subprocess, datetime, urllib.request, urllib.parse, urllib.error

API = "https://graph.facebook.com/v24.0"
SECO = os.environ.get("SECO") == "1"
TOKEN = os.environ.get("TOKEN", "")
REPO = os.environ.get("GITHUB_REPOSITORY", "tommycarajo/ntm-sin-menu")
FORZAR_AHORA = os.environ.get("AHORA")  # solo para pruebas en seco
VENTANA = datetime.timedelta(minutes=40)
REINTENTO_ESPERA = datetime.timedelta(minutes=10)
TZ = datetime.timezone(datetime.timedelta(hours=-3))  # America/Argentina/Buenos_Aires (sin horario de verano)
ESTADOS_CERRADOS = {"PROGRAMADO", "PUBLICADO", "BLOQUEADO", "ERROR", "INCIERTO", "CANCELADO"}


class ErrorAPI(Exception):
    def __init__(self, msg, temporal, etapa):
        super().__init__(msg); self.temporal = temporal; self.etapa = etapa


def ahora():
    if FORZAR_AHORA:
        return datetime.datetime.fromisoformat(FORZAR_AHORA)
    return datetime.datetime.now(datetime.timezone.utc)


def sha256(ruta):
    h = hashlib.sha256()
    with open(ruta, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def call(method, url, data, etapa):
    data = dict(data, access_token=TOKEN)
    if method == "GET":
        url += "?" + urllib.parse.urlencode(data); payload = None
    else:
        payload = urllib.parse.urlencode(data).encode()
    req = urllib.request.Request(url, data=payload, method=method)
    try:
        return json.load(urllib.request.urlopen(req, timeout=300))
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


def raw(carpeta, nombre):
    return f"https://raw.githubusercontent.com/{REPO}/main/{carpeta}/{nombre}"


def esperar(cid, etapa):
    for _ in range(90):
        st = call("GET", f"{API}/{cid}", {"fields": "status_code,status"}, etapa)
        if st.get("status_code") == "FINISHED":
            return
        if st.get("status_code") in ("ERROR", "EXPIRED"):
            raise ErrorAPI(f"contenedor {cid}: {st}", False, etapa)
        time.sleep(10)
    raise ErrorAPI(f"contenedor {cid} no terminó de procesarse", True, etapa)


def guardar(msg):
    if SECO or os.environ.get("GIT_PUSH") != "1":
        return
    subprocess.run(["git", "add", "paquetes"], check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"]).returncode != 0:
        subprocess.run(["git", "commit", "-q", "-m", msg], check=True)
        subprocess.run(["git", "pull", "--rebase", "-q", "origin", "main"], check=True)
        subprocess.run(["git", "push", "-q", "origin", "HEAD:main"], check=True)


def escribir(ruta, datos):
    with open(ruta, "w", encoding="utf-8") as f:
        json.dump(datos, f, ensure_ascii=False, indent=2)
        f.write("\n")


def validar(carpeta, ag, man, der, ig_id):
    """Devuelve lista de problemas (vacía = todo coincide)."""
    p = []
    for k_ag, k_man in (("id", "id"), ("revision", "revision"), ("formato", "format"), ("programar_at", "programar_at"),
                        ("carpeta_id", "folder_id")):
        if str(ag.get(k_ag)) != str(man.get(k_man)):
            p.append(f"{k_ag} distinto entre calendario ({ag.get(k_ag)}) y manifiesto ({man.get(k_man)})")
    if ag.get("estado_creativo") != "APROBADO": p.append("estado_creativo no es APROBADO")
    if ag.get("aprobado") != "SI": p.append("aprobado no es SI")
    if man.get("approved") is not True: p.append("manifiesto sin approved=true")
    for campo in ("revision", "carpeta_id", "manifiesto_id"):
        if not ag.get(campo): p.append(f"{campo} vacío en el calendario")
    if not carpeta.replace("\\", "/").endswith(f"{ag.get('id')}/{ag.get('revision')}"):
        p.append("la carpeta del paquete no corresponde al id/revisión")
    if man.get("account_id") and str(man["account_id"]) != str(ig_id):
        p.append("el manifiesto apunta a otra cuenta")
    try:
        datetime.datetime.fromisoformat(ag["programar_at"])
    except Exception:
        p.append("programar_at inválido")
    # archivos y hashes
    copy = os.path.join(carpeta, "Copy.txt")
    if not os.path.exists(copy): p.append("falta Copy.txt")
    elif man.get("copy_sha256") and sha256(copy) != man["copy_sha256"]: p.append("Copy.txt no coincide con el hash aprobado")
    items = sorted(man.get("media", []), key=lambda m: m["orden"])
    if [m["orden"] for m in items] != list(range(1, len(items) + 1)): p.append("orden de media con saltos o repetidos")
    for m in items:
        r = os.path.join(carpeta, m["nombre"])
        if not os.path.exists(r): p.append(f"falta {m['nombre']}")
        elif m.get("sha256") and sha256(r) != m["sha256"]: p.append(f"{m['nombre']} no coincide con el hash aprobado")
    if man.get("cover_file_id"):
        r = os.path.join(carpeta, "Cover.png")
        if not os.path.exists(r): p.append("falta Cover.png")
        elif man.get("cover_sha256") and sha256(r) != man["cover_sha256"]: p.append("Cover.png no coincide con el hash aprobado")
    for orig, d in der.items():
        r = os.path.join(carpeta, d["archivo"])
        if not os.path.exists(r) or sha256(r) != d["sha256"]: p.append(f"derivado de {orig} faltante o alterado")
    fmt = man.get("format")
    if fmt == "POST" and len(items) != 1: p.append("POST con más de una imagen")
    if fmt == "CARRUSEL" and not 2 <= len(items) <= 10: p.append("CARRUSEL fuera de 2–10 slides")
    if fmt == "REEL" and (len(items) != 1 or not items[0]["nombre"].lower().endswith((".mp4", ".mov"))): p.append("REEL sin un único video")
    if fmt in ("POST", "CARRUSEL") and any(m["nombre"] not in der for m in items): p.append("falta el JPEG para la API de alguna imagen")
    if fmt not in ("POST", "CARRUSEL", "REEL"): p.append(f"formato no soportado: {fmt}")
    return p


def ya_publicado(ig_id, texto, desde):
    """True si en el perfil ya hay un posteo con el mismo copy desde 'desde'."""
    if SECO:
        return False
    r = call("GET", f"{API}/{ig_id}/media", {"fields": "id,caption,timestamp,permalink", "limit": "25"}, "verificar_perfil")
    for m in r.get("data", []):
        t = datetime.datetime.fromisoformat(m["timestamp"].replace("+0000", "+00:00"))
        if t >= desde and (m.get("caption") or "").strip() == texto.strip():
            return m
    return None


def publicar(carpeta, man, der, ig_id):
    texto = open(os.path.join(carpeta, "Copy.txt"), encoding="utf-8").read()  # exacto, sin tocar
    items = sorted(man["media"], key=lambda m: m["orden"])
    fmt = man["format"]
    if SECO:
        return "SECO-" + man["id"], None
    if fmt == "POST":
        c = call("POST", f"{API}/{ig_id}/media", {"image_url": raw(carpeta, der[items[0]["nombre"]]["archivo"]), "caption": texto}, "crear_contenedor")
        esperar(c["id"], "procesar")
    elif fmt == "CARRUSEL":
        hijos = []
        for m in items:
            h = call("POST", f"{API}/{ig_id}/media", {"image_url": raw(carpeta, der[m["nombre"]]["archivo"]), "is_carousel_item": "true"}, "crear_slide")
            esperar(h["id"], "procesar_slide"); hijos.append(h["id"])
        c = call("POST", f"{API}/{ig_id}/media", {"media_type": "CAROUSEL", "children": ",".join(hijos), "caption": texto}, "crear_contenedor")
        esperar(c["id"], "procesar")
    else:  # REEL: conserva el audio original, no agrega música
        d = {"media_type": "REELS", "video_url": raw(carpeta, items[0]["nombre"]), "caption": texto, "share_to_feed": "true"}
        if "Cover.png" in der:
            d["cover_url"] = raw(carpeta, der["Cover.png"]["archivo"])
        c = call("POST", f"{API}/{ig_id}/media", d, "crear_contenedor")
        esperar(c["id"], "procesar")
    pub = call("POST", f"{API}/{ig_id}/media_publish", {"creation_id": c["id"]}, "media_publish")
    info = call("GET", f"{API}/{pub['id']}", {"fields": "permalink,timestamp"}, "confirmar")
    return pub["id"], info.get("permalink")


def main():
    cfg = json.load(open("config.json", encoding="utf-8"))
    if not cfg.get("activacion"):
        print("activacion OFF: no se publica nada."); return
    ig_id = cfg.get("ig_id")
    if not ig_id or cfg.get("usuario") != "ntmsinmenu":
        sys.exit("config incompleta: falta ig_id o la cuenta no es ntmsinmenu")
    if not SECO:
        if not TOKEN:
            sys.exit("falta el secreto INSTAGRAM_ACCESS_TOKEN")
        yo = call("GET", f"{API}/{ig_id}", {"fields": "id,username"}, "verificar_cuenta")
        if yo.get("username") != "ntmsinmenu" or str(yo.get("id")) != str(ig_id):
            sys.exit(f"CUENTA INCORRECTA: {yo.get('username')} ({yo.get('id')}). No se publica nada.")
    t0 = ahora(); hechos = 0
    for f in sorted(glob.glob("paquetes/*/r*/agenda.json")):
        carpeta = os.path.dirname(f)
        ag = json.load(open(f, encoding="utf-8"))
        est = ag.get("estado_operativo")
        if est == "EN_CURSO":  # una corrida anterior murió a mitad de camino
            ag.update(estado_operativo="INCIERTO", error="La corrida anterior se cortó durante la publicación: requiere verificación humana.")
            escribir(f, ag); guardar(f"{ag['id']}: INCIERTO"); continue
        reintento = est == "ERROR" and ag.get("reintentar_desde") and ag.get("intentos", 0) == 1
        if est in ESTADOS_CERRADOS and not reintento:
            continue
        if est != "PENDIENTE" and not reintento:
            continue
        man = json.load(open(os.path.join(carpeta, "Publicacion.json"), encoding="utf-8"))
        der_ruta = os.path.join(carpeta, "derivados.json")
        der = json.load(open(der_ruta, encoding="utf-8")) if os.path.exists(der_ruta) else {}
        t = datetime.datetime.fromisoformat(ag["programar_at"])
        if t0 < t:
            continue
        if reintento and t0 < datetime.datetime.fromisoformat(ag["reintentar_desde"]):
            continue
        res = {"id": ag["id"], "revision": ag["revision"], "cuenta": "@ntmsinmenu", "fecha_programada": ag["programar_at"],
               "fecha_publicada": None, "formato": ag["formato"], "trabajo_id": ag.get("trabajo_id"), "media_id": None,
               "resultado": None, "error": None}
        if t0 > t + VENTANA:
            ag.update(estado_operativo="BLOQUEADO", error="Fecha vencida: necesita una nueva fecha en el calendario.")
            res.update(resultado="BLOQUEADO", error=ag["error"])
            escribir(f, ag); escribir(os.path.join(carpeta, "Publicacion_resultado.json"), res)
            guardar(f"{ag['id']}: BLOQUEADO (vencida)"); continue
        problemas = validar(carpeta, ag, man, der, ig_id)
        if problemas:
            ag.update(estado_operativo="BLOQUEADO", error="; ".join(problemas))
            res.update(resultado="BLOQUEADO", error=ag["error"])
            escribir(f, ag); escribir(os.path.join(carpeta, "Publicacion_resultado.json"), res)
            guardar(f"{ag['id']}: BLOQUEADO"); print("BLOQUEADO", ag["id"], problemas); continue
        texto = open(os.path.join(carpeta, "Copy.txt"), encoding="utf-8").read()
        previo = ya_publicado(ig_id, texto, t - datetime.timedelta(hours=1))
        if previo:
            ag.update(estado_operativo="PUBLICADO", media_id=previo["id"], permalink=previo.get("permalink"), error=None)
            res.update(resultado="PUBLICADO", media_id=previo["id"], fecha_publicada=previo["timestamp"], error="Ya estaba en el perfil: no se volvió a publicar.")
            escribir(f, ag); escribir(os.path.join(carpeta, "Publicacion_resultado.json"), res)
            guardar(f"{ag['id']}: ya estaba publicado"); continue
        ag.update(estado_operativo="EN_CURSO", trabajo_id=f"ntmsinmenu:{ag['id']}:{ag['revision']}")
        res["trabajo_id"] = ag["trabajo_id"]
        escribir(f, ag); guardar(f"{ag['id']}: publicando")
        try:
            mid, link = publicar(carpeta, man, der, ig_id)
            ag.update(estado_operativo="PUBLICADO", media_id=mid, permalink=link, error=None, reintentar_desde=None)
            res.update(resultado="PUBLICADO", media_id=mid, fecha_publicada=ahora().astimezone(TZ).isoformat())
            print("PUBLICADO", ag["id"], link); hechos += 1
        except ErrorAPI as e:
            res["error"] = f"[{e.etapa}] {e}"
            if e.etapa in ("media_publish", "confirmar"):
                ag.update(estado_operativo="INCIERTO", error="No se pudo confirmar si se publicó: requiere verificación humana. " + res["error"])
            elif e.temporal and ag.get("intentos", 0) == 0:
                ag.update(estado_operativo="ERROR", intentos=1, error=res["error"],
                          reintentar_desde=(ahora() + REINTENTO_ESPERA).isoformat())
            else:
                ag.update(estado_operativo="ERROR", intentos=ag.get("intentos", 0) + 1, error=res["error"], reintentar_desde=None)
            res["resultado"] = ag["estado_operativo"]
            print(ag["estado_operativo"], ag["id"], res["error"])
        escribir(f, ag); escribir(os.path.join(carpeta, "Publicacion_resultado.json"), res)
        guardar(f"{ag['id']}: {ag['estado_operativo']}")
        break  # una sola publicación por corrida: nunca varias juntas
    print("listo,", hechos, "publicaciones")


if __name__ == "__main__":
    main()
