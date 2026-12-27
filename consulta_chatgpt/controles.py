"""Herramientas de control de la casa para ChatGPT: lista cerrada de equipos y acciones.

Qué se puede tocar lo dice un archivo de Home Assistant (/local/chatgpt_permitidos.json). Sin ese
archivo no se controla nada. Además, este código fija qué clase de entidad admite cada tipo: aunque
alguien agregue una cerradura o un interruptor cualquiera a la lista, se rechaza.
Toda orden se verifica releyendo el estado en Home Assistant.
"""
import http.client, json, re, sys, time, unicodedata, urllib.error, urllib.parse, urllib.request

LISTA = "/local/chatgpt_permitidos.json"
# Candado independiente de la lista: qué entidades acepta cada tipo
FORMA = {
    "sonos": r"media_player\.[a-z0-9_]+",
    "cortina": r"cover\.(cortina|hk_persianas)[a-z0-9_]*",
    "luz": r"light\.[a-z0-9_]+",
    "clima": r"climate\.[a-z0-9_]+",
    "tele": r"(media_player\.[a-z0-9_]+|switch\.hk_tv_[a-z0-9_]+)",
    "escena": r"(scene|script)\.[a-z0-9_]+",
}
ENLACES = ("open.spotify.com", "tidal.com", "listen.tidal.com", "www.deezer.com", "deezer.com")
APAGADA = ("off", "unavailable", "unknown", "standby", None)
FALLAS = (urllib.error.URLError, http.client.HTTPException, OSError, ValueError)


class Rechazo(Exception):
    pass


def normal(t):
    t = unicodedata.normalize("NFD", str(t).lower())
    t = "".join(c for c in t if unicodedata.category(c) != "Mn")
    return " ".join(re.sub(r"[^a-z0-9 ]", " ", t).split())


def limpio(t):
    sobran = {"el", "la", "los", "las", "de", "del", "en", "todo", "todos", "toda", "todas", "cortina", "cortinas",
              "persiana", "persianas", "luz", "luces", "tele", "teles", "televisor", "televisores", "tv", "sonos",
              "parlante", "aire", "aires", "habitacion", "cuarto"}
    return " ".join(p for p in normal(t).split() if p not in sobran)


