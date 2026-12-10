"""Consulta pública por GTIN para sugerir dados no cadastro web."""
import json
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

from django.core.cache import cache
from django.utils.text import slugify


class CatalogoIndisponivel(Exception):
    pass


def gtin_valido(codigo):
    if not re.fullmatch(r"[0-9]{8}|[0-9]{12,14}", codigo):
        return False
    soma = sum(int(digito) * (3 if posicao % 2 == 0 else 1)
               for posicao, digito in enumerate(reversed(codigo[:-1])))
    return (soma + int(codigo[-1])) % 10 == 0 and any(digito != "0" for digito in codigo)


def _texto(produto, campo):
    valor = produto.get(campo)
    return " ".join(valor.split()) if isinstance(valor, str) else ""


def _sugestoes(produto):
    nome = next((_texto(produto, campo) for campo in (
        "product_name_pt", "product_name", "generic_name_pt", "generic_name"
    ) if _texto(produto, campo)), "")
    marca = _texto(produto, "brands").split(",", 1)[0].strip()
    quantidade = _texto(produto, "quantity")
    if nome:
        for detalhe in (marca, quantidade):
            if detalhe and not re.search(rf"(?<!\w){re.escape(detalhe)}(?!\w)", nome, re.IGNORECASE):
                nome = f"{nome} {detalhe}"
    categorias = _texto(produto, "categories").split(",")
    categorias_pt = produto.get("categories_tags")
    if isinstance(categorias_pt, list):
        categorias.extend(
            tag[3:] for tag in categorias_pt if isinstance(tag, str) and tag.startswith("pt:")
        )
    return {"nome": nome[:200].rstrip(), "categorias": [slugify(item) for item in categorias if item.strip()]}


def consultar_catalogo(codigo):
    chave = f"catalogo-barras:v1:{codigo.zfill(14)}"
    dados = cache.get(chave)
    if dados is not None:
        return dados
    parametros = urlencode({
        "product_type": "all",
        "fields": "product_name_pt,product_name,generic_name_pt,generic_name,brands,quantity,categories,categories_tags",
    })
    request = Request(
        f"https://world.openfoodfacts.org/api/v2/product/{codigo}?{parametros}",
        headers={"User-Agent": "ApPdv/1.0 (https://github.com/julicorlando/appdv)", "Accept": "application/json"},
    )
    try:
        with urlopen(request, timeout=4) as resposta:
            conteudo = json.load(resposta)
        if not isinstance(conteudo, dict):
            raise CatalogoIndisponivel
        produto = conteudo.get("product")
        if isinstance(produto, dict):
            dados = _sugestoes(produto)
        elif conteudo.get("status") == 0:
            dados = {}
        else:
            raise CatalogoIndisponivel
    except HTTPError as erro:
        if erro.code != 404:
            raise CatalogoIndisponivel from erro
        dados = {}
    except (URLError, OSError, ValueError) as erro:
        raise CatalogoIndisponivel from erro
    cache.set(chave, dados, 86400 if dados else 900)
    return dados
