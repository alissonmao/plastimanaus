from datetime import date, timedelta
from decimal import Decimal as D
from unittest import mock

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings

from . import boletos as B
from .models import BoletoTitulo, ComprovanteTitulo, DdaBoleto, FluxoCaixa


def codigo(valor_centavos=123456, venc=None):
    venc = venc or date.today()
    fator = 1000 + (venc - date(2025, 2, 22)).days
    semdv = "3419" + f"{fator:04d}" + f"{valor_centavos:010d}" + "1090000000012345678901234"
    return semdv[:4] + B.mod11_banco(semdv) + semdv[4:]


def pdf_com(texto):
    """PDF mínimo com uma linha de texto (o pypdf extrai)."""
    stream = f"BT /F1 10 Tf 20 100 Td ({texto}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>stream\n" % len(stream) + stream + b"\nendstream", b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    x = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    return out + b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % (len(objs) + 1, x)


class BoletosTest(TestCase):
    def setUp(self):
        import tempfile
        self.tmp = tempfile.mkdtemp()
        self.ov = override_settings(ARQUIVOS_DIR=__import__("pathlib").Path(self.tmp))
        self.ov.enable()
        self.u = User.objects.create_superuser("admb", "", "x")
        self.client.force_login(self.u)
        h = date.today()
        base = dict(categoria="Fornecedores", grupo="Custos", situacao="A vencer", tipo="Conta a pagar", data_emissao=h - timedelta(days=20),
                    origem="omie", forma_pagamento="Boleto")
        self.t = FluxoCaixa.objects.create(fornecedor="RESINAS SA", cnpj_cpf="11.222.333/0001-81", valor_conta=D("-1234.56"), data_vencimento=h, omie_codigo=555, **base)
        self.velho = FluxoCaixa.objects.create(fornecedor="ENERGIA", valor_conta=D("-500"), data_vencimento=h - timedelta(days=2), omie_codigo=556, **base)
        self.pago = FluxoCaixa.objects.create(fornecedor="FRETE", valor_conta=D("-80"), valor_pago=D("-80"), data_vencimento=h, data_pagamento=h,
                                              omie_codigo=557, **{**base, "situacao": "Pago"})

    def tearDown(self):
        self.ov.disable()

    def test_normalizar(self):
        b = codigo()
        linha = B.linha_de(b)
        self.assertEqual(B.normalizar(linha), (b, linha))
        self.assertEqual(B.normalizar(b)[0], b)
        self.assertEqual(B.info(b), (D("1234.56"), date.today()))
        errado = linha[:-1] + ("0" if linha[-1] != "0" else "1")
        with self.assertRaises(ValueError):
            B.normalizar(errado)
        with self.assertRaises(ValueError):
            B.normalizar("123")
        c = ("8360" + "00000012345" + "1234567890123456789012345678901")[:44]
        c = c[:3] + B.mod10(c[:3] + c[4:]) + c[4:]
        self.assertEqual(B.normalizar(B.linha_de(c))[0], c)

    def test_importar_pdf_e_sobrevive_a_sincronizacao(self):
        b = codigo()
        pdf = pdf_com("Pague em qualquer banco " + B.linha_de(b))
        self.client.post("/financeiro/pagar/anexos/", {"chave": "omie:555", "fornecedor": "RESINAS SA", "acao": "boleto_arquivo",
                                                       "arquivo": SimpleUploadedFile("boleto.pdf", pdf, "application/pdf"), "voltar": "/financeiro/pagamentos/"})
        bol = BoletoTitulo.objects.get()
        self.assertEqual((bol.barras, bol.origem, bol.valor), (b, "arquivo", D("1234.56")))
        self.assertEqual(self.client.get(f"/financeiro/anexo/boleto/{bol.pk}/").status_code, 200)
        # a sincronização recria a linha do Omie: o boleto continua no título
        self.t.delete()
        novo = FluxoCaixa.objects.create(fornecedor="RESINAS SA", cnpj_cpf="11.222.333/0001-81", valor_conta=D("-1234.56"), data_vencimento=date.today(),
                                         omie_codigo=555, categoria="F", grupo="C", situacao="A vencer", tipo="x", data_emissao=date.today(), origem="omie")
        tela = self.client.get("/financeiro/pagamentos/")
        self.assertContains(tela, B.linha_de(b))
        self.assertContains(tela, f'data-barras="{b}"')
        self.assertContains(self.client.get(f"/financeiro/titulo/{novo.pk}/"), B.linha_de(b))
        self.assertContains(self.client.get("/financeiro/pagar/?situacao=hoje"), "🧾")

    def test_foto_lida_pela_ia_e_codigo_digitado_errado(self):
        b = codigo(50000)
        with mock.patch("secretaria.ia.disponivel", return_value=True), mock.patch("secretaria.ia.cliente_ia") as cli:
            cli.return_value.beta.messages.create.return_value = mock.Mock(content=[mock.Mock(type="text", text='{"linha_digitavel": "%s"}' % B.linha_de(b))])
            self.client.post("/financeiro/pagar/anexos/", {"chave": "omie:556", "acao": "boleto_arquivo", "arquivo": SimpleUploadedFile("b.jpg", b"jpg")})
        self.assertEqual(BoletoTitulo.objects.get(chave="omie:556").origem, "ia")
        r = self.client.post("/financeiro/pagar/anexos/", {"chave": "omie:555", "acao": "boleto_codigo", "codigo": "1234"}, follow=True)
        self.assertContains(r, "Boleto de banco tem 47")
        self.assertFalse(BoletoTitulo.objects.filter(chave="omie:555").exists())

    def test_dda_sugere_e_comprovante(self):
        b = codigo()
        DdaBoleto.objects.create(barras=b, cnpj="11222333000181", venc=date.today(), valor=D("1234.56"), valor_pagar=D("1234.56"), beneficiario="RESINAS SA")
        tela = self.client.get("/financeiro/pagamentos/")
        self.assertContains(tela, "Achei no DDA")
        self.assertContains(tela, "ENERGIA")           # atrasado em aberto aparece
        self.assertContains(tela, "Pagos no dia")
        from .models import DdaBoleto as DB
        self.client.post("/financeiro/pagar/anexos/", {"chave": "omie:555", "acao": "boleto_dda", "dda": DB.objects.get().pk})
        self.assertEqual(BoletoTitulo.objects.get(chave="omie:555").origem, "dda")
        self.client.post("/financeiro/pagar/anexos/", {"chave": "omie:557", "acao": "comprovante",
                                                       "arquivo": [SimpleUploadedFile("comp.pdf", b"%PDF"), SimpleUploadedFile("comp2.png", b"png")]})
        self.assertEqual(ComprovanteTitulo.objects.filter(chave="omie:557").count(), 2)
        r = self.client.post("/financeiro/pagar/anexos/", {"chave": "omie:557", "acao": "comprovante", "arquivo": SimpleUploadedFile("x.exe", b"MZ")}, follow=True)
        self.assertContains(r, "Tipo de arquivo não aceito")
        self.assertEqual(self.client.post("/financeiro/pagar/anexos/", {"chave": "../etc", "acao": "comprovante"}).status_code, 404)
        self.assertEqual(self.client.get("/hoje/").status_code, 200)