class Casa:
    def __init__(self, base, token, abrir):
        self.base, self.token, self.abrir = base, token, abrir
        self.movida = {}  # cortina -> (número de orden, hora)

    # ---------- Home Assistant ----------
    def pedir(self, ruta, datos=None):
        req = urllib.request.Request(self.base + ruta, data=None if datos is None else json.dumps(datos).encode(),
                                     method="GET" if datos is None else "POST",
                                     headers={"Authorization": "Bearer " + self.token, "Content-Type": "application/json"})
        with self.abrir(req, timeout=30) as r:
            return json.loads(r.read().decode() or "null")

    def estado(self, entidad):
        try:
            return self.pedir("/api/states/" + entidad)
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return {"state": None, "attributes": {}}
            raise

    def orden(self, servicio, datos):
        dominio, nombre = servicio.split(".")
        self.pedir(f"/api/services/{dominio}/{nombre}", datos)

    def lista(self):
        try:
            with self.abrir(urllib.request.Request(self.base + LISTA), timeout=20) as r:
                cruda = json.loads(r.read().decode())
        except FALLAS:
            raise Rechazo("No pude leer la lista de equipos autorizados; no se controla nada.")
        equipos = []
        for e in cruda.get("equipos", []):
            forma = FORMA.get(e.get("tipo"))
            entidades = [x for x in (e.get("entidades") or []) + [e.get("medios")] if x]
            if forma and entidades and all(re.fullmatch(forma, x) for x in entidades):
                equipos.append(e)
        cruda["equipos"] = equipos
        return cruda

    def elegir(self, lista, tipo, objetivo):
        propios = [e for e in lista["equipos"] if e["tipo"] == tipo]
        pedido = normal(objetivo)
        if not pedido:
            raise Rechazo("Falta decir qué equipo o habitación.")
        for clave in (pedido, limpio(objetivo)):
            if not clave:
                continue
            exactos = [e for e in propios if clave in [normal(e["nombre"])] + [normal(a) for a in e.get("alias", [])]]
            if exactos:
                return exactos
        sala = limpio(objetivo)
        if tipo == "luz" and sala == "parque":  # en la casa «jardín» y «parque» son lo mismo
            sala = "jardin"
        if sala:
            de_sala = [e for e in propios if sala == normal(e.get("habitacion", "")) and not e.get("solo_por_nombre")]
            if de_sala:
                return de_sala
        elif re.search(r"\btod[oa]s?\b", pedido):
            return [e for e in propios if not e.get("solo_por_nombre")]
        nombres = ", ".join(f'{e["nombre"]} ({e.get("habitacion", "-")})' for e in propios)
        raise Rechazo(f"«{objetivo}» no está autorizado o no existe. Disponibles: {nombres or 'ninguno'}.")

    def esperar(self, controles, plazo, quieto=3, sin_conexion_vale=()):
        """controles: {entidad: función(estado) -> bool}. Confirma solo si la condición se sostiene `quieto`
        segundos entre lecturas: varios equipos informan el destino antes de llegar. Un equipo sin conexión
        nunca cuenta como confirmado, salvo una tele a la que se le pidió apagarse."""
        fin, finales, desde, ok = time.time() + plazo, {}, {}, set()
        while True:
            for ent, prueba in controles.items():
                try:
                    finales[ent] = self.estado(ent)
                except FALLAS:
                    finales[ent] = {"state": None, "attributes": {}}
                leido = time.time()
                vivo = finales[ent]["state"] not in ("unavailable", None) or ent in sin_conexion_vale
                if vivo and prueba(finales[ent]):
                    desde.setdefault(ent, leido)
                    if leido - desde[ent] >= quieto:
                        ok.add(ent)
                else:
                    desde.pop(ent, None)
                    ok.discard(ent)
            if len(ok) == len(controles) or time.time() >= fin:
                return finales, ok
            time.sleep(1.5)

    def anotar(self, texto):
        print("control:", texto, file=sys.stderr, flush=True)
        try:
            self.orden("logbook.log", {"name": "ChatGPT", "message": texto[:250]})
        except FALLAS:
            pass

    def correr(self, ordenes, plazo, quieto=3, sin_conexion_vale=()):
        """ordenes: [(equipo, entidad, servicio, datos, prueba)]. Manda de a una y verifica todas juntas."""
        antes = {ent: self.estado(ent) for _, ent, _, _, _ in ordenes}
        salida, controles = [], {}
        for equipo, ent, servicio, datos, prueba in ordenes:
            fila = {"equipo": equipo, "antes": resumen(antes[ent])}
            salida.append((fila, ent))
            if antes[ent]["state"] in ("unavailable", None) and ent not in sin_conexion_vale:
                fila.update(resultado="sin conexión: no se mandó la orden", confirmado=False)
                continue
            try:
                self.orden(servicio, {"entity_id": ent, **datos})
                controles[ent] = prueba
            except urllib.error.HTTPError as e:
                fila.update(resultado=f"Home Assistant rechazó la orden ({e.code})", confirmado=False)
            except FALLAS:
                fila.update(resultado="sin respuesta de Home Assistant al mandar la orden", confirmado=False)
        finales, ok = self.esperar(controles, plazo, quieto, sin_conexion_vale) if controles else ({}, set())
        for fila, ent in salida:
            if ent in controles and "resultado" not in fila:
                fila.update(despues=resumen(finales[ent]), confirmado=ent in ok,
                            resultado="confirmado" if ent in ok else
                            "orden enviada pero el estado todavía no coincide; consultar de nuevo con casa_estado")
        return [f for f, _ in salida]


