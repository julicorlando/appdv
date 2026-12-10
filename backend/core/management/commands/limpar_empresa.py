"""Apaga todos os dados operacionais de UMA empresa, mantendo a empresa, os usuários e a assinatura.

Uso:
    python manage.py limpar_empresa --empresa "Armazém G4"            # só mostra o que seria apagado
    python manage.py limpar_empresa --empresa 12 --confirmar           # apaga de verdade (pede para digitar o nome)
    python manage.py limpar_empresa --empresa 12 --confirmar --sim     # apaga sem perguntar (para scripts)

Fica preservado: a Empresa (cadastro, dados fiscais e integrações), membros e perfis de usuários,
assinatura e faturas do Master, terminais PDV autorizados, sessões do PDV e a política de desconto.
Todo o resto da empresa (produtos, categorias, estoque, depósitos, clientes, fornecedores, vendas, caixas,
NFC-e, pedidos, orçamentos, compras, contas a pagar/receber, créditos, Pix, inventários e histórico) é apagado.
A operação é feita numa única transação: ou apaga tudo, ou nada.
"""
from django.core.management.base import BaseCommand, CommandError

from core.limpeza_empresa import LimpezaEmpresaError, contar, limpar
from core.models import Empresa


class Command(BaseCommand):
    help = "Apaga os dados de uma empresa (produtos, estoque, clientes, vendas...) mantendo empresa e usuários."

    def add_arguments(self, parser):
        parser.add_argument("--empresa", required=True, help="ID ou nome exato da empresa.")
        parser.add_argument("--confirmar", action="store_true", help="Apaga de verdade. Sem isto, só simula.")
        parser.add_argument("--sim", action="store_true", help="Não pede para digitar o nome da empresa.")

    def handle(self, *args, **opts):
        alvo = opts["empresa"].strip()
        if alvo.isdigit():
            empresa = Empresa.objects.filter(pk=int(alvo)).first()
        else:
            achadas = list(Empresa.objects.filter(nome__iexact=alvo))
            if len(achadas) > 1:
                lista = ", ".join(f"{e.pk} ({e.nome})" for e in achadas)
                raise CommandError(f"Mais de uma empresa com esse nome: {lista}. Use o ID.")
            empresa = achadas[0] if achadas else None
        if not empresa:
            raise CommandError(f"Empresa não encontrada: {alvo}")

        try:
            contagem = {k: v for k, v in contar(empresa).items() if v}
        except LimpezaEmpresaError as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(f"Empresa #{empresa.pk} — {empresa.nome}")
        if not contagem:
            self.stdout.write(self.style.SUCCESS("Nada para apagar: a empresa já está limpa."))
            return
        for nome, n in sorted(contagem.items()):
            self.stdout.write(f"  {nome}: {n}")
        self.stdout.write(f"  Total: {sum(contagem.values())} registros")

        if not opts["confirmar"]:
            self.stdout.write(self.style.WARNING("Simulação: nada foi apagado. Rode de novo com --confirmar para apagar."))
            return
        if not opts["sim"]:
            digitado = input(f'Isto não pode ser desfeito. Digite o nome da empresa ("{empresa.nome}") para confirmar: ')
            if digitado.strip().lower() != empresa.nome.strip().lower():
                raise CommandError("Nome não confere. Nada foi apagado.")

        try:
            apagados = limpar(empresa)
        except (LimpezaEmpresaError, Empresa.DoesNotExist) as exc:
            raise CommandError(str(exc)) from exc
        self.stdout.write(self.style.SUCCESS(f"Pronto: {sum(apagados.values())} registros apagados de {empresa.nome}."))
        self.stdout.write("Empresa, usuários, assinatura e terminais foram mantidos.")
