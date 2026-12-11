from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import ValidationError

from . import dfe_recebidas
from .integracoes_http import ErroIntegracao
from .management_services import audit
from .models import CompraEntrada, ConfiguracaoDFe, Empresa, MembroEmpresa
from .purchases import importar_nfe
from .web import require_membership


@login_required
@require_http_methods(["GET", "POST"])
def master_documentos(request, empresa_id):
    if not request.user.is_superuser:
        raise PermissionDenied
    empresa = get_object_or_404(Empresa, pk=empresa_id)
    config = ConfiguracaoDFe.objects.filter(empresa=empresa).first()
    if request.method == "POST":
        documento = request.POST.get("documento", "").strip().translate(str.maketrans("", "", ".-/ "))
        ativa = request.POST.get("ativa") == "on"
        token = request.POST.get("token", "").strip()
        token = token or (config.token if config and config.documento == documento else "")
        if not documento.isascii() or not documento.isdigit() or len(documento) not in (11, 14):
            messages.error(request, "Informe um CPF de 11 ou um CNPJ de 14 dígitos.")
        elif len(token) > 200 or (ativa and (len(documento) != 14 or not token)):
            messages.error(request, "Para ativar a consulta, informe um CNPJ e o token de produção da Focus NFe.")
        else:
            with transaction.atomic():
                ConfiguracaoDFe.objects.update_or_create(
                    empresa=empresa, defaults={"documento": documento, "token": token, "ativa": ativa},
                )
                audit(empresa, request.user, "MASTER_DOCUMENTOS_FISCAIS", empresa.pk, consulta_ativa=ativa)
            messages.success(request, "Configuração de documentos salva.")
            return redirect("master-documentos", empresa_id=empresa_id)
    return render(request, "master_documentos.html", {"empresa": empresa, "config": config})


@login_required
@require_http_methods(["GET", "POST"])
def empresa_nfes_recebidas(request, empresa_id):
    membro = require_membership(
        request, empresa_id, (MembroEmpresa.Papel.ADMIN, MembroEmpresa.Papel.GERENTE)
    )
    empresa = membro.empresa
    config = ConfiguracaoDFe.objects.filter(empresa=empresa, ativa=True).first()
    notas = []
    buscou = False
    proxima = None
    try:
        if request.method == "POST":
            chave = request.POST.get("chave", "")
            acao = request.POST.get("acao", "importar")
            if acao == "ciencia":
                if membro.papel != MembroEmpresa.Papel.ADMIN:
                    raise PermissionDenied
                if request.POST.get("confirmar_ciencia") != "on":
                    raise ValidationError("Confirme o envio da ciência da operação.")
                registrada = dfe_recebidas.registrar_ciencia(config, chave)
                if registrada:
                    audit(empresa, request.user, "DFE_CIENCIA", chave)
                    messages.success(request, "Ciência registrada. Consulte novamente quando o XML estiver disponível.")
                else:
                    messages.info(request, "A nota já possui uma manifestação registrada.")
                return redirect("empresa-nfes-recebidas", empresa_id=empresa_id)
            if acao != "importar":
                raise ValidationError("Ação inválida.")
            arquivo = dfe_recebidas.baixar_xml(config, chave)
            importar_nfe(empresa=empresa, usuario=request.user, documento=arquivo,
                         chave_esperada=chave, destinatario_esperado=config.documento)
            messages.success(request, "NF-e enviada para conferência. Confira os itens antes de receber.")
            return redirect("empresa-compras", empresa_id=empresa_id)
        if config and "versao" in request.GET:
            versao = int(request.GET["versao"])
            if not 0 <= versao < 10**18:
                raise ValueError
            notas = dfe_recebidas.listar(config, versao)
            buscou = True
            importadas = set(CompraEntrada.objects.filter(
                empresa=empresa, chave_acesso__in=[nota["chave_nfe"] for nota in notas],
            ).values_list("chave_acesso", flat=True))
            for nota in notas:
                nota["importada"] = nota["chave_nfe"] in importadas
                autorizada = nota.get("situacao") == "autorizada"
                nota["disponivel"] = autorizada and nota.get("nfe_completa") in (True, "true", "1")
                nota["pode_manifestar"] = (
                    autorizada and not nota["disponivel"] and membro.papel == MembroEmpresa.Papel.ADMIN
                    and nota.get("manifestacao_destinatario") in (None, "", "nulo")
                )
            maior = max((int(nota["versao"]) for nota in notas if str(nota.get("versao")).isdigit()), default=versao)
            if len(notas) == 100 and maior > versao:
                proxima = maior
    except (ValidationError, ErroIntegracao) as exc:
        messages.error(request, str(exc.detail) if isinstance(exc, ValidationError) else "Não foi possível consultar a Focus NFe.")
    except ValueError:
        messages.error(request, "A página de notas solicitada é inválida.")
    return render(request, "empresa_nfes_recebidas.html", {
        "empresa": empresa, "membro": membro, "config": config, "notas": notas,
        "buscou": buscou, "proxima": proxima,
    })