def resumen(e):
    a, r = e.get("attributes", {}), {"estado": e.get("state")}
    for origen, destino in (("current_position", "apertura_pct"), ("temperature", "temperatura"),
                            ("current_temperature", "temperatura_actual"), ("source", "fuente"),
                            ("media_title", "titulo"), ("media_artist", "artista"), ("media_playlist", "lista"),
                            ("is_volume_muted", "silenciado")):
        if a.get(origen) is not None:
            r[destino] = a[origen]
    if a.get("brightness") is not None:
        r["brillo_pct"] = round(a["brightness"] / 2.55)
    if a.get("volume_level") is not None:
        r["volumen_pct"] = round(a["volume_level"] * 100)
    if len(a.get("group_members") or []) > 1:
        r["agrupado_con"] = a["group_members"]
    return r


def volumen_es(s, n):
    v = s["attributes"].get("volume_level")
    return v is not None and round(v * 100) == n


def pct(v, que):
    if not isinstance(v, (int, float)) or isinstance(v, bool) or not 0 <= v <= 100:
        raise Rechazo(f"{que} tiene que ser un número de 0 a 100.")
    return int(round(v))


# ---------- Herramientas ----------
def h_equipos(casa, a):
    lista = casa.lista()
    todos = {e["entity_id"]: e for e in casa.pedir("/api/states")}
    filas = []
    for e in lista["equipos"]:
        if a.get("tipo") and e["tipo"] != a["tipo"]:
            continue
        principal = e.get("medios") or e["entidades"][0]
        fila = {"tipo": e["tipo"], "nombre": e["nombre"], "habitacion": e.get("habitacion"), "alias": e.get("alias", [])}
        if e["tipo"] != "escena":
            fila["ahora"] = resumen(todos.get(principal, {"state": "no existe"}))
        if e.get("nota"):
            fila["nota"] = e["nota"]
        filas.append(fila)
    return {"equipos": filas, "contenidos_guardados": [c["nombre"] for c in lista.get("contenidos", [])]}


def h_estado(casa, a):
    lista = casa.lista()
    elegidos = casa.elegir(lista, a.get("tipo"), a.get("objetivo"))
    return {"estado": [{"equipo": e["nombre"], **resumen(casa.estado(x))}
                       for e in elegidos for x in ([e["medios"]] if e.get("medios") else e["entidades"])]}


def h_cortinas(casa, a):
    accion = a.get("accion")
    elegidos = casa.elegir(casa.lista(), "cortina", a.get("objetivo"))
    meta = {"abrir": 100, "cerrar": 0, "posicion": None, "detener": None}
    if accion not in meta:
        raise Rechazo("Acción de cortinas: abrir, cerrar, detener o posicion.")
    destino = pct(a.get("porcentaje"), "porcentaje") if accion == "posicion" else meta[accion]
    ordenes, mias = [], {}
    for e in elegidos:
        for ent in e["entidades"]:
            numero, hora = casa.movida.get(ent, (0, 0))
            casa.movida[ent] = (numero + 1, time.time())
            mias[ent] = numero + 1
            if accion == "detener":
                ordenes.append((e["nombre"], ent, "cover.stop_cover", {},
                                lambda s: s["state"] not in ("opening", "closing")))
                continue
            # Una orden mandada mientras la cortina se mueve puede perderse: primero se frena
            if time.time() - hora < 45:
                try:
                    casa.orden("cover.stop_cover", {"entity_id": ent})
                    time.sleep(1.5)
                except FALLAS:
                    pass
            ordenes.append((e["nombre"], ent, "cover.set_cover_position", {"position": destino},
                            lambda s, d=destino: s["state"] not in ("opening", "closing")
                            and s["attributes"].get("current_position") is not None
                            and abs(s["attributes"]["current_position"] - d) <= 3))
    filas = casa.correr(ordenes, 50, 4 if accion == "detener" else 10)
    for fila, orden in zip(filas, ordenes):
        if casa.movida[orden[1]][0] != mias[orden[1]]:
            fila.update(confirmado=False, resultado="la reemplazó una orden posterior")
    r = {"cortinas": filas}
    notas = sorted({e["nota"] for e in elegidos if e.get("nota")})
    if notas:
        r["notas"] = notas
    casa.anotar(f"cortinas {accion} {destino if accion == 'posicion' else ''}: " + ", ".join(e["nombre"] for e in elegidos))
    return r


