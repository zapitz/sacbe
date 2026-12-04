# Cambios

Todos los cambios importantes de este proyecto se anotan aquí.

El formato sigue [Keep a Changelog](https://keepachangelog.com/es-ES/1.1.0/) y el proyecto usa [versionado semántico](https://semver.org/lang/es/).

## [Sin publicar]

## [0.4.0] - por publicar

### Agregado

- `GET /v1/saldo`: el crédito gratis de cada organización (libre, vencimiento, días), lo que se perdería al ritmo de gasto de los últimos 7 días y el mes del programa que pregunta (gasto, tope, lo que queda, si está cortado y si es una bolsa para aprovechar crédito). Cualquier llave `pia_`, por las dos puertas; sale de la foto en memoria, sin leer la base. Abierto en `pasarela/puerta.py` y en los ejemplos de Traefik y Caddy. Ver [docs/conectar-programas.md](docs/conectar-programas.md).
- Cuando Anthropic rechaza por saldo, el log del gestor deja la forma de la petición (modelo, `max_tokens`, claves, tipos de herramienta y betas), nunca su contenido.
- Librería `sacbe` 0.4.0: `sacbe.estado()` agrega `llave_rechazada`, `ultimo_motivo` y `ultimo_estado`; `sacbe.decidir()` expone la decisión sobre una respuesta de error.

### Cambiado

- Regla de respaldo directo, igual en la librería `sacbe`, en `ops/cliente-python/sitecustomize.py`, en el ejemplo y en la documentación:
  - `ReadError` y `RemoteProtocolError` ya no pasan a directo: la petición ya había salido y el gestor pudo reenviarla y cobrarse. Siguen el camino del timeout de lectura (el error sube y tres seguidos abren el enfriamiento). Solo pasan a directo `ConnectError`, `ConnectTimeout`, `WriteError` y `WriteTimeout`.
  - Un error se juzga por su cuerpo y no por su código. Los de Anthropic (su JSON de error, sin prefijo) salen tal cual con cualquier código, también 502, 503 y 504: antes un `504 timeout_error` de Anthropic mandaba al programa 60 s a directo y podía pagarse dos veces. Los del gestor (prefijo `pasarela-ia:`) y los de algo en medio (vacío, HTML, texto o JSON sin esa forma, con cualquier código, como un 500 del gestor roto o un 521, 522 o 523 de Cloudflare) pasan a directo. El 524 de Cloudflare (llegó al gestor y no hubo respuesta) se trata como un timeout de lectura.
  - Si el gestor rechaza la llave `pia_` (401 con prefijo), el programa sigue en directo pero 600 s en lugar de 60, con una línea `ALERTA` en stderr y la cuenta en `estado()`. Así una llave rotada no queda escondida ni junta llaves inválidas que castiguen la IP en la puerta pública.
  - Si el gestor no pudo cobrar, el programa pasa solo a su llave directa, con el enfriamiento normal: un 401 de Anthropic sin prefijo (rechazó la llave de una organización del gestor, por ejemplo revocada) o la falta de saldo (todas las organizaciones la rechazaron por saldo y el gestor reenvió el error de la última; la misma prueba que `es_falta_de_saldo`). En el aviso salen como `motivo=cuenta_rechazada` y `motivo=sin_saldo`. Un error cuyo mensaje empieza con `Sacbé (pasarela-ia):` es del gestor, no se repite y sale tal cual con cualquier código.
- El 402 de un lote o archivo fijado en una organización con tarjeta (programa `extra`) empieza con `Sacbé (pasarela-ia):` y lleva `x-should-retry: false`: el cliente lo deja tal cual y el SDK no lo reintenta.
- `es_falta_de_saldo` reconoce los mensajes de saldo de Anthropic solo al inicio del mensaje. Antes una palabra suelta como «billing» dejaba que cualquier llave marcara organizaciones como agotadas con un campo de más («billing: Extra inputs are not permitted»).
- Solo los `POST` que gastan marcan organizaciones como agotadas. Si todas rechazan la misma petición por saldo, no se marca una sin tarjeta que según la foto tiene saldo; si otra la acepta, las anteriores sí se marcan.

### Arreglado

- La proyección de crédito por perderse cuenta la concesión el día en que vence; ese día decía US$0.00.
- El ejemplo `docs/ejemplos/cliente_con_respaldo.py` aplica la regla también a `messages.stream()`, que hace la petición al entrar al `with`, fuera de `llamar()`.
- `tests/test_costo.py` ya no caduca: la ruta del panel se prueba con 90 días.

### Seguridad

- Los ids de lotes, archivos y modelos en la ruta solo aceptan `[A-Za-z0-9_-]` (hasta 120). Un `%3F` o `%23` decodificado saltaba la revisión de dueño y httpx lo tomaba como inicio de la consulta, así que un programa podía ver o borrar archivos de otro.

## [0.3.0] - 2026-11-26

### Agregado

- Avisos firmados (webhooks) con el formato de Standard Webhooks: `uso.diario`, `saldo.bajo`, `cuenta.cambio` y `llave.rotada`, más `prueba`. Reintentos a 1 min, 5 min, 30 min, 2 h y 6 h; doble firma 24 h al rotar el secreto. Órdenes `ops/pia webhook alta|rotar|cambiar|lista|prueba|generar|entregar`; el vigía genera y entrega en cada vuelta. Ver [docs/avisos-firmados.md](docs/avisos-firmados.md).

## [0.2.0] - 2026-11-25

### Agregado

- Librería de Python `sacbe` en `cliente/`: `from sacbe import Anthropic` (y `AsyncAnthropic`) es el SDK oficial con la regla de respaldo directo por debajo, sin tocar el resto del código. Lee `SACBE_URL`, `SACBE_LLAVE` y `ANTHROPIC_API_KEY`. Probada con el SDK 0.42 a 2.14 y Python 3.9 a 3.14.

### Cambiado

- El paquete del servidor se llama ahora `sacbe-servidor` en `pyproject.toml`, para dejarle el nombre `sacbe` a la librería. No cambia nada al instalar con Docker.

## [0.1.0] - 2026-11-25

Primera versión pública. Copyright 2026 Ariel Urtaza, bajo Apache-2.0.

### Agregado

- Proxy hacia la API de Anthropic bajo `/anthropic/v1/*`: mensajes (con stream), conteo de tokens, modelos, lotes y archivos.
- Varias organizaciones de la consola de Anthropic en `PIA_FUENTES`, con una llave por organización.
- Orden de gasto: primero la concesión de crédito que vence antes, luego organizaciones sin tarjeta, al final las de tarjeta y solo para programas de clase `produccion`.
- Una llave interna `pia_` por programa, guardada solo como hash, con alta, rotación y baja.
- Topes mensuales por programa en modo aviso o corte, y presupuesto mensual de lo pagado con tarjeta.
- Registro de uso por petición (modelo, tokens, costo estimado y organización, nunca el contenido), `GET /v1/uso` y `GET /v1/catalogo`.
- Alias `claude-ultimo-opus`, `claude-ultimo-sonnet` y `claude-ultimo-haiku`.
- Lotes y archivos fijados a la organización donde nacieron, con listas que juntan las de todas.
- Concesiones de crédito dadas de alta a mano y conciliación diaria con el reporte de costos de Anthropic desde tu máquina.
- Página de costos en el panel (`/panel/costo`): barras por día apiladas por modelo, programa u organización, totales y tabla, sin JavaScript.
- Vigía de programas callados: avisa si un programa con tráfico real lleva 48 h sin pasar por el gestor (`ops/pia silencios`).
- Panel interno de solo lectura y panel con login detrás de Cloudflare Access, con papeles dueño, finanzas, responsable y lector.
- `ops/pia` para administrar por ssh, con bitácora de cambios (`--por` y `--cita`).
- `ops/vigia.sh`: salud, base y avisos por webhook (`PIA_AVISOS_URL`).
- `ops/cliente-python/sitecustomize.py`: regreso automático a directo para programas en Python con httpx o httpx2 (SDK de Anthropic 0.x a 2.x).
- Zona horaria del panel configurable con `PIA_ZONA_HORARIA`.
- Ejemplos de Traefik, Caddy, cron de conciliación y cliente de Python con respaldo en `docs/ejemplos/`.

[Sin publicar]: https://github.com/zapitz/sacbe/compare/v0.4.0...HEAD
[0.4.0]: https://github.com/zapitz/sacbe/compare/v0.3.0...v0.4.0
[0.3.0]: https://github.com/zapitz/sacbe/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/zapitz/sacbe/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/zapitz/sacbe/releases/tag/v0.1.0
