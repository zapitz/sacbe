"""Pruebas del cliente `sacbe` con el SDK oficial de anthropic y una red falsa (sin internet)."""

import asyncio
import json
import sys

import anthropic
import pytest

import sacbe
from sacbe import _transporte

GESTOR = "http://gestor.prueba/anthropic"
LIB = sacbe._libreria(anthropic.DefaultHttpxClient)   # httpx2 con el SDK 1.x y 2.x, httpx con el 0.x

MENSAJE = {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-haiku-4-5",
           "content": [{"type": "text", "text": "hola"}], "stop_reason": "end_turn", "stop_sequence": None,
           "usage": {"input_tokens": 3, "output_tokens": 1}}


def sse(texto, id_="msg_1"):
    """Un stream de mensaje con un solo bloque de texto, como lo manda Anthropic."""
    eventos = [
        ("message_start", {"type": "message_start", "message": dict(MENSAJE, id=id_, content=[])}),
        ("content_block_start", {"type": "content_block_start", "index": 0,
                                 "content_block": {"type": "text", "text": ""}}),
        ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                 "delta": {"type": "text_delta", "text": texto}}),
        ("content_block_stop", {"type": "content_block_stop", "index": 0}),
        ("message_delta", {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None},
                           "usage": {"output_tokens": 2}}),
        ("message_stop", {"type": "message_stop"}),
    ]
    return "".join(f"event: {n}\ndata: {json.dumps(d)}\n\n" for n, d in eventos).encode()


def de_anthropic(tipo, mensaje):
    return {"type": "error", "error": {"type": tipo, "message": mensaje}, "request_id": "req_1"}


def del_gestor(tipo, mensaje):
    return {"type": "error", "error": {"type": tipo, "message": "pasarela-ia: " + mensaje}}


class Red:
    """Decide qué contesta el gestor y anota cada petición: (host, ruta, llave)."""

    def __init__(self, gestor):
        # (estado, cuerpo): un dict sale como JSON y bytes tal cual; o el nombre de una excepción de la librería;
        # o una lista de esas cosas, una por petición al gestor.
        self.gestor = gestor
        self.pedidas = []

    def __call__(self, request):
        llave = request.headers.get("x-api-key") or request.headers.get("authorization")
        self.pedidas.append((request.url.host, request.url.path, llave))
        if request.url.host == "api.anthropic.com":
            if request.url.path.endswith("count_tokens"):
                return LIB.Response(200, json={"input_tokens": 7})
            if request.content and json.loads(request.content).get("stream"):
                return LIB.Response(200, headers={"content-type": "text/event-stream"},
                                    content=sse("hola directo", "msg_directo"))
            return LIB.Response(200, json=dict(MENSAJE, id="msg_directo"))
        gestor = self.gestor.pop(0) if isinstance(self.gestor, list) else self.gestor
        if isinstance(gestor, str):
            raise getattr(LIB, gestor)("falla de prueba", request=request)
        estado, cuerpo = gestor
        if isinstance(cuerpo, bytes):
            return LIB.Response(estado, content=cuerpo)
        return LIB.Response(estado, json=cuerpo)

    def hosts(self):
        return [p[0] for p in self.pedidas]


@pytest.fixture(autouse=True)
def limpio(monkeypatch):
    for v in ("SACBE_URL", "SACBE_LLAVE", "PASARELA_IA_URL", "PASARELA_IA_LLAVE", "ANTHROPIC_BASE_URL"):
        monkeypatch.delenv(v, raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-directa")
    _transporte._estados.clear()


def cliente(red, **kw):
    return sacbe.Anthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", transporte=LIB.MockTransport(red),
                           max_retries=0, **kw)


def crear(c):
    return c.messages.create(model="claude-haiku-4-5", max_tokens=5, messages=[{"role": "user", "content": "hola"}])


def test_va_por_el_gestor_con_la_llave_pia():
    red = Red((200, MENSAJE))
    r = crear(cliente(red))
    assert r.id == "msg_1"
    host, ruta, llave = red.pedidas[0]
    assert (host, ruta) == ("gestor.prueba", "/anthropic/v1/messages")
    assert "pia_prueba" in llave and "sk-directa" not in llave
    assert sacbe.estado(GESTOR)["enrutadas"] == 1


