from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.files.base import ContentFile
from django.urls import reverse

from .models import CodigoFornecedor, CompraEntrada, ConfiguracaoDFe, ContaPagar
from .purchases import importar_nfe
from rest_framework.exceptions import ValidationError
from .test_v03 import Base


class ComprasDFeTests(Base):
    chave = "35171179060190000182550010000002661875685069"

    def xml(self, chave=None, numero="1"):
        chave = chave or self.chave
        return ContentFile(f"""
        <nfeProc><NFe><infNFe Id="NFe{chave}">
        <ide><nNF>{numero}</nNF><serie>1</serie></ide>
        <emit><CNPJ>55555555000155</CNPJ><xNome>Distribuidora</xNome></emit>
        <dest><CNPJ>{self.company.cnpj}</CNPJ></dest>
        <det><prod><cProd>P1</cProd><cEAN>3017624010701</cEAN><xProd>Material</xProd>
        <uCom>CX</uCom><qCom>2</qCom><vUnCom>100</vUnCom><vProd>200</vProd></prod></det>
        <cobr><dup><dVenc>2027-02-15</dVenc><vDup>80.00</vDup></dup>
        <dup><dVenc>2027-03-15</dVenc><vDup>120.00</vDup></dup></cobr>
        </infNFe></NFe></nfeProc>
        """.encode(), name="compra.xml")

    def test_vinculo_por_fornecedor_e_parcelas(self):
        compra = importar_nfe(empresa=self.company, usuario=self.user, documento=self.xml())
        item = compra.itens.get()
        self.assertIsNone(item.produto_id)
        self.assertFalse(ContaPagar.objects.filter(compra=compra).exists())
        self.client.post(reverse("empresa-compras", args=[self.company.pk]), {
            "acao": "receber", "compra": compra.pk, f"produto_{item.pk}": self.product.pk,
        })
        self.assertEqual(list(conta.valor_original for conta in compra.contas_pagar.all()), [Decimal("80"), Decimal("120")])
        self.assertEqual(CodigoFornecedor.objects.get(fornecedor=compra.fornecedor, codigo="P1").produto, self.product)
        proxima = importar_nfe(empresa=self.company, usuario=self.user,
                               documento=self.xml(chave=self.chave[:-1]+"0", numero="2"))
        self.assertEqual(proxima.itens.get().produto, self.product)

    def test_cadastro_assistido_sem_movimentar_saldo(self):
        compra = importar_nfe(empresa=self.company, usuario=self.user, documento=self.xml())
        item = compra.itens.get()
        url = reverse("empresa-produtos", args=[self.company.pk])
        self.assertContains(self.client.get(url, {"item_compra": item.pk}), "3017624010701")
        resposta = self.client.post(url, {
            "item_compra": item.pk, "categoria": self.category.pk, "codigo": "NOVO",
            "nome": "Material", "codigo_barras": item.barras_xml, "unidade": "CX",
            "fator_conversao": 1, "setor": "A", "endereco": "A1",
            "preco_venda": "150", "custo_medio": "0", "estoque_minimo": "0",
        })
        self.assertRedirects(resposta, reverse("empresa-compras", args=[self.company.pk]))
        item.refresh_from_db()
        self.assertEqual(item.produto.codigo, "NOVO")
        self.assertEqual(item.produto.estoque_atual, 0)

    def test_apenas_master_configura_documento_e_token_nao_e_exibido(self):
        url = reverse("master-documentos", args=[self.company.pk])
        self.assertEqual(self.client.post(url, {}).status_code, 403)
        self.client.force_login(get_user_model().objects.create_superuser("master-dfe"))
        response = self.client.post(url, {"documento": self.company.cnpj, "token": "token-teste-dfe", "ativa": "on"})
        self.assertRedirects(response, url)
        self.assertNotContains(self.client.get(url), "token-teste-dfe")
        self.assertTrue(ConfiguracaoDFe.objects.get(empresa=self.company).ativa)

    @patch("core.dfe_web.dfe_recebidas.baixar_xml")
    def test_importar_do_provedor_cria_rascunho_sem_movimentar_estoque(self, baixar):
        ConfiguracaoDFe.objects.create(empresa=self.company, documento=self.company.cnpj, token="teste", ativa=True)
        baixar.return_value = self.xml()
        url = reverse("empresa-nfes-recebidas", args=[self.company.pk])
        resposta = self.client.post(url, {"chave": self.chave})
        self.assertRedirects(resposta, reverse("empresa-compras", args=[self.company.pk]))
        compra = CompraEntrada.objects.get(empresa=self.company)
        self.assertEqual(compra.estado, CompraEntrada.Estado.RASCUNHO)
        self.assertFalse(compra.contas_pagar.exists())
        self.product.refresh_from_db()
        self.assertEqual(self.product.estoque_atual, 100)


    @patch("core.dfe_recebidas.integracoes_http.enviar")
    def test_nota_cancelada_apos_importacao_nao_entra_no_estoque(self, enviar):
        ConfiguracaoDFe.objects.create(empresa=self.company, documento=self.company.cnpj, token="teste", ativa=True)
        compra = importar_nfe(empresa=self.company, usuario=self.user, documento=self.xml(),
                              chave_esperada=self.chave, destinatario_esperado=self.company.cnpj)
        enviar.return_value = (200, {
            "chave_nfe": self.chave, "cnpj_destinatario": self.company.cnpj, "situacao": "cancelada",
        })
        item = compra.itens.get()
        self.client.post(reverse("empresa-compras", args=[self.company.pk]), {
            "acao": "receber", "compra": compra.pk, f"produto_{item.pk}": self.product.pk,
        })
        compra.refresh_from_db()
        self.assertEqual(compra.estado, CompraEntrada.Estado.RASCUNHO)
        self.product.refresh_from_db()
        self.assertEqual(self.product.estoque_atual, 100)
        self.assertFalse(compra.contas_pagar.exists())

    def test_xml_de_outro_destinatario_e_recusado(self):
        with self.assertRaises(ValidationError):
            importar_nfe(empresa=self.company, usuario=self.user, documento=self.xml(),
                         chave_esperada=self.chave, destinatario_esperado="22222222000199")
        self.assertFalse(CompraEntrada.objects.filter(empresa=self.company).exists())

    @patch("core.dfe_recebidas.integracoes_http.enviar")
    def test_ciencia_requer_confirmacao_e_nao_cria_compra(self, enviar):
        cnpj = self.company.cnpj
        ConfiguracaoDFe.objects.create(empresa=self.company, documento=cnpj, token="teste", ativa=True)
        enviar.side_effect = [
            (200, {"chave_nfe": self.chave, "cnpj_destinatario": cnpj, "situacao": "autorizada"}),
            (200, {}),
        ]
        url = reverse("empresa-nfes-recebidas", args=[self.company.pk])
        formulario = {"acao": "ciencia", "chave": self.chave}
        self.client.post(url, formulario)
        enviar.assert_not_called()
        self.assertRedirects(self.client.post(url, {**formulario, "confirmar_ciencia": "on"}), url)
        self.assertEqual(enviar.call_args.kwargs["corpo"], {"tipo": "ciencia"})
        self.assertFalse(CompraEntrada.objects.filter(empresa=self.company).exists())