def h_luces(casa, a):
    accion, brillo = a.get("accion"), a.get("brillo")
    if accion not in ("encender", "apagar"):
        raise Rechazo("Acción de luces: encender o apagar (con brillo opcional al encender).")
    if brillo is not None:
        brillo = pct(brillo, "brillo")
        if brillo == 0:
            accion, brillo = "apagar", None
    elegidos = casa.elegir(casa.lista(), "luz", a.get("objetivo"))
    ordenes = []
    for e in elegidos:
        for ent in e["entidades"]:
            if accion == "apagar":
                ordenes.append((e["nombre"], ent, "light.turn_off", {}, lambda s: s["state"] == "off"))
                continue
            modos = casa.estado(ent)["attributes"].get("supported_color_modes") or []
            datos = {"brightness_pct": brillo} if brillo is not None and modos != ["onoff"] else {}
            ordenes.append((e["nombre"], ent, "light.turn_on", datos,
                            lambda s, b=datos.get("brightness_pct"): s["state"] == "on" and (
                                b is None or (s["attributes"].get("brightness") is not None
                                             and abs(round(s["attributes"]["brightness"] / 2.55) - b) <= 3))))
    r = {"luces": casa.correr(ordenes, 12)}
    if brillo is not None:
        r["nota"] = "Las luces que solo prenden y apagan ignoran el brillo."
    casa.anotar(f"luces {accion} {brillo if brillo is not None else ''}: " + ", ".join(e["nombre"] for e in elegidos))
    return r


def h_clima(casa, a):
    accion, temp, modo = a.get("accion"), a.get("temperatura"), a.get("modo")
    elegidos = casa.elegir(casa.lista(), "clima", a.get("objetivo"))
    ordenes, previas = [], []
    for e in elegidos:
        for ent in e["entidades"]:
            at = casa.estado(ent)["attributes"]
            if accion == "apagar":
                ordenes.append((e["nombre"], ent, "climate.set_hvac_mode", {"hvac_mode": "off"}, lambda s: s["state"] == "off"))
                continue
            if accion not in ("encender", "ajustar"):
                raise Rechazo("Acción de clima: encender, apagar o ajustar.")
            modos = [m for m in at.get("hvac_modes", []) if m != "off"]
            if modo is not None and modo not in modos:
                raise Rechazo(f"{e['nombre']} admite estos modos: {', '.join(modos) or 'ninguno ahora (sin conexión)'}.")
            elegido = modo or (modos[0] if accion == "encender" and modos else None)
            if temp is None and elegido is None:
                raise Rechazo("Para ajustar hace falta temperatura o modo.")
            if temp is not None:
                if isinstance(temp, bool) or not isinstance(temp, (int, float)) or not at.get("min_temp", 16) <= temp <= at.get("max_temp", 30):
                    raise Rechazo(f"La temperatura va de {at.get('min_temp', 16)} a {at.get('max_temp', 30)} grados.")
            if elegido:
                previas.append((e["nombre"], ent, "climate.set_hvac_mode", {"hvac_mode": elegido},
                                lambda s, m=elegido: s["state"] == m))
            if temp is not None:
                ordenes.append((e["nombre"], ent, "climate.set_temperature", {"temperature": temp},
                                lambda s, t=temp, m=elegido: s["attributes"].get("temperature") == t
                                and (m is None or s["state"] == m)))
    filas = (casa.correr(previas, 20) if previas else []) + (casa.correr(ordenes, 20) if ordenes else [])
    r = {"clima": filas}
    notas = sorted({e["nota"] for e in elegidos if e.get("nota")})
    if notas:
        r["notas"] = notas
    casa.anotar(f"clima {accion} {modo or ''} {temp or ''}: " + ", ".join(e["nombre"] for e in elegidos))
    return r


