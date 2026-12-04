"""Pruebas de ops/cliente-python/sitecustomize.py (la pasarela automática para programas en Python)."""

import asyncio
import importlib.util
import json
import pathlib

import httpx
import httpx2
import pytest

RUTA = pathlib.Path(__file__).resolve().parents[1] / "ops" / "cliente-python" / "sitecustomize.py"
GESTOR = "http://pasarela-ia-api:8080/anthropic"


@pytest.fixture(params=["httpx", "httpx2"])
def lib(request):
    return {"httpx": httpx, "httpx2": httpx2}[request.param]


class Falso:
    """Hace de red: decide qué contesta cada host y anota lo que se pidió."""

    def __init__(self, gestor, lib):
        # nombre de una excepción (se crea con la librería del caso), o (estado, cuerpo) o (estado, cuerpo, cabeceras)
        self.gestor = gestor
        self.lib = lib
        self.pedidas = []

    def responder(self, request):
        self.pedidas.append((request.url.host, request.url.path, request.headers.get("x-api-key"), request.content))
        if request.url.host == "api.anthropic.com":
            return self.lib.Response(200, json={"de": "directo"})
        if isinstance(self.gestor, str):
            raise getattr(self.lib, self.gestor)("falla de prueba")
        estado, cuerpo, *resto = self.gestor
        cabeceras = resto[0] if resto else None
        if isinstance(cuerpo, bytes):
            return self.lib.Response(estado, content=cuerpo, headers=cabeceras)
        return self.lib.Response(estado, json=cuerpo, headers=cabeceras)


@pytest.fixture
def cargar(monkeypatch, lib):
    def _cargar(gestor, url=GESTOR):
        falso = Falso(gestor, lib)

        def sync(self, request):
            return falso.responder(request)

        async def asincrono(self, request):
            return falso.responder(request)

        for m in (httpx, httpx2):
            monkeypatch.setattr(m.HTTPTransport, "handle_request", sync)
            monkeypatch.setattr(m.AsyncHTTPTransport, "handle_async_request", asincrono)
            monkeypatch.delattr(m, "_pasarela_ia_instalada", raising=False)
        monkeypatch.setenv("PASARELA_IA_URL", url)
        monkeypatch.setenv("PASARELA_IA_LLAVE", "pia_interna")
        spec = importlib.util.spec_from_file_location("pasarela_cliente_prueba", RUTA)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod, falso

    return _cargar


def _pedir_sync(lib, path="/v1/messages"):
    with lib.Client() as c:
        return c.post("https://api.anthropic.com" + path, headers={"x-api-key": "directa"},
                      content=json.dumps({"m": 1}))


def _pedir_async(lib, path="/v1/messages"):
    async def go():
        async with lib.AsyncClient() as c:
            return await c.post("https://api.anthropic.com" + path, headers={"x-api-key": "directa"},
                                content=json.dumps({"m": 1}))
    return asyncio.run(go())


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
def test_va_por_el_gestor_con_llave_interna(cargar, pedir, lib):
    mod, falso = cargar((200, {"de": "gestor"}))
    r = pedir(lib)
    assert r.json() == {"de": "gestor"}
    assert falso.pedidas == [("pasarela-ia-api", "/anthropic/v1/messages", "pia_interna", b'{"m": 1}')]
    assert mod.estado()["enrutadas"] == 1


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
def test_count_tokens_tambien(cargar, pedir, lib):
    _, falso = cargar((200, {"de": "gestor"}))
    pedir(lib, "/v1/messages/count_tokens")
    assert falso.pedidas[0][1] == "/anthropic/v1/messages/count_tokens"


def de_gestor(tipo, mensaje):
    return {"type": "error", "error": {"type": tipo, "message": "pasarela-ia: " + mensaje}}


def de_anthropic(tipo, mensaje):
    return {"type": "error", "error": {"type": tipo, "message": mensaje}}


def deliberado(tipo, mensaje):
    """Un error del gestor que no se repite: sin el prefijo «pasarela-ia:» y con «Sacbé (pasarela-ia):» al inicio."""
    return {"type": "error", "error": {"type": tipo, "message": "Sacbé (pasarela-ia): " + mensaje}}


