import logging

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_http_methods

from .limpeza_empresa import LimpezaEmpresaError, excluir_empresa, limpar
from .models import Empresa

logger = logging.getLogger(__name__)

ACOES = {
    "limpar": ("Zerar dados da empresa", limpar),
    "excluir": ("Excluir empresa", excluir_empresa),
}


@login_required
@require_http_methods(["GET", "POST"])
def master_limpeza_empresa(request, empresa_id, acao):
    if not request.user.is_superuser:
        raise PermissionDenied
    empresa = get_object_or_404(Empresa, pk=empresa_id)
    titulo, executar = ACOES[acao]
    confirmacao = f"{acao.upper()} {empresa.slug}"
    erro = ""
    if request.method == "POST":
        if request.POST.get("confirmacao", "").strip() != confirmacao:
            erro = "Digite a confirmação exatamente como aparece na tela."
        elif not request.user.check_password(request.POST.get("senha", "")):
            erro = "Senha do Master incorreta."
        else:
            try:
                executar(empresa)
            except LimpezaEmpresaError as exc:
                erro = str(exc)
            except Empresa.DoesNotExist:
                messages.error(request, "Empresa indisponível. Atualize a lista.")
                return redirect("master")
            except IntegrityError:
                logger.exception("Falha ao executar %s na empresa %s", acao, empresa_id)
                erro = "A operação foi interrompida por vínculos de dados. Nenhum registro foi apagado."
            else:
                logger.info("Master %s executou %s na empresa %s", request.user.pk, acao, empresa_id)
                if acao == "excluir":
                    if str(request.session.get("master_empresa")) == str(empresa_id):
                        request.session.pop("master_empresa", None)
                    messages.success(request, f"Empresa {empresa.nome} excluída.")
                else:
                    messages.success(request, f"Dados operacionais de {empresa.nome} apagados.")
                return redirect("master")
    return render(request, "master_limpeza_empresa.html", {
        "empresa": empresa, "acao": acao, "titulo": titulo,
        "confirmacao": confirmacao, "erro": erro,
    }, status=400 if erro else 200)