def test_count_tokens_tambien_va_por_el_gestor():
    red = Red((200, {"input_tokens": 9}))
    assert cliente(red).messages.count_tokens(model="claude-haiku-4-5",
                                              messages=[{"role": "user", "content": "x"}]).input_tokens == 9
    assert red.pedidas[0][1] == "/anthropic/v1/messages/count_tokens"


@pytest.mark.parametrize("gestor", [
    # la petición no llegó entera al gestor
    "ConnectError", "ConnectTimeout", "WriteError", "WriteTimeout",
    # errores propios del gestor
    (429, del_gestor("rate_limit_error", "tope mensual del proyecto alcanzado")),
    (402, del_gestor("billing_error", "todas las fuentes están agotadas")),
    (502, del_gestor("api_error", "no pude hablar con Anthropic (ConnectError)")),
    (503, del_gestor("api_error", "todavía no cargo los proyectos; reintenta")),
    # algo en medio: el proxy con el gestor caído, el gestor roto, un CDN, una ruta que el proxy no abre
    (502, b"Bad Gateway"), (503, b""), (504, b"Gateway Timeout"), (502, {"x": 1}),
    (500, b"Internal Server Error"), (522, b"<html>connection timed out</html>"), (404, b""),
    (503, {"error": "Service Unavailable"}),
])
def test_regresa_directo_con_la_llave_de_anthropic_y_se_queda(gestor):
    red = Red(gestor)
    c = cliente(red)
    assert crear(c).id == "msg_directo"
    assert red.pedidas[-1][:2] == ("api.anthropic.com", "/v1/messages") and "sk-directa" in red.pedidas[-1][2]
    crear(c)   # enfriamiento: ya no prueba el gestor
    assert red.hosts().count("gestor.prueba") == 1
    e = sacbe.estado(GESTOR)
    assert e["regresos"] == 1 and e["en_directo"] and e["llave_rechazada"] == 0


@pytest.mark.parametrize("estado_http,tipo,clase", [
    (504, "timeout_error", anthropic.InternalServerError),
    (503, "api_error", anthropic.InternalServerError),
    (502, "api_error", anthropic.InternalServerError),
    (500, "api_error", anthropic.InternalServerError),
    (529, "overloaded_error", anthropic.APIStatusError),   # la clase exacta del 529 cambia entre versiones del SDK
    (401, "authentication_error", anthropic.AuthenticationError),
    (400, "invalid_request_error", anthropic.BadRequestError),
])
def test_un_error_de_anthropic_con_cualquier_codigo_sale_tal_cual(estado_http, tipo, clase):
    """El gestor reenvía los errores de Anthropic con su código y su JSON: no es una caída del gestor."""
    red = Red((estado_http, de_anthropic(tipo, "Request timed out")))
    with pytest.raises(clase) as e:
        crear(cliente(red))
    assert e.value.status_code == estado_http and "Request timed out" in str(e.value)
    assert red.hosts() == ["gestor.prueba"]
    assert sacbe.estado(GESTOR)["regresos"] == 0 and not sacbe.estado(GESTOR)["en_directo"]


def test_llave_pia_rechazada_sigue_en_directo_con_alerta_y_enfriamiento_largo(monkeypatch, capsys):
    ahora = [1000.0]
    monkeypatch.setattr(_transporte.time, "monotonic", lambda: ahora[0])
    red = Red((401, del_gestor("authentication_error", "llave interna inválida")))
    c = cliente(red)
    assert crear(c).id == "msg_directo"
    assert "ALERTA" in capsys.readouterr().err
    e = sacbe.estado(GESTOR)
    assert e["llave_rechazada"] == 1 and e["ultimo_motivo"] == "llave_rechazada" and e["ultimo_estado"] == 401
    ahora[0] += sacbe.ENFRIAMIENTO_S + 1
    crear(c)
    assert red.hosts().count("gestor.prueba") == 1          # a los 60 s todavía no vuelve a probar
    ahora[0] = 1000.0 + sacbe.ENFRIAMIENTO_LLAVE_S + 1
    crear(c)
    assert red.hosts().count("gestor.prueba") == 2 and sacbe.estado(GESTOR)["llave_rechazada"] == 2


def test_vuelve_a_probar_el_gestor_al_terminar_el_enfriamiento(monkeypatch):
    ahora = [1000.0]
    monkeypatch.setattr(_transporte.time, "monotonic", lambda: ahora[0])
    red = Red((503, {}))
    c = cliente(red)
    crear(c)
    ahora[0] += sacbe.ENFRIAMIENTO_S + 1
    red.gestor = (200, MENSAJE)
    assert crear(c).id == "msg_1"


