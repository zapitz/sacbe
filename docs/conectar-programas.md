# Conectar programas

Este es el contrato entre tus programas y Sacbé. Todo lo de aquí sale del código: `pasarela/proxy.py`, `pasarela/puerta.py`, `pasarela/llaves.py` y `ops/cliente-python/sitecustomize.py`.

## URL base y llave

El gestor imita la API de Anthropic bajo el prefijo `/anthropic`:

| Desde dónde | URL base |
|---|---|
| Un contenedor en la misma red que el gestor | `http://pasarela-ia-api:8080/anthropic` |
| Internet, por tu proxy inverso | `https://ia.example.com/anthropic` |

La llave `pia_...` del programa se usa como `api_key` normal del SDK. El gestor la acepta en `x-api-key` o en `Authorization: Bearer`, igual que Anthropic. Las cabeceras `anthropic-version` y `anthropic-beta` pasan tal cual.

Un programa de clase `extra` nunca llega a una organización con tarjeta. Uno de clase `produccion` sí, cuando se acaba el crédito de las demás.

## Rutas que acepta

Bajo `/anthropic`, con los métodos `GET`, `POST` y `DELETE` (lista `RUTAS` de `pasarela/proxy.py`):

| Ruta | Para qué |
|---|---|
| `/v1/messages` | Mensajes, con o sin stream. |
| `/v1/messages/count_tokens` | Contar tokens. |
| `/v1/models`, `/v1/models/{id}` | Modelos. |
| `/v1/messages/batches`, `/v1/messages/batches/{id}` | Crear, listar, ver y borrar lotes. |
| `/v1/messages/batches/{id}/results`, `/v1/messages/batches/{id}/cancel` | Resultados y cancelación. |
| `/v1/files`, `/v1/files/{id}`, `/v1/files/{id}/content` | Subir, listar, ver, borrar y bajar archivos. |

Cualquier otra ruta responde 404 con el prefijo `pasarela-ia:`.

Además, fuera de `/anthropic`, con la misma llave:

- `GET /v1/uso`: uso del mes (UTC) del programa dueño de la llave: peticiones, costo estimado en dólares, su última petición y la organización que le tocaría ahora. Con `?proyectos=todos` agrega los programas que la tabla `lectura` le deja ver (`ops/pia lectura ...`).
- `GET /v1/saldo`: el crédito gratis de cada organización y lo que se perdería si no se usa, más el mes del programa dueño de la llave. Cualquier llave `pia_` lo ve, por las dos puertas. Sale de la última foto que el gestor tiene en memoria (se recalcula cada `PIA_ORDEN_S`, 60 s por defecto): no lee la base. Ver solo informa; para gastar de más hace falta una bolsa (abajo).
- `GET /v1/catalogo`: los modelos con precio y los alias, para armar menús.
- `GET /salud`: si el gestor está vivo. Por la puerta pública solo dice `{"ok": true}`.

Respuesta de `GET /v1/saldo` (los montos van en dólares, como texto con 4 decimales):

```json
{
  "ts": "2027-01-12T17:59:00Z",
  "cuentas": [
    {"cuenta": "org1", "con_tarjeta": false, "libre_usd": "100.0000", "vence": "2027-01-20", "dias": 8,
     "se_pierden_usd": "60.0000", "ritmo_diario_usd": "4.0000", "cuadrado": "2027-01-12T13:00:00Z"},
    {"cuenta": "org2", "con_tarjeta": true, "libre_usd": "0.0000", "vence": null, "dias": null,
     "se_pierden_usd": null, "ritmo_diario_usd": "0.0000", "cuadrado": null}
  ],
  "en_riesgo_usd": "60.0000",
  "proximo_vencimiento": "2027-01-20",
  "programa": {"proyecto": "crm", "clase": "produccion", "mes": "2027-01", "gasto_mes_usd": "2.5000",
               "tope_usd": "100.0000", "modo_tope": "corte", "queda_usd": "97.5000", "cortado": false,
               "bolsa_para_aprovechar": false},
  "como_aprovechar": "Para gastar de más y aprovechar crédito que vence, propón el trabajo al dueño del gestor: ..."
}
```

