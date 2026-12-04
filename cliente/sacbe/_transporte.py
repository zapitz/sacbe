"""La regla de respaldo directo de Sacbé, como transporte de httpx o httpx2.

Envuelve el transporte normal del cliente. Solo actúa sobre POST /v1/messages y /v1/messages/count_tokens hacia
api.anthropic.com; todo lo demás pasa sin tocar. La regla es la de docs/conectar-programas.md:

  1. Pasa a directo (la petición ORIGINAL, con la llave de Anthropic del programa) si la petición no llegó al gestor
     (ConnectError, ConnectTimeout, WriteError, WriteTimeout) o si el gestor responde un error que no viene de
     Anthropic: uno propio, cuyo error.message empieza con «pasarela-ia:», o uno de algo en medio (cuerpo vacío,
     HTML, texto o JSON sin la forma de error de Anthropic, como el 502 de un proxy con el gestor caído).
  2. Después del cambio se queda ENFRIAMIENTO_S en directo. Si el gestor rechazó la llave pia_ (401 con prefijo),
     se queda ENFRIAMIENTO_LLAVE_S y lo anota como ALERTA: es un error de configuración que no se arregla solo.
  3. Si la petición ya salió hacia el gestor y la respuesta no llega (ReadTimeout, ReadError, RemoteProtocolError,
     o el 524 de Cloudflare: llegó al gestor y no contestó a tiempo) no se repite en directo: el gestor pudo
     reenviarla a Anthropic y cobrarse. El error sube al programa y tres seguidos abren el enfriamiento. Los
     reintentos propios del SDK (max_retries) deciden si se repite.
  4. Los errores que vienen de Anthropic (su JSON de error, sin prefijo) se devuelven tal cual, con cualquier código,
     salvo dos que dicen que el gestor no pudo cobrar y pasan a directo con el enfriamiento normal: un 401 (Anthropic
     rechazó la llave de una organización del gestor, por ejemplo revocada) y la falta de saldo (todas las
     organizaciones del gestor la rechazaron por saldo y el gestor reenvió el error de la última: 402, o 400, 403 o
     429 con error.type billing_error o un mensaje de saldo de Anthropic). En los dos no se cobró nada.
  5. Un error cuyo error.message empieza con «Sacbé (pasarela-ia):» es del gestor y no se repite (Anthropic pudo
     cobrarla, o un archivo o lote vive en una organización donde el programa no gasta): sale tal cual, con cualquier
     código, aunque sea 401 o 402. Lleva x-should-retry: false para que el SDK tampoco la repita.
  6. La conexión al gestor tiene CONEXION_S para conectar.
"""
from __future__ import annotations

import json
import re
import sys
import threading
import time

HOST = "api.anthropic.com"
RUTAS = frozenset({"/v1/messages", "/v1/messages/count_tokens"})
PREFIJO = "pasarela-ia:"
NO_REPETIR = "Sacbé (pasarela-ia):"   # errores deliberados del gestor que no se repiten: salen tal cual
# Los mensajes con que Anthropic avisa la falta de saldo. Debe ir igual que PATRON_SALDO en pasarela/orden.py (el
# gestor lo usa para pasar a la siguiente organización); el cliente no puede importar el servidor.
PATRON_SALDO = re.compile(r"\s*(your credit balance is too low|you have reached your specified (workspace )?api usage limit"
                          r"|your organization has reached its (spend|usage) limit)", re.I)
CONEXION_S = 3.0
ENFRIAMIENTO_S = 60.0
ENFRIAMIENTO_LLAVE_S = 600.0
TIMEOUTS_SEGUIDOS = 3
QUITAR_RESPUESTA = (b"content-encoding", b"content-length", b"transfer-encoding")

DIRECTO = "directo"          # falla del gestor o de algo en medio: la petición se repite en directo
LLAVE = "llave"              # el gestor no reconoce la llave pia_: directo, pero con alerta y enfriamiento largo
TAL_CUAL = "tal_cual"        # error de Anthropic: se devuelve sin tocar
SIN_RESPUESTA = "sin_respuesta"   # algo en medio dice que la petición llegó y no hubo respuesta: tal cual, como un timeout
TIMEOUT_EN_MEDIO = frozenset({524})   # Cloudflare: llegó al gestor y el gestor no contestó en 100 s