def h_tele(casa, a):
    accion, valor = a.get("accion"), a.get("valor")
    elegidos = casa.elegir(casa.lista(), "tele", a.get("objetivo"))
    ordenes = []
    for e in elegidos:
        medio = e["medios"]
        interruptor = e["entidades"][0] if e["entidades"] and e["entidades"][0].startswith("switch.") else None
        if accion in ("encender", "apagar"):
            if not interruptor:
                prende = accion == "encender"
                ordenes.append(casa.correr([(e["nombre"], medio, "media_player.turn_on" if prende else "media_player.turn_off", {},
                                             lambda s, on=prende: (s["state"] not in APAGADA) == on)], 20,
                                           sin_conexion_vale=(medio,))[0])
                continue
            # El interruptor de Casa prende por red; apagada, la tele figura sin conexión y eso es normal
            encender = accion == "encender"
            antes = resumen(casa.estado(medio))
            casa.orden("switch.turn_on" if encender else "switch.turn_off", {"entity_id": interruptor})
            finales, ok = casa.esperar({medio: lambda s: (s["state"] not in APAGADA) == encender},
                                       40 if encender else 15, sin_conexion_vale=() if encender else (medio,))
            ordenes.append({"equipo": e["nombre"], "antes": antes, "despues": resumen(finales[medio]), "confirmado": medio in ok,
                            "resultado": "confirmado" if medio in ok else "orden enviada; la tele no la confirmó"})
            continue
        base = casa.estado(medio)
        if base["state"] in APAGADA:
            ordenes.append({"equipo": e["nombre"], "antes": resumen(base), "confirmado": False,
                            "resultado": "la tele está apagada: primero hay que encenderla"})
            continue
        vol = base["attributes"].get("volume_level")
        datos, prueba = {}, lambda s: s["state"] not in APAGADA
        if accion == "volumen":
            n = pct(valor, "valor")
            servicio, datos = "volume_set", {"volume_level": n / 100}
            prueba = lambda s, n=n: volumen_es(s, n)
        elif accion in ("subir_volumen", "bajar_volumen"):
            servicio = "volume_up" if accion == "subir_volumen" else "volume_down"
            sube = accion == "subir_volumen"
            prueba = lambda s, v=vol, up=sube: (v is not None and s["attributes"].get("volume_level") is not None
                                                and (s["attributes"]["volume_level"] > v if up
                                                     else s["attributes"]["volume_level"] < v))
        elif accion in ("silenciar", "quitar_silencio"):
            servicio, datos = "volume_mute", {"is_volume_muted": accion == "silenciar"}
            prueba = lambda s, m=accion == "silenciar": s["attributes"].get("is_volume_muted") == m
        elif accion == "fuente":
            fuentes = base["attributes"].get("source_list") or []
            elegida = next((f for f in fuentes if normal(f) == normal(valor or "")), None)
            if not elegida:
                raise Rechazo(f"Fuentes de {e['nombre']}: {', '.join(fuentes) or 'ninguna'}.")
            servicio, datos = "select_source", {"source": elegida}
            prueba = lambda s, f=elegida: s["attributes"].get("source") == f
        elif accion in ("play", "pausa", "siguiente", "anterior"):
            servicio = {"play": "media_play", "pausa": "media_pause",
                        "siguiente": "media_next_track", "anterior": "media_previous_track"}[accion]
        else:
            raise Rechazo("Acción de tele: encender, apagar, volumen, subir_volumen, bajar_volumen, silenciar, "
                          "quitar_silencio, fuente, play, pausa, siguiente o anterior.")
        fila = casa.correr([(e["nombre"], medio, "media_player." + servicio, datos, prueba)], 8)[0]
        if servicio in ("media_play", "media_pause", "media_next_track", "media_previous_track") and fila["confirmado"]:
            fila["resultado"] = "orden enviada; la tele no informa si cambió"
            fila["confirmado"] = False
        ordenes.append(fila)
    r = {"teles": ordenes}
    notas = sorted({e["nota"] for e in elegidos if e.get("nota")})
    if notas:
        r["notas"] = notas
    casa.anotar(f"tele {accion} {valor if valor is not None else ''}: " + ", ".join(e["nombre"] for e in elegidos))
    return r


def enlace_valido(t):
    u = urllib.parse.urlsplit(t)
    return u.scheme == "https" and u.netloc in ENLACES


