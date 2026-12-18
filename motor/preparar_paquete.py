"""Arma paquetes/<ID>/<rev>/ a partir de los archivos bajados de Drive.

Uso: python3 motor/preparar_paquete.py <carpeta_origen> <agenda.json>
- <carpeta_origen> tiene Publicacion.json, Copy.txt y los archivos tal cual salen de Drive.
- Verifica cada hash del manifiesto; si algo no coincide, no arma nada.
- Copia los originales byte a byte y genera, aparte, el JPEG que exige la API de Instagram
  (misma resolución, calidad 100, sin submuestreo de color). Los originales no se tocan.
"""
import json, os, sys, shutil, hashlib
from PIL import Image


def sha256(r):
    return hashlib.sha256(open(r, "rb").read()).hexdigest()


def main(origen, agenda_ruta):
    ag = json.load(open(agenda_ruta, encoding="utf-8"))
    man = json.load(open(os.path.join(origen, "Publicacion.json"), encoding="utf-8"))
    esperados = {"Copy.txt": man["copy_sha256"], **{m["nombre"]: m["sha256"] for m in man["media"]}}
    if man.get("cover_sha256"):
        esperados["Cover.png"] = man["cover_sha256"]
    for nombre, h in esperados.items():
        r = os.path.join(origen, nombre)
        if not os.path.exists(r):
            sys.exit(f"falta {nombre}")
        if sha256(r) != h:
            sys.exit(f"{nombre}: el hash no coincide con el manifiesto")
    destino = os.path.join("paquetes", ag["id"], ag["revision"])
    os.makedirs(os.path.join(destino, "api"), exist_ok=True)
    for nombre in list(esperados) + ["Publicacion.json"]:
        shutil.copyfile(os.path.join(origen, nombre), os.path.join(destino, nombre))
    der = {}
    for nombre in esperados:
        if nombre.lower().endswith(".png"):
            salida = os.path.join("api", nombre[:-4] + ".jpg")
            Image.open(os.path.join(destino, nombre)).convert("RGB").save(
                os.path.join(destino, salida), "JPEG", quality=100, subsampling=0)
            der[nombre] = {"archivo": salida, "sha256": sha256(os.path.join(destino, salida)),
                           "origen_sha256": esperados[nombre]}
    json.dump(der, open(os.path.join(destino, "derivados.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    shutil.copyfile(agenda_ruta, os.path.join(destino, "agenda.json"))
    print("paquete listo:", destino)


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2])
