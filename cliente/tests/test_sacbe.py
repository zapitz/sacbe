"""Pruebas del cliente `sacbe` con el SDK oficial de anthropic y una red falsa (sin internet)."""

import ast
import asyncio
import json
import pathlib
import re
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


def deliberado(tipo, mensaje):
    """Un error del gestor que no se repite: sin el prefijo «pasarela-ia:» y con «Sacbé (pasarela-ia):» al inicio."""
    return {"type": "error", "error": {"type": tipo, "message": "Sacbé (pasarela-ia): " + mensaje}}


SALDO = ("Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or "
         "purchase credits.")
NO_REPETIR = {"x-should-retry": "false"}


class Red:
    """Decide qué contesta el gestor y anota cada petición: (host, ruta, llave)."""

    def __init__(self, gestor):
        # (estado, cuerpo) o (estado, cuerpo, cabeceras): un dict sale como JSON y bytes tal cual; o el nombre de una
        # excepción de la librería; o una lista de esas cosas, una por petición al gestor.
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
        estado, cuerpo, *resto = gestor
        cabeceras = resto[0] if resto else None
        if isinstance(cuerpo, bytes):
            return LIB.Response(estado, content=cuerpo, headers=cabeceras)
        return LIB.Response(estado, json=cuerpo, headers=cabeceras)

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


@pytest.mark.parametrize("estado_http,tipo,mensaje,clase", [
    (400, "invalid_request_error", "prompt is too long: 250000 tokens > 200000 maximum", anthropic.BadRequestError),
    (429, "rate_limit_error", "Number of request tokens has exceeded your per-minute rate limit",
     anthropic.RateLimitError),
    (400, "invalid_request_error", "billing: Extra inputs are not permitted", anthropic.BadRequestError),
])
def test_un_error_de_anthropic_que_no_es_de_saldo_sale_tal_cual(estado_http, tipo, mensaje, clase):
    red = Red((estado_http, de_anthropic(tipo, mensaje)))
    with pytest.raises(clase) as e:
        crear(cliente(red))
    assert e.value.status_code == estado_http and red.hosts() == ["gestor.prueba"]
    assert sacbe.estado(GESTOR)["regresos"] == 0 and not sacbe.estado(GESTOR)["en_directo"]


@pytest.mark.parametrize("estado_http,cuerpo,motivo", [
    # Anthropic rechazó la llave de la organización del gestor (revocada): no se cobró nada
    (401, de_anthropic("authentication_error", "invalid x-api-key"), "cuenta_rechazada"),
    # todas las organizaciones del gestor rechazaron por saldo y el gestor reenvió el error de la última
    (400, de_anthropic("invalid_request_error", SALDO), "sin_saldo"),
    (402, de_anthropic("billing_error", "This organization has no credit."), "sin_saldo"),
    (429, de_anthropic("billing_error", "billing problem"), "sin_saldo"),
    (403, de_anthropic("permission_error", "Your organization has reached its spend limit."), "sin_saldo"),
    (400, de_anthropic("invalid_request_error", "  you have reached your specified workspace API usage limits"),
     "sin_saldo"),
])
def test_sin_saldo_o_cuenta_rechazada_en_el_gestor_va_directo(monkeypatch, estado_http, cuerpo, motivo, capsys):
    """Si el gestor no puede cobrar (todas sus cuentas sin saldo, o Anthropic le revocó una llave), el programa pasa
    solo a su llave directa, con el enfriamiento normal."""
    ahora = [1000.0]
    monkeypatch.setattr(_transporte.time, "monotonic", lambda: ahora[0])
    red = Red((estado_http, cuerpo))
    c = cliente(red)
    assert crear(c).id == "msg_directo"
    assert red.pedidas[-1][:2] == ("api.anthropic.com", "/v1/messages") and "sk-directa" in red.pedidas[-1][2]
    e = sacbe.estado(GESTOR)
    assert e["regresos"] == 1 and e["llave_rechazada"] == 0 and e["en_directo"]
    assert e["ultimo_motivo"] == motivo and e["ultimo_estado"] == estado_http
    err = capsys.readouterr().err
    assert f"motivo={motivo}" in err and "ALERTA" not in err
    crear(c)
    assert red.hosts().count("gestor.prueba") == 1          # enfriamiento: ya no prueba el gestor
    ahora[0] += sacbe.ENFRIAMIENTO_S + 1
    crear(c)
    assert red.hosts().count("gestor.prueba") == 2          # a los 60 s vuelve a probar


@pytest.mark.parametrize("estado_http,tipo,clase", [
    (402, "billing_error", anthropic.APIStatusError),
    (500, "api_error", anthropic.InternalServerError),
    (401, "authentication_error", anthropic.AuthenticationError),
])
def test_un_error_deliberado_del_gestor_sale_tal_cual_y_no_se_repite(estado_http, tipo, clase):
    """«Sacbé (pasarela-ia):» marca los errores que el gestor no quiere que se repitan (Anthropic pudo cobrar, o un
    objeto fijado vive en una organización donde el programa no gasta): le ganan a la regla del 401 y la de saldo."""
    red = Red((estado_http, deliberado(tipo, "esto no se repite solo"), NO_REPETIR))
    c = sacbe.Anthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", transporte=LIB.MockTransport(red))
    with pytest.raises(clase) as e:
        crear(c)                                            # con los reintentos del SDK (2 por defecto)
    assert e.value.status_code == estado_http and "Sacbé (pasarela-ia): esto no se repite solo" in str(e.value)
    assert red.hosts() == ["gestor.prueba"]                 # ni directo ni reintento del SDK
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


