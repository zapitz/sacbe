"""GET /v1/saldo: cualquier programa ve el crédito de las cuentas, lo que se perdería y su propio mes."""
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path

from pasarela import puerta
from pasarela.bolsa import EstadoConcesion, Foto
from pasarela.orden import CuentaViva
from pasarela.proxy import AVISO_SALDO, forma_de_peticion, saldo_json

T = datetime(2027, 1, 12, 18, 0)
PUB = {"x-pia-puerta": "publica", "x-real-ip": "203.0.113.9"}


def foto(**cambios):
    f = Foto(
        con_cuentas=True,
        vivas=(CuentaViva("org1", False, 100_000_000, date(2027, 1, 20), True, 1),
               CuentaViva("org3", False, 50_000_000, date(2027, 2, 5), True, 0),
               CuentaViva("org2", True, 0, None, False, 2)),
        concesiones=(
            EstadoConcesion(3, "org1", 150_000_000, date(2026, 12, 20), date(2027, 1, 20), True, True,
                            100_000_000, 60_000_000, 4_000_000),
            EstadoConcesion(4, "org1", 150_000_000, date(2026, 11, 10), date(2026, 12, 20), True, True, 0, 0, 0),
            EstadoConcesion(2, "org3", 50_000_000, date(2027, 1, 5), date(2027, 2, 5), False, True,
                            50_000_000, 50_000_000, 0)),
        cortados=frozenset({"lotes"}), gasto_mes={"crm": 2_500_000, "lotes": 40_000_000},
        topes={"lotes": (40_000_000, "corte"), "crm": (100_000_000, "corte")}, pagado_mes_micro=0,
        presupuesto_micro=None, conciliada={"org1": datetime(2027, 1, 12, 13, 0)}, sin_llave=(),
        tarjetas=frozenset({"org2"}), ts=datetime(2027, 1, 12, 17, 59), sin_datos=frozenset({"org2"}))
    return replace(f, **cambios)


class P:
    def __init__(self, nombre, clase):
        self.nombre, self.clase = nombre, clase


def test_resumen_de_cuentas_y_riesgo():
    d = saldo_json(foto(), P("crm", "produccion"), T)
    org1, org3, tarjeta = d["cuentas"]
    assert org1 == {"cuenta": "org1", "con_tarjeta": False, "libre_usd": "100.0000", "vence": "2027-01-20", "dias": 8,
                    "se_pierden_usd": "60.0000", "ritmo_diario_usd": "4.0000", "cuadrado": "2027-01-12T13:00:00Z"}
    assert org3["se_pierden_usd"] == "50.0000" and org3["cuadrado"] is None
    assert tarjeta["se_pierden_usd"] is None and tarjeta["vence"] is None and tarjeta["libre_usd"] == "0.0000"
    assert tarjeta["con_tarjeta"] is True
    assert d["en_riesgo_usd"] == "110.0000" and d["proximo_vencimiento"] == "2027-01-20"
    assert d["como_aprovechar"] == AVISO_SALDO and d["ts"] == "2027-01-12T17:59:00Z"


def test_programa_de_produccion_sin_bolsa():
    p = saldo_json(foto(), P("crm", "produccion"), T)["programa"]
    assert p == {"proyecto": "crm", "clase": "produccion", "mes": "2027-01", "gasto_mes_usd": "2.5000",
                 "tope_usd": "100.0000", "modo_tope": "corte", "queda_usd": "97.5000", "cortado": False,
                 "bolsa_para_aprovechar": False}


def test_bolsa_extra_agotada():
    p = saldo_json(foto(), P("lotes", "extra"), T)["programa"]
    assert p["bolsa_para_aprovechar"] and p["cortado"] and p["queda_usd"] == "0.0000"


def test_sin_tope():
    p = saldo_json(foto(topes={}), P("crm", "produccion"), T)["programa"]
    assert (p["tope_usd"], p["modo_tope"], p["queda_usd"], p["bolsa_para_aprovechar"]) == (None, None, None, False)


def test_endpoint_pide_llave_y_foto(cliente, llaves):
    assert cliente.get("/v1/saldo").status_code == 401
    assert cliente.get("/v1/saldo", headers={"x-api-key": "pia_mala_" + "x" * 32}).status_code == 401
    estado = cliente.app.state.pia
    estado.bolsa.foto = None
    assert cliente.get("/v1/saldo", headers={"x-api-key": llaves["prod"]}).status_code == 503
    estado.bolsa.foto = foto()
    r = cliente.get("/v1/saldo", headers={"x-api-key": llaves["prod"]})
    assert r.status_code == 200 and r.headers["cache-control"] == "no-store"
    assert r.json()["programa"]["proyecto"] == "crm" and len(r.json()["cuentas"]) == 3


def test_por_la_puerta_publica(cliente, llaves):
    cliente.app.state.pia.bolsa.foto = foto()
    r = cliente.get("/v1/saldo", headers={"authorization": f"Bearer {llaves['extra']}", **PUB})
    assert r.status_code == 200 and r.json()["programa"]["proyecto"] == "lotes"


def test_forma_de_peticion_no_lleva_contenido():
    cuerpo = (b'{"model":"claude-ultimo-sonnet","max_tokens":4096,"stream":true,'
              b'"messages":[{"role":"user","content":"secreto"}],'
              b'"tools":[{"type":"web_search_20250305","name":"web_search"},{"name":"buscar_cliente"}]}')
    f = forma_de_peticion(cuerpo, "files-api-2025-04-14")
    assert "secreto" not in f and "modelo=claude-ultimo-sonnet" in f and "max_tokens=4096" in f
    assert "herramientas=custom,web_search_20250305" in f and f.endswith("beta=files-api-2025-04-14")
    assert forma_de_peticion(b"no", None) == "bytes=2 json=no"
    assert forma_de_peticion(b"[1]", None) == "bytes=3 json=list"


def test_los_ejemplos_de_proxy_y_la_puerta_abren_el_saldo():
    ejemplos = Path(__file__).resolve().parents[1] / "docs/ejemplos"
    assert "Path(`/v1/saldo`)" in (ejemplos / "traefik.yml").read_text()
    assert " /v1/saldo " in (ejemplos / "Caddyfile").read_text()
    assert "/v1/saldo" in puerta.EXACTAS
