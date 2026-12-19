"""Aviso de pagamento da mensalidade do ApPdv no PDV.

O servidor manda o aviso em cada sincronização (a cada 10 s), para qualquer usuário logado:
aparece a partir de 10 dias antes do vencimento e some assim que a fatura é paga, voltando só
no próximo ciclo. O último aviso fica guardado no computador para continuar aparecendo depois
de reabrir o PDV sem internet, até a próxima sincronização dizer que foi pago.
"""
import json


def _chave(empresa):
    return f"assinatura/aviso_cobranca/{empresa}"


def salvar(settings, empresa, aviso):
    if aviso:
        settings.setValue(_chave(empresa), json.dumps(aviso))
    else:
        settings.remove(_chave(empresa))


def carregar(settings, empresa):
    try:
        bruto = settings.value(_chave(empresa), "") or ""
        aviso = json.loads(bruto) if bruto else None
    except (TypeError, ValueError):
        return None
    return aviso if isinstance(aviso, dict) and aviso.get("texto") else None


def texto_faixa(aviso, papel="CAIXA"):
    texto = str(aviso.get("texto") or "")
    if papel in ("ADMIN", "GERENTE"):
        complemento = "Pague em Assinatura do ApPdv, no painel web."
    else:
        complemento = "Avise o administrador da empresa."
    return f"💳 {texto} {complemento}".strip()