SALDO = ("Your credit balance is too low to access the Anthropic API. Please go to Plans & Billing to upgrade or "
         "purchase credits.")


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
@pytest.mark.parametrize("gestor", [
    "ConnectError", "ConnectTimeout", "WriteError", "WriteTimeout",
    (502, b"Bad Gateway"), (503, b""), (504, b"Gateway Timeout"), (502, {"x": 1}), (500, b"Internal Server Error"),
    (402, de_gestor("billing_error", "sin crédito")),
    (503, de_gestor("api_error", "todavía no cargo los proyectos; reintenta")),
])
def test_regresa_directo_con_la_llave_original(cargar, pedir, gestor, lib):
    mod, falso = cargar(gestor)
    r = pedir(lib)
    assert r.json() == {"de": "directo"}
    assert falso.pedidas[-1] == ("api.anthropic.com", "/v1/messages", "directa", b'{"m": 1}')
    assert mod.estado()["regresos"] == 1 and mod.estado()["llave_rechazada"] == 0
    # enfriamiento: la siguiente sale directo sin probar el gestor
    pedir(lib)
    assert [p[0] for p in falso.pedidas].count("pasarela-ia-api") == 1


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
def test_llave_rechazada_regresa_con_alerta_y_enfriamiento_largo(cargar, pedir, lib, capsys):
    mod, falso = cargar((401, de_gestor("authentication_error", "llave interna inválida")))
    assert pedir(lib).json() == {"de": "directo"}
    assert mod.estado()["llave_rechazada"] == 1 and "ALERTA" in capsys.readouterr().err
    assert mod._estado["hasta"] - mod.time.monotonic() > mod.ENFRIAMIENTO_S


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
@pytest.mark.parametrize("estado_http,tipo", [(429, "rate_limit_error"), (504, "timeout_error"), (503, "api_error"),
                                              (502, "api_error"), (529, "overloaded_error"),
                                              (400, "invalid_request_error")])
def test_error_de_anthropic_se_devuelve_tal_cual(cargar, pedir, lib, estado_http, tipo):
    mod, falso = cargar((estado_http, de_anthropic(tipo, "de Anthropic")))
    r = pedir(lib)
    assert r.status_code == estado_http and r.json()["error"]["message"] == "de Anthropic"
    assert len(falso.pedidas) == 1 and mod.estado()["regresos"] == 0


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
@pytest.mark.parametrize("estado_http,tipo,mensaje", [
    (400, "invalid_request_error", "prompt is too long: 250000 tokens > 200000 maximum"),
    (429, "rate_limit_error", "Number of request tokens has exceeded your per-minute rate limit"),
    (400, "invalid_request_error", "billing: Extra inputs are not permitted"),
    (500, "api_error", "Your credit balance is too low"),        # un 500 no es falta de saldo, igual que en el gestor
])
def test_error_de_anthropic_que_no_es_de_saldo_sale_tal_cual(cargar, pedir, lib, estado_http, tipo, mensaje):
    mod, falso = cargar((estado_http, de_anthropic(tipo, mensaje)))
    r = pedir(lib)
    assert r.status_code == estado_http and r.json()["error"]["message"] == mensaje
    assert len(falso.pedidas) == 1 and mod.estado()["regresos"] == 0


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
@pytest.mark.parametrize("estado_http,cuerpo,motivo", [
    # Anthropic rechazó la llave de la organización del gestor (revocada): no se cobró nada
    (401, de_anthropic("authentication_error", "invalid x-api-key"), "cuenta_rechazada"),
    # todas las organizaciones del gestor rechazaron por saldo y el gestor reenvió el error de la última
    (400, de_anthropic("invalid_request_error", SALDO), "sin_saldo"),
    (402, de_anthropic("billing_error", "This organization has no credit."), "sin_saldo"),
    (429, de_anthropic("billing_error", "billing problem"), "sin_saldo"),
    (403, de_anthropic("permission_error", "Your organization has reached its spend limit."), "sin_saldo"),
])
def test_sin_saldo_o_cuenta_rechazada_en_el_gestor_va_directo(cargar, pedir, lib, capsys, estado_http, cuerpo,
                                                               motivo):
    mod, falso = cargar((estado_http, cuerpo))
    assert pedir(lib).json() == {"de": "directo"}
    assert falso.pedidas[-1] == ("api.anthropic.com", "/v1/messages", "directa", b'{"m": 1}')
    assert mod.estado()["regresos"] == 1 and mod.estado()["llave_rechazada"] == 0
    err = capsys.readouterr().err
    assert f"motivo={motivo} estado={estado_http}" in err and "ALERTA" not in err
    assert 0 < mod._estado["hasta"] - mod.time.monotonic() <= mod.ENFRIAMIENTO_S     # enfriamiento normal
    pedir(lib)
    assert [p[0] for p in falso.pedidas].count("pasarela-ia-api") == 1


