"""Run with: CARTIQ_API_KEY=... uv run python examples/corporate_network.py"""

import asyncio
import ssl

import httpx

from cartiq import AsyncCartIQ, CartIQ


def make_ssl_context(
    cafile: str | None = None,
    cert: tuple[str, str] | None = None,
) -> ssl.SSLContext:
    # To use the OS trust store instead of a PEM bundle, install `truststore`
    # and return `truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)`.
    ctx = ssl.create_default_context(cafile=cafile)
    if cert is not None:
        ctx.load_cert_chain(*cert)
    return ctx


def run_sync(
    proxy: str | None = "http://proxy.corp.local:8080",
    cafile: str | None = None,
    cert: tuple[str, str] | None = None,
) -> None:
    ctx = make_ssl_context(cafile, cert)
    # Caller-owned http_client: CartIQ.close() will not close `http`.
    with (
        httpx.Client(proxy=proxy, verify=ctx) as http,
        CartIQ(http_client=http) as cartiq,
    ):
        grammar = cartiq.describe()
        print("sync hard facets:", ", ".join(grammar["hard_facets"]))


async def run_async(
    proxy: str | None = "http://proxy.corp.local:8080",
    cafile: str | None = None,
    cert: tuple[str, str] | None = None,
) -> None:
    ctx = make_ssl_context(cafile, cert)
    async with (
        httpx.AsyncClient(proxy=proxy, verify=ctx) as http,
        AsyncCartIQ(http_client=http) as cartiq,
    ):
        grammar = await cartiq.describe()
        print("async hard facets:", ", ".join(grammar["hard_facets"]))


if __name__ == "__main__":
    run_sync()
    asyncio.run(run_async())