def test_error_de_anthropic_se_devuelve_tal_cual():
    red = Red((429, de_anthropic("rate_limit_error", "rate limited")))
    with pytest.raises(anthropic.RateLimitError):
        crear(cliente(red))
    assert red.hosts() == ["gestor.prueba"] and sacbe.estado(GESTOR)["regresos"] == 0


@pytest.mark.parametrize("falla,error", [
    ("ReadTimeout", anthropic.APITimeoutError),
    ("ReadError", anthropic.APIConnectionError),
    ("RemoteProtocolError", anthropic.APIConnectionError),
])
def test_sin_respuesta_no_se_repite_y_tres_abren_el_enfriamiento(falla, error):
    """La petición ya salió hacia el gestor: pudo reenviarse a Anthropic y cobrarse. Repetirla pagaría dos veces."""
    red = Red(falla)
    c = cliente(red)
    for _ in range(3):
        with pytest.raises(error):
            crear(c)
    assert red.hosts() == ["gestor.prueba"] * 3
    assert sacbe.estado(GESTOR)["regresos"] == 1
    assert crear(c).id == "msg_directo"


def test_el_524_de_cloudflare_es_un_timeout_y_no_se_repite():
    """Cloudflare llegó al gestor y el gestor no contestó en 100 s: la petición pudo cobrarse."""
    red = Red((524, b"<html>A timeout occurred</html>"))
    c = cliente(red)
    for _ in range(3):
        with pytest.raises(anthropic.APIStatusError) as e:
            crear(c)
        assert e.value.status_code == 524
    assert red.hosts() == ["gestor.prueba"] * 3
    assert sacbe.estado(GESTOR)["regresos"] == 1 and crear(c).id == "msg_directo"


def test_un_exito_reinicia_la_cuenta_de_cortes():
    red = Red(["ReadError", "ReadError", (200, MENSAJE), "RemoteProtocolError", "ReadTimeout"])
    c = cliente(red)
    for _ in range(2):
        with pytest.raises(anthropic.APIConnectionError):
            crear(c)
    assert crear(c).id == "msg_1"
    for _ in range(2):
        with pytest.raises(anthropic.APIConnectionError):
            crear(c)
    assert not sacbe.estado(GESTOR)["en_directo"] and sacbe.estado(GESTOR)["timeouts_seguidos"] == 2


def test_con_los_reintentos_del_sdk_una_conexion_vieja_se_repite_por_el_gestor():
    """Con max_retries (2 por defecto), el SDK repite un corte como lo haría sin Sacbé: por el gestor, nunca directo."""
    red = Red(["RemoteProtocolError", (200, MENSAJE)])
    c = sacbe.Anthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", transporte=LIB.MockTransport(red),
                        max_retries=1)
    assert crear(c).id == "msg_1" and red.hosts() == ["gestor.prueba", "gestor.prueba"]


def test_otras_rutas_salen_directo():
    red = Red((200, {}))
    c = cliente(red)
    c._client.post("https://api.anthropic.com/v1/messages/batches", content=b"{}")
    c._client.get("https://api.anthropic.com/v1/messages")
    assert "gestor.prueba" not in red.hosts()


def test_streaming_pasa_por_el_gestor():
    def red(request):
        assert request.url.host == "gestor.prueba"
        return LIB.Response(200, headers={"content-type": "text/event-stream"}, content=sse("hola gestor"))

    c = sacbe.Anthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", transporte=LIB.MockTransport(red))
    with c.messages.stream(model="claude-haiku-4-5", max_tokens=5,
                           messages=[{"role": "user", "content": "hola"}]) as s:
        assert "".join(s.text_stream) == "hola gestor"


@pytest.mark.parametrize("gestor", ["ConnectError", (502, b"Bad Gateway"), (503, del_gestor("api_error", "x"))])
def test_messages_stream_tambien_regresa_a_directo(gestor):
    """messages.stream() hace la petición al entrar al with; la regla vive en el transporte, así que también aplica."""
    red = Red(gestor)
    c = cliente(red)
    with c.messages.stream(model="claude-haiku-4-5", max_tokens=5,
                           messages=[{"role": "user", "content": "hola"}]) as s:
        assert "".join(s.text_stream) == "hola directo"
    assert red.hosts() == ["gestor.prueba", "api.anthropic.com"]


