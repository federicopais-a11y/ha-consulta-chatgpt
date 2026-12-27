# Consulta para ChatGPT

Complemento de Home Assistant que conecta el servidor MCP de solo lectura con ChatGPT mediante el túnel saliente de OpenAI. No abre puertos. Las claves se cargan en la configuración del complemento.

Desde la versión 1.1.0 suma herramientas de control (Sonos, cortinas, luces, clima, televisores y escenas) limitadas a los equipos que figuran en `/config/www/chatgpt_permitidos.json`. Sin ese archivo no se controla nada. No admite cerraduras, alarmas, cámaras ni comandos libres.
