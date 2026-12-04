# sacbe (cliente de Python)

Cliente de Anthropic que pasa por el gestor [Sacbé](https://github.com/zapitz/sacbe) y regresa solo a la conexión directa si el gestor falla. Es el SDK oficial `anthropic` con una regla de respaldo por debajo: tu código no cambia.

## Instalar

Desde GitHub:

```bash
pip install "sacbe @ git+https://github.com/zapitz/sacbe@v0.4.0#subdirectory=cliente"
```

Necesita Python 3.9 o más nuevo y el SDK `anthropic` 0.40 o más nuevo (probado con 0.42, 0.109, 0.125, 1.11, 2.12 y 2.14). GitHub ya no ofrece Python 3.9 para sus pruebas automáticas, así que 3.9 se probó a mano.

## Usar

Cambia una línea:

```python
# antes
from anthropic import Anthropic
# después
from sacbe import Anthropic

cliente = Anthropic()
respuesta = cliente.messages.create(
    model="claude-opus-5-5",
    max_tokens=512,
    messages=[{"role": "user", "content": "Hola"}],
)
```

Y define tres variables de entorno:

| Variable | Qué es |
|---|---|
| `SACBE_URL` | La dirección del gestor con `/anthropic` al final, por ejemplo `https://ia.example.com/anthropic`. |
| `SACBE_LLAVE` | La llave `pia_` del programa, la que da `ops/pia alta`. |
| `ANTHROPIC_API_KEY` | La llave de Anthropic del programa. Solo se usa si el gestor falla. |

También puedes pasarlas al crear el cliente: `Anthropic(sacbe_url=..., sacbe_llave=..., api_key=...)`. Se aceptan los nombres viejos `PASARELA_IA_URL` y `PASARELA_IA_LLAVE`.

Para código asíncrono, `from sacbe import AsyncAnthropic`.

Todo lo demás es el SDK de siempre: streaming (`create(stream=True)` y `messages.stream()`), herramientas, `count_tokens`, lotes, archivos, `with_options()`.

## Qué hace por debajo

Solo `POST /v1/messages` y `POST /v1/messages/count_tokens` van al gestor, con la llave `pia_`. Lo demás (lotes, archivos, modelos) sale directo a Anthropic. La regla es la de [docs/conectar-programas.md](../docs/conectar-programas.md) y vive en el transporte HTTP, así que aplica igual a `create`, `create(stream=True)` y `messages.stream()`:

1. **Pasa a directo** con tu llave de Anthropic cuando la petición no llegó al gestor (no conectó o no se pudo mandar) o cuando el gestor responde un error que no viene de Anthropic: uno propio, cuyo mensaje empieza con `pasarela-ia:` (por ejemplo, el programa llegó a su tope), o uno de algo en medio, como el `502 Bad Gateway` de tu proxy con el gestor caído (cuerpo vacío, HTML, texto o JSON sin la forma de error de Anthropic). También pasa a directo cuando el gestor no pudo cobrar y reenvía el error de Anthropic sin prefijo: un `401` (Anthropic rechazó la llave de una organización del gestor, por ejemplo revocada) o la falta de saldo (todas sus organizaciones la rechazaron por saldo: `402`, o `400`, `403` o `429` con `billing_error` o un mensaje como `Your credit balance is too low`). Ahí Anthropic no cobró nada.
2. **Se queda 60 s en directo** y después vuelve a probar el gestor. Si el gestor rechazó tu llave `pia_` (401 con prefijo), se queda **600 s** y escribe una `ALERTA`: revisa `SACBE_LLAVE`.
3. **Si la petición ya salió y la respuesta no llega, no se manda a directo.** Es un timeout de lectura, una conexión cortada mientras espera (`ReadTimeout`, `ReadError`, `RemoteProtocolError`) o el `524` de Cloudflare (llegó al gestor y no hubo respuesta en 100 s): el gestor pudo reenviarla a Anthropic y cobrarse. Tres seguidos abren los 60 s de directo.
4. **Los demás errores de Anthropic llegan tal cual, con cualquier código** (400, 429, 500, 502, 503, 504, 529 y demás). El gestor los reenvía con su código y su JSON de error, sin prefijo: así se distinguen de los del gestor. Un `504 timeout_error` de Anthropic no es una caída del gestor. Un error cuyo mensaje empieza con `Sacbé (pasarela-ia):` también llega tal cual, con cualquier código, aunque sea 401 o 402: es del gestor y no se debe repetir.
5. **Para conectar con el gestor espera 3 s** como máximo.

| El gestor contesta | Qué hace |
|---|---|
| Nada: no conecta | directo 60 s |
| `402 pasarela-ia: todas las fuentes están agotadas` | directo 60 s |
| `401 pasarela-ia: llave interna inválida` | directo 600 s y `ALERTA` |
| `502 Bad Gateway` (texto del proxy) | directo 60 s |
| `401 authentication_error` o `400 Your credit balance is too low` (de Anthropic, sin prefijo) | directo 60 s |
| `504 {"error": {"type": "timeout_error", ...}}` (de Anthropic) | tal cual |
| `402 Sacbé (pasarela-ia): ...` (del gestor, no se repite) | tal cual |
| Se corta mientras espera la respuesta | sube el error |

Cada cambio a directo se anota en stderr: `sacbe: regreso a conexion directa (motivo=... estado=...)`. Para ver cómo va dentro del programa: `sacbe.estado()`, con `enrutadas`, `regresos`, `en_directo`, `timeouts_seguidos`, `llave_rechazada` (más de 0 es un error de configuración) y el `ultimo_motivo` y `ultimo_estado` del último cambio.

Los reintentos propios del SDK (`max_retries`, 2 por defecto) siguen funcionando igual que sin Sacbé: un timeout o una conexión cortada se repiten por el gestor, nunca directo. Eso también cubre el caso común de una conexión inactiva que el gestor ya había cerrado. Si no quieres que el SDK repita nada que pudo cobrarse, crea el cliente con `max_retries=0`.

Hay casos que no se pueden separar desde el programa: si el gestor se reinicia a mitad de una petición detrás de un proxy, el proxy contesta 502 en texto (o 504 si se cansó de esperar); y el gestor contesta `502 pasarela-ia: no pude leer la respuesta de Anthropic` cuando Anthropic ya la recibió. En esos casos el programa pasa a directo y esa petición se puede pagar dos veces.

## Casos especiales

- **Sin `SACBE_URL` o `SACBE_LLAVE`:** es el cliente normal de Anthropic. Sirve para desarrollo local.
- **Sin `ANTHROPIC_API_KEY`:** todo va al gestor y no hay a dónde regresar; los errores del gestor suben al programa.
- **Con `base_url` o `ANTHROPIC_BASE_URL` apuntando a otro lado:** no se toca. Si antes conectabas el programa poniendo `ANTHROPIC_BASE_URL` al gestor, quítala al pasarte a esta librería.
- **Con tu propio `http_client`:** da error. Si necesitas otro transporte (un proxy de salida, pruebas), pásalo con `transporte=`.

## Pruebas

```bash
cd cliente
pip install anthropic pytest
python -m pytest
```

Las pruebas no usan red: arman un gestor falso y revisan cada caso de la regla con el SDK real.

## Licencia

Apache-2.0. Copyright 2026 Ariel Urtaza.
