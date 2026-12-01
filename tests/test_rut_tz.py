"""RUT chileno, zona horaria America/Santiago y dinero exacto."""

from __future__ import annotations

import random
from datetime import date
from decimal import Decimal

import pytest

from app.core.money import MontoInvalido, dinero, formato
from app.core.rut import RutInvalido, calcular_dv, normalizar_rut, rut_valido
from app.core.timezone import TimestampInvalido, fecha_local, naive_local, parsear_timestamp


@pytest.mark.parametrize(
    "entrada,esperado",
    [
        ("12.345.678-5", "12345678-5"),
        ("12345678-5", "12345678-5"),
        ("12345678 5", "12345678-5"),
        ("6.000.000-k", "6000000-K"),
        ("6000000K", "6000000-K"),
        ("11.111.111-1", "11111111-1"),
        (" 7.000.000-8 ", "7000000-8"),
    ],
)
def test_rut_valido_se_normaliza(entrada, esperado):
    assert normalizar_rut(entrada) == esperado


@pytest.mark.parametrize(
    "entrada",
    [
        "12.345.678-4",
        "6000000-9",
        "1234567",
        "12.345.678-",
        "AB345678-5",
        "123-4",
        "",
        "12/345/678#5",
        "12345678-KK",
    ],
)
def test_rut_invalido_se_rechaza(entrada):
    with pytest.raises(RutInvalido):
        normalizar_rut(entrada)
    assert rut_valido(entrada) is False


def test_rut_none_se_rechaza():
    with pytest.raises(RutInvalido):
        normalizar_rut(None)


def test_digito_verificador_k_y_cero():
    assert calcular_dv("6000000") == "K"
    assert calcular_dv("12345678") == "5"
    assert calcular_dv("5000000") == "1"


def test_todo_cuerpo_aleatorio_produce_un_rut_que_se_normaliza_a_si_mismo():
    rnd = random.Random(7)
    for _ in range(300):
        cuerpo = str(rnd.randint(1_000_000, 99_999_999))
        rut = f"{cuerpo}-{calcular_dv(cuerpo)}"
        assert normalizar_rut(rut) == rut


def test_zona_horaria_en_verano_y_en_invierno():
    verano = parsear_timestamp("2025-01-15T12:00:00Z")
    invierno = parsear_timestamp("2025-07-15T12:00:00Z")
    assert verano.isoformat() == "2025-01-15T09:00:00-03:00"
    assert invierno.isoformat() == "2025-07-15T08:00:00-04:00"


def test_offset_explicito_se_convierte_a_santiago():
    dt = parsear_timestamp("2025-03-05T18:00:00+00:00")
    assert dt.utcoffset().total_seconds() / 3600 in (-3, -4)
    assert dt.tzinfo.key == "America/Santiago"


def test_naive_se_interpreta_como_hora_de_santiago():
    dt = parsear_timestamp("2025-03-10T10:00:00")
    assert dt.hour == 10 and dt.tzinfo.key == "America/Santiago"


def test_fecha_local_cruza_el_dia_correctamente():
    # 02:30 UTC del 1 de marzo es 23:30 del 28 de febrero en Santiago (UTC-3 en esa fecha)
    dt = parsear_timestamp("2025-03-01T02:30:00Z")
    assert fecha_local(dt) == date(2025, 2, 28)


def test_timestamp_invalido_se_rechaza():
    for texto in ["", None, "ayer", "2025-13-40T00:00:00"]:
        with pytest.raises(TimestampInvalido):
            parsear_timestamp(texto)


def test_naive_local_quita_la_zona_sin_cambiar_la_hora_local():
    dt = parsear_timestamp("2025-07-15T12:00:00Z")
    assert naive_local(dt).isoformat() == "2025-07-15T08:00:00"


def test_dinero_se_redondea_half_up_y_tiene_dos_decimales():
    assert formato("1794867.8") == "1794867.80"
    assert dinero(Decimal("0.125")) == Decimal("0.13")  # half-up, no half-even
    assert dinero(Decimal("2.5")) == Decimal("2.50")


def test_float_prohibido_para_dinero():
    with pytest.raises(TypeError):
        dinero(12.5)


def test_monto_con_formato_invalido_se_rechaza():
    for texto in ["1,5", "1e3", "12.345", "abc", "-"]:
        with pytest.raises(MontoInvalido):
            dinero(texto)
