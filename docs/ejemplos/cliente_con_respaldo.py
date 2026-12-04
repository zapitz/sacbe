"""Cliente de Anthropic que pasa por Sacbé y regresa a la conexión directa si el gestor falla.

Usa dos clientes del SDK oficial `anthropic` (0.x, 1.x o 2.x): uno hacia el gestor, con la llave pia_, y otro
directo a api.anthropic.com, con la llave de Anthropic del programa. La regla es la de docs/conectar-programas.md:

  - Pasa a directo si la petición no llegó al gestor (no conectó o no se pudo mandar) o si el gestor responde un
    error que no viene de Anthropic: uno propio, cuyo error.message empieza con «pasarela-ia:», o uno de algo en
    medio (cuerpo vacío, HTML, texto o JSON sin la forma de error de Anthropic). Después del cambio, se queda
    ENFRIAMIENTO_S en directo; ENFRIAMIENTO_LLAVE_S si el gestor rechazó la llave pia_ (401 con prefijo).
  - Si la petición ya salió y la respuesta no llega (timeout de lectura, conexión cortada o el 524 de Cloudflare),
    nunca se repite: pudo llegar a Anthropic y cobrarse. Tres seguidos abren el enfriamiento.
  - También pasa a directo, con ENFRIAMIENTO_S, cuando el gestor no pudo cobrar y reenvía el error de Anthropic
    sin prefijo: un 401 (Anthropic rechazó la llave de una organización del gestor) o la falta de saldo (todas sus
    organizaciones la rechazaron por saldo). En los dos no se cobró nada.
  - Los demás errores de Anthropic (su JSON de error, sin prefijo) se devuelven tal cual, con cualquier código. Uno
    cuyo error.message empieza con «Sacbé (pasarela-ia):» es del gestor y no se repite: también sale tal cual.
  - El cliente del gestor tiene max_retries=0 y 3 s para conectar.

Uso:
    cliente = ClienteConRespaldo.desde_entorno()
    respuesta = cliente.llamar(lambda c: c.messages.create(model="claude-...", max_tokens=512, messages=[...]))
    with cliente.llamar(lambda c: c.messages.stream(model="claude-...", max_tokens=512, messages=[...])) as s:
        texto = "".join(s.text_stream)
"""
import os
import re
import sys
import threading
import time

import anthropic

PREFIJO = "pasarela-ia:"
NO_REPETIR = "Sacbé (pasarela-ia):"   # errores deliberados del gestor que no se repiten: salen tal cual
# Los mensajes con que Anthropic avisa la falta de saldo (los mismos que usa el gestor en pasarela/orden.py).
PATRON_SALDO = re.compile(r"\s*(your credit balance is too low|you have reached your specified (workspace )?api usage limit"
                          r"|your organization has reached its (spend|usage) limit)", re.I)
ENFRIAMIENTO_S = 60.0
ENFRIAMIENTO_LLAVE_S = 600.0
TIMEOUTS_SEGUIDOS = 3
CONEXION_S = 3.0
# Fallas en las que la petición no llegó entera al gestor: se puede mandar directo sin pagar dos veces.
NO_SALIO = frozenset({"ConnectError", "ConnectTimeout", "WriteError", "WriteTimeout"})
TIMEOUT_EN_MEDIO = frozenset({524})   # Cloudflare: llegó al gestor y no hubo respuesta en 100 s
DIRECTO = "https://api.anthropic.com"


def _error(e: anthropic.APIStatusError):
    """El objeto error si el cuerpo tiene la forma de error de Anthropic (error.type y error.message); si no, None."""
    cuerpo = e.body
    detalle = cuerpo.get("error") if isinstance(cuerpo, dict) else None
    if isinstance(detalle, dict) and isinstance(detalle.get("type"), str) and isinstance(detalle.get("message"), str):
        return detalle
    return None