| Campo | Qué es |
|---|---|
| `cuentas[].libre_usd` | Saldo gratis estimado de las concesiones vigentes de esa organización. |
| `cuentas[].vence`, `dias` | Vencimiento de la concesión vigente con saldo que vence antes, y los días que faltan. |
| `cuentas[].se_pierden_usd` | Lo que vencería sin usarse al ritmo de gasto de los últimos 7 días (`ritmo_diario_usd`). `null` si la organización nunca se ha cuadrado con Anthropic. |
| `cuentas[].cuadrado` | Hora (UTC) de la última conciliación con el reporte de costos de Anthropic; `null` si nunca. |
| `en_riesgo_usd`, `proximo_vencimiento` | La suma de `se_pierden_usd` y el vencimiento más cercano de una organización con saldo. |
| `programa` | El mes (UTC) del programa que pregunta: gasto, tope, `modo_tope` (`aviso` o `corte`), lo que le queda, si ya está cortado, y `bolsa_para_aprovechar` (es de clase `extra` con tope en corte). |

De las tarjetas solo dice si una organización tiene. Si hay crédito por perderse y un programa quiere gastarlo, el camino es una **bolsa**: el dueño del gestor da de alta un programa de clase `extra` con un tope en modo corte (`ops/pia alta ... --clase extra` y `ops/pia tope ...`). Un `extra` nunca llega a una organización con tarjeta y el tope lo corta en seco, así que lo más que puede gastar es lo aprobado.

Lotes y archivos se quedan en la organización donde se crearon: el gestor recuerda dónde nació cada uno y manda ahí las peticiones que lo usan. Una petición que mezcla archivos de dos organizaciones responde 400. Las listas de archivos y de lotes juntan los de todas las organizaciones, solo del programa que pregunta.

En `model` puedes usar `claude-ultimo-opus`, `claude-ultimo-sonnet` o `claude-ultimo-haiku`. El gestor los cambia por el modelo más nuevo de esa familia que tenga precio en `pasarela/precios.py`.

## Errores propios del gestor

Tienen la misma forma que los de Anthropic y el `error.message` siempre empieza con `pasarela-ia:`:

```json
{"type": "error", "error": {"type": "authentication_error", "message": "pasarela-ia: llave interna inválida"}}
```

| Código | `error.type` | Cuándo |
|---|---|---|
| 400 | `invalid_request_error` | JSON con demasiados niveles, archivos de dos organizaciones, alias que no apunta a ningún modelo, parámetros de lista que el gestor no admite, cursor que no es del programa. |
| 401 | `authentication_error` | Falta la llave `pia_` o no existe. |
| 402 | `billing_error` | No queda crédito para la clase del programa (`sin crédito gratis disponible`, `todas las fuentes están agotadas`). |
| 404 | `not_found_error` | Ruta que no pasa por el gestor; archivo o lote de otro programa; organización que ya no está configurada. Por la puerta pública, `ruta no disponible`. |
| 408 | `timeout_error` | Una subida pasó 30 s sin mandar datos. |
| 413 | `request_too_large` | Cuerpo de más de 32 MB, o subida de archivo de más de 100 MB. |
| 429 | `rate_limit_error` | Tope mensual del programa en modo corte; demasiadas subidas a la vez (con `retry-after: 2`); por la puerta pública, 20 llaves inválidas desde una IP en 10 minutos castigan a esa IP 15 minutos. |
| 502 | `api_error` | El gestor no pudo hablar con Anthropic o no pudo leer su respuesta. |
| 503 | `api_error` | El gestor todavía no carga proyectos o modelos, la base no contesta, o todas las conexiones hacia Anthropic están ocupadas. |

Hay una excepción: un error del gestor que no se debe repetir no lleva el prefijo. Su mensaje empieza con `Sacbé (pasarela-ia):` y lleva la cabecera `x-should-retry: false`, para que el SDK tampoco lo reintente. Es el 402 `billing_error` que sale cuando un programa `extra` usa un lote o archivo que nació en una organización con tarjeta. Como no lleva prefijo, el cliente no pasa a directo y no gasta por su cuenta lo que el gestor le negó.

Cuando Anthropic contesta que una organización no tiene saldo (`billing_error`, o un mensaje que empieza con `Your credit balance is too low`, `You have reached your specified API usage limit` o `Your organization has reached its spend limit`), el gestor prueba la siguiente organización de la lista. Si otra la acepta, las que la rechazaron quedan marcadas como agotadas. Si todas rechazan la misma petición, el gestor reenvía tal cual el error de Anthropic de la última (el cliente lo toma como falta de saldo y pasa a directo, ver la regla de abajo) y solo se marcan las que según la última foto ya no tenían saldo (o tienen tarjeta): si la foto dice que tienen, el problema es esa petición y no la organización, y marcarlas dejaría a todos los programas en 402. Solo los `POST` que gastan (`/v1/messages` y `/v1/messages/batches`) marcan organizaciones. En el log del gestor queda una línea con la forma de la petición rechazada (modelo, `max_tokens`, claves, tipos de herramienta y betas), nunca su contenido.

