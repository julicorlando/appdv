from decimal import Decimal
from uuid import uuid4

from django import forms
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.db.models import Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils.cache import add_never_cache_headers
from django.views.decorators.http import require_http_methods
from rest_framework.exceptions import ValidationError

from .access import conta_ativa, mensagem_erro
from .models import Caixa, MembroEmpresa, Produto
from .services import abrir_caixa, registrar_entrada
from .web import require_membership


GESTAO_ESTOQUE = (MembroEmpresa.Papel.ADMIN, MembroEmpresa.Papel.GERENTE)


class AberturaForm(forms.Form):
    saldo = forms.DecimalField(label="Saldo inicial em R$", min_value=0, max_digits=12, decimal_places=2,
                               localize=True, widget=forms.TextInput(attrs={"inputmode": "decimal"}))


class EntradaForm(forms.Form):
    produto = forms.IntegerField(min_value=1, max_value=2**63 - 1)
    chave = forms.UUIDField()
    quantidade = forms.DecimalField(label="Quantidade na unidade de estoque", min_value=Decimal("0.001"),
                                    max_digits=14, decimal_places=3, localize=True,
                                    widget=forms.TextInput(attrs={"inputmode": "decimal"}))


def _tela(request, **dados):
    resposta = render(request, "mobile_operacao.html", dados)
    add_never_cache_headers(resposta)
    return resposta


@login_required
@require_http_methods(["GET"])
def inicio(request):
    if not conta_ativa(request.user):
        raise PermissionDenied
    vinculos = MembroEmpresa.objects.filter(
        usuario=request.user, ativo=True, empresa__ativa=True,
    ).select_related("empresa").order_by("empresa__nome")
    return _tela(request, vinculos=vinculos)


@login_required
@require_http_methods(["GET", "POST"])
def operacao(request, empresa_id):
    membro = require_membership(request, empresa_id)
    empresa = membro.empresa
    pode_estoque = membro.papel in GESTAO_ESTOQUE
    abertura = AberturaForm(initial={"saldo": 0})
    entrada = EntradaForm()
    busca = request.GET.get("q", "").strip()[:100] if pode_estoque else ""
    if request.method == "POST":
        acao = request.POST.get("acao")
        try:
            if acao == "abrir":
                abertura = AberturaForm(request.POST)
                if abertura.is_valid():
                    caixa, criado = abrir_caixa(
                        empresa=empresa, usuario=request.user, dispositivo="web", saldo=abertura.cleaned_data["saldo"],
                    )
                    messages.success(request, f"Caixa #{caixa.pk} aberto." if criado else f"Caixa #{caixa.pk} já está aberto.")
                    return redirect("mobile-operacao", empresa_id)
            elif acao == "entrada":
                if not pode_estoque:
                    raise PermissionDenied
                entrada = EntradaForm(request.POST)
                if entrada.is_valid():
                    dados = entrada.cleaned_data
                    movimento = registrar_entrada(
                        empresa=empresa, usuario=request.user, produto_id=dados["produto"],
                        quantidade=dados["quantidade"], chave=dados["chave"], referencia="Entrada pelo ApPdv Android",
                    )
                    messages.success(request, f"Entrada de {movimento.produto.nome} registrada.")
                    return redirect("mobile-operacao", empresa_id)
            else:
                raise Http404
        except Produto.DoesNotExist as erro:
            raise Http404 from erro
        except ValidationError as erro:
            messages.error(request, mensagem_erro(erro))

    produtos = []
    if busca:
        catalogo = Produto.objects.filter(empresa=empresa, ativo=True)
        exatos = list(catalogo.filter(Q(codigo__iexact=busca) | Q(codigo_barras=busca)).order_by("pk")[:20])
        produtos = exatos or list(catalogo.filter(nome__icontains=busca).order_by("nome", "pk")[:20])
        for produto in produtos:
            produto.chave_formulario = (
                entrada.data.get("chave") if entrada.data.get("produto") == str(produto.pk)
                and not entrada.has_error("chave") else uuid4()
            )
            produto.entrada_formulario = entrada if entrada.data.get("produto") == str(produto.pk) else EntradaForm()
    caixa = Caixa.objects.filter(empresa=empresa, operador=request.user, estado=Caixa.Estado.ABERTO).first()
    return _tela(request, empresa=empresa, caixa=caixa, abertura=abertura, pode_estoque=pode_estoque,
                 busca=busca, produtos=produtos, entrada=entrada)
