#!/usr/bin/env python3
"""Puente entre un asistente (stdio) y el MCP oficial de Home Assistant.

Uso en la Mac: puente_consulta.py <cuenta>   (claude-code | antigravity | chatgpt)
Uso en la Pi (túnel de ChatGPT): puente_consulta.py remoto <archivo-con-la-clave> <dirección-de-HA>
En modo remoto la lista de consulta es más corta, porque los datos salen de la casa, y se suman las
herramientas de control de controles.py (lista cerrada de equipos). En la Mac sigue siendo solo consulta.
La clave de cada asistente vive en el Llavero (servicio «home-assistant-ia»), nunca acá.
Doble cerrojo de la consulta: HA ofrece /api/mcp en modo solo lectura y este puente además solo deja
pasar a HA herramientas marcadas readOnlyHint=true.
"""
import json, subprocess, sys, threading, urllib.error, urllib.request

URL = "http://homeassistant:8123/api/mcp"
SERVICIO = "home-assistant-ia"
METODOS = {"initialize", "ping", "tools/list", "tools/call", "prompts/list", "prompts/get",
           "resources/list", "resources/read", "resources/templates/list"}
# Los registros internos pueden traer datos sensibles y no hacen falta para consultar la casa
EXCLUIDAS = {"hassio__get_logs", "system_log__get_entries"}
REMOTAS = {"search__search", "history__get_history", "history__search_statistics", "llm__GetDateTime",
           "homeassistant__render_template", "automation__list_automations"}
remoto = False
permitidas = None
candado = threading.Lock()
controles = casa = None
salida = threading.Lock()
AYUDA = ("Casa de la familia. Para dar órdenes usá las herramientas casa_*; para historial, las demás. Cuando la persona "
         "pide una acción concreta sobre un equipo autorizado, ejecutala sin volver a preguntar y contá el estado real "
         "que devuelve. Si no quedó confirmado, decilo. No hay control de cerraduras, alarmas ni cámaras.")


def clave(cuenta):
    r = subprocess.run(["/usr/bin/security", "find-generic-password", "-s", SERVICIO, "-a", cuenta, "-w"],
                       capture_output=True, text=True)
    if r.returncode or not r.stdout.strip():
        sys.exit(f"Falta la clave de «{cuenta}» en el Llavero")
    return r.stdout.strip()


class SinRedirigir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a):
        return None  # la clave no viaja nunca a otra dirección


abrir = urllib.request.build_opener(urllib.request.ProxyHandler({}), SinRedirigir).open


def pedir(msg, token):
    req = urllib.request.Request(URL, data=json.dumps(msg).encode(), method="POST", headers={
        "Authorization": "Bearer " + token, "Content-Type": "application/json",
        "Accept": "application/json, text/event-stream"})
    with abrir(req, timeout=60) as r:
        cuerpo = r.read().decode()
        if "event-stream" in r.headers.get("Content-Type", ""):
            for linea in cuerpo.splitlines():
                if linea.startswith("data:"):
                    d = json.loads(linea[5:])
                    if d.get("id") == msg.get("id"):
                        return d
            return None
        return json.loads(cuerpo) if cuerpo.strip() else None


def solo_lectura(h):
    if remoto and h["name"] not in REMOTAS:
        return False
    return (h.get("annotations") or {}).get("readOnlyHint") is True and h["name"] not in EXCLUIDAS


def listar(token):
    global permitidas
    r = pedir({"jsonrpc": "2.0", "id": "lista", "method": "tools/list", "params": {}}, token)
    permitidas = {h["name"] for h in r["result"]["tools"] if solo_lectura(h)}


def error(i, texto, codigo=-32000):
    return {"jsonrpc": "2.0", "id": i, "error": {"code": codigo, "message": texto}}


def atender(msg, token):
    i, m = msg.get("id"), msg.get("method")
    if i is None:
        return None  # avisos del asistente: HA no los necesita
    if m not in METODOS:
        return error(i, "Método no disponible en la conexión de consulta", -32601)
    try:
        if m == "tools/call" and casa and (msg.get("params") or {}).get("name") in controles.FUNCIONES:
            p = msg["params"]
            return {"jsonrpc": "2.0", "id": i, "result": controles.ejecutar(casa, p["name"], p.get("arguments"))}
        if m == "tools/call":
            with candado:
                if permitidas is None:
                    listar(token)
            nombre = (msg.get("params") or {}).get("name")
            if nombre not in permitidas:
                return error(i, f"Bloqueado: «{nombre}» no está habilitada en la conexión de consulta")
        r = pedir(msg, token)
        if r is None:
            return error(i, "Home Assistant no devolvió respuesta")
        if m == "tools/list" and "result" in r:
            r["result"]["tools"] = [h for h in r["result"]["tools"] if solo_lectura(h)]
            if casa and not r["result"].get("nextCursor"):
                r["result"]["tools"] += controles.ESQUEMAS
        if m == "initialize" and casa and "result" in r:
            r["result"]["instructions"] = AYUDA
        return r
    except urllib.error.HTTPError as e:
        return error(i, f"Home Assistant respondió {e.code}")
    except (OSError, ValueError, KeyError) as e:
        return error(i, f"No se pudo consultar Home Assistant ({type(e).__name__}). ¿La Mac está en el WiFi de casa?")


def responder(msg, token):
    try:
        r = atender(msg, token)
    except Exception as e:  # p. ej. una respuesta cortada: el asistente siempre recibe contestación
        r = None if msg.get("id") is None else error(msg["id"], f"Falló el puente ({type(e).__name__})")
    if r is not None:
        with salida:
            sys.stdout.write(json.dumps(r, ensure_ascii=False) + "\n")
            sys.stdout.flush()


def main():
    global remoto, URL, controles, casa
    if sys.argv[1] == "remoto":
        remoto, URL = True, sys.argv[3].rstrip("/") + "/api/mcp"
        with open(sys.argv[2]) as f:
            token = f.read().strip()
        import controles as modulo
        controles = modulo
        casa = modulo.Casa(sys.argv[3].rstrip("/"), token, abrir)
    else:
        token = clave(sys.argv[1])
    for linea in sys.stdin:
        if not linea.strip():
            continue
        try:
            msg = json.loads(linea)
        except ValueError:
            continue
        # En hilos: una cortina tarda 40 s y no tiene que trabar las consultas
        h = threading.Thread(target=responder, args=(msg, token))
        h.start()
        if msg.get("method") == "initialize":
            h.join()


if __name__ == "__main__":
    main()
