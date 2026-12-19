"""Aviso de pagamento 10 dias antes do vencimento (painel e PDV) e status do Mercado Pago no Master."""
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from rest_framework.test import APIClient

from . import cobranca
from .models import Assinatura, ConfiguracaoMaster, Fatura, MembroEmpresa
from .test_cobranca import Base


class AvisoPagamentoTests(Base):
    def setUp(self):
        super().setUp()
        self.caixa = get_user_model().objects.create_user("caixa1", password="Caixa#Seguro123")
        MembroEmpresa.objects.create(empresa=self.empresa, usuario=self.caixa, papel="CAIXA")
        Assinatura.objects.filter(pk=self.assinatura.pk).update(teste_ate=self.hoje - timedelta(days=40), estado="ATIVA")
        self.assinatura.refresh_from_db()

    def fatura(self, dias_para_vencer):
        return Fatura.objects.create(empresa=self.empresa, competencia=self.hoje.replace(day=1), descricao="Mensalidade",
                                     valor=Decimal("99.90"), vencimento=self.hoje + timedelta(days=dias_para_vencer))

    def test_aparece_com_10_dias_e_nao_antes(self):
        fatura = self.fatura(11)
        self.assertIsNone(cobranca.aviso(self.empresa, self.hoje))
        Fatura.objects.filter(pk=fatura.pk).update(vencimento=self.hoje + timedelta(days=10))
        aviso = cobranca.aviso(self.empresa, self.hoje)
        self.assertEqual(aviso["nivel"], "aviso")
        self.assertIn("Pagamento necessário", aviso["texto"])
        self.assertIn("R$ 99,90", aviso["texto"])

    def test_some_quando_paga_e_volta_no_proximo_ciclo(self):
        fatura = self.fatura(5)
        self.assertIsNotNone(cobranca.aviso(self.empresa, self.hoje))
        cobranca.baixa_manual(fatura, self.master, "PIX")
        self.assertIsNone(cobranca.aviso(self.empresa, self.hoje))
        proxima = Fatura.objects.create(empresa=self.empresa, competencia=cobranca._somar_meses(self.hoje.replace(day=1), 1),
                                        descricao="Mensalidade", valor=Decimal("99.90"),
                                        vencimento=self.hoje + timedelta(days=30))
        self.assertIsNone(cobranca.aviso(self.empresa, self.hoje))
        self.assertIsNotNone(cobranca.aviso(self.empresa, proxima.vencimento - timedelta(days=10)))

    def test_fatura_e_gerada_a_tempo_do_aviso(self):
        config = ConfiguracaoMaster.atual()
        config.dias_antecedencia = 3
        config.save()
        dia = (self.hoje + timedelta(days=10))
        Assinatura.objects.filter(pk=self.assinatura.pk).update(dia_vencimento=min(dia.day, 28))
        self.assinatura.refresh_from_db()
        venc = cobranca.vencimento(self.assinatura, cobranca.competencia(dia))
        cobranca.processar_assinatura(self.assinatura, venc - timedelta(days=10))
        self.assertTrue(Fatura.objects.filter(empresa=self.empresa, vencimento=venc).exists())

    def test_painel_mostra_para_qualquer_usuario_inclusive_caixa(self):
        self.fatura(7)
        for usuario in (self.dono, self.caixa):
            self.client.force_login(usuario)
            resposta = self.client.get(f"/empresa/{self.empresa.pk}/", follow=True)
            self.assertContains(resposta, "billing-notice")
            self.assertContains(resposta, "Pagamento necessário")
        self.assertContains(resposta, "Avise o administrador")

    def test_heartbeat_do_pdv_traz_o_aviso_e_depois_de_pago_nao(self):
        fatura = self.fatura(3)
        api = APIClient()
        api.force_authenticate(self.caixa)
        h = {"HTTP_X_EMPRESA_ID": str(self.empresa.pk)}
        dados = api.post("/api/v1/terminais/heartbeat/", {"identificador": "pc1:caixa1", "pendentes": 0}, format="json", **h).json()
        self.assertEqual(dados["aviso_cobranca"]["fatura"], fatura.pk)
        self.assertIn("Pagamento necessário", dados["aviso_cobranca"]["texto"])
        cobranca.baixa_manual(fatura, self.master, "PIX")
        dados = api.post("/api/v1/terminais/heartbeat/", {"identificador": "pc1:caixa1", "pendentes": 0}, format="json", **h).json()
        self.assertIsNone(dados["aviso_cobranca"])

    def test_cartao_recorrente_avisa_que_sera_cobrado(self):
        Assinatura.objects.filter(pk=self.assinatura.pk).update(mp_preapproval_id="abc", mp_preapproval_status="authorized")
        self.fatura(4)
        from .models import Empresa
        self.assertIn("cartão cadastrado", cobranca.aviso(Empresa.objects.get(pk=self.empresa.pk), self.hoje)["texto"])


class StatusMercadoPagoTests(Base):
    def setUp(self):
        super().setUp()
        config = ConfiguracaoMaster.atual()
        config.mp_access_token = "APP_USR-123"
        config.save()

    def test_online_guarda_resultado_e_nao_repete_chamada(self):
        with patch("core.integracoes_http.enviar", return_value=(200, {"nickname": "LOJAMASTER"})) as chamada:
            status = cobranca.status_mercadopago()
            cobranca.status_mercadopago()
        self.assertEqual((status["estado"], status["conta"], status["ambiente"]), ("online", "LOJAMASTER", "produção"))
        self.assertEqual(chamada.call_count, 1)
        self.assertNotIn("APP_USR-123", str(ConfiguracaoMaster.atual().mp_status))

    def test_token_recusado_e_sem_rede(self):
        with patch("core.integracoes_http.enviar", return_value=(401, {})):
            self.assertEqual(cobranca.status_mercadopago(forcar=True)["estado"], "erro")
        from .integracoes_http import ErroIntegracao
        with patch("core.integracoes_http.enviar", side_effect=ErroIntegracao("timeout")):
            status = cobranca.status_mercadopago(forcar=True)
        self.assertEqual(status["estado"], "erro")
        self.assertIn("Sem comunicação", status["mensagem"])

    def test_sem_token(self):
        ConfiguracaoMaster.objects.update(mp_access_token="")
        self.assertEqual(cobranca.status_mercadopago()["estado"], "sem_token")

    def test_webhook_registra_horario(self):
        with patch("core.integracoes_http.enviar", return_value=(404, {})):
            APIClient().post(self._webhook(), {"type": "payment", "data": {"id": "1"}}, format="json")
        self.assertIsNotNone(ConfiguracaoMaster.atual().mp_ultimo_webhook)

    def _webhook(self):
        from django.urls import reverse
        return reverse("cobranca-webhook")

    def test_master_ve_banco_online_e_testa_agora(self):
        self.client.force_login(self.master)
        with patch("core.integracoes_http.enviar", return_value=(200, {"nickname": "LOJAMASTER"})):
            self.assertContains(self.client.get("/master/cobranca/"), "Banco online")
            self.assertContains(self.client.get("/master/"), "Banco online")
            resposta = self.client.post("/master/cobranca/mercado-pago/testar/", follow=True)
        self.assertContains(resposta, "LOJAMASTER")
        with patch("core.integracoes_http.enviar", return_value=(401, {})):
            resposta = self.client.post("/master/cobranca/mercado-pago/testar/", follow=True)
        self.assertContains(resposta, "Banco com problema")
