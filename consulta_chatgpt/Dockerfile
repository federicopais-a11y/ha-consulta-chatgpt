FROM python:3.13-slim
# Versión fija y suma verificada: github.com/openai/tunnel-client v0.0.23 (11/12/2026)
RUN python3 -c "import urllib.request,hashlib,zipfile,io;b=urllib.request.urlopen('https://github.com/openai/tunnel-client/releases/download/v0.0.23/tunnel-client-v0.0.23-linux-arm64.zip').read();assert hashlib.sha256(b).hexdigest()=='eb2613d8d6dbcfdb6ed1babf9e7cedb031a4294e9ebddeead74b59621a06787a','suma distinta';zipfile.ZipFile(io.BytesIO(b)).extractall('/opt/tunel')" \
 && install -m 755 /opt/tunel/tunnel-client /usr/local/bin/tunnel-client && rm -rf /opt/tunel \
 && tunnel-client --version
COPY puente_consulta.py controles.py arrancar.py /app/
CMD ["python3", "/app/arrancar.py"]
