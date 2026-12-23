import base64
import os
import sys
from urllib.parse import urlsplit
import requests
from requests.adapters import HTTPAdapter
HOSTS_INPI = {'portaltramites.inpi.gob.ar', 'ws.inpi.gob.ar'}
CABECERA_CLAVE = 'X-Relay-Clave'
LECTURA_MINIMA = 85

def _timeout_ampliado(timeout):
    if timeout is None:
        return None
    if isinstance(timeout, tuple):
        conexion, lectura = timeout
        return (conexion, None if lectura is None else max(lectura, LECTURA_MINIMA))
    try:
        return (timeout, max(float(timeout), LECTURA_MINIMA))
    except (TypeError, ValueError):
        return timeout
_send_original = HTTPAdapter.send
_activo = False

def configuracion():
    url = (os.environ.get('INPI_RELAY_URL') or '').strip()
    clave = (os.environ.get('INPI_RELAY_CLAVE') or '').strip()
    if not url or not clave:
        return (None, None)
    return (url, clave)

def es_de_inpi(url: str) -> bool:
    try:
        partes = urlsplit(url)
    except ValueError:
        return False
    return partes.scheme == 'https' and (partes.hostname or '').lower() in HOSTS_INPI

def _send(self, request, **kwargs):
    url, clave = configuracion()
    if not url or not es_de_inpi(request.url) or CABECERA_CLAVE in request.headers:
        return _send_original(self, request, **kwargs)
    copia = request.copy()
    copia.prepare_url(url, {'b': base64.urlsafe_b64encode(request.url.encode()).decode().rstrip('=')})
    copia.headers[CABECERA_CLAVE] = clave
    copia.headers.pop('Host', None)
    if 'timeout' in kwargs:
        kwargs['timeout'] = _timeout_ampliado(kwargs['timeout'])
    respuesta = _send_original(self, copia, **kwargs)
    error = respuesta.headers.get('X-Relay-Error')
    if error or (respuesta.status_code == 404 and (not respuesta.headers.get('Content-Type', '').startswith('text/html'))):
        respuesta.close()
        motivo = error or 'el reenvío respondió 404 (¿clave o URL del reenvío mal cargadas?)'
        raise requests.ConnectionError(f'Reenvío al INPI por el hosting: {motivo}', request=request)
    respuesta.url = request.url
    respuesta.request = request
    return respuesta

def activar() -> bool:
    global _activo
    url, _ = configuracion()
    if not url:
        return False
    if not _activo:
        HTTPAdapter.send = _send
        _activo = True
        print(f'[inpi-relay] pedidos al INPI por {urlsplit(url).hostname}', file=sys.stderr, flush=True)
    return True

def desactivar() -> None:
    global _activo
    HTTPAdapter.send = _send_original
    _activo = False
activar()