def h_sonos(casa, a):
    accion, contenido, volumen = a.get("accion"), a.get("contenido"), a.get("volumen")
    lista = casa.lista()
    elegidos = casa.elegir(lista, "sonos", a.get("habitacion"))
    ents = [e["entidades"][0] for e in elegidos]
    nombres = {e["entidades"][0]: e["nombre"] for e in elegidos}
    if volumen is not None:
        volumen = pct(volumen, "volumen")
    ordenes, previas = [], []
    if accion == "reproducir" and contenido:
        guardado = next((c for c in lista.get("contenidos", [])
                         if normal(contenido) in [normal(c["nombre"])] + [normal(x) for x in c.get("alias", [])]), None)
        pedido = guardado["enlace"] if guardado else contenido.strip()
        # Con varias habitaciones suena en la primera y las demás se le unen
        lider = ents[0]
        antes = casa.estado(lider)
        if enlace_valido(pedido):
            servicio, datos = "media_player.play_media", {"media_content_type": "music", "media_content_id": pedido}
        else:
            fav = next((f for f in antes["attributes"].get("source_list", []) if normal(f) == normal(pedido) and f != "TV"), None)
            if not fav:
                raise Rechazo("No encontré ese contenido. Usá un favorito de Sonos, un contenido guardado, o un enlace "
                              "https de Spotify, TIDAL o Deezer (ver casa_sonos_buscar).")
            servicio, datos = "media_player.select_source", {"source": fav}
        if volumen is not None:
            ordenes += [(nombres[x], x, "media_player.volume_set", {"volume_level": volumen / 100},
                         lambda s, v=volumen: volumen_es(s, v)) for x in ents]
            previas = casa.correr(ordenes, 8)
            ordenes = []
        if len(ents) > 1:
            previas += casa.correr([(nombres[lider], lider, "media_player.join", {"group_members": ents[1:]},
                                     lambda s: set(ents) <= set(s["attributes"].get("group_members") or []))], 12)
        previo = antes["attributes"].get("media_content_id")
        ordenes.append((nombres[lider], lider, servicio, datos,
                        lambda s: s["state"] == "playing" and s["attributes"].get("media_content_id") != previo))
        plazo = 25
    elif accion in ("reproducir", "continuar", "pausar", "detener", "siguiente", "anterior"):
        servicio = {"reproducir": "media_play", "continuar": "media_play", "pausar": "media_pause",
                    "detener": "media_stop", "siguiente": "media_next_track", "anterior": "media_previous_track"}[accion]
        for x in ents:
            titulo = casa.estado(x)["attributes"].get("media_content_id")
            if accion in ("siguiente", "anterior"):
                prueba = lambda s, t=titulo: s["attributes"].get("media_content_id") not in (None, t)
            elif accion in ("pausar", "detener"):
                prueba = lambda s: s["state"] in ("paused", "idle")
            else:
                prueba = lambda s: s["state"] == "playing"
            ordenes.append((nombres[x], x, "media_player." + servicio, {}, prueba))
        plazo = 12
    elif accion == "volumen":
        if volumen is None:
            raise Rechazo("Falta el volumen (0 a 100).")
        ordenes = [(nombres[x], x, "media_player.volume_set", {"volume_level": volumen / 100},
                    lambda s, v=volumen: volumen_es(s, v)) for x in ents]
        plazo = 10
    elif accion in ("silenciar", "quitar_silencio"):
        m = accion == "silenciar"
        ordenes = [(nombres[x], x, "media_player.volume_mute", {"is_volume_muted": m},
                    lambda s, m=m: s["attributes"].get("is_volume_muted") == m) for x in ents]
        plazo = 10
    elif accion == "agrupar":
        if len(ents) < 2:
            raise Rechazo("Para agrupar decí al menos dos habitaciones, o una habitación que tenga varios parlantes.")
        ordenes = [(nombres[ents[0]], ents[0], "media_player.join", {"group_members": ents[1:]},
                    lambda s: set(ents) <= set(s["attributes"].get("group_members") or []))]
        plazo = 15
    elif accion == "separar":
        ordenes = [(nombres[x], x, "media_player.unjoin", {},
                    lambda s: s["attributes"].get("group_members") == [s.get("entity_id")]) for x in ents]
        plazo = 15
    else:
        raise Rechazo("Acción de Sonos: reproducir, continuar, pausar, detener, siguiente, anterior, volumen, "
                      "silenciar, quitar_silencio, agrupar o separar.")
    filas = casa.correr(ordenes, plazo, 4)
    r = {"sonos": previas + filas}
    if accion == "reproducir" and contenido:
        r["nota"] = ("«Confirmado» quiere decir que empezó a sonar algo distinto de lo anterior; comparar el título "
                     "para saber si es lo pedido.")
    casa.anotar(f"sonos {accion} {contenido or ''}: " + ", ".join(nombres.values()))
    return r


