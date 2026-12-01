"""Banco Central do Brasil PTAX: official daily USD/BRL closing rate.

Docs: https://dadosabertos.bcb.gov.br/dataset/dolar-americano-usd-todos-os-boletins-diarios
"""

from datetime import date

import httpx
import psycopg

from mtg_oracle.db import upsert

URL = (
    "https://olinda.bcb.gov.br/olinda/servico/PTAX/versao/v1/odata/"
    "CotacaoDolarPeriodo(dataInicial=@dataInicial,dataFinalCotacao=@dataFinalCotacao)"
)
COLUMNS = ("day", "base", "quote", "source", "buy", "sell")
KEY = ("base", "quote", "source", "day")


def rate_rows(payload: dict) -> list[tuple]:
    """One row per day, keeping the last quote published that day."""
    by_day = {}
    for q in sorted(payload["value"], key=lambda q: q["dataHoraCotacao"]):
        day = q["dataHoraCotacao"][:10]
        by_day[day] = (day, "USD", "BRL", "ptax", q["cotacaoCompra"], q["cotacaoVenda"])
    return list(by_day.values())


def fetch_rates(client: httpx.Client, start: date, end: date) -> list[tuple]:
    fmt = "%m-%d-%Y"
    query = (
        f"?@dataInicial='{start.strftime(fmt)}'&@dataFinalCotacao='{end.strftime(fmt)}'"
        "&$format=json&$select=cotacaoCompra,cotacaoVenda,dataHoraCotacao"
    )
    response = client.get(URL + query)
    response.raise_for_status()
    return rate_rows(response.json())


def collect_rates(conn: psycopg.Connection, client: httpx.Client, start: date, end: date) -> int:
    return upsert(conn, "fx_rates", COLUMNS, KEY, fetch_rates(client, start, end))