def test_el_patron_de_saldo_es_el_del_gestor(cargar):
    """El parche no puede importar el servidor: copia PATRON_SALDO de pasarela/orden.py y debe ir igual."""
    from pasarela.orden import PATRON_SALDO
    mod, _ = cargar((200, {}))
    assert (mod.PATRON_SALDO.pattern, mod.PATRON_SALDO.flags) == (PATRON_SALDO.pattern, PATRON_SALDO.flags)


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
@pytest.mark.parametrize("estado_http,tipo", [(402, "billing_error"), (500, "api_error"),
                                              (401, "authentication_error")])
def test_un_error_deliberado_del_gestor_sale_tal_cual_y_no_se_repite(cargar, pedir, lib, estado_http, tipo):
    """«Sacbé (pasarela-ia):» le gana a la regla del 401 y a la de saldo: el gestor no quiere que se repita."""
    mod, falso = cargar((estado_http, deliberado(tipo, "esto no se repite solo"), {"x-should-retry": "false"}))
    r = pedir(lib)
    assert r.status_code == estado_http and r.headers["x-should-retry"] == "false"
    assert r.json()["error"]["message"] == "Sacbé (pasarela-ia): esto no se repite solo"
    assert len(falso.pedidas) == 1 and mod.estado()["regresos"] == 0


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
def test_el_524_de_cloudflare_sale_tal_cual_y_cuenta_como_timeout(cargar, pedir, lib):
    mod, falso = cargar((524, b"<html>A timeout occurred</html>"))
    for _ in range(3):
        assert pedir(lib).status_code == 524
    assert [p[0] for p in falso.pedidas] == ["pasarela-ia-api"] * 3 and mod.estado()["regresos"] == 1
    assert pedir(lib).json() == {"de": "directo"}


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
@pytest.mark.parametrize("falla", ["ReadTimeout", "ReadError", "RemoteProtocolError"])
def test_sin_respuesta_no_se_repite_y_tres_abren_enfriamiento(cargar, pedir, lib, falla):
    mod, falso = cargar(falla)
    for _ in range(3):
        with pytest.raises(getattr(lib, falla)):
            pedir(lib)
    assert all(p[0] == "pasarela-ia-api" for p in falso.pedidas) and len(falso.pedidas) == 3
    assert mod.estado()["regresos"] == 1
    assert pedir(lib).json() == {"de": "directo"}


@pytest.mark.parametrize("pedir", [_pedir_sync, _pedir_async])
def test_otras_rutas_salen_directo(cargar, pedir, lib):
    _, falso = cargar((200, {"de": "gestor"}))
    pedir(lib, "/v1/messages/batches")
    assert falso.pedidas[0][0] == "api.anthropic.com"


def test_sin_configuracion_no_instala(monkeypatch):
    monkeypatch.delenv("PASARELA_IA_URL", raising=False)
    antes = httpx.HTTPTransport.handle_request, httpx2.HTTPTransport.handle_request
    spec = importlib.util.spec_from_file_location("pasarela_cliente_vacio", RUTA)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert (httpx.HTTPTransport.handle_request, httpx2.HTTPTransport.handle_request) == antes
    assert mod.estado()["activa"] is False


def test_instala_en_las_dos_librerias(cargar):
    mod, _ = cargar((200, {}))
    assert mod.estado()["librerias"] == ["httpx", "httpx2"]


def test_avisa_si_el_sdk_usa_una_libreria_sin_cubrir(cargar, monkeypatch, capsys, tmp_path):
    sdk = tmp_path / "anthropic"
    sdk.mkdir()
    (sdk / "__init__.py").write_text("")
    (sdk / "_base_client.py").write_text("import httpx3\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    import sys
    monkeypatch.delitem(sys.modules, "anthropic", raising=False)
    cargar((200, {}))
    assert "ALERTA el SDK de anthropic usa 'httpx3'" in capsys.readouterr().err


def test_no_avisa_si_el_sdk_esta_cubierto(cargar, monkeypatch, capsys, tmp_path):
    sdk = tmp_path / "anthropic"
    sdk.mkdir()
    (sdk / "__init__.py").write_text("")
    (sdk / "_base_client.py").write_text("import httpx2\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    import sys
    monkeypatch.delitem(sys.modules, "anthropic", raising=False)
    cargar((200, {}))
    assert "ALERTA" not in capsys.readouterr().err
