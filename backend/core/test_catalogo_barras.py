import io
import json
from urllib.error import URLError
from unittest.mock import patch

from .test_v03 import Base
from .models import Categoria, Empresa


class CadastroPorCodigoDeBarrasTests(Base):
    codigo = "3017624010701"

    def consultar(self, codigo=None):
        return self.client.get(f"{self.url}/produtos/consultar-barras/", {
            "codigo": self.codigo if codigo is None else codigo,
        })

    @patch("core.catalogo_barras.urlopen")
    def test_sugere_apenas_campos_do_cadastro_e_reutiliza_cache(self, abrir):
        categoria = Categoria.objects.create(empresa=self.company, nome="Cremes de avelã")
        abrir.return_value = io.BytesIO(json.dumps({"product": {
            "product_name_pt": "Creme de avelã", "product_name": "Hazelnut spread",
            "brands": "Nutella", "quantity": "350 g", "categories_tags": ["pt:cremes-de-avela"],
            "price": 12, "custo_medio": 6,
        }}).encode())
        esperado = {"campos": {
            "nome": "Creme de avelã Nutella 350 g", "codigo": self.codigo, "categoria": categoria.pk,
        }}
        self.assertEqual(self.consultar().json(), esperado)
        self.assertEqual(self.consultar().json(), esperado)
        abrir.assert_called_once()

    @patch("core.catalogo_barras.urlopen")
    def test_produto_existente_e_codigo_invalido_dispensam_consulta_externa(self, abrir):
        self.product.codigo_barras = self.codigo
        self.product.save(update_fields=["codigo_barras"])
        self.assertEqual(
            self.consultar().json()["editar_url"], f"{self.url}/produtos/{self.product.pk}/editar/",
        )
        self.assertIn("GTIN", self.consultar("3017624010702").json()["mensagem"])
        abrir.assert_not_called()

    @patch("core.catalogo_barras.urlopen", side_effect=URLError("timeout"))
    def test_falha_externa_permite_cadastro_manual(self, abrir):
        self.assertEqual(self.consultar().status_code, 503)
        resposta = self.client.post(f"{self.url}/produtos/", {
            "categoria": self.category.pk, "codigo": "MANUAL", "nome": "Cadastro manual",
            "codigo_barras": self.codigo, "unidade": "UN", "fator_conversao": "1",
            "setor": "A", "endereco": "A-1", "preco_venda": "10", "custo_medio": "1",
            "estoque_minimo": "0",
        })
        self.assertEqual(resposta.status_code, 302)
        self.assertTrue(self.company.produtos.filter(codigo="MANUAL", preco_venda=10).exists())

    @patch("core.catalogo_barras.urlopen")
    def test_usuario_de_outra_empresa_nao_pode_consultar(self, abrir):
        outra = Empresa.objects.create(nome="Outra empresa", slug="outra", cnpj="12345678000144")
        resposta = self.client.get(f"/empresa/{outra.pk}/produtos/consultar-barras/", {"codigo": self.codigo})
        self.assertEqual(resposta.status_code, 403)
        abrir.assert_not_called()
