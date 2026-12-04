"""Pasarela automática para programas en Python que hablan con Anthropic por httpx o httpx2 (SDK o suelto).

Se monta en el contenedor (solo lectura) y se pone su carpeta en PYTHONPATH; Python la carga solo al
arrancar cualquier proceso (uvicorn, gunicorn, celery, scripts). No hace nada si faltan
PASARELA_IA_URL (p. ej. http://pasarela-ia-api:8080/anthropic) o PASARELA_IA_LLAVE.

Aplica la regla de respaldo directo de docs/conectar-programas.md a nivel de HTTPTransport y AsyncHTTPTransport
de httpx y de httpx2 (el SDK 0.x usa httpx; el 1.x y el 2.x, httpx2), para no tocar el código ni la imagen de cada
programa:
  - Solo POST /v1/messages y /v1/messages/count_tokens a api.anthropic.com van al gestor, con la llave interna.
  - Regreso a directo (la petición ORIGINAL, con su llave) si la petición no llegó al gestor (ConnectError,
    ConnectTimeout, WriteError, WriteTimeout) o si el gestor responde un error que no viene de Anthropic: uno
    propio (error.message empieza con «pasarela-ia:») o uno de algo en medio (vacío, HTML, texto o JSON sin la
    forma de error de Anthropic). Luego 60 s directo; 600 s y una ALERTA si el gestor rechazó la llave (401).
  - Los errores de Anthropic (su JSON de error, sin prefijo) se devuelven tal cual, con cualquier código.
  - Si la petición ya salió y no hay respuesta (ReadTimeout, ReadError, RemoteProtocolError, o el 524 de
    Cloudflare) NO se repite en directo (pagaría dos veces); 3 seguidos abren el enfriamiento.
Para quitarla: borrar PYTHONPATH y el montaje del compose y recrear el contenedor.
"""

import json
import logging
import os
import sys
import threading
import time

_log = logging.getLogger("pasarela_ia")

HOST = "api.anthropic.com"
RUTAS = frozenset({"/v1/messages", "/v1/messages/count_tokens"})
PREFIJO = "pasarela-ia:"
CONEXION_S = 3.0
ENFRIAMIENTO_S = 60.0
ENFRIAMIENTO_LLAVE_S = 600.0
TIMEOUTS_SEGUIDOS = 3
TIMEOUT_EN_MEDIO = frozenset({524})   # Cloudflare: la petición llegó al gestor y no hubo respuesta en 100 s

_estado = {"hasta": 0.0, "timeouts": 0, "enrutadas": 0, "regresos": 0, "llave_rechazada": 0}
_candado = threading.Lock()


def _config():
    url = (os.environ.get("PASARELA_IA_URL") or "").strip().rstrip("/")
    llave = (os.environ.get("PASARELA_IA_LLAVE") or "").strip()
    return (url, llave) if url and llave else None


def _aviso(msg):
    # logging puede no estar configurado todavía; stderr siempre llega a docker logs.
    try:
        print(f"pasarela_ia: {msg}", file=sys.stderr, flush=True)
    except Exception:
        pass


def _regresar(motivo, estado_http=None, enfriamiento=ENFRIAMIENTO_S):
    with _candado:
        _estado["regresos"] += 1
        _estado["timeouts"] = 0
        _estado["hasta"] = time.monotonic() + enfriamiento
    _aviso(f"regreso a conexion directa (motivo={motivo} estado={estado_http or '-'}), directo {int(enfriamiento)}s")


def _aplica(request):
    return (request.method == "POST" and request.url.host == HOST and request.url.path in RUTAS
            and time.monotonic() >= _estado["hasta"])


def _error(contenido):
    """El objeto error si el cuerpo tiene la forma de error de Anthropic (error.type y error.message, texto)."""
    try:
        e = json.loads(contenido)["error"]
    except Exception:
        return None
    if isinstance(e, dict) and isinstance(e.get("type"), str) and isinstance(e.get("message"), str):
        return e
    return None


def _decidir(estado_http, contenido):
    """True si la respuesta de error se devuelve tal cual (es de Anthropic); False si se repite en directo."""
    e = _error(contenido)
    if e is not None and not e["message"].startswith(PREFIJO):
        _bien()
        return True
    if e is None and estado_http in TIMEOUT_EN_MEDIO:
        _sin_respuesta()
        return True
    if e is not None and estado_http == 401:
        with _candado:
            _estado["llave_rechazada"] += 1
        _aviso("ALERTA el gestor rechazo la llave interna (revisa PASARELA_IA_LLAVE); las peticiones salen directo")
        _regresar("llave_rechazada", estado_http, ENFRIAMIENTO_LLAVE_S)
    else:
        _regresar("error_propio_gestor" if e is not None else "gestor_caido", estado_http)
    return False


def _bien():
    """Una respuesta que llegó (buena o error de Anthropic): reinicia la cuenta de cortes seguidos."""
    with _candado:
        _estado["timeouts"] = 0
        _estado["enrutadas"] += 1


def _sin_respuesta():
    """La petición ya salió y no hubo respuesta: no se repite; tres seguidas abren el enfriamiento."""
    with _candado:
        _estado["timeouts"] += 1
        abrir = _estado["timeouts"] >= TIMEOUTS_SEGUIDOS
    if abrir:
        _regresar("timeouts_seguidos")


