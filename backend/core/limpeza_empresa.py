from django.apps import apps
from django.db import transaction
from django.db.models import ProtectedError, RestrictedError
from django.db.models.fields.related import ForeignKey, OneToOneField

from .models import Assinatura, Empresa

class LimpezaEmpresaError(Exception):
    pass


MANTER = {
    "Empresa", "MembroEmpresa", "UsuarioPerfil", "Assinatura", "Fatura", "TerminalPDV",
    "SessaoDesktopTicket", "PoliticaDesconto", "Plano", "ConfiguracaoMaster", "Cupom", "ConfiguracaoDFe",
}


def _querysets(empresa):
    """Para cada modelo do app core (fora de MANTER), o queryset dos registros que pertencem à empresa."""
    modelos = [m for m in apps.get_app_config("core").get_models() if m.__name__ not in MANTER]
    resolvidos = {}
    pendentes = list(modelos)
    while pendentes:
        progresso = False
        for modelo in list(pendentes):
            campos = {f.name: f for f in modelo._meta.get_fields() if isinstance(f, (ForeignKey, OneToOneField))}
            qs = None
            if "empresa" in campos and campos["empresa"].related_model is Empresa:
                qs = modelo.objects.filter(empresa=empresa)
            else:
                for nome, campo in campos.items():
                    pai = campo.related_model
                    if pai in resolvidos:
                        qs = modelo.objects.filter(**{f"{nome}__in": resolvidos[pai]})
                        break
            if qs is not None:
                resolvidos[modelo] = qs
                pendentes.remove(modelo)
                progresso = True
        if not progresso:
            nomes = ", ".join(m.__name__ for m in pendentes)
            raise LimpezaEmpresaError(f"Não sei a que empresa pertencem estes modelos: {nomes}. Atualize limpar_empresa.py.")
    return resolvidos


def contar(empresa):
    return {m.__name__: qs.count() for m, qs in _querysets(empresa).items()}


def limpar(empresa):
    """Apaga tudo em ordem segura (os PROTECT obrigam apagar filhos antes dos pais). Retorna contagem apagada."""
    apagados = {}
    with transaction.atomic():
        empresa = Empresa.objects.select_for_update().get(pk=empresa.pk)
        restantes = _querysets(empresa)
        for _ in range(len(restantes) + 5):
            if not restantes:
                break
            for modelo, qs in list(restantes.items()):
                if not qs.exists():
                    restantes.pop(modelo)
                    continue
                try:
                    with transaction.atomic():
                        _, por_modelo = qs.delete()
                except (ProtectedError, RestrictedError):
                    continue
                for rotulo, n in por_modelo.items():
                    nome = rotulo.split(".")[-1]
                    apagados[nome] = apagados.get(nome, 0) + n
                restantes.pop(modelo)
        if restantes:
            nomes = ", ".join(m.__name__ for m in restantes)
            raise LimpezaEmpresaError(f"Não consegui apagar: {nomes}. Nada foi alterado.")
    return apagados



@transaction.atomic
def excluir_empresa(empresa):
    empresa = Empresa.objects.select_for_update().get(pk=empresa.pk)
    recorrencia = (Assinatura.objects.select_for_update().filter(empresa=empresa)
                   .exclude(mp_preapproval_id="").exclude(mp_preapproval_status="cancelled").first())
    if recorrencia:
        raise LimpezaEmpresaError("Cancele a cobrança recorrente no Mercado Pago antes de excluir a empresa.")
    limpar(empresa)
    empresa.delete()
