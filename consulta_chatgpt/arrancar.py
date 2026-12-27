"""Pasa las claves a archivos privados en memoria y arranca el túnel. Nunca las muestra."""
import json, os
o = json.load(open("/data/options.json"))
if not all(o.get(k) for k in ("tunnel_id", "clave_openai", "clave_casa")):
    raise SystemExit("Faltan datos en la configuración del complemento")
os.umask(0o077)
for nombre in ("clave_openai", "clave_casa"):
    with open("/dev/shm/" + nombre, "w") as f:
        f.write(o[nombre].strip())
os.execvp("tunnel-client", ["tunnel-client", "run",
    "--control-plane.tunnel-id", o["tunnel_id"],
    "--control-plane.api-key=file:/dev/shm/clave_openai",
    "--mcp.command", "python3 /app/puente_consulta.py remoto /dev/shm/clave_casa http://homeassistant:8123"])
