"""Consulta de NF-e de entrada pela distribuição do Focus NFe."""
import base64
import re
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import HTTPRedirectHandler, Request, build_opener

from django.core.files.base import ContentFile
from rest_framework.exceptions import ValidationError

from . import integracoes_http
from .purchases import MAX_XML_BYTES


API = "https://api.focusnfe.com.br/v2/nfes_recebidas"


def _cnpj(config):
    if not config or not config.ativa or not config.token or not re.fullmatch(r"[0-9]{14}", config.documento):
        raise ValidationError("Configure as NF-e recebidas no painel Master.")
    return config.documento


def _json(config, url):
    status, resposta = integracoes_http.enviar("GET", url, token_basico=config.token, timeout=10)
    if status != 200:
        raise ValidationError(f"A Focus NFe recusou a consulta (HTTP {status}). Confira a configuração no Master.")
    return resposta


def listar(config, versao):
    cnpj = _cnpj(config)
    dados = _json(config, f"{API}?{urlencode({'cnpj': cnpj, 'versao': versao})}").get("dados")
    if not isinstance(dados, list):
        raise ValidationError("A Focus NFe devolveu uma listagem em formato inesperado.")
    return [
        nota for nota in dados if isinstance(nota, dict)
        and nota.get("cnpj_destinatario", cnpj) == cnpj
        and re.fullmatch(r"[0-9]{44}", str(nota.get("chave_nfe", "")))
    ]


class _SemRedirecionamento(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def consultar_autorizacao(config, chave):
    cnpj = _cnpj(config)
    if not re.fullmatch(r"[0-9]{44}", chave):
        raise ValidationError("Chave de acesso inválida.")
    query = urlencode({"cnpj": cnpj})
    nota = _json(config, f"{API}/{chave}.json?{query}")
    if nota.get("cnpj_destinatario") != cnpj or nota.get("chave_nfe") != chave:
        raise ValidationError("A nota não pertence ao CNPJ configurado.")
    if nota.get("situacao") != "autorizada":
        raise ValidationError("Apenas notas autorizadas podem ir para conferência.")
    return nota


def baixar_xml(config, chave):
    nota = consultar_autorizacao(config, chave)
    query = urlencode({"cnpj": config.documento})
    if nota.get("nfe_completa") not in (True, "true", "1"):
        raise ValidationError("O XML completo ainda não está disponível na Focus NFe.")
    auth = base64.b64encode(f"{config.token}:".encode()).decode()
    request = Request(f"{API}/{chave}.xml?{query}", headers={
        "Authorization": f"Basic {auth}", "Accept": "application/xml",
    })
    try:
        with build_opener(_SemRedirecionamento()).open(request, timeout=10) as resposta:
            dados = resposta.read(MAX_XML_BYTES + 1)
    except (HTTPError, URLError, OSError) as exc:
        raise ValidationError("Não foi possível baixar o XML. Confira a disponibilidade na Focus NFe.") from exc
    return ContentFile(dados, name=f"{chave}.xml")


def registrar_ciencia(config, chave):
    nota = consultar_autorizacao(config, chave)
    if nota.get("manifestacao_destinatario") not in (None, "", "nulo"):
        return False
    status, dados = integracoes_http.enviar(
        "POST", f"{API}/{chave}/manifesto", token_basico=config.token,
        corpo={"tipo": "ciencia"}, timeout=15,
    )
    if status != 200 or dados.get("status") == "erro":
        raise ValidationError("A Focus NFe não confirmou o registro da ciência. Consulte a nota antes de tentar novamente.")
    return True