def _instalar(httpx):
    """Parcha una librería con la forma de httpx (httpx o httpx2, que usa el SDK de Anthropic 1.x y 2.x)."""
    if getattr(httpx, "_pasarela_ia_instalada", False):
        return
    # La petición no llegó entera al gestor (lee el cuerpo completo antes de reenviar): se puede repetir directo.
    no_salio = (httpx.ConnectError, httpx.ConnectTimeout, httpx.WriteError, httpx.WriteTimeout)
    # Ya salió y no hubo respuesta: el gestor pudo reenviarla a Anthropic y cobrarse.
    sin_respuesta = (httpx.ReadTimeout, httpx.ReadError, httpx.RemoteProtocolError, httpx.PoolTimeout)

    def hacia_gestor(request, url, llave):
        headers = [(k, v) for k, v in request.headers.raw
                   if k.lower() not in (b"x-api-key", b"authorization", b"host")]
        bearer = "authorization" in request.headers
        if bearer:
            headers.append((b"authorization", f"Bearer {llave}".encode()))
        if "x-api-key" in request.headers or not bearer:
            headers.append((b"x-api-key", llave.encode()))
        ext = dict(request.extensions)
        t = dict(ext.get("timeout") or {})
        previo = t.get("connect")
        t["connect"] = CONEXION_S if previo is None else min(previo, CONEXION_S)
        ext["timeout"] = t
        return httpx.Request(request.method, url + request.url.raw_path.decode("ascii"),
                             headers=headers, content=request.content, extensions=ext)

    def copia_plana(resp):
        headers = [(k, v) for k, v in resp.headers.raw
                   if k.lower() not in (b"content-encoding", b"content-length", b"transfer-encoding")]
        return httpx.Response(resp.status_code, headers=headers, content=resp.content,
                              extensions=resp.extensions)

    original_sync = httpx.HTTPTransport.handle_request
    original_async = httpx.AsyncHTTPTransport.handle_async_request

    def handle_request(self, request):
        cfg = _config()
        if cfg is None or not _aplica(request):
            return original_sync(self, request)
        request.read()
        try:
            resp = original_sync(self, hacia_gestor(request, *cfg))
        except no_salio as e:
            _regresar(type(e).__name__)
            return original_sync(self, request)
        except sin_respuesta:
            _sin_respuesta()
            raise
        if resp.status_code < 400:
            _bien()
            return resp
        contenido = None
        try:
            contenido = resp.read()
        except httpx.HTTPError:
            pass
        finally:
            resp.close()
        if _decidir(resp.status_code, contenido):
            return copia_plana(resp)
        return original_sync(self, request)

    async def handle_async_request(self, request):
        cfg = _config()
        if cfg is None or not _aplica(request):
            return await original_async(self, request)
        await request.aread()
        try:
            resp = await original_async(self, hacia_gestor(request, *cfg))
        except no_salio as e:
            _regresar(type(e).__name__)
            return await original_async(self, request)
        except sin_respuesta:
            _sin_respuesta()
            raise
        if resp.status_code < 400:
            _bien()
            return resp
        contenido = None
        try:
            contenido = await resp.aread()
        except httpx.HTTPError:
            pass
        finally:
            await resp.aclose()
        if _decidir(resp.status_code, contenido):
            return copia_plana(resp)
        return await original_async(self, request)

    httpx.HTTPTransport.handle_request = handle_request
    httpx.AsyncHTTPTransport.handle_async_request = handle_async_request
    httpx._pasarela_ia_instalada = True


LIBRERIAS = ("httpx", "httpx2")
_instaladas = []


def estado():
    return dict(_estado, activa=_config() is not None, librerias=list(_instaladas))


def _cliente_de_anthropic():
    """Qué librería HTTP importa el SDK de Anthropic instalado, sin importarlo (no arrancar nada pesado)."""
    import importlib.util
    spec = importlib.util.find_spec("anthropic")
    if spec is None or not spec.submodule_search_locations:
        return None
    base = os.path.join(list(spec.submodule_search_locations)[0], "_base_client.py")
    try:
        with open(base, encoding="utf-8") as f:
            fuente = f.read()
    except OSError:
        return "desconocida"
    import re
    nombres = re.findall(r"^\s*(?:import|from)\s+(httpx\w*)\b", fuente, re.M)
    return nombres[0] if nombres else "desconocida"


def _arrancar():
    import importlib
    for nombre in LIBRERIAS:
        try:
            mod = importlib.import_module(nombre)
        except ImportError:
            continue
        try:
            _instalar(mod)
            _instaladas.append(nombre)
        except Exception as e:  # nunca impedir que el programa arranque
            _aviso(f"no se pudo instalar en {nombre} ({type(e).__name__}); sale directo")
    usa = _cliente_de_anthropic()
    if usa is not None and usa not in _instaladas:
        # El SDK sale por una librería que no sabemos parchar: sus llamadas irían directo sin que el gestor las vea.
        _aviso(f"ALERTA el SDK de anthropic usa '{usa}' y no esta cubierta; sus llamadas salen directo sin el gestor")
    elif _instaladas and (os.getpid() == 1 or os.environ.get("PASARELA_IA_AVISO") == "1"):
        _aviso(f"activa hacia {_config()[0]} en {', '.join(_instaladas)} (regreso automatico a directo)")


if _config() is not None:
    try:
        _arrancar()
    except Exception as e:  # nunca impedir que el programa arranque
        _aviso(f"no se pudo instalar ({type(e).__name__}); sale directo")