Los ids de lotes, archivos y modelos en la ruta solo pueden llevar letras, números, `_` y `-` (hasta 120). Cualquier otra cosa, como un `%3F` o un `%23`, responde 404.

Todo lo que contesta Anthropic sale tal cual, con su código y su cuerpo. Por la red interna las respuestas llevan `x-pia-fuente` con la organización que se usó; por la puerta pública esa cabecera y `anthropic-organization-id` se quitan.

## La regla de respaldo directo

Cada programa guarda dos cosas: su llave `pia_` y su propia llave de Anthropic, para hablar directo cuando el gestor no puede. La regla tiene que distinguir dos preguntas: si el error viene de Anthropic o del camino hacia Anthropic (el gestor, tu proxy inverso, un CDN), y si la petición ya pudo cobrarse.

1. **Pasa a directo** cuando la petición no llegó al gestor, cuando el gestor responde un error que no viene de Anthropic o cuando el gestor no pudo cobrar. La petición se repite tal cual hacia `api.anthropic.com` con la llave de Anthropic del programa. Son cuatro casos:
   - **No llegó:** no se pudo conectar, o la petición no se pudo mandar entera (`ConnectError`, `ConnectTimeout`, `WriteError` y `WriteTimeout` de httpx). El gestor lee el cuerpo completo antes de hablar con Anthropic, así que no hay cobro.
   - **Error propio del gestor:** cualquier código cuyo `error.message` empieza con `pasarela-ia:` (tope del programa, sin crédito, base caída, llave inválida).
   - **Error de algo en medio:** cuerpo vacío, HTML, texto o JSON sin la forma de error de Anthropic, con cualquier código. Por ejemplo el `502 Bad Gateway` de Traefik o el 502 vacío de Caddy con el gestor caído, un `500 Internal Server Error` del gestor roto, el 521, 522 o 523 de Cloudflare (no pudo llegar al gestor) o el 404 de un proxy que no abre la ruta.
   - **El gestor no pudo cobrar:** el gestor reenvía tal cual un error de Anthropic, sin prefijo, que dice que ninguna de sus organizaciones pudo atender la petición. Es un `401` (Anthropic rechazó la llave de una organización del gestor, por ejemplo porque la revocaron) o la falta de saldo (todas las organizaciones la rechazaron por saldo y el gestor reenvió el error de la última). La falta de saldo se reconoce igual que en el gestor: un `402`, o un `400`, `403` o `429` con `error.type` `billing_error` o con un mensaje que empieza con `Your credit balance is too low`, `You have reached your specified API usage limit` o `Your organization has reached its spend limit`. Anthropic no cobró nada. Si el rechazo por saldo era de esa petición y no de las organizaciones, la paga la llave del programa.
2. **Después del cambio, se queda 60 s en directo.** Pasado ese tiempo, la siguiente petición vuelve a probar el gestor. Si el gestor rechazó la llave `pia_` (401 con prefijo: llave rotada, dada de baja o mal copiada) se queda **600 s** y escribe una línea con `ALERTA`: es un error de configuración que no se arregla solo, el programa sigue funcionando con su llave de Anthropic y el gestor no ve ese gasto. Probar cada 60 s desde varios procesos juntaría llaves inválidas, y 20 en 10 minutos castigan la IP en la puerta pública, con todos los programas que salen por ella.
3. **Si la petición ya salió y la respuesta no llega, nunca se repite en directo.** Es un timeout de lectura (`ReadTimeout`), una conexión cortada mientras se espera (`ReadError`, `RemoteProtocolError`) o el `524` de Cloudflare, que dice que la petición llegó al gestor y no hubo respuesta en 100 s (sale tal cual). El gestor pudo reenviarla a Anthropic y cobrarse; repetirla pagaría dos veces. El error sube al programa. **Tres seguidos abren el enfriamiento** de 60 s, como un cambio a directo. Una respuesta buena reinicia la cuenta.
4. **Los demás errores que vienen de Anthropic se devuelven tal cual, con cualquier código** (400, 429, 500, 502, 503, 504, 529 y demás), salvo el 401 y la falta de saldo del punto 1. El gestor los reenvía con su mismo código y su JSON (`{"type": "error", "error": {"type": ..., "message": ...}}`), sin prefijo: así se reconocen. No son una caída del gestor y no se repiten en directo; un `504 timeout_error` de Anthropic, además, pudo cobrarse. Un error cuyo `error.message` empieza con `Sacbé (pasarela-ia):` también sale tal cual, con cualquier código, aunque sea 401 o 402: es un error del gestor que no se debe repetir, y esta regla le gana a la del punto 1.
5. **La conexión al gestor tiene timeout de 3 s** y el cliente del gestor usa **`max_retries=0`**: el SDK no reintenta solo, la regla decide.