def _sin_cobrar(status: int, detalle: dict) -> bool:
    """Un error de Anthropic sin prefijo que dice que el gestor no pudo cobrar: Anthropic rechazó la llave de una de
    sus organizaciones (401) o todas se quedaron sin saldo (402, o 400, 403 o 429 con billing_error o un mensaje de
    saldo). «Sacbé (pasarela-ia):» le gana: es un error del gestor que no se repite."""
    if detalle["message"].startswith(NO_REPETIR):
        return False
    if status in (401, 402):
        return True
    return status in (400, 403, 429) and (detalle["type"] == "billing_error"
                                          or bool(PATRON_SALDO.match(detalle["message"])))


def _abrir(resultado):
    """messages.stream() regresa un gestor de contexto que hace la petición al entrar al with. Se entra aquí, dentro
    de la regla, y se regresa el stream ya abierto, que también se usa con with."""
    if type(resultado).__name__.endswith("StreamManager"):
        return resultado.__enter__()
    return resultado


class ClienteConRespaldo:
    def __init__(self, url_gestor: str, llave_gestor: str, llave_directa: str, *, reloj=time.monotonic,
                 http_gestor=None, http_directo=None, timeout_s: float = 600.0):
        extra_gestor = {"http_client": http_gestor} if http_gestor is not None else {}
        extra_directo = {"http_client": http_directo} if http_directo is not None else {}
        self.gestor = anthropic.Anthropic(base_url=url_gestor, api_key=llave_gestor, max_retries=0,
                                          timeout=anthropic.Timeout(timeout_s, connect=CONEXION_S), **extra_gestor)
        self.directo = anthropic.Anthropic(base_url=DIRECTO, api_key=llave_directa,
                                           timeout=anthropic.Timeout(timeout_s), **extra_directo)
        self._reloj = reloj
        self._candado = threading.Lock()
        self._hasta = 0.0
        self._timeouts = 0

    @classmethod
    def desde_entorno(cls, **opciones) -> "ClienteConRespaldo":
        """PASARELA_IA_URL (por ejemplo https://ia.example.com/anthropic), PASARELA_IA_LLAVE y ANTHROPIC_API_KEY."""
        return cls(os.environ["PASARELA_IA_URL"], os.environ["PASARELA_IA_LLAVE"], os.environ["ANTHROPIC_API_KEY"],
                   **opciones)

    def en_directo(self) -> bool:
        return self._reloj() < self._hasta

    def _regresar(self, enfriamiento: float = ENFRIAMIENTO_S) -> None:
        with self._candado:
            self._timeouts = 0
            self._hasta = self._reloj() + enfriamiento

    def _sin_respuesta(self) -> None:
        with self._candado:
            self._timeouts += 1
            abrir = self._timeouts >= TIMEOUTS_SEGUIDOS
        if abrir:
            self._regresar()

    def llamar(self, fn):
        """`fn` recibe un cliente de Anthropic y hace la llamada, por ejemplo lambda c: c.messages.create(...)."""
        if self.en_directo():
            return _abrir(fn(self.directo))
        try:
            respuesta = _abrir(fn(self.gestor))
        except anthropic.APIStatusError as e:
            detalle = _error(e)
            if detalle is not None and not detalle["message"].startswith(PREFIJO):
                if _sin_cobrar(e.status_code, detalle):
                    self._regresar()              # el gestor no pudo cobrar: directo, sin pagar dos veces
                    return _abrir(fn(self.directo))
                with self._candado:
                    self._timeouts = 0
                raise                             # error de Anthropic: tal cual
            if detalle is None and e.status_code in TIMEOUT_EN_MEDIO:
                self._sin_respuesta()
                raise                             # llegó al gestor y no hubo respuesta: no se repite
            if detalle is not None and e.status_code == 401:
                print("ALERTA: el gestor rechazó la llave pia_; las peticiones salen directo", file=sys.stderr)
                self._regresar(ENFRIAMIENTO_LLAVE_S)
            else:
                self._regresar()                  # error del gestor o de algo en medio
            return _abrir(fn(self.directo))
        except anthropic.APIConnectionError as e:  # APITimeoutError es una subclase: se distingue por la causa
            if type(e.__cause__).__name__ in NO_SALIO:
                self._regresar()
                return _abrir(fn(self.directo))
            self._sin_respuesta()                 # ya salió y no hubo respuesta: no se repite
            raise
        with self._candado:
            self._timeouts = 0
        return respuesta
