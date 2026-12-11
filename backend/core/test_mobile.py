from decimal import Decimal
from uuid import uuid4

from django.urls import reverse

from .models import Caixa, MembroEmpresa, MovimentacaoEstoque
from .test_v03 import Base


class OperacaoAndroidTests(Base):
    def setUp(self):
        super().setUp()
        self.url = reverse("mobile-operacao", args=[self.company.pk])

    def test_login_e_selecao_de_empresa(self):
        inicio = reverse("mobile-inicio")
        self.client.logout()
        self.assertRedirects(self.client.get(inicio), f"/accounts/login/?next={inicio}")
        self.client.force_login(self.user)
        self.assertContains(self.client.get(inicio), self.url)

    def test_abertura_reaproveita_caixa_web(self):
        payload = {"acao": "abrir", "saldo": "20,50"}
        self.assertRedirects(self.client.post(self.url, payload), self.url)
        self.assertRedirects(self.client.post(self.url, payload), self.url)
        caixa = Caixa.objects.get(empresa=self.company, operador=self.user)
        self.assertEqual(caixa.dispositivo_id, "web")
        self.assertEqual(caixa.saldo_abertura, Decimal("20.50"))
        self.assertContains(self.client.get(self.url), f"#{caixa.pk}")

    def test_busca_e_entrada_na_unidade_base_sem_duplicar_reenvio(self):
        self.product.codigo_barras = "7891234000123"
        self.product.unidade_estoque = "M"
        self.product.save()
        url = self.url + "?q=" + self.product.codigo_barras
        self.assertContains(self.client.get(url), "Entrada em M")
        dados = {"acao": "entrada", "produto": self.product.pk, "chave": uuid4(), "quantidade": "2,500"}
        self.assertRedirects(self.client.post(url, dados), self.url)
        self.assertRedirects(self.client.post(url, dados), self.url)
        movimento = MovimentacaoEstoque.objects.get(chave_entrada=dados["chave"])
        self.assertEqual(movimento.quantidade, Decimal("2.500"))
        self.assertEqual(movimento.operador, self.user)
        self.product.refresh_from_db()
        self.assertEqual(self.product.estoque_atual, Decimal("102.500"))

    def test_perfil_caixa_nao_lanca_estoque(self):
        MembroEmpresa.objects.filter(empresa=self.company, usuario=self.user).update(papel="CAIXA")
        self.assertNotContains(self.client.get(self.url), "Entrada de estoque")
        resposta = self.client.post(self.url, {"acao": "entrada", "produto": self.product.pk,
                                               "chave": uuid4(), "quantidade": 1})
        self.assertEqual(resposta.status_code, 403)
        self.assertFalse(MovimentacaoEstoque.objects.filter(produto=self.product).exists())
