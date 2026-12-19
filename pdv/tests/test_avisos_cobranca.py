import unittest

from app import avisos_cobranca


class FakeSettings:
    def __init__(self):
        self.dados = {}

    def setValue(self, chave, valor):
        self.dados[chave] = valor

    def value(self, chave, padrao=None):
        return self.dados.get(chave, padrao)

    def remove(self, chave):
        self.dados.pop(chave, None)


class AvisosCobrancaTests(unittest.TestCase):
    def test_guarda_aviso_e_some_quando_pago(self):
        s = FakeSettings()
        aviso = {"nivel": "aviso", "texto": "Pagamento necessário: mensalidade do ApPdv de R$ 99,90 vence em 23/12/2026 (4 dias).",
                 "fatura": 7}
        avisos_cobranca.salvar(s, "1", aviso)
        self.assertEqual(avisos_cobranca.carregar(s, "1")["fatura"], 7)
        self.assertIsNone(avisos_cobranca.carregar(s, "2"))
        avisos_cobranca.salvar(s, "1", None)  # servidor disse que foi pago
        self.assertIsNone(avisos_cobranca.carregar(s, "1"))

    def test_texto_por_papel(self):
        aviso = {"texto": "Pagamento necessário."}
        self.assertIn("Avise o administrador", avisos_cobranca.texto_faixa(aviso, "CAIXA"))
        self.assertIn("Assinatura do ApPdv", avisos_cobranca.texto_faixa(aviso, "ADMIN"))

    def test_valor_corrompido_e_ignorado(self):
        s = FakeSettings()
        s.setValue("assinatura/aviso_cobranca/1", "{quebrado")
        self.assertIsNone(avisos_cobranca.carregar(s, "1"))


if __name__ == "__main__":
    unittest.main()