def h_buscar(casa, a):
    lista = casa.lista()
    primero = next((e for e in lista["equipos"] if e["tipo"] == "sonos"), None)
    favoritos = []
    if primero:
        favoritos = [f for f in casa.estado(primero["entidades"][0])["attributes"].get("source_list", []) if f != "TV"]
    return {"favoritos_sonos": favoritos, "contenidos_guardados": [c["nombre"] for c in lista.get("contenidos", [])],
            "como_reproducir": ("Pasar a casa_sonos el nombre de un favorito o contenido guardado. Para cualquier otra cosa, "
                                "buscar en la web el enlace público de Spotify (lista, álbum o tema) y pasarlo tal cual. "
                                "Los enlaces de Apple Music no funcionan en estos parlantes. La búsqueda completa en los "
                                "servicios vinculados la hace el complemento oficial de Sonos de ChatGPT.")}


def h_escena(casa, a):
    elegidos = casa.elegir(casa.lista(), "escena", a.get("nombre"))
    if len(elegidos) != 1:
        raise Rechazo("Indicá una sola escena: " + ", ".join(e["nombre"] for e in elegidos))
    e = elegidos[0]
    ent = e["entidades"][0]
    antes = casa.estado(ent)
    if antes["state"] in ("unavailable", None):
        raise Rechazo(f"«{e['nombre']}» no está disponible en Home Assistant.")
    es_script = ent.startswith("script.")
    if es_script and antes["state"] == "on":
        return {"escena": e["nombre"], "confirmado": False, "resultado": "ya se está ejecutando: no se volvió a mandar"}
    campo = (lambda s: s["attributes"].get("last_triggered")) if es_script else (lambda s: s["state"])
    marca = campo(antes)
    casa.orden(ent.split(".")[0] + ".turn_on", {"entity_id": ent})
    finales, ok = casa.esperar({ent: lambda s: campo(s) not in (None, marca)}, 10, 0)
    casa.anotar("escena: " + e["nombre"])
    return {"escena": e["nombre"], "confirmado": ent in ok,
            "resultado": "Home Assistant la ejecutó" if ent in ok else "orden enviada sin confirmación",
            "nota": "Verificar con casa_estado los equipos que interesen. " + e.get("nota", "")}


TEXTO = {"type": "string"}
NUM = {"type": "number", "minimum": 0, "maximum": 100}


def herramienta(nombre, descripcion, props, requeridos, lectura=False):
    return {"name": nombre, "description": descripcion,
            "inputSchema": {"type": "object", "properties": props, "required": requeridos, "additionalProperties": False},
            "annotations": {"readOnlyHint": lectura, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}}


ORDEN = " Si el usuario lo pidió explícitamente, ejecutar sin pedir otra confirmación. Informar el estado real devuelto."
OBJ = {"type": "string", "description": "Nombre, alias o habitación tal como lo dice la persona, p. ej. «quincho»."}