class Estado:
    """Cuándo vuelve a probarse el gestor y cuántos cortes van seguidos. Uno por URL de gestor y proceso."""

    def __init__(self, reloj=None):
        self.reloj = reloj or (lambda: time.monotonic())
        self.candado = threading.Lock()
        self.hasta = 0.0
        self.timeouts = 0
        self.enrutadas = 0
        self.regresos = 0
        self.llave_rechazada = 0
        self.ultimo_motivo = None
        self.ultimo_estado = None

    def en_directo(self) -> bool:
        return self.reloj() < self.hasta

    def regresar(self, motivo: str, estado_http=None, enfriamiento: float = ENFRIAMIENTO_S) -> None:
        with self.candado:
            self.regresos += 1
            self.timeouts = 0
            self.hasta = self.reloj() + enfriamiento
            self.ultimo_motivo, self.ultimo_estado = motivo, estado_http
        _avisar(f"sacbe: regreso a conexion directa (motivo={motivo} estado={estado_http or '-'}), "
                f"directo {int(enfriamiento)}s")

    def llave_mala(self, estado_http) -> None:
        """El gestor no reconoce la llave pia_ (rotada, dada de baja o mal copiada). El programa sigue en directo con
        su llave de Anthropic, pero esto no se arregla solo: se anota fuerte y se vuelve a probar cada
        ENFRIAMIENTO_LLAVE_S, para no juntar llaves inválidas que castiguen la IP en la puerta pública."""
        with self.candado:
            self.llave_rechazada += 1
        _avisar("sacbe: ALERTA el gestor rechazo la llave pia_ (revisa SACBE_LLAVE); las peticiones salen directo "
                "con ANTHROPIC_API_KEY y el gestor no las ve")
        self.regresar("llave_rechazada", estado_http, ENFRIAMIENTO_LLAVE_S)

    def timeout(self) -> None:
        with self.candado:
            self.timeouts += 1
            abrir = self.timeouts >= TIMEOUTS_SEGUIDOS
        if abrir:
            self.regresar("timeouts_seguidos")

    def bien(self) -> None:
        with self.candado:
            self.timeouts = 0
            self.enrutadas += 1

    def resumen(self) -> dict:
        return {"en_directo": self.en_directo(), "enrutadas": self.enrutadas, "regresos": self.regresos,
                "timeouts_seguidos": self.timeouts, "llave_rechazada": self.llave_rechazada,
                "ultimo_motivo": self.ultimo_motivo, "ultimo_estado": self.ultimo_estado}


def _avisar(texto: str) -> None:
    try:
        print(texto, file=sys.stderr, flush=True)
    except Exception:
        pass


_estados: dict[str, Estado] = {}
_candado_estados = threading.Lock()


def estado_de(url: str) -> Estado:
    with _candado_estados:
        if url not in _estados:
            _estados[url] = Estado()
        return _estados[url]


def error_de(contenido: bytes | None) -> dict | None:
    """El objeto error si el cuerpo tiene la forma de error de Anthropic ({"error": {"type": ..., "message": ...}},
    los dos texto); None si no (vacío, HTML, texto o cualquier otro JSON). El gestor usa la misma forma."""
    try:
        e = json.loads(contenido)["error"]
    except Exception:
        return None
    if isinstance(e, dict) and isinstance(e.get("type"), str) and isinstance(e.get("message"), str):
        return e
    return None


def es_falta_de_saldo(estado_http: int, e: dict) -> bool:
    """La misma prueba que es_falta_de_saldo en pasarela/orden.py, sobre un error que ya tiene la forma de Anthropic."""
    if estado_http == 402:
        return True
    if estado_http not in (400, 403, 429):
        return False
    return e["type"] == "billing_error" or bool(PATRON_SALDO.match(e["message"]))


def decidir_con_motivo(estado_http: int, contenido: bytes | None) -> tuple[str, str | None]:
    """decidir() y, si pasa a directo, el motivo que se anota: gestor_caido, error_propio_gestor, cuenta_rechazada o
    sin_saldo (llave_rechazada con LLAVE)."""
    e = error_de(contenido)
    if e is None:
        return (SIN_RESPUESTA, None) if estado_http in TIMEOUT_EN_MEDIO else (DIRECTO, "gestor_caido")
    if e["message"].startswith(PREFIJO):
        return (LLAVE, "llave_rechazada") if estado_http == 401 else (DIRECTO, "error_propio_gestor")
    if e["message"].startswith(NO_REPETIR):
        return TAL_CUAL, None
    if estado_http == 401:
        return DIRECTO, "cuenta_rechazada"
    if es_falta_de_saldo(estado_http, e):
        return DIRECTO, "sin_saldo"
    return TAL_CUAL, None


def decidir(estado_http: int, contenido: bytes | None) -> str:
    """Qué hacer con una respuesta de error (>= 400) del gestor: DIRECTO, LLAVE, TAL_CUAL o SIN_RESPUESTA.
    Lo que contesta Anthropic sale tal cual: el gestor lo reenvía con su código y su JSON, sin prefijo. Un error con
    prefijo es del gestor y uno sin la forma de Anthropic es de algo en medio (proxy, CDN, el gestor roto), salvo el
    524 de Cloudflare: la petición sí llegó al gestor y pudo cobrarse, así que se trata como un timeout. De lo que
    reenvía de Anthropic, un 401 (llave de una organización del gestor rechazada) y la falta de saldo (todas sus
    organizaciones sin saldo) pasan a directo: el gestor no pudo cobrar. Un mensaje que empieza con «Sacbé
    (pasarela-ia):» es un error deliberado del gestor que no se repite y sale tal cual, con cualquier código."""
    return decidir_con_motivo(estado_http, contenido)[0]