@pytest.mark.parametrize("gestor", ["ConnectError", (502, b"Bad Gateway"), (503, del_gestor("api_error", "x")),
                                    (400, de_anthropic("invalid_request_error", SALDO))])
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


@pytest.mark.parametrize("gestor,motivo", [
    ((401, de_anthropic("authentication_error", "invalid x-api-key")), "cuenta_rechazada"),
    ((400, de_anthropic("invalid_request_error", SALDO)), "sin_saldo"),
    ((402, de_anthropic("billing_error", "sin saldo")), "sin_saldo"),
])
def test_asincrono_sin_saldo_o_cuenta_rechazada_va_directo(gestor, motivo):
    red = Red(gestor)

    async def go():
        c = sacbe.AsyncAnthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", transporte=LIB.MockTransport(red),
                                 max_retries=0)
        return await c.messages.create(model="claude-haiku-4-5", max_tokens=5,
                                       messages=[{"role": "user", "content": "hola"}])

    assert asyncio.run(go()).id == "msg_directo"
    assert red.hosts() == ["gestor.prueba", "api.anthropic.com"] and "sk-directa" in red.pedidas[-1][2]
    assert sacbe.estado(GESTOR)["ultimo_motivo"] == motivo and sacbe.estado(GESTOR)["regresos"] == 1


def test_asincrono_un_error_deliberado_sale_tal_cual():
    red = Red([(402, deliberado("billing_error", "objeto fijado"), NO_REPETIR),
               (500, deliberado("api_error", "Anthropic pudo cobrar"), NO_REPETIR)])

    async def go():
        c = sacbe.AsyncAnthropic(sacbe_url=GESTOR, sacbe_llave="pia_prueba", transporte=LIB.MockTransport(red))
        for estado_http in (402, 500):
            with pytest.raises(anthropic.APIStatusError) as e:
                await c.messages.create(model="claude-haiku-4-5", max_tokens=5,
                                        messages=[{"role": "user", "content": "hola"}])
            assert e.value.status_code == estado_http

    asyncio.run(go())
    assert red.hosts() == ["gestor.prueba", "gestor.prueba"] and sacbe.estado(GESTOR)["regresos"] == 0


@pytest.mark.parametrize("estado_http,cuerpo,que", [
    (504, b'{"type":"error","error":{"type":"timeout_error","message":"Request timed out"}}', "tal_cual"),
    (402, b'{"type":"error","error":{"type":"billing_error","message":"Sacb\xc3\xa9 (pasarela-ia): el archivo vive en una organizaci\xc3\xb3n con tarjeta."}}', "tal_cual"),
    (500, b'{"type":"error","error":{"type":"api_error","message":"Sacb\\u00e9 (pasarela-ia): Anthropic pudo cobrarla."}}', "tal_cual"),
    (401, b'{"type":"error","error":{"type":"authentication_error","message":"Sacb\xc3\xa9 (pasarela-ia): x"}}', "tal_cual"),
    (429, b'{"type":"error","error":{"type":"rate_limit_error","message":"pasarela-ia: tope"}}', "directo"),
    (401, b'{"type":"error","error":{"type":"authentication_error","message":"pasarela-ia: llave interna inv\xc3\xa1lida"}}', "llave"),
    (401, b'{"type":"error","error":{"type":"authentication_error","message":"invalid x-api-key"}}', "directo"),
    (400, b'{"type":"error","error":{"type":"invalid_request_error","message":"Your credit balance is too low to access the Anthropic API."}}', "directo"),
    (402, b'{"type":"error","error":{"type":"billing_error","message":"This organization has no credit."}}', "directo"),
    (429, b'{"type":"error","error":{"type":"billing_error","message":"x"}}', "directo"),
    (403, b'{"type":"error","error":{"type":"permission_error","message":"Your organization has reached its usage limit"}}', "directo"),
    (500, b'{"type":"error","error":{"type":"api_error","message":"Your credit balance is too low"}}', "tal_cual"),
    (400, b'{"type":"error","error":{"type":"invalid_request_error","message":"prompt is too long: 250000 tokens > 200000 maximum"}}', "tal_cual"),
    (400, b'{"type":"error","error":{"type":"invalid_request_error","message":"billing: Extra inputs are not permitted"}}', "tal_cual"),
    (429, b'{"type":"error","error":{"type":"rate_limit_error","message":"rate limited"}}', "tal_cual"),
    (529, b'{"type":"error","error":{"type":"overloaded_error","message":"Overloaded"}}', "tal_cual"),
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


def test_el_patron_de_saldo_es_el_del_gestor():
    """El cliente no puede importar el servidor: copia PATRON_SALDO de pasarela/orden.py y debe ir igual."""
    orden = pathlib.Path(__file__).resolve().parents[2] / "pasarela" / "orden.py"
    if not orden.exists():
        pytest.skip("sin el código del gestor junto al cliente")
    m = re.search(r"^PATRON_SALDO = re\.compile\((.*?), re\.I\)$", orden.read_text(encoding="utf-8"), re.S | re.M)
    assert m is not None
    assert _transporte.PATRON_SALDO.pattern == ast.literal_eval("(" + m.group(1) + ")")
    assert _transporte.PATRON_SALDO.flags & re.I