| Qué pasó | Ejemplo | Qué hace |
|---|---|---|
| No conectó o no se pudo mandar | gestor apagado, `ConnectError` | directo 60 s |
| Error del gestor | `402 pasarela-ia: todas las fuentes están agotadas` | directo 60 s |
| El gestor no reconoce la llave | `401 pasarela-ia: llave interna inválida` | directo 600 s y `ALERTA` |
| Error de algo en medio | `502 Bad Gateway` de Traefik, `500` en texto | directo 60 s |
| El gestor no pudo cobrar | `401 authentication_error` o `400 Your credit balance is too low` de Anthropic, sin prefijo | directo 60 s |
| Error de Anthropic | `504 timeout_error`, `529 overloaded_error`, `400 invalid_request_error` | tal cual |
| Error del gestor que no se repite | `402 Sacbé (pasarela-ia): el archivo o lote de esta petición vive en...` | tal cual |
| Salió y no hubo respuesta | `ReadTimeout`, `RemoteProtocolError`, `524` de Cloudflare | sube el error; 3 seguidos, directo 60 s |

Hay casos que la regla no puede separar. Si el gestor se reinicia a mitad de una petición detrás de un proxy, el proxy contesta 502 en texto y el cliente pasa a directo aunque el gestor ya la había reenviado; lo mismo con el `504` en texto de un proxy que se cansó de esperar. Y el gestor contesta con prefijo `502 pasarela-ia: no pude leer la respuesta de Anthropic` cuando Anthropic ya la recibió. En esos casos se puede pagar dos veces esa petición.

Una conexión que el gestor cerró por estar inactiva también puede dar `RemoteProtocolError`. Con la regla 3 ese error sube; los reintentos propios del SDK (`max_retries`) lo repiten por el gestor en una conexión nueva, igual que sin Sacbé.

## La forma más fácil en Python: la librería `sacbe`

Si tu programa usa el SDK oficial de Anthropic, instala la librería y cambia una línea:

```bash
pip install "sacbe @ git+https://github.com/zapitz/sacbe@v0.4.0#subdirectory=cliente"
```

```python
from sacbe import Anthropic   # en lugar de: from anthropic import Anthropic
```

Con `SACBE_URL`, `SACBE_LLAVE` y `ANTHROPIC_API_KEY` en el entorno, aplica la regla de arriba por debajo del SDK, en el transporte HTTP: cubre `messages.create` (con o sin stream), `messages.stream()` y `count_tokens`. Una diferencia: los reintentos propios del SDK (`max_retries`, 2 por defecto) siguen activos, así que un timeout de lectura o una conexión cortada sí se repiten por el gestor, como se repetirían sin Sacbé. Para cumplir la regla 3 al pie de la letra, crea el cliente con `max_retries=0`. Para ver cómo va dentro del programa, `sacbe.estado()`: `llave_rechazada` mayor que cero quiere decir que hay que revisar `SACBE_LLAVE`. Detalles en [cliente/README.md](../cliente/README.md).

Las otras dos opciones siguen sirviendo: el ejemplo de abajo, si prefieres ver y controlar la regla en tu código, y el parche `sitecustomize.py`, si no puedes tocar el código del programa.

## Ejemplo en Python

Dos clientes del SDK `anthropic` y una función de respaldo. Es el archivo [ejemplos/cliente_con_respaldo.py](ejemplos/cliente_con_respaldo.py), probado sin red en `tests/test_ejemplo_integracion.py`:

```python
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
```

Uso:

```python
from cliente_con_respaldo import ClienteConRespaldo

cliente = ClienteConRespaldo.desde_entorno()   # PASARELA_IA_URL, PASARELA_IA_LLAVE y ANTHROPIC_API_KEY
r = cliente.llamar(lambda c: c.messages.create(
    model="claude-ultimo-sonnet", max_tokens=512,
    messages=[{"role": "user", "content": "Hola"}]))

with cliente.llamar(lambda c: c.messages.stream(
        model="claude-ultimo-sonnet", max_tokens=512,
        messages=[{"role": "user", "content": "Hola"}])) as s:
    texto = "".join(s.text_stream)
```