def test_with_options_conserva_la_regla():
    red = Red((503, {}))
    c = cliente(red).with_options(timeout=30)
    assert crear(c).id == "msg_directo" and red.hosts() == ["gestor.prueba", "api.anthropic.com"]


def test_asincrono():
    red = Red((502, b"Bad Gateway"))

    async def go():
        c = sacbe.AsyncAnthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", transporte=LIB.MockTransport(red),
                                 max_retries=0)
        return await c.messages.create(model="claude-haiku-4-5", max_tokens=5,
                                       messages=[{"role": "user", "content": "hola"}])

    assert asyncio.run(go()).id == "msg_directo"
    assert red.hosts() == ["gestor.prueba", "api.anthropic.com"]


def test_lee_el_entorno_y_los_nombres_viejos(monkeypatch):
    monkeypatch.setenv("PASARELA_IA_URL", GESTOR + "/")
    monkeypatch.setenv("PASARELA_IA_LLAVE", "pia_vieja")
    assert sacbe.configuracion() == (GESTOR, "pia_vieja")
    monkeypatch.setenv("SACBE_URL", "http://otro/anthropic")
    monkeypatch.setenv("SACBE_LLAVE", "pia_nueva")
    assert sacbe.configuracion() == ("http://otro/anthropic", "pia_nueva")


def test_sin_configuracion_es_el_cliente_normal():
    c = sacbe.Anthropic()
    assert not sacbe._es_envoltura(getattr(c._client, "_transport", None))
    assert str(c.base_url).startswith("https://api.anthropic.com")


def test_sin_llave_directa_todo_va_al_gestor(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    c = sacbe.Anthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba")
    assert str(c.base_url).rstrip("/") == GESTOR and c.api_key == "pia_prueba"


def test_otra_base_url_no_se_toca():
    c = sacbe.Anthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", base_url="http://mi-proxy:9000")
    assert not sacbe._es_envoltura(getattr(c._client, "_transport", None))


def test_http_client_propio_se_rechaza():
    with pytest.raises(TypeError, match="http_client"):
        sacbe.Anthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", http_client=anthropic.DefaultHttpxClient())


def test_la_libreria_es_la_del_sdk():
    assert LIB.__name__ in ("httpx", "httpx2") and LIB is sys.modules[LIB.__name__]


def test_asincrono_respeta_los_errores_de_anthropic_y_los_cortes():
    red = Red([(504, de_anthropic("timeout_error", "Request timed out")), "RemoteProtocolError"])

    async def go():
        c = sacbe.AsyncAnthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", transporte=LIB.MockTransport(red),
                                 max_retries=0)
        for error in (anthropic.InternalServerError, anthropic.APIConnectionError):
            with pytest.raises(error):
                await c.messages.create(model="claude-haiku-4-5", max_tokens=5,
                                        messages=[{"role": "user", "content": "hola"}])

    asyncio.run(go())
    assert red.hosts() == ["gestor.prueba", "gestor.prueba"] and sacbe.estado(GESTOR)["regresos"] == 0


@pytest.mark.parametrize("estado_http,cuerpo,que", [
    (504, b'{"type":"error","error":{"type":"timeout_error","message":"Request timed out"}}', "tal_cual"),
    (402, b'{"type":"error","error":{"type":"billing_error","message":"Este proyecto no puede gastar en la cuenta pagada."}}', "tal_cual"),
    (429, b'{"type":"error","error":{"type":"rate_limit_error","message":"pasarela-ia: tope"}}', "directo"),
    (401, b'{"type":"error","error":{"type":"authentication_error","message":"pasarela-ia: llave interna inv\xc3\xa1lida"}}', "llave"),
    (401, b'{"type":"error","error":{"type":"authentication_error","message":"invalid x-api-key"}}', "tal_cual"),
    (502, b"Bad Gateway", "directo"),
    (503, b"", "directo"),
    (502, None, "directo"),
    (500, b'{"detail":"x"}', "directo"),
    (503, b'{"error":{"message":"sin tipo"}}', "directo"),
    (400, b'[]', "directo"),
    (524, b"<html>A timeout occurred</html>", "sin_respuesta"),
    (524, b'{"type":"error","error":{"type":"api_error","message":"pasarela-ia: x"}}', "directo"),
])
def test_decidir(estado_http, cuerpo, que):
    assert sacbe.decidir(estado_http, cuerpo) == que