_clases: dict[str, tuple] = {}


def clases(lib):
    """(Transporte, TransporteAsincrono) para una librería con la forma de httpx (httpx o httpx2)."""
    if lib.__name__ in _clases:
        return _clases[lib.__name__]
    # La petición no llegó entera al gestor: no pudo reenviarla (lee el cuerpo completo antes de hablar con Anthropic).
    no_salio = (lib.ConnectError, lib.ConnectTimeout, lib.WriteError, lib.WriteTimeout)
    # Ya salió y la respuesta no llegó: el gestor pudo reenviarla y cobrarse. PoolTimeout: no hubo conexión libre en el
    # programa; el directo usa el mismo pool, así que tampoco se repite.
    sin_respuesta = (lib.ReadTimeout, lib.ReadError, lib.RemoteProtocolError, lib.PoolTimeout)

    class _Base:
        def __init__(self, interno, url: str, llave: str, estado: Estado | None = None):
            self.interno = interno
            self.url = url.strip().rstrip("/")
            self.llave = llave.strip()
            self.estado = estado or estado_de(self.url)

        def _aplica(self, request) -> bool:
            return (request.method == "POST" and request.url.host == HOST and request.url.path in RUTAS
                    and not self.estado.en_directo())

        def _hacia_gestor(self, request):
            headers = [(k, v) for k, v in request.headers.raw
                       if k.lower() not in (b"x-api-key", b"authorization", b"host")]
            bearer = "authorization" in request.headers
            if bearer:
                headers.append((b"authorization", f"Bearer {self.llave}".encode()))
            if "x-api-key" in request.headers or not bearer:
                headers.append((b"x-api-key", self.llave.encode()))
            ext = dict(request.extensions)
            t = dict(ext.get("timeout") or {})
            previo = t.get("connect")
            t["connect"] = CONEXION_S if previo is None else min(previo, CONEXION_S)
            ext["timeout"] = t
            return lib.Request(request.method, self.url + request.url.raw_path.decode("ascii"),
                               headers=headers, content=request.content, extensions=ext)

        def _decision(self, resp, contenido) -> str:
            """Aplica la decisión al estado. contenido None: el cuerpo del error no se pudo leer (cuenta como algo en
            medio, igual que un cuerpo vacío)."""
            que, motivo = decidir_con_motivo(resp.status_code, contenido)
            if que == LLAVE:
                self.estado.llave_mala(resp.status_code)
            elif que == DIRECTO:
                self.estado.regresar(motivo, resp.status_code)
            elif que == SIN_RESPUESTA:
                self.estado.timeout()
            else:
                self.estado.bien()
            return que

        @staticmethod
        def _plana(resp):
            headers = [(k, v) for k, v in resp.headers.raw if k.lower() not in QUITAR_RESPUESTA]
            return lib.Response(resp.status_code, headers=headers, content=resp.content, extensions=resp.extensions)

    class Transporte(_Base, lib.BaseTransport):
        def handle_request(self, request):
            if not self._aplica(request):
                return self.interno.handle_request(request)
            request.read()
            try:
                resp = self.interno.handle_request(self._hacia_gestor(request))
            except no_salio as e:
                self.estado.regresar(type(e).__name__)
                return self.interno.handle_request(request)
            except sin_respuesta:
                self.estado.timeout()
                raise
            if resp.status_code < 400:
                self.estado.bien()
                return resp
            contenido = None
            try:
                contenido = resp.read()
            except lib.HTTPError:
                pass
            finally:
                resp.close()
            if self._decision(resp, contenido) in (TAL_CUAL, SIN_RESPUESTA):
                return self._plana(resp)
            return self.interno.handle_request(request)

        def close(self):
            self.interno.close()

    class TransporteAsincrono(_Base, lib.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if not self._aplica(request):
                return await self.interno.handle_async_request(request)
            await request.aread()
            try:
                resp = await self.interno.handle_async_request(self._hacia_gestor(request))
            except no_salio as e:
                self.estado.regresar(type(e).__name__)
                return await self.interno.handle_async_request(request)
            except sin_respuesta:
                self.estado.timeout()
                raise
            if resp.status_code < 400:
                self.estado.bien()
                return resp
            contenido = None
            try:
                contenido = await resp.aread()
            except lib.HTTPError:
                pass
            finally:
                await resp.aclose()
            if self._decision(resp, contenido) in (TAL_CUAL, SIN_RESPUESTA):
                return self._plana(resp)
            return await self.interno.handle_async_request(request)

        async def aclose(self):
            await self.interno.aclose()

    _clases[lib.__name__] = (Transporte, TransporteAsincrono)
    return _clases[lib.__name__]