Con `stream=True` o con `messages.stream()` la regla aplica al abrir el stream: un error del gestor llega antes del primer evento. `messages.stream()` hace la petición al entrar al `with`, así que `llamar()` lo abre por dentro y regresa el stream ya abierto; usa el `with` sobre lo que regresa `llamar()`. Si el stream se corta a la mitad, no se repite.

Si el programa es asíncrono, la misma lógica sirve con `anthropic.AsyncAnthropic` y `await` en `llamar`; para `messages.stream()`, entra con `await resultado.__aenter__()` en lugar de `__enter__()`.

## Parche automático para Python: `sitecustomize.py`

Si no quieres tocar el código de un programa en Python, `ops/cliente-python/sitecustomize.py` aplica la misma regla por debajo del SDK. Python carga `sitecustomize` solo al arrancar cualquier proceso (uvicorn, gunicorn, celery, scripts) si su carpeta está en `PYTHONPATH`.

Montaje en el compose del programa:

```yaml
services:
  mi-app:
    volumes:
      - ./sacbe/ops/cliente-python:/pasarela-cliente:ro
    environment:
      PYTHONPATH: /pasarela-cliente
      PASARELA_IA_URL: http://pasarela-ia-api:8080/anthropic
      PASARELA_IA_LLAVE: ${PASARELA_IA_LLAVE}
      PASARELA_IA_AVISO: "1"          # opcional: imprime una línea al activarse
```

Qué hace:

- Parcha `HTTPTransport` y `AsyncHTTPTransport` de **httpx** y de **httpx2**. El SDK de Anthropic 0.x usa httpx; el 1.x y el 2.x usan httpx2. Con eso cubre del 0.x al 2.x sin tocar la imagen.
- Solo desvía `POST /v1/messages` y `POST /v1/messages/count_tokens` que van a `api.anthropic.com`. Lotes, archivos y modelos siguen directo.
- Cambia la llave del programa por `PASARELA_IA_LLAVE` en la misma cabecera que usaba (`x-api-key` o `Authorization: Bearer`) y aplica la regla de respaldo con la petición original.
- Si el gestor rechaza la llave, escribe en stderr `ALERTA el gestor rechazo la llave interna` y se queda 600 s en directo. `estado()` lleva la cuenta en `llave_rechazada`.
- Al arrancar, mira qué librería importa el SDK de `anthropic` instalado. Si no es una de las que cubre, escribe en stderr `ALERTA el SDK de anthropic usa '...' y no esta cubierta`: esas llamadas saldrían directo sin que el gestor las vea.
- Sin `PASARELA_IA_URL` o sin `PASARELA_IA_LLAVE` no hace nada. Nunca impide que el programa arranque.

Si la imagen ya trae su propio `sitecustomize.py`, el de `PYTHONPATH` gana y el otro deja de cargarse. Revisa antes de montarlo.

Para quitarlo, borra `PYTHONPATH` y el volumen, y recrea el contenedor.

## Otros lenguajes

Cualquier cliente que deje cambiar la URL base y la llave funciona. La regla de respaldo la tienes que escribir tú, con los mismos cinco puntos.

curl:

```sh
curl https://ia.example.com/anthropic/v1/messages \
  -H "x-api-key: $PASARELA_IA_LLAVE" \
  -H "anthropic-version: 2023-06-01" \
  -H "content-type: application/json" \
  -d '{"model": "claude-ultimo-haiku", "max_tokens": 64, "messages": [{"role": "user", "content": "Hola"}]}'
```

TypeScript con `@anthropic-ai/sdk`:

```ts
import Anthropic from "@anthropic-ai/sdk";

const gestor = new Anthropic({
  baseURL: "https://ia.example.com/anthropic",
  apiKey: process.env.PASARELA_IA_LLAVE,
  maxRetries: 0,
});
const directo = new Anthropic({ apiKey: process.env.ANTHROPIC_API_KEY });
```

Uso y saldo del mes:

```sh
curl -H "x-api-key: $PASARELA_IA_LLAVE" https://ia.example.com/v1/uso
curl -H "x-api-key: $PASARELA_IA_LLAVE" https://ia.example.com/v1/saldo
```

## El caché del prompt

El caché de prompts de Anthropic vive en cada organización. Cuando el gestor cambia de organización (porque se acabó un crédito o porque entró otro que vence antes), la primera petición en la organización nueva no encuentra el caché y lo vuelve a escribir. Pasa una vez por cambio. Lo mismo al pasar a directo y al regresar.