HERRAMIENTAS = [
    (herramienta("casa_equipos", "Lista los equipos y escenas que se pueden controlar, con habitación, alias y estado actual.",
                 {"tipo": {"type": "string", "enum": list(FORMA)}}, [], lectura=True), h_equipos),
    (herramienta("casa_estado", "Estado real y actual de un equipo o habitación autorizada.",
                 {"tipo": {"type": "string", "enum": [t for t in FORMA if t != "escena"]}, "objetivo": OBJ},
                 ["tipo", "objetivo"], lectura=True), h_estado),
    (herramienta("casa_sonos", "Controla Sonos: reproducir (favorito, contenido guardado o enlace de Spotify, TIDAL "
                 "o Deezer), pausar, continuar, cambiar de tema, volumen, silencio y agrupar habitaciones. No cambia el volumen "
                 "salvo que se pida: no mandar «volumen» al reproducir si el usuario quiere conservarlo." + ORDEN,
                 {"habitacion": OBJ, "accion": {"type": "string", "enum": ["reproducir", "continuar", "pausar", "detener",
                  "siguiente", "anterior", "volumen", "silenciar", "quitar_silencio", "agrupar", "separar"]},
                  "contenido": TEXTO, "volumen": NUM}, ["habitacion", "accion"]), h_sonos),
    (herramienta("casa_sonos_buscar", "Lista qué música se puede pedir: favoritos de Sonos, contenidos guardados y cómo reproducir enlaces.",
                 {}, [], lectura=True), h_buscar),
    (herramienta("casa_cortinas", "Abre, cierra, detiene o lleva a un porcentaje de apertura (0 cerrada, 100 abierta) las cortinas "
                 "y persianas, por nombre o habitación." + ORDEN,
                 {"objetivo": OBJ, "accion": {"type": "string", "enum": ["abrir", "cerrar", "detener", "posicion"]},
                  "porcentaje": NUM}, ["objetivo", "accion"]), h_cortinas),
    (herramienta("casa_luces", "Enciende, apaga y regula luces por nombre o habitación." + ORDEN,
                 {"objetivo": OBJ, "accion": {"type": "string", "enum": ["encender", "apagar"]}, "brillo": NUM},
                 ["objetivo", "accion"]), h_luces),
    (herramienta("casa_clima", "Climatización: encender, apagar, o ajustar temperatura y modo." + ORDEN,
                 {"objetivo": OBJ, "accion": {"type": "string", "enum": ["encender", "apagar", "ajustar"]},
                  "temperatura": {"type": "number"}, "modo": TEXTO}, ["objetivo", "accion"]), h_clima),
    (herramienta("casa_tele", "Televisores: encender, apagar, volumen, silencio, fuente o aplicación, play y pausa." + ORDEN,
                 {"objetivo": OBJ, "accion": {"type": "string", "enum": ["encender", "apagar", "volumen", "subir_volumen",
                  "bajar_volumen", "silenciar", "quitar_silencio", "fuente", "play", "pausa", "siguiente", "anterior"]},
                  "valor": {"type": ["number", "string"], "description": "Volumen 0-100 o nombre de la fuente."}},
                 ["objetivo", "accion"]), h_tele),
    (herramienta("casa_escena", "Ejecuta una escena o rutina de la casa expresamente autorizada." + ORDEN,
                 {"nombre": TEXTO}, ["nombre"]), h_escena),
]
ESQUEMAS = [h for h, _ in HERRAMIENTAS]
FUNCIONES = {h["name"]: f for h, f in HERRAMIENTAS}


def ejecutar(casa, nombre, argumentos):
    """Resultado en el formato de tools/call."""
    try:
        esquema = next(h for h in ESQUEMAS if h["name"] == nombre)["inputSchema"]
        a = argumentos or {}
        sobran = set(a) - set(esquema["properties"])
        faltan = [r for r in esquema["required"] if a.get(r) in (None, "")]
        if sobran or faltan:
            raise Rechazo(f"Parámetros inválidos. Sobran: {sorted(sobran)}. Faltan: {faltan}.")
        datos, mal = FUNCIONES[nombre](casa, a), False
    except Rechazo as e:
        datos, mal = {"rechazado": str(e)}, True
    except Exception as e:  # cualquier falla tiene que contestarse, nunca dejar el pedido colgado
        datos, mal = {"error": f"No se pudo completar ({type(e).__name__}). Consultar el estado antes de repetir."}, True
    return {"content": [{"type": "text", "text": json.dumps(datos, ensure_ascii=False)}], "isError": mal}
