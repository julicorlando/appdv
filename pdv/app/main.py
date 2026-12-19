import json
import base64
import html
import os
import re
from datetime import datetime
import socket
import sys
import time
import uuid
from decimal import Decimal
from pathlib import Path

from PySide6.QtGui import QDesktopServices, QIcon, QKeySequence, QPixmap, QShortcut
from PySide6.QtCore import QEventLoop, QUrl, QTimer, Qt, QSettings, QThread, Signal
import requests
from PySide6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDialog, QDialogButtonBox, QFormLayout, QHBoxLayout,
    QInputDialog, QLineEdit, QLabel, QMainWindow, QMessageBox, QProgressDialog, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from app import VERSION, parse_version
from app.api_client import ArmazemAPI
from app.local_store import LocalStore
from app import offline_auth, updater
from app.payments import PaymentDialog
from app.quotes import quote_html
from app.discounts import distribute_discount
from app.customers import normalize_cpf
from app import perifericos
from app.assinatura import EstadoSuspensao, codigo_erro, mensagem_erro as mensagem_assinatura
from app import avisos_cobranca


def asset_path(name):
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    return str(base / "assets" / name)


class LoginDialog(QDialog):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Conectar ao ApPdv")
        self.setWindowIcon(QIcon(asset_path("appdv-icon-256.png")))
        self.api = None
        self.settings = QSettings("ApPdv", "PDV")
        # Em tela cheia o formulário fica centralizado num cartão de largura fixa.
        outer = QVBoxLayout(self)
        outer.addStretch(1)
        row = QHBoxLayout()
        outer.addLayout(row)
        outer.addStretch(1)
        card = QWidget()
        card.setObjectName("loginCard")
        card.setMinimumWidth(440)
        card.setMaximumWidth(520)
        row.addStretch(1)
        row.addWidget(card)
        row.addStretch(1)
        layout = QVBoxLayout(card)
        layout.setContentsMargins(28, 24, 28, 24)
        logo = QLabel()
        logo.setPixmap(QPixmap(asset_path("appdv-logo-web.png")).scaled(
            240, 90, Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(logo)
        heading = QLabel("Entre para iniciar o caixa")
        heading.setAlignment(Qt.AlignmentFlag.AlignCenter)
        layout.addWidget(heading)
        form = QFormLayout()
        self.url = QLineEdit(os.getenv("APPDV_API_URL") or self.settings.value(
            "server", "https://appdv.axionwebdigital.com.br"))
        self.username = QLineEdit(self.settings.value("username", ""))
        self.password = QLineEdit()
        self.password.setEchoMode(QLineEdit.EchoMode.Password)
        for field in (self.url, self.username, self.password):
            field.setMinimumHeight(36)
        form.addRow("Usuário", self.username)
        form.addRow("Senha", self.password)
        layout.addLayout(form)
        show_password = QCheckBox("Mostrar senha")
        show_password.toggled.connect(lambda checked: self.password.setEchoMode(
            QLineEdit.EchoMode.Normal if checked else QLineEdit.EchoMode.Password))
        layout.addWidget(show_password)
        self.remember = QCheckBox("Lembrar usuário")
        self.remember.setChecked(bool(self.username.text()))
        layout.addWidget(self.remember)
        advanced = QCheckBox("Configurações avançadas")
        layout.addWidget(advanced)
        server_panel = QWidget()
        server_form = QFormLayout(server_panel)
        server_form.addRow("Servidor", self.url)
        server_panel.hide()
        advanced.toggled.connect(server_panel.setVisible)
        layout.addWidget(server_panel)
        self.error = QLabel()
        self.error.setWordWrap(True)
        layout.addWidget(self.error)
        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Entrar")
        self.buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Sair")
        self.buttons.accepted.connect(self.authenticate)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)
        (self.password if self.username.text() else self.username).setFocus()

    def authenticate(self):
        if not self.username.text().strip() or not self.password.text():
            self.error.setText("Informe o usuário e a senha.")
            return
        url = QUrl(self.url.text().strip())
        if url.scheme() != "https" or not url.host() or url.userInfo():
            self.error.setText("Informe um endereço HTTPS válido para o servidor.")
            return
        server, username, password = self.url.text().strip(), self.username.text().strip(), self.password.text()
        try:
            self.api = ArmazemAPI(server)
            tokens = self.api.login(username, password)
            self.api.username = username
            self.api.offline_login = False
            self._save_offline_access(server, username, password, tokens.get("refresh", ""))
            self.settings.setValue("server", server)
            self.settings.setValue("username", self.api.username if self.remember.isChecked() else "")
            self.password.clear()
            self.accept()
        except requests.HTTPError as exc:
            self.error.setText("Usuário ou senha inválidos." if exc.response is not None and
                               exc.response.status_code in (400, 401, 403) else
                               "O servidor não conseguiu concluir o acesso. Tente novamente.")
        except (requests.ConnectionError, requests.Timeout):
            self._offline_login(server, username, password)
        except requests.RequestException:
            self.error.setText("Não foi possível conectar. Confira a internet e o servidor.")
        except (ValueError, KeyError):
            self.error.setText("Resposta de autenticação inválida. Confira o servidor.")

    def _save_offline_access(self, server, username, password, refresh):
        try:
            LocalStore().save_offline_login(server, username, offline_auth.criar_registro(password, refresh))
        except Exception:
            pass  # o login online continua valendo mesmo se o disco local falhar

    def _offline_login(self, server, username, password):
        """Sem internet: entra com a verificação guardada no último login online (até 30 dias)."""
        try:
            record = LocalStore().offline_login(server, username)
        except Exception:
            record = None
        ok, reason = offline_auth.conferir(record, password)
        if not ok:
            self.api = None
            self.error.setText("Sem conexão com o servidor. " + reason)
            return
        self.api = ArmazemAPI(server)
        self.api.username = username
        self.api.refresh_token = record.get("refresh") or None
        self.api.offline_login = True
        self.api.cached_companies = record.get("companies") or []
        self.password.clear()
        until = datetime.fromtimestamp(float(record["valid_until"])).strftime("%d/%m/%Y")
        QMessageBox.information(self, "Modo offline",
                                f"Sem internet: entrando com o acesso offline (válido até {until}).\n"
                                "As vendas ficam guardadas neste computador e sobem sozinhas quando a conexão voltar.")
        self.accept()


def is_permanent_rejection(exc):
    """4xx de regra de negócio (preço, estoque, caixa…): reenviar igual não resolve.

    401/403/408/429 são tratados como temporários (sessão, permissão ou limite).
    """
    response = getattr(exc, 'response', None)
    code = getattr(response, 'status_code', None)
    return code is not None and 400 <= code < 500 and code not in (401, 403, 408, 429)


class PendingSyncWorker(QThread):
    result = Signal(str, str, object)
    rejected = Signal(str, str)

    cash_mapped = Signal(str, int)
    cash_op_done = Signal(str, str)
    catalog_changed = Signal()
    connection = Signal(bool, str)
    auth_updated = Signal(str, str)
    account_notice = Signal(str, str)  # assinatura_suspensa | limite_caixas | "" (tudo certo)
    billing_notice = Signal(object)  # aviso de pagamento da mensalidade (dict) ou None

    def __init__(self, api, rows, parent=None, store=None, tenant_id=None, operator=None):
        super().__init__(parent)
        self.rows = rows
        self.store = store
        self.tenant_id = tenant_id
        self.operator = operator
        self.client = ArmazemAPI(api.base_url, empresa_id=api.empresa_id, timeout=4)
        self.client.session.headers.update(api.session.headers)
        self.client.refresh_token = api.refresh_token
        self.client.username = api.username

    def _queue(self):
        """Vendas e operações de caixa na ordem em que aconteceram."""
        itens = [('venda', key, raw, ordem) for ordem, (key, raw) in enumerate(self.rows)]
        if self.store is None:
            return itens
        ordem_vendas = {}
        with self.store.connect() as db:
            for key, ordem in db.execute("SELECT idempotency_key, ordem FROM pending_sales"):
                ordem_vendas[key] = ordem
        itens = [('venda', key, raw, ordem_vendas.get(key, 0)) for key, raw in self.rows]
        for op in self.store.pending_cash_ops(self.tenant_id, self.operator):
            if op['status'] == 'PENDENTE':
                itens.append(('caixa', op['chave'], op, op['ordem']))
        return sorted(itens, key=lambda item: item[3])

    def _resolve_cash(self, payload):
        local = payload.get('caixa_local')
        if not local:
            return payload.get('caixa')
        server_id = self.store.resolve_cash(self.tenant_id, local) if self.store else None
        if server_id is None:
            raise LookupError('Aguardando a abertura do caixa ser registrada no servidor.')
        return server_id

    def _cash_op(self, op):
        data = op['payload']
        if op['tipo'] == 'ABRIR':
            caixa = self.client.abrir_caixa(data['dispositivo'], data['saldo'])
            self.store.map_cash(self.tenant_id, data['local_id'], caixa['id'])
            self.cash_mapped.emit(data['local_id'], int(caixa['id']))
        elif op['tipo'] == 'MOVIMENTO':
            self.client.movimentar_caixa(self._resolve_cash(data), data['tipo'], data['valor'], data['motivo'], chave=op['chave'])
        elif op['tipo'] == 'FECHAR':
            caixa = self._resolve_cash(data)
            # O fechamento só sobe depois de todas as vendas do mesmo caixa.
            for _, raw in self.store.pending_sales(self.tenant_id, include_rejected=True):
                venda = json.loads(raw)
                if venda.get('operador_local') == self.operator and (venda.get('caixa') == caixa or
                        (data.get('caixa_local') and venda.get('caixa_local') == data.get('caixa_local'))):
                    raise LookupError('Fechamento aguardando o envio (ou a revisão) das vendas deste caixa.')
            self.client.fechar_caixa(caixa, data['saldo'])
        self.store.finish_cash_op(op['chave'])
        self.cash_op_done.emit(op['tipo'], op['chave'])

    def _sync_catalog(self):
        estado = self.store.sync_state(self.tenant_id)
        hoje = datetime.now().strftime('%Y-%m-%d')
        # Carga completa a cada hora e na virada do dia (promoções começam/terminam por data).
        completa = not estado['cursor'] or estado['full_day'] != hoje or time.time() - estado['full_at'] > 3600
        produtos = self.client.produtos() if completa else self.client.produtos(desde=estado['cursor'])
        if completa:
            self.store.replace_products(self.tenant_id, produtos)
            try:
                self.store.save_customers(self.tenant_id, self.client.clientes())
            except requests.HTTPError:
                pass
        elif produtos:
            self.store.apply_product_changes(self.tenant_id, produtos)
        cursor = max((p.get('atualizado_em') or '' for p in produtos), default='') or estado['cursor']
        self.store.save_sync_state(self.tenant_id, cursor, time.time() if completa else None, hoje if completa else None)
        if completa or produtos:
            self.catalog_changed.emit()

    def run(self):
        pending = len(self.rows) + (len(self.store.pending_cash_ops(self.tenant_id, self.operator)) if self.store else 0)
        errors = []
        for kind, key, item, _ in self._queue():
            if kind == 'caixa':
                try:
                    self._cash_op(item)
                    pending -= 1
                except (requests.ConnectionError, requests.Timeout):
                    self.connection.emit(False, 'Sem conexão; nova tentativa automática.')
                    return
                except LookupError as exc:
                    self.store.set_cash_op_error(key, str(exc))
                    errors.append(f'{key[:8]}: {exc}')
                except requests.HTTPError as exc:
                    errors.append(f'{key[:8]}: {exc}')
                    self.store.set_cash_op_error(key, str(exc), rejected=is_permanent_rejection(exc))
                continue
            raw = item
            payload = json.loads(raw)
            try:
                if payload.get('caixa_local'):
                    payload['caixa'] = self._resolve_cash(payload)
                    payload.pop('caixa_local', None)
                if payload.get('cliente_offline'):
                    customer = payload['cliente_offline']
                    saved = self.client.cadastrar_cliente_cpf(customer['documento'], customer['nome'], customer.get('telefone', ''))
                    payload['cliente'] = saved['id']
                response = self.client.registrar_venda(payload)
                pending -= 1
                if self.store is not None:
                    self.store.mark_synced(key)
                self.result.emit(key, '', response)
            except (requests.ConnectionError, requests.Timeout):
                self.result.emit(key, 'Sem conexão; nova tentativa automática.', None)
                self.connection.emit(False, 'Sem conexão; nova tentativa automática.')
                return
            except LookupError as exc:
                self.result.emit(key, str(exc), None)
            except requests.HTTPError as exc:
                errors.append(f'{key[:8]}: {exc}')
                if codigo_erro(exc) == 'assinatura_suspensa':
                    self.account_notice.emit('assinatura_suspensa', mensagem_assinatura(exc))
                    self.result.emit(key, 'Assinatura suspensa: a venda fica guardada neste PC.', None)
                    break
                if is_permanent_rejection(exc):
                    self.rejected.emit(key, str(exc))
                else:
                    self.result.emit(key, str(exc), None)
            except Exception as exc:
                errors.append(f'{key[:8]}: {exc}')
                self.result.emit(key, str(exc), None)
        try:
            if self.store is not None:
                self._sync_catalog()
            resposta = self.client.heartbeat(pending, '\n'.join(errors))
            self.connection.emit(True, '')
            self.account_notice.emit('', '')
            if isinstance(resposta, dict):
                self.billing_notice.emit(resposta.get('aviso_cobranca'))
        except (requests.ConnectionError, requests.Timeout):
            self.connection.emit(False, 'Sem conexão; nova tentativa automática.')
        except requests.RequestException as exc:
            codigo = codigo_erro(exc)
            if codigo:
                self.connection.emit(True, '')
                self.account_notice.emit(codigo, mensagem_assinatura(exc))
        auth = self.client.session.headers.get('Authorization', '')
        refresh = self.client.refresh_token
        if isinstance(auth, str) and auth:
            self.auth_updated.emit(auth, refresh if isinstance(refresh, str) else '')


SYNC_INTERVAL_MS = 10_000  # vendas e caixa sobem, preços e estoque descem


def _cash_ref(cash_id):
    return f"l:{cash_id[2:]}" if isinstance(cash_id, str) and cash_id.startswith('l:') else (f"s:{cash_id}" if cash_id else None)


def _cash_from_ref(ref):
    if not ref:
        return None
    return ref if ref.startswith('l:') else int(ref[2:])


class PDVWindow(QMainWindow):
    closed = Signal()

    def __init__(self, api):
        super().__init__()
        self.logout_requested = False
        self.api = api
        self.store = LocalStore()
        self.products = []
        self.cart = {}
        self.cash_id = None
        self.tenant_id = None
        self.company_info = {}
        self.selected_customer = None
        self.loaded_quote = None
        self.sale_key = str(uuid.uuid4())
        self.discount_approval = None
        # Login offline começa sem conexão; o primeiro envio bem-sucedido volta para online.
        self.online = getattr(api, 'offline_login', False) is not True
        self.offline_since = None if self.online else time.time()
        self.sync_worker = None
        self.total_discount = None
        self.quote_save_key = None
        self.checkout_payload = None
        self.current_product = None
        self.company_roles = {}
        self.tenant_role = "CAIXA"
        self.settings = QSettings("ApPdv", "PDV")
        self.suspensao = EstadoSuspensao(self.settings)
        self.perifericos = perifericos.carregar(self.settings)
        self.nfce_pos_sync = []
        self.setWindowTitle(f"ApPdv {VERSION} — Frente de Caixa")
        self.setWindowIcon(QIcon(asset_path("appdv-icon-256.png")))
        self.resize(1120, 740)
        self._build()
        self._select_company()
        QTimer.singleShot(1500, self._check_version)
        self.update_timer = QTimer(self)
        self.update_timer.timeout.connect(self._check_version)
        self.update_timer.start(30 * 60 * 1000)  # procura atualização a cada 30 minutos
        self.sync_timer = QTimer(self)
        self.sync_timer.timeout.connect(self._sync_pending)
        self.sync_timer.start(SYNC_INTERVAL_MS)

    def _build(self):
        self.setStyleSheet("""
            QLabel#brandTitle { color: palette(highlighted-text); font-size: 20px; font-weight: 800; }
            QLabel#operator, QLabel#clock, QLabel#status { font-weight: 700; }
            QLabel#productName, QLabel#total {
                background: palette(highlight);
                color: palette(highlighted-text);
                font-weight: 800;
                padding: 9px 14px;
                border-radius: 8px;
            }
            QLabel#productName { font-size: 22px; }
            QLabel#total { font-size: 32px; }
            QLabel#productValue {
                background: palette(base);
                color: palette(text);
                font-size: 16px;
                font-weight: 700;
                padding: 7px 9px;
                border: 1px solid palette(mid);
                border-radius: 6px;
            }
            QLabel#subtotal { font-size: 15px; font-weight: 700; }
            QFrame#panel {
                background: palette(window);
                border: 1px solid palette(mid);
                border-radius: 10px;
            }
            QLineEdit, QComboBox { min-height: 28px; }
            QPushButton { min-height: 34px; padding: 5px 10px; }
            QPushButton#primary { min-height: 44px; font-weight: 700; }
        """)
        root = QWidget()
        root.setObjectName("posRoot")
        layout = QVBoxLayout(root)
        layout.setContentsMargins(16, 12, 16, 12)
        layout.setSpacing(10)

        header = QHBoxLayout()
        brand_icon = QLabel()
        pixmap = QPixmap(asset_path("appdv-icon-256.png"))
        if not pixmap.isNull():
            brand_icon.setPixmap(pixmap.scaled(44, 44, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        brand_title = QLabel("ApPdv · Frente de Caixa")
        brand_title.setObjectName("brandTitle")
        brand_box = QWidget()
        brand_box.setStyleSheet("background:palette(highlight); border-radius:9px;")
        brand_layout = QHBoxLayout(brand_box)
        brand_layout.setContentsMargins(8, 4, 14, 4)
        brand_layout.addWidget(brand_icon)
        brand_layout.addWidget(brand_title)
        header.addWidget(brand_box)

        self.company = QComboBox()
        self.company.setMinimumWidth(150)
        self.status = QLabel("Conectando")
        self.status.setObjectName("status")
        self.operator_label = QLabel(f"Atendente: {getattr(self.api, 'username', '—')}")
        self.operator_label.setObjectName("operator")
        self.clock_label = QLabel()
        self.clock_label.setObjectName("clock")
        header.addWidget(QLabel("Empresa"))
        header.addWidget(self.company)
        header.addStretch(1)
        header.addWidget(self.operator_label)
        header.addWidget(self.clock_label)
        header.addWidget(self.status)
        self.connection_label = QLabel("● Conectando")
        self.connection_label.setObjectName("connection")
        self.connection_label.setToolTip("Sincronização automática a cada 10 segundos.")
        header.addWidget(self.connection_label)
        # Aparece só quando o servidor anuncia uma versão mais nova do PDV.
        self.update_button = QPushButton("⬆ Atualizar ApPdv")
        self.update_button.setObjectName("updateButton")
        self.update_button.setStyleSheet("QPushButton#updateButton { background: #2e7d32; color: white; font-weight: 800; padding: 6px 14px; }")
        self.update_button.clicked.connect(self._update_app)
        self.update_button.hide()
        header.addWidget(self.update_button)
        self.update_info = None
        self.update_worker = None
        self.devices_button = QPushButton("Periféricos")
        self.devices_button.setToolTip("Gaveta de dinheiro, balança e etiqueta de balança deste computador.")
        self.devices_button.clicked.connect(self._configure_devices)
        header.addWidget(self.devices_button)
        self.logout_button = QPushButton("Sair")
        self.logout_button.setToolTip("Encerra a sessão deste operador e volta para a tela de login.")
        self.logout_button.clicked.connect(self._logout)
        header.addWidget(self.logout_button)
        layout.addLayout(header)
        # F11 alterna a tela cheia (útil para acessar outras janelas do Windows).
        QShortcut(QKeySequence(Qt.Key.Key_F11), self, activated=self._toggle_fullscreen)

        # Faixa de aviso da assinatura do ApPdv (suspensa / limite do plano).
        self.account_banner = QLabel()
        self.account_banner.setWordWrap(True)
        self.account_banner.hide()
        layout.addWidget(self.account_banner)

        self.product_banner = QLabel("Leia um código de barras ou pesquise um produto")
        self.product_banner.setObjectName("productName")
        layout.addWidget(self.product_banner)

        search = QHBoxLayout()
        self.query = QLineEdit()
        self.query.setPlaceholderText("Código, código de barras ou nome do produto")
        self.query.returnPressed.connect(self._add_by_code)
        add = QPushButton("Adicionar ao carrinho")
        add.setObjectName("primary")
        add.clicked.connect(self._add_by_code)
        search.addWidget(QLabel("Código / busca"))
        search.addWidget(self.query, 1)
        search.addWidget(add)
        layout.addLayout(search)

        work_area = QHBoxLayout()
        product_panel = QWidget()
        product_panel.setObjectName("panel")
        product_layout = QVBoxLayout(product_panel)
        product_layout.addWidget(QLabel("Consulta de estoque e preço"))
        detail_rows = QHBoxLayout()
        logo = QLabel()
        self.company_logo_label = logo
        logo_pixmap = QPixmap(asset_path("appdv-logo-web.png"))
        if not logo_pixmap.isNull():
            logo.setPixmap(logo_pixmap.scaled(170, 90, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
        logo.setAlignment(Qt.AlignmentFlag.AlignCenter)
        detail_rows.addWidget(logo, 1)
        facts = QVBoxLayout()
        self.detail_code = QLabel("Código: —")
        self.detail_quantity = QLabel("Quantidade no carrinho: —")
        self.detail_price = QLabel("Preço unitário: —")
        self.detail_line_total = QLabel("Preço total: —")
        self.detail_stock = QLabel("Saldo disponível: —")
        for label in (self.detail_code, self.detail_quantity, self.detail_price, self.detail_line_total, self.detail_stock):
            label.setObjectName("productValue")
            facts.addWidget(label)
        detail_rows.addLayout(facts, 2)
        product_layout.addLayout(detail_rows)

        self.catalog = QTableWidget(0, 6)
        self.catalog.setHorizontalHeaderLabels(["Código", "Produto", "Setor", "Endereço", "Preço", "Saldo"])
        self.catalog.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.catalog.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self.catalog.cellDoubleClicked.connect(self._add_selected)
        product_layout.addWidget(self.catalog, 1)
        work_area.addWidget(product_panel, 5)

        cart_panel = QWidget()
        cart_panel.setObjectName("panel")
        cart_layout = QVBoxLayout(cart_panel)
        cart_layout.addWidget(QLabel("Itens da venda"))
        self.cart_table = QTableWidget(0, 5)
        self.cart_table.setHorizontalHeaderLabels(["Produto", "Qtd.", "Preço", "Desconto", "Total"])
        self.cart_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self.cart_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        cart_layout.addWidget(self.cart_table, 1)
        cart_actions = QHBoxLayout()
        self.edit_cart_item = QPushButton("Quantidade")
        self.edit_cart_item.clicked.connect(self._edit_cart_item)
        self.remove_cart_item = QPushButton("Remover")
        self.remove_cart_item.clicked.connect(self._remove_cart_item)
        self.discount_cart_item = QPushButton("Desconto total (R$ / %)")
        self.discount_cart_item.clicked.connect(self._discount_cart_item)
        self.discount_cart_item.setEnabled(False)
        self.pending_button = QPushButton("Sincronização")
        self.pending_button.clicked.connect(self._show_pending)
        cart_actions.addWidget(self.pending_button)
        self.hold_cart = QPushButton("Suspender")
        self.hold_cart.clicked.connect(self._suspend_sale)
        self.resume_cart = QPushButton("Retomar")
        self.resume_cart.clicked.connect(self._resume_sale)
        for button in (self.edit_cart_item, self.remove_cart_item, self.discount_cart_item, self.hold_cart, self.resume_cart):
            cart_actions.addWidget(button)
        cart_layout.addLayout(cart_actions)
        work_area.addWidget(cart_panel, 7)
        layout.addLayout(work_area, 1)

        totals = QHBoxLayout()
        self.subtotal = QLabel("Subtotal: R$ 0,00")
        self.subtotal.setObjectName("subtotal")
        self.total = QLabel("TOTAL  R$ 0,00")
        self.total.setObjectName("total")
        totals.addWidget(self.subtotal, 1)
        totals.addWidget(self.total, 1)
        layout.addLayout(totals)

        actions = QHBoxLayout()
        self.pay = QPushButton("F2 · Finalizar venda")
        self.pay.setObjectName("primary")
        self.pay.clicked.connect(self._checkout)
        self.quote = QPushButton("F3 · Fazer / imprimir orçamento")
        self.quote.clicked.connect(self._print_quote)
        self.find_quote = QPushButton("Buscar orçamento")
        self.find_quote.clicked.connect(self._find_quote)
        self.web_order = QPushButton("Pedido via WhatsApp")
        self.web_order.clicked.connect(self._create_web_order)
        self.web_orders = QPushButton("Pedidos confirmados")
        self.web_orders.clicked.connect(self._review_web_orders)
        self.cash_move = QPushButton("Sangria / suprimento")
        self.cash_move.clicked.connect(self._cash_movement)
        self.close_cash = QPushButton("Fechar caixa")
        self.close_cash.clicked.connect(self._close_cash)
        self.cancel_sale = QPushButton("Cancelar venda")
        self.cancel_sale.clicked.connect(self._cancel_sale)
        self.open_cash_button = QPushButton("Abrir caixa")
        self.open_cash_button.clicked.connect(self._open_cash_mode)
        self.admin_button = QPushButton("Gestão da empresa")
        self.admin_button.clicked.connect(self._open_admin_panel)
        self.admin_button.setVisible(False)
        self.nfce_button = QPushButton("NFC-e da última venda")
        self.nfce_button.clicked.connect(self._nfce_last_sale)
        self.nfce_button.setVisible(False)
        self.nfce_offline_button = QPushButton("NFC-e das vendas offline")
        self.nfce_offline_button.clicked.connect(self._show_offline_nfce)
        self.nfce_offline_button.setVisible(False)
        self.password_button = QPushButton("Trocar senha")
        self.password_button.clicked.connect(self._change_password)
        self.last_sale_id = None
        for button in (self.pay, self.quote, self.find_quote, self.web_order, self.web_orders, self.cash_move, self.close_cash, self.cancel_sale, self.open_cash_button, self.nfce_button, self.nfce_offline_button, self.admin_button, self.password_button):
            actions.addWidget(button)
        layout.addLayout(actions)

        self.setCentralWidget(root)
        self._clock_timer = QTimer(self)
        self._clock_timer.timeout.connect(self._update_clock)
        self._clock_timer.start(1000)
        self._update_clock()

    def _select_company(self):
        try:
            try:
                companies = self.api.minhas_empresas()
                self.online = True
                try:
                    self.store.save_offline_companies(self.api.base_url, self.api.username, companies)
                except Exception:
                    pass
            except (requests.ConnectionError, requests.Timeout):
                companies = list(getattr(self.api, 'cached_companies', None) or [])
                if not companies:
                    raise
                self._set_online(False)
            for company in companies:
                self.company.addItem(company["nome"], company["id"])
                self.company_roles[str(company["id"])] = company.get("papel", "CAIXA")
            self.company.currentIndexChanged.connect(self._company_changed)
            if companies:
                self._company_changed(0)
            else:
                QMessageBox.warning(
                    self, "Sem acesso", "Sua conta não está vinculada a nenhuma empresa."
                )
        except Exception as exc:
            QMessageBox.critical(self, "Falha de conexão", str(exc))

    def _company_changed(self, index):
        if index < 0:
            return
        self.total_discount = None
        self.selected_customer = None
        self.loaded_quote = None
        self.checkout_payload = None
        self.tenant_id = str(self.company.currentData())
        self.tenant_role = self.company_roles.get(self.tenant_id, "CAIXA")
        self.discount_cart_item.setEnabled(True)
        self.admin_button.setVisible(self.tenant_role in ("ADMIN", "GERENTE"))
        self.api.selecionar_empresa(self.tenant_id)
        try:
            self.company_info = self.api.empresa_info()
            self.store.save_company(self.tenant_id, self.company_info)
        except Exception:
            self.company_info = self.store.company(self.tenant_id) or {"nome": self.company.currentText(), "logo_data_url": ""}
        self._update_company_logo()
        self._render_account_banner()
        self.cart.clear()
        self.cash_id = None
        if self.tenant_role in ('ADMIN','GERENTE'):
            mode,accepted=QInputDialog.getItem(self,'Modo de trabalho','Como deseja utilizar o ApPdv?', ['Gestão da empresa','Operar caixa'],0,False)
            if not accepted:return
            if mode=='Gestão da empresa':
                self.status.setText('Gestão · caixa fechado')
                self._load_catalog()
                QTimer.singleShot(0,self._open_admin_panel)
                return
        self._open_cash_mode()

    def _open_cash_mode(self):
        if not self.tenant_id:return
        if self.cash_id:
            QMessageBox.information(self,'Caixa','Seu caixa já está aberto.')
            return
        resumed = self._resume_cash()
        if resumed:
            self.cash_id = resumed
            self.status.setText("Caixa retomado" + (" · offline" if not self.online else ""))
        else:
            saldo, accepted = QInputDialog.getDouble(
                self, "Abertura do caixa", "Saldo inicial em dinheiro (R$):",
                0.00, 0.00, 10000000.00, 2,
            )
            if not accepted:
                return
            try:
                if not self.online:
                    raise requests.ConnectionError('offline')
                caixa = self.api.abrir_caixa(socket.gethostname(), saldo)
                self.cash_id = caixa["id"]
                self.status.setText("Caixa aberto · online")
            except (requests.ConnectionError, requests.Timeout):
                self._set_online(False)
                self.cash_id = self._open_cash_offline(saldo)
                self.status.setText("Caixa aberto · offline (sobe na próxima sincronização)")
            except Exception as exc:
                self.cash_id = None
                self.status.setText("Caixa indisponível")
                QMessageBox.warning(self, "Abertura de caixa", str(exc))
            if self.cash_id:
                self.store.set_current_cash(self.tenant_id, self.api.username, _cash_ref(self.cash_id))
        self._load_catalog()
        attempt = self.store.checkout_attempt(self.tenant_id, self.api.username)
        if attempt:
            self.checkout_payload = attempt['payload']
            self.sale_key = self.checkout_payload["idempotency_key"]
            self.selected_customer = attempt.get('cliente')
            self.loaded_quote = self.checkout_payload.get('orcamento')
            self.last_payments = self.checkout_payload['pagamentos']
            self.cart = {int(pk): {'produto': item['produto'], 'quantidade': Decimal(item['quantidade']), 'desconto': Decimal(item['desconto'])} for pk, item in attempt['cart'].items()}
            self.company.setEnabled(False)
            self._render_cart()
            QMessageBox.information(self, "Venda pendente recuperada", "Há uma tentativa de venda pendente deste operador. Clique em Finalizar para confirmar a mesma operação sem duplicar.")

    def _resume_cash(self):
        """Caixa aberto antes (reinício do PDV ou queda de internet) continua o mesmo."""
        ref = self.store.current_cash(self.tenant_id, self.api.username)
        cash = _cash_from_ref(ref) if isinstance(ref, str) else None
        if isinstance(cash, str):
            mapped = self.store.resolve_cash(self.tenant_id, cash[2:])
            return mapped or cash
        if cash and self.online:
            try:
                resumo = self.api.resumo_caixa(cash)
                if resumo.get('estado', 'ABERTO') != 'ABERTO':
                    raise ValueError('fechado')
            except (requests.ConnectionError, requests.Timeout):
                self._set_online(False)
            except Exception:
                self.store.set_current_cash(self.tenant_id, self.api.username, None)
                return None
        return cash

    def _open_cash_offline(self, saldo):
        local_id = str(uuid.uuid4())
        self.store.queue_cash_op(self.tenant_id, self.api.username, 'ABRIR', {
            'local_id': local_id, 'dispositivo': socket.gethostname(), 'saldo': str(Decimal(str(saldo)).quantize(Decimal('0.01'))),
            'aberto_em': datetime.now().isoformat(timespec='seconds')})
        return 'l:' + local_id

    def _cash_is_local(self):
        return isinstance(self.cash_id, str) and self.cash_id.startswith('l:')

    def _set_online(self, online, message=''):
        if online and not self.online:
            self.status.setText('Conexão restabelecida · sincronizando')
            if hasattr(self, 'update_button'):
                QTimer.singleShot(2000, self._check_version)
        if not online and self.online:
            self.offline_since = time.time()
        if online:
            self.offline_since = None
        self.online = online
        self._update_connection_label(message)

    def _update_connection_label(self, message=''):
        if not hasattr(self, 'connection_label'):
            return
        try:
            pendentes = self.store.pending_count(self.tenant_id, self.api.username) if self.tenant_id else 0
        except Exception:
            pendentes = 0
        if self.online:
            texto = '● Online' + (f' · {pendentes} pendente(s) enviando' if pendentes else '')
            cor = '#2e7d32' if not pendentes else '#b26a00'
        else:
            minutos = int((time.time() - (self.offline_since or time.time())) // 60)
            texto = f"● Offline há {minutos} min" if minutos else '● Offline'
            texto += f' · {pendentes} guardada(s) neste PC' if pendentes else ''
            if pendentes and minutos >= 20 * 60 and self.company_info.get('nfce_automatica'):
                texto += ' · ⚠ conecte o caixa: NFC-e devem ser transmitidas em até 24 h'
            cor = '#c62828'
        self.connection_label.setText(texto)
        self.connection_label.setStyleSheet(f'color: {cor}; font-weight: 700;')
        if message:
            self.connection_label.setToolTip(message)

    def _load_catalog(self):
        if not self.tenant_id:
            return
        try:
            if not self.online and not getattr(self, '_force_catalog', False):
                raise requests.ConnectionError('offline')
            self.products = self.api.produtos()
            self._set_online(True)
            self.store.replace_products(self.tenant_id, self.products)
            cursor = max((p.get('atualizado_em') or '' for p in self.products), default='')
            self.store.save_sync_state(self.tenant_id, cursor, time.time(), datetime.now().strftime('%Y-%m-%d'))
            self.status.setText("Catálogo atualizado · online")
        except Exception as exc:
            if codigo_erro(exc):
                self._account_notice(codigo_erro(exc), mensagem_assinatura(exc))
            self._set_online(False)
            self.products = self.store.list_products(self.tenant_id)
            self.status.setText("Offline · catálogo neste computador")
        self._render_catalog()
        self._sync_pending()

    def _render_catalog(self):
        self.catalog.setRowCount(len(self.products))
        for row, product in enumerate(self.products):
            values = [
                product.get("codigo", ""), product.get("nome", ""),
                product.get("setor", ""), product.get("endereco", ""),
                f"R$ {Decimal(str(product.get('preco_venda', 0))):.2f}",
                f"{product.get('estoque_atual', '0')} {product.get('unidade_estoque') or product.get('unidade', '')}",
            ]
            for col, value in enumerate(values):
                self.catalog.setItem(row, col, QTableWidgetItem(str(value)))
        self.catalog.resizeColumnsToContents()

    def _add_by_code(self):
        query = self.query.text().strip().lower()
        if not query:
            return
        etiqueta = perifericos.ler_etiqueta(query, self.perifericos)
        if etiqueta:
            product = perifericos.produto_da_etiqueta(self.products, etiqueta)
            if product is None:
                QMessageBox.information(self, "Etiqueta de balança", f"Nenhum produto com o código {etiqueta['codigo']} da etiqueta.")
                return
            try:
                quantity = perifericos.quantidade_da_etiqueta(product, etiqueta)
            except perifericos.ErroPeriferico as exc:
                QMessageBox.warning(self, "Etiqueta de balança", str(exc))
                return
            self._add_product(product, quantity)
            self.query.clear()
            return
        exact = next(
            (p for p in self.products if query in (
                str(p.get("codigo", "")).strip().lower(),
                str(p.get("codigo_barras", "")).strip().lower(),
            )),
            None,
        )
        matches = [exact] if exact else [
            p for p in self.products if query in str(p.get("nome", "")).lower()
            or query in str(p.get("codigo", "")).lower()
        ]
        if len(matches) == 1:
            self._add_product(matches[0])
            self.query.clear()
        elif matches:
            choices = [
                f"{p.get('codigo','')} · {p.get('nome','')} · "
                f"R$ {Decimal(str(p.get('preco_venda',0))):.2f} · saldo {p.get('estoque_atual',0)}"
                for p in matches[:100]
            ]
            selected, accepted = QInputDialog.getItem(
                self, "Selecionar produto", "Foram encontrados vários resultados:",
                choices, 0, False,
            )
            if accepted:
                self._add_product(matches[choices.index(selected)])
                self.query.clear()
        else:
            QMessageBox.information(
                self, "Produto não localizado", "Atualize o catálogo ou confira o código."
            )

    def _add_selected(self, row, _column):
        if row < len(self.products):
            self._add_product(self.products[row])

    def _add_product(self, product, increment=None):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Finalize a tentativa pendente antes de alterar o carrinho.")
            return
        if increment is None and perifericos.vende_por_peso(product) and perifericos.balanca_configurada(self.perifericos):
            increment = self._weigh(product)
            if increment is None:
                return
        product_id = int(product["id"])
        available = Decimal(str(product.get("estoque_atual", "0")))
        quantity = self.cart.get(product_id, {}).get("quantidade", Decimal("0")) + (increment or Decimal("1"))
        if quantity * Decimal(str(product.get("fator_conversao", "1"))) > available:
            QMessageBox.warning(
                self, "Estoque", "A quantidade excede o saldo disponível no último catálogo."
            )
            return
        prior_discount = self.cart.get(product_id, {}).get("desconto", Decimal("0"))
        self.cart[product_id] = {
            "produto": product, "quantidade": quantity, "desconto": prior_discount,
        }
        self._show_product(product)
        self._render_cart()

    def _suspend_sale(self):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Finalize a tentativa pendente antes de alterar o carrinho.")
            return
        if not self.cart or not self.tenant_id:
            QMessageBox.information(self, "Suspender venda", "O carrinho está vazio.")
            return
        label, accepted = QInputDialog.getText(
            self, "Suspender venda", "Identificação para localizar depois:",
            text=f"Venda {datetime.now().strftime('%H:%M')}",
        )
        if not accepted:
            return
        payload = {
            "cliente": self.selected_customer,
            "orcamento": self.loaded_quote,
            "items": [
                {
                    "produto": product_id, "quantidade": str(item["quantidade"]),
                    "desconto": str(item.get("desconto", Decimal("0"))),
                }
                for product_id, item in self.cart.items()
            ]
        }
        self.store.hold_sale(self.tenant_id, label.strip() or "Venda suspensa", payload)
        self.total_discount = None
        self.loaded_quote = None
        self.selected_customer = None
        self.cart.clear()
        self._render_cart()
        QMessageBox.information(self, "Venda suspensa", "O carrinho foi salvo neste computador.")

    def _resume_sale(self):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Finalize a tentativa pendente antes de alterar o carrinho.")
            return
        if not self.tenant_id:
            return
        held = self.store.held_sales(self.tenant_id)
        if not held:
            QMessageBox.information(self, "Retomar venda", "Não há vendas suspensas neste computador.")
            return
        choices = [f"{row[1]} · {row[3]}" for row in held]
        selected, accepted = QInputDialog.getItem(
            self, "Retomar venda", "Selecione um carrinho suspenso:", choices, 0, False
        )
        if not accepted:
            return
        sale_id, _label, raw_payload, _created = held[choices.index(selected)]
        payload = json.loads(raw_payload)
        product_map = {int(product["id"]): product for product in self.products}
        restored = {}
        for line in payload.get("items", []):
            product_id = int(line["produto"])
            product = product_map.get(product_id)
            if not product:
                QMessageBox.warning(
                    self, "Produto indisponível",
                    f"O produto {product_id} não está no catálogo em cache. Atualize o catálogo.",
                )
                return
            restored[product_id] = {
                "produto": product,
                "quantidade": Decimal(str(line["quantidade"])),
                "desconto": Decimal(str(line.get("desconto", "0"))),
            }
        if self.cart:
            decision = QMessageBox.question(
                self, "Carrinho em uso",
                "Deseja suspender o carrinho atual antes de retomar o selecionado?",
            )
            if decision != QMessageBox.StandardButton.Yes:
                return
            self._suspend_sale()
            if self.cart:
                return
        self.total_discount = None
        self.loaded_quote = payload.get("orcamento")
        self.selected_customer = payload.get("cliente")
        self.cart = restored
        self.store.remove_held_sale(sale_id, self.tenant_id)
        self._render_cart()

    def _edit_cart_item(self):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Finalize a tentativa pendente antes de alterar o carrinho.")
            return
        row = self.cart_table.currentRow()
        entries = list(self.cart.items())
        if row < 0 or row >= len(entries):
            QMessageBox.information(self, "Carrinho", "Selecione um item do carrinho.")
            return
        product_id, item = entries[row]
        product = item["produto"]
        available = Decimal(str(product.get("estoque_atual", "0"))) / Decimal(str(product.get("fator_conversao", "1")))
        quantity, accepted = QInputDialog.getDouble(
            self, "Alterar quantidade", product["nome"],
            float(item["quantidade"]), 0.001, float(available), 3,
        )
        if not accepted:
            return
        if Decimal(str(quantity)) > available:
            QMessageBox.warning(self, "Estoque", "A quantidade excede o saldo disponível.")
            return
        new_quantity = Decimal(str(quantity)).quantize(Decimal("0.001"))
        gross = (Decimal(str(product["preco_venda"])) * new_quantity).quantize(Decimal("0.01"))
        self.cart[product_id]["quantidade"] = new_quantity
        if self.cart[product_id].get("desconto", Decimal("0")) > gross:
            self.cart[product_id]["desconto"] = Decimal("0")
        self._show_product(product)
        self._render_cart()

    def _discount_cart_item(self):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Finalize a tentativa pendente antes de alterar o carrinho.")
            return
        if not self.cart:
            return
        mode, ok = QInputDialog.getItem(self, "Desconto no total", "Tipo de desconto:", ["R$", "%"], 0, False)
        if not ok:
            return
        gross = sum(((Decimal(str(item['produto']['preco_venda'])) * item['quantidade']).quantize(Decimal('.01')) for item in self.cart.values()), Decimal('0'))
        value, ok = QInputDialog.getDouble(self, "Desconto no total", "Percentual (%):" if mode == '%' else "Valor do desconto (R$):", 0, 0, 100 if mode == '%' else float(gross), 2)
        if not ok:
            return
        previous_mode = self.total_discount
        previous_values = [item.get('desconto', Decimal('0')) for item in self.cart.values()]
        self.total_discount = (mode, Decimal(str(value)))
        self._render_cart()
        if not self._ensure_discount_approval(self.sale_key, self._cart_lines()):
            self.total_discount = previous_mode
            for item, discount in zip(self.cart.values(), previous_values):
                item['desconto'] = discount
            self._render_cart()
            return
        # A conversão exigirá salvar novo orçamento se suas condições forem alteradas.
        self._render_cart()

    def _remove_cart_item(self):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Finalize a tentativa pendente antes de alterar o carrinho.")
            return
        row = self.cart_table.currentRow()
        entries = list(self.cart)
        if row < 0 or row >= len(entries):
            QMessageBox.information(self, "Carrinho", "Selecione um item do carrinho.")
            return
        self.cart.pop(entries[row], None)
        self._render_cart()

    def _render_cart(self):
        rows = list(self.cart.values())
        if self.total_discount and rows:
            gross_values = [(Decimal(str(item['produto']['preco_venda'])) * item['quantidade']).quantize(Decimal('.01')) for item in rows]
            mode, value = self.total_discount
            if mode == 'R$':
                value = min(value, sum(gross_values, Decimal('0')))
            for item, discount in zip(rows, distribute_discount(gross_values, mode, value)):
                item['desconto'] = discount
        self.cart_table.setRowCount(len(rows))
        total = Decimal("0")
        for row, item in enumerate(rows):
            product, quantity = item["produto"], item["quantidade"]
            price = Decimal(str(product["preco_venda"]))
            discount = Decimal(str(item.get("desconto", "0")))
            line_total = (quantity * price - discount).quantize(Decimal("0.01"))
            total += line_total
            values = [
                product["nome"], str(quantity), f"R$ {price:.2f}",
                f"R$ {discount:.2f}", f"R$ {line_total:.2f}",
            ]
            for col, value in enumerate(values):
                self.cart_table.setItem(row, col, QTableWidgetItem(str(value)))
        gross = sum(((Decimal(str(item['produto']['preco_venda'])) * item['quantidade']).quantize(Decimal('.01')) for item in rows), Decimal('0'))
        self.subtotal.setText(f"Subtotal: R$ {gross:.2f} · Desconto: R$ {gross - total:.2f}")
        self.total.setText(f"Total: R$ {total:.2f}")

    def _update_clock(self):
        self.clock_label.setText(datetime.now().strftime("%H:%M:%S  |  %d/%m/%Y"))

    def _show_product(self, product):
        self.current_product = product
        product_id = int(product["id"])
        cart_item = self.cart.get(product_id, {})
        quantity = cart_item.get("quantidade", Decimal("0"))
        discount = cart_item.get("desconto", Decimal("0"))
        price = Decimal(str(product.get("preco_venda", "0")))
        line_total = (quantity * price - discount).quantize(Decimal("0.01"))
        self.product_banner.setText(str(product.get("nome", "Produto")))
        self.detail_code.setText(f"Código: {product.get('codigo', '—')} · EAN: {product.get('codigo_barras', '—')}")
        self.detail_quantity.setText(f"Quantidade no carrinho: {quantity if quantity else '—'} {product.get('unidade', '')}")
        self.detail_price.setText(f"Preço unitário: R$ {price:.2f}")
        self.detail_line_total.setText(f"Preço total: R$ {line_total:.2f}" if quantity else "Preço total: —")
        stock_unit = product.get("unidade_estoque") or product.get("unidade", "")
        factor = Decimal(str(product.get("fator_conversao", "1")))
        conversion = f" · 1 {product.get('unidade', '')} = {factor.normalize():g} {stock_unit}" if factor != 1 or stock_unit != product.get("unidade", "") else ""
        self.detail_stock.setText(
            f"Saldo disponível: {product.get('estoque_atual', 0)} {stock_unit}{conversion}  ·  "
            f"{product.get('setor', 'Sem setor')} / {product.get('endereco', 'Sem endereço')}"
        )

    def _open_admin_panel(self):
        if self.tenant_role not in ("ADMIN", "GERENTE"):
            QMessageBox.warning(self, "Acesso negado", "A área administrativa exige perfil autorizado.")
            return
        from app.integrated_management import ManagementDialog
        dialog=ManagementDialog(self.api,self.tenant_id,self.company.currentText(),self.tenant_role,self)
        self.hide()
        try:dialog.exec()
        finally:
            dialog.deleteLater()
            self.show()
            try:
                self.company_info=self.api.empresa_info()
                self.store.save_company(self.tenant_id,self.company_info)
                self._update_company_logo()
            except (requests.RequestException, ValueError):
                pass
            self._load_catalog()

    def _preview_document(self,path):
        from app.integrated_management import DocumentPreviewDialog
        dialog=DocumentPreviewDialog(path,self)
        dialog.exec();dialog.deleteLater()

    def _identify_customer(self):
        cpf, accepted = QInputDialog.getText(self, "Identificar cliente", "CPF do cliente:",
            text=(self.selected_customer or {}).get("documento", ""))
        if not accepted:
            return None
        try:
            cpf = normalize_cpf(cpf.strip())
            offline = False
            try:
                if not self.online:
                    raise requests.ConnectionError('offline')  # não espera o tempo limite a cada cliente
                customer = self.api.cliente_cpf(cpf)
                self._set_online(True)
            except (requests.ConnectionError, requests.Timeout):
                offline = True
                self._set_online(False)
                customer = self.store.customer(self.tenant_id, cpf)
            if customer:
                if QMessageBox.question(self, "Cliente encontrado", f"Utilizar o cadastro de {customer['nome']}?" + (" (cache local)" if offline else "")) != QMessageBox.StandardButton.Yes:
                    return None
            else:
                name, accepted = QInputDialog.getText(self, "Novo cliente", "CPF não cadastrado. Nome completo:" + (" (cadastro local pendente)" if offline else ""))
                if not accepted or not name.strip():
                    return None
                phone, accepted = QInputDialog.getText(self, "Novo cliente", "Telefone (opcional):")
                if not accepted:
                    return None
                customer = {'id': None, 'nome': name.strip(), 'documento': cpf, 'telefone': phone.strip(), 'limite_credito': '0', 'offline': True}
                if not offline:
                    try:
                        customer = self.api.cadastrar_cliente_cpf(cpf, name.strip(), phone.strip())
                    except (requests.ConnectionError, requests.Timeout):
                        self.online = False
            self.store.save_customer(self.tenant_id, customer)
            self.selected_customer = customer
            return customer
        except Exception as exc:
            QMessageBox.warning(self, "Cliente", str(exc))
            return None

    def _show_saved_quote(self, quote):
        folder = Path(self.store.path).parent / "orcamentos"
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / f"orcamento-{quote['id']}.html"
        path.write_text(quote_html(quote, self.company_info, asset_path("appdv-logo-web.png")), encoding="utf-8")
        self._preview_document(path)

    def _print_quote(self):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Finalize a tentativa pendente antes de alterar o carrinho.")
            return
        if not self.cart:
            QMessageBox.information(self, "Orçamento", "Adicione produtos antes de salvar o orçamento.")
            return
        customer = self._identify_customer()
        if not customer:
            return
        validity, accepted = QInputDialog.getInt(self, "Validade", "Validade em dias:", 7, 1, 90)
        if not accepted:
            return
        from datetime import timedelta
        payload = {"cliente": customer['id'], "validade": (datetime.now().date() + timedelta(days=validity)).isoformat(),
            "itens": [{"produto": pk, "quantidade": str(item['quantidade']), "desconto": str(item.get('desconto', '0'))} for pk, item in self.cart.items()]}
        signature = json.dumps(payload, sort_keys=True)
        if not self.quote_save_key or self.quote_save_key[0] != signature:
            self.quote_save_key = (signature, str(uuid.uuid4()))
        payload['chave'] = self.quote_save_key[1]
        if not self._ensure_discount_approval(payload['chave'], payload['itens']):
            return
        if self.discount_approval:
            payload['autorizacao_desconto'] = self.discount_approval[1]
        try:
            quote = self.api.salvar_orcamento(payload)
            self.loaded_quote = quote["id"]
            self._show_saved_quote(quote)
            QMessageBox.information(self, "Orçamento salvo", f"Orçamento nº {quote['id']} salvo no sistema. Pesquise pelo número ou CPF.")
        except Exception as exc:
            QMessageBox.warning(self, "Orçamento", f"Não foi possível salvar/imprimir. Tente novamente; a tentativa utiliza a mesma chave para evitar duplicação.\n{exc}")

    def _find_quote(self):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Conclua a tentativa de venda antes de buscar outro orçamento.")
            return
        kind, ok = QInputDialog.getItem(self, "Buscar orçamento", "Pesquisar por:", ["Número", "CPF"], 0, False)
        if not ok:
            return
        query, ok = QInputDialog.getText(self, "Buscar orçamento", kind + ":")
        if not ok or not query.strip():
            return
        try:
            quotes = self.api.buscar_orcamentos(query.strip(), 'cpf' if kind == 'CPF' else 'numero')
            if not quotes:
                QMessageBox.information(self, "Orçamentos", "Nenhum orçamento encontrado nesta empresa.")
                return
            labels = [f"#{q['id']} · {q['cliente']['nome']} · R$ {q['total']} · {q['estado']} · até {q['validade']}" for q in quotes]
            choice, ok = QInputDialog.getItem(self, "Orçamentos", "Selecione:", labels, 0, False)
            if not ok:
                return
            quote = quotes[labels.index(choice)]
            action, ok = QInputDialog.getItem(self, "Orçamento", "Ação:", ['Imprimir novamente', 'Carregar para venda'], 0, False)
            if not ok:
                return
            if action == 'Imprimir novamente':
                self._show_saved_quote(quote)
                return
            if quote['estado'] != 'ABERTO':
                QMessageBox.warning(self, "Orçamento", "Somente orçamentos abertos e dentro da validade podem ser convertidos.")
                return
            if self.cart and QMessageBox.question(self, "Substituir carrinho", "Substituir os itens atuais pelos itens do orçamento?") != QMessageBox.StandardButton.Yes:
                return
            products = self.api.produtos()
            products = products.get('results', []) if isinstance(products, dict) else products
            catalog = {int(product['id']): product for product in products}
            cart, changed = {}, False
            for item in quote['itens']:
                product = catalog.get(int(item['produto']))
                if not product:
                    raise ValueError('Há produto indisponível no orçamento. Atualize o cadastro antes de converter.')
                changed = changed or Decimal(str(product['preco_venda'])) != Decimal(item['preco_venda'])
                cart[int(item['produto'])] = {'produto': product, 'quantidade': Decimal(item['quantidade']), 'desconto': Decimal(item['desconto'])}
            if changed and QMessageBox.question(self, "Preços atualizados", "Os preços mudaram desde o orçamento. Carregar os preços atuais para conferência antes do pagamento?") != QMessageBox.StandardButton.Yes:
                return
            self.total_discount = None
            self.cart = cart
            self.selected_customer = quote['cliente']
            self.loaded_quote = quote['id']
            self._render_cart()
            self.status.setText(f"Orçamento #{quote['id']} · {quote['cliente']['nome']} · confira e finalize com F2")
        except Exception as exc:
            QMessageBox.warning(self, "Orçamento", str(exc))

    def _checkout(self):
        if self.tenant_id and self.suspensao.travado(self.tenant_id):
            QMessageBox.critical(self, "Assinatura suspensa",
                                 "O caixa está bloqueado porque a mensalidade do ApPdv não foi paga. "
                                 "Peça ao administrador para pagar em Assinatura do ApPdv; o caixa libera sozinho em seguida.")
            return
        if self.checkout_payload:
            self._submit_checkout(self.checkout_payload)
            return
        if not self.cash_id:
            QMessageBox.warning(self, "Caixa", "Abra o caixa antes de vender.")
            return
        if not self.cart:
            return
        for item in self.cart.values():
            product = item['produto']
            if item['quantidade'] * Decimal(str(product.get('fator_conversao', '1'))) > Decimal(str(product.get('estoque_atual', '0'))):
                QMessageBox.warning(self, 'Estoque local', f"Quantidade acima do saldo conhecido de {product['nome']}.")
                return
        total = sum(
            ((Decimal(str(item["produto"]["preco_venda"])) * item["quantidade"]).quantize(Decimal("0.01"))
             - Decimal(str(item.get("desconto", "0")))
             for item in self.cart.values()),
            Decimal("0"),
        ).quantize(Decimal("0.01"))
        customer = self._identify_customer()
        if not customer:
            return
        customer_id = customer['id']
        dialog = PaymentDialog(total, customer, self)
        if self.online and self.company_info.get('pix_configurado'):
            dialog.configure_pix(self.api)
        if self.online and self.company_info.get('point_configurado'):
            dialog.configure_point(self.api)
        def change_discount():
            self._discount_cart_item()
            gross = sum(((Decimal(str(item['produto']['preco_venda'])) * item['quantidade']).quantize(Decimal('.01')) for item in self.cart.values()), Decimal('0'))
            discount = sum((Decimal(str(item.get('desconto', '0'))) for item in self.cart.values()), Decimal('0'))
            return gross, discount
        dialog.configure_discount(change_discount, True)
        gross = sum(((Decimal(str(i['produto']['preco_venda']))*i['quantidade']).quantize(Decimal('.01')) for i in self.cart.values()),Decimal('0'))
        manual = sum((Decimal(str(i.get('desconto','0'))) for i in self.cart.values()),Decimal('0'))
        self.active_automatic_discount = Decimal('0')
        def policy_discount(value, automatic):
            self.total_discount = None
            weights = [(Decimal(str(i['produto']['preco_venda']))*i['quantidade']).quantize(Decimal('.01')) for i in self.cart.values()]
            for i,d in zip(self.cart.values(),distribute_discount(weights,'R$',value)):
                i['desconto'] = d
            self.active_automatic_discount = automatic
            self._render_cart()
        dialog.configure_policy(self.company_info.get('politica_desconto',{}),gross,manual,policy_discount)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        payments, credit = dialog.payments, dialog.credit
        total = dialog.total
        self.last_payments = payments
        key = self.sale_key
        payload = {
            "idempotency_key": key,
            "caixa": None if self._cash_is_local() else self.cash_id,
            "observacao": "",
            "cliente": customer_id,
            "operador_local": self.api.username,
            "credito": str(credit),
            "itens": [
                {
                    "produto": product_id, "quantidade": str(item["quantidade"]),
                    "desconto": str(item.get("desconto", Decimal("0"))),
                }
                for product_id, item in self.cart.items()
            ],
            "pagamentos": payments,
        }
        if self._cash_is_local():
            payload['caixa_local'] = self.cash_id[2:]
        if customer.get('offline'):
            payload['cliente_offline'] = customer
        if credit > 0 and not self.online and not self._offline_credit_ok(customer, credit):
            return
        if not self._ensure_discount_approval(key, payload['itens'], allow_auto=True):
            return
        if self.discount_approval:
            payload['autorizacao_desconto'] = self.discount_approval[1]
        for line in payload['itens']:
            line['preco_esperado'] = str(self.cart[line['produto']]['produto']['preco_venda'])
        if self.loaded_quote:
            payload['orcamento'] = self.loaded_quote
            payload['total_confirmado'] = str(total)
        self.store.save_checkout_attempt(self.tenant_id, self.api.username, {
            'payload': payload, 'cliente': self.selected_customer,
            'cart': {str(pk): {'produto': item['produto'], 'quantidade': str(item['quantidade']), 'desconto': str(item.get('desconto', '0'))} for pk, item in self.cart.items()}})
        self.checkout_payload = payload
        self.company.setEnabled(False)
        self._submit_checkout(payload)

    def _offline_credit_ok(self, customer, credit):
        """Sem internet, a prazo só até o limite disponível conhecido na última sincronização."""
        cached = (self.store.customer(self.tenant_id, customer.get('documento', '')) or {}) if customer.get('documento') else {}
        if not customer.get('id') or 'limite_disponivel' not in cached:
            QMessageBox.warning(self, "Venda a prazo", "Sem internet, a venda a prazo só é possível para clientes já sincronizados neste computador.")
            return False
        disponivel = Decimal(str(cached['limite_disponivel']))
        if Decimal(str(credit)) > disponivel:
            QMessageBox.warning(self, "Venda a prazo", f"Sem internet, o limite disponível conhecido é R$ {disponivel:.2f}.")
            return False
        return True

    def _submit_checkout(self, payload):
        try:
            if not self.online or payload.get('caixa_local'):
                raise requests.ConnectionError('offline')
            if self.tenant_id and self.suspensao.dias_restantes(self.tenant_id) is not None:
                # Assinatura suspensa (dentro da tolerância): a venda fica guardada neste PC.
                raise requests.ConnectionError('assinatura suspensa')
            if payload.get('cliente_offline'):
                local = payload['cliente_offline']
                customer = self.api.cadastrar_cliente_cpf(local['documento'], local['nome'], local.get('telefone', ''))
                payload['cliente'] = customer['id']
                self.store.save_customer(self.tenant_id, customer)
            response = self.api.registrar_venda(payload)
            receipt = self._build_receipt(response["id"])
            receipt_path = self.store.save_receipt(response["id"], receipt)
            box = QMessageBox(self)
            box.setWindowTitle("Venda concluída")
            box.setText(f"Venda #{response['id']} registrada. Cupom interno salvo.")
            nfce = response.get("nfce") or {}
            self.last_sale_id = response["id"]
            self.nfce_button.setVisible(bool(self.company_info.get('nfce_configurada')))
            details = str(receipt_path)
            if nfce:
                details += f"\nNFC-e: {nfce.get('estado_texto', '')} {nfce.get('mensagem', '')}".rstrip()
            box.setInformativeText(details)
            open_button = box.addButton("Abrir cupom", QMessageBox.ButtonRole.AcceptRole)
            danfe_button = box.addButton("Imprimir NFC-e", QMessageBox.ButtonRole.ActionRole) if nfce.get("danfe_url") else None
            emit_button = None
            if self.company_info.get('nfce_configurada') and not nfce.get("danfe_url"):
                emit_button = box.addButton("Emitir NFC-e", QMessageBox.ButtonRole.ActionRole)
            box.addButton("Fechar", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() == open_button:
                self._preview_document(receipt_path)
            elif danfe_button is not None and box.clickedButton() == danfe_button:
                self._open_danfe(nfce["danfe_url"])
            elif emit_button is not None and box.clickedButton() == emit_button:
                self._nfce_last_sale()
            self._open_drawer_for_sale(payload)
            self.store.clear_checkout_attempt(self.tenant_id, self.api.username)
            self.checkout_payload = None
            self.sale_key = str(uuid.uuid4())
            self.discount_approval = None
            self.company.setEnabled(True)
            self.total_discount = None
            self.loaded_quote = None
            self.selected_customer = None
            self.cart.clear()
            self._render_cart()
            self._load_catalog()
        except (requests.exceptions.ConnectionError, requests.exceptions.Timeout):
            self._set_online(False)
            credit = Decimal(payload.get('credito', '0'))
            if credit > 0:
                customer = self.selected_customer or {}
                if not self._offline_credit_ok(customer, credit):
                    return
                cached = self.store.customer(self.tenant_id, customer['documento'])
                cached['limite_disponivel'] = str(Decimal(str(cached['limite_disponivel'])) - credit)
                self.store.save_customer(self.tenant_id, cached)
            self.store.queue_sale(self.tenant_id, payload, "Aguardando conexão")
            self._open_drawer_for_sale(payload)
            path = self.store.save_receipt('PENDENTE-' + payload['idempotency_key'], self._build_receipt('PENDENTE — ' + payload['idempotency_key']))
            # Local quantities are provisional; the server validates again on sync.
            for line in payload['itens']:
                for product in self.products:
                    if int(product['id']) == int(line['produto']):
                        product['estoque_atual'] = str(max(Decimal('0'), Decimal(str(product['estoque_atual'])) - Decimal(line['quantidade']) * Decimal(str(product.get('fator_conversao', '1')))))
            self.store.save_products(self.tenant_id, self.products)
            self.store.clear_checkout_attempt(self.tenant_id, self.api.username)
            self.checkout_payload = None
            self.company.setEnabled(True)
            self.sale_key = str(uuid.uuid4())
            self.discount_approval = None
            self.total_discount = None
            self.loaded_quote = None
            self.selected_customer = None
            self.cart.clear()
            self._render_cart()
            self._render_catalog()
            self.status.setText('Offline · venda salva localmente · aguardando sincronização')
            self._update_connection_label()
            QMessageBox.information(self, "Venda registrada localmente", f"Comprovante provisório: {path}\nA sincronização é automática quando a conexão voltar. Divergências ficarão pendentes de revisão.")
        except requests.HTTPError as exc:
            if codigo_erro(exc) == 'assinatura_suspensa':
                self._account_notice('assinatura_suspensa', mensagem_assinatura(exc))
                if not self.suspensao.travado(self.tenant_id):
                    self._submit_checkout(payload)
                    return
            if exc.response is not None and 400 <= exc.response.status_code < 500:
                self.store.clear_checkout_attempt(self.tenant_id, self.api.username)
                self.checkout_payload = None
                self.company.setEnabled(True)
            QMessageBox.critical(self, "Venda recusada", str(exc))
        except Exception as exc:
            QMessageBox.critical(self, "Confirmação pendente", "Mantenha a tentativa e clique em Finalizar novamente. " + str(exc))

    # ------------------------------------------------------------------ NFC-e
    def _open_danfe(self, url):
        target = QUrl(url)
        if target.scheme() == "https" and target.host() in ("api.focusnfe.com.br", "homologacao.focusnfe.com.br"):
            QDesktopServices.openUrl(target)
        else:
            QMessageBox.warning(self, "NFC-e", "Endereço do DANFE inesperado; abra pela Central fiscal.")

    def _nfce_last_sale(self):
        if not self.last_sale_id:
            QMessageBox.information(self, "NFC-e", "Finalize uma venda primeiro.")
            return
        try:
            data = self.api.nfce_emitir(self.last_sale_id).get("nfce") or {}
        except requests.RequestException as exc:
            QMessageBox.warning(self, "NFC-e não emitida", str(exc))
            return
        if data.get("danfe_url"):
            self._open_danfe(data["danfe_url"])
        else:
            QMessageBox.information(self, "NFC-e", f"Venda #{self.last_sale_id}: {data.get('estado_texto', '')}\n{data.get('mensagem', '')}")

    # ------------------------------------------------------------- conta e versão
    def _change_password(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("Trocar senha")
        form = QFormLayout(dialog)
        current, new, repeat = QLineEdit(), QLineEdit(), QLineEdit()
        for field in (current, new, repeat):
            field.setEchoMode(QLineEdit.EchoMode.Password)
        form.addRow("Senha atual", current)
        form.addRow("Nova senha (mín. 10 caracteres)", new)
        form.addRow("Repita a nova senha", repeat)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        form.addRow(buttons)
        try:
            if dialog.exec() != QDialog.DialogCode.Accepted:
                return
            if new.text() != repeat.text():
                QMessageBox.warning(self, "Trocar senha", "A confirmação não confere com a nova senha.")
                return
            self.api.alterar_senha(current.text(), new.text())
            QMessageBox.information(self, "Trocar senha", "Senha alterada. Use a nova senha no próximo acesso, aqui e no painel.")
        except requests.RequestException as exc:
            QMessageBox.warning(self, "Senha não alterada", str(exc))
        finally:
            for field in (current, new, repeat):
                field.clear()

    def _check_version(self):
        if not self.online:
            return
        try:
            data = self.api.versao_pdv()
        except Exception:
            return
        nova = parse_version(VERSION) < parse_version(data.get("versao_atual", "0"))
        self.update_info = data if nova else None
        self.update_button.setVisible(nova)
        if nova:
            self.update_button.setToolTip(f"Versão {data.get('versao_atual')} disponível (esta é a {VERSION}). Clique para baixar e instalar.")
        if parse_version(VERSION) < parse_version(data.get("versao_minima", "0")):
            link = data.get("download_url") or "o link enviado pelo administrador"
            QMessageBox.warning(self, "Atualize o ApPdv",
                                f"Esta instalação ({VERSION}) está abaixo da versão mínima ({data.get('versao_minima')}). "
                                f"Baixe o instalador novo em {link} antes de continuar vendendo.")
        elif parse_version(VERSION) < parse_version(data.get("versao_atual", "0")):
            self.status.setText(f"Nova versão do ApPdv disponível ({data.get('versao_atual')}).")

    def _update_app(self):
        info = self.update_info or {}
        versao = info.get("versao_atual", "")
        if not versao:
            return
        if not updater.instalado() or not info.get("instalador_url"):
            QMessageBox.information(self, "Atualizar ApPdv",
                                    f"A versão {versao} está disponível. Esta cópia não foi instalada pelo instalador "
                                    "(versão portátil), então o download abre no navegador: substitua a pasta pelos arquivos novos.")
            QDesktopServices.openUrl(QUrl(info.get("download_url") or "https://github.com/julicorlando/appdv/releases/latest"))
            return
        if self.checkout_payload:
            QMessageBox.warning(self, "Atualizar ApPdv", "Confirme a venda pendente antes de atualizar.")
            return
        aviso = (f"Baixar e instalar o ApPdv {versao}?\n\nO programa fecha durante a instalação (cerca de 1 minuto) e abre "
                 "sozinho no final. Vendas guardadas neste computador e o caixa aberto são mantidos.")
        if QMessageBox.question(self, "Atualizar ApPdv", aviso) != QMessageBox.StandardButton.Yes:
            return
        progresso = QProgressDialog("Baixando a atualização…", "Cancelar", 0, 100, self)
        progresso.setWindowTitle("Atualizar ApPdv")
        progresso.setMinimumDuration(0)
        self.update_worker = updater.DownloadWorker(info["instalador_url"], info.get("sha256_url", ""), versao,
                                                    servidor=getattr(self.api, "base_url", ""), parent=self)

        def avancou(recebido, total):
            if total:
                progresso.setValue(int(recebido * 100 / total))
                progresso.setLabelText(f"Baixando a atualização… {recebido // 1048576} de {total // 1048576} MB")

        def falhou(mensagem):
            progresso.close()
            QMessageBox.warning(self, "Atualizar ApPdv", f"Não foi possível atualizar agora: {mensagem}")

        def baixou(caminho):
            progresso.close()
            self._install_update(caminho)

        progresso.canceled.connect(lambda: setattr(self.update_worker, "cancelado", True))
        self.update_worker.progress.connect(avancou)
        self.update_worker.failed.connect(falhou)
        self.update_worker.done.connect(baixou)
        self.update_worker.start()

    def _install_update(self, caminho):
        """Termina a sincronização, inicia o instalador e fecha o ApPdv (o instalador o reabre)."""
        self.sync_timer.stop()
        self.update_timer.stop()
        if self.sync_worker and self.sync_worker.isRunning():
            self.sync_worker.wait(15000)
        try:
            copia = updater.backup_dados_locais(self.store.path)
            self.status.setText(f"Cópia de segurança dos dados locais: {copia.name}")
        except Exception as exc:  # noqa: BLE001
            resposta = QMessageBox.question(self, "Atualizar ApPdv",
                                            f"Não consegui copiar os dados locais antes de atualizar ({exc}). Atualizar mesmo assim?")
            if resposta != QMessageBox.StandardButton.Yes:
                self.sync_timer.start(SYNC_INTERVAL_MS)
                return
        try:
            updater.iniciar_instalador(caminho)
        except OSError as exc:
            QMessageBox.warning(self, "Atualizar ApPdv", f"Não foi possível iniciar o instalador: {exc}")
            self.sync_timer.start(SYNC_INTERVAL_MS)
            return
        self.logout_requested = False
        self.close()

    def _create_web_order(self):
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Finalize a tentativa pendente antes de alterar o carrinho.")
            return
        if not self.cart:
            QMessageBox.information(self, "Carrinho vazio", "Adicione produtos antes de criar o pedido.")
            return
        if any(item.get("desconto", Decimal("0")) > 0 for item in self.cart.values()):
            QMessageBox.warning(
                self, "Desconto",
                "Pedidos enviados pelo WhatsApp ainda não aceitam descontos. Remova os descontos antes de criar o pedido.",
            )
            return
        nome, ok = QInputDialog.getText(self, "Pedido via WhatsApp", "Nome do cliente:")
        if not ok or not nome.strip():
            return
        telefone, ok = QInputDialog.getText(
            self, "Pedido via WhatsApp", "WhatsApp com DDD (ex.: 81999998888):"
        )
        telefone = re.sub(r"\D", "", telefone)
        if not ok or len(telefone) < 10:
            QMessageBox.warning(self, "Telefone inválido", "Informe um número com DDD.")
            return
        if len(telefone) in (10, 11):
            telefone = "55" + telefone
        endereco_entrega, ok = QInputDialog.getText(
            self, "Entrega", "Endereço de entrega (opcional):"
        )
        if not ok:
            return
        entrega_data, ok = QInputDialog.getText(
            self, "Entrega", "Data desejada (AAAA-MM-DD; opcional):"
        )
        if not ok:
            return
        itens = [
            {"produto": product_id, "quantidade": str(item["quantidade"])}
            for product_id, item in self.cart.items()
        ]
        try:
            pedido = self.api.criar_pedido_web(
                nome.strip(), telefone, itens, endereco_entrega.strip(), entrega_data.strip()
            )
            total = Decimal(str(pedido["total"]))
            frete = Decimal(str(pedido.get("frete", "0")))
            resumo = "\n".join(
                f"• {item['quantidade']} x {item['produto']['nome']}"
                for item in self.cart.values()
            )
            mensagem = (
                f"Olá, {nome.strip()}! Seu pedido #{pedido['id']} da {self.company.currentText()}:"
                f"\n{resumo}\nFrete: R$ {frete:.2f}\nTotal: R$ {total:.2f}\n"
                f"Confira e confirme pelo link: {pedido['public_url']}"
            )
            from urllib.parse import quote
            link_whatsapp = f"https://wa.me/{telefone}?text={quote(mensagem)}"
            QApplication.clipboard().setText(mensagem)
            QMessageBox.information(self, "Mensagem do pedido", "A mensagem com o link do pedido foi copiada. Cole no canal de atendimento do cliente quando desejar enviar.")
            self.cart.clear()
            self._render_cart()
            QMessageBox.information(
                self, "Pedido criado",
                f"Pedido #{pedido['id']} criado. A mensagem está disponível na área de transferência. "
                "O aplicativo não abre um navegador externo."
            )
        except Exception as exc:
            QMessageBox.critical(self, "Não foi possível criar o pedido", str(exc))

    def _build_receipt(self, sale_id):
        def data_uri(path):
            try:
                raw = Path(path).read_bytes()
                encoded = base64.b64encode(raw).decode("ascii")
                return f"data:image/png;base64,{encoded}"
            except OSError:
                return ""

        system_logo = data_uri(asset_path("appdv-icon-256.png"))
        company_logo = self.company_info.get("logo_data_url", "")
        company_name = html.escape(self.company_info.get("nome") or self.company.currentText())
        cnpj = html.escape(self.company_info.get("cnpj") or "")
        rows = []
        total = Decimal("0")
        for product_id, item in self.cart.items():
            product = item["produto"]
            quantity = item["quantidade"]
            price = Decimal(str(product["preco_venda"]))
            discount = Decimal(str(item.get("desconto", "0")))
            line_total = (quantity * price - discount).quantize(Decimal("0.01"))
            total += line_total
            rows.append(
                f"<tr><td><b>{html.escape(str(product['codigo']))}</b> "
                f"{html.escape(str(product['nome']))}<br>"
                f"<small>{quantity} x R$ {price:.2f} · desconto R$ {discount:.2f}</small></td>"
                f"<td class='right'>R$ {line_total:.2f}</td></tr>"
            )
        system_img = f"<img class='system-logo' src='{system_logo}' alt='ApPdv'>" if system_logo else ""
        company_img = f"<img class='company-logo' src='{company_logo}' alt='Logo {company_name}'>" if company_logo else ""
        identity = [self.company_info.get("razao_social"), "CNPJ: " + cnpj if cnpj else "",
                    self.company_info.get("inscricao_estadual"), self.company_info.get("endereco_documento"),
                    self.company_info.get("telefone"), self.company_info.get("email")]
        tax_id = "".join(f"<div>{html.escape(str(value))}</div>" for value in identity if value)
        if self.selected_customer:
            tax_id += "<div>Cliente: " + html.escape(self.selected_customer['nome']) + " · CPF: " + html.escape(self.selected_customer.get('documento', '')) + "</div>"
        payment_labels = {
            "DINHEIRO": "Dinheiro", "PIX": "PIX",
            "CARTAO": "Cartão", "OUTRO": "Outro",
        }
        payment_text = ", ".join(
            f"{p.get('referencia_externa') or payment_labels.get(p['meio'], p['meio'])}: R$ {Decimal(str(p['valor'])):.2f}"
            for p in self.last_payments
        )
        change = sum((Decimal(str(p.get("troco", "0"))) for p in self.last_payments), Decimal("0"))
        pending_notice = "<h2>VENDA LOCAL PENDENTE DE SINCRONIZAÇÃO</h2>" if str(sale_id).startswith('PENDENTE') else ""
        if pending_notice and self.company_info.get('nfce_automatica'):
            pending_notice += "<div>Sem internet no momento da venda: a NFC-e é emitida automaticamente quando a conexão voltar.</div>"
        return f"""<!doctype html>
<html lang="pt-BR"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<title>Cupom interno #{sale_id}</title>
<style>
@page {{ size: 80mm auto; margin: 4mm; }}
* {{ box-sizing: border-box; }}
body {{ width: 72mm; margin: 0 auto; color: #111; font: 12px Arial, sans-serif; }}
.brand {{ text-align: center; padding: 4px 0 8px; }}
.system-logo {{ display:block; width:145px; height:42px; object-fit:contain; margin:0 auto 4px; }}
.company-logo {{ display:block; max-width:62mm; max-height:22mm; object-fit:contain; margin:4px auto; }}
h1 {{ font-size:15px; margin:5px 0; }}
p {{ margin:3px 0; }}
.rule {{ border:0; border-top:1px dashed #333; margin:8px 0; }}
table {{ width:100%; border-collapse:collapse; }}
td {{ padding:4px 0; vertical-align:top; }}
.right {{ text-align:right; white-space:nowrap; }}
.total {{ font-size:16px; font-weight:bold; }}
.footer {{ text-align:center; font-size:10px; margin-top:10px; }}
button {{ width:100%; padding:10px; margin:12px 0; }}
@media print {{ button {{ display:none; }} body {{ width:auto; }} }}
</style></head><body>
<header class="brand">{system_img}{company_img}<h1>{company_name}</h1>{tax_id}
{pending_notice}<div>CUPOM DE COMPRA — NÃO FISCAL</div>
<div>Venda #{sale_id}</div><div>{datetime.now().strftime('%d/%m/%Y %H:%M:%S')}</div></header>
<hr class="rule"><table><tbody>{"".join(rows)}</tbody></table><hr class="rule">
<p class="total">TOTAL: R$ {total:.2f}</p>
<p>Pagamento: {html.escape(payment_text or "—")}</p>
<p>Troco: R$ {change:.2f}</p>
<div class="footer">Documento não fiscal. Válido apenas como comprovante interno.</div>
<button onclick="window.print()">Imprimir comprovante</button>
</body></html>"""

    def _cancel_sale(self):
        sale_id, ok = QInputDialog.getInt(self, "Cancelar venda", "Número da venda:")
        if not ok:
            return
        token, ok = QInputDialog.getText(
            self, "Autorização do gerente", "Token temporário:",
            QLineEdit.EchoMode.Password,
        )
        if not ok or not token:
            return
        reason, ok = QInputDialog.getText(
            self, "Justificativa", "Motivo do cancelamento:"
        )
        if not ok or not reason.strip():
            QMessageBox.warning(self, "Justificativa obrigatória", "Informe o motivo do cancelamento.")
            return
        confirm = QMessageBox.question(
            self, "Confirmar cancelamento",
            f"Cancelar a venda #{sale_id}? O estoque será devolvido e a operação ficará auditada.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            self.api.cancelar_venda(sale_id, token, reason)
            QMessageBox.information(self, "Venda cancelada", f"A venda #{sale_id} foi cancelada.")
            self._load_catalog()
        except Exception as exc:
            QMessageBox.critical(self, "Cancelamento recusado", str(exc))

    def _review_web_orders(self):
        if not self.tenant_id:
            return
        try:
            pedidos = [
                pedido for pedido in self.api.pedidos_web()
                if pedido.get("estado") in ("CONFIRMADO", "SEPARANDO")
            ]
        except Exception as exc:
            QMessageBox.critical(self, "Pedidos web", f"Não foi possível consultar os pedidos: {exc}")
            return
        if not pedidos:
            QMessageBox.information(self, "Pedidos web", "Não há pedidos confirmados aguardando atendimento.")
            return
        opcoes = [
            f"Pedido #{p['id']} · {p['cliente_nome']} · R$ {Decimal(str(p['total'])):.2f} · {p['estado']}"
            for p in pedidos
        ]
        selecionado, ok = QInputDialog.getItem(
            self, "Pedidos confirmados", "Selecione o pedido para concluir no caixa:", opcoes, 0, False
        )
        if not ok:
            return
        pedido = pedidos[opcoes.index(selecionado)]
        resumo = "\n".join(
            f"{item['quantidade']} × {item['nome']} — R$ {Decimal(str(item['total'])):.2f}"
            for item in pedido["itens"]
        )
        total = Decimal(str(pedido["total"]))
        if not self.cash_id:
            QMessageBox.warning(self, "Caixa fechado", "Abra o caixa para finalizar este pedido.")
            return
        if self._cash_is_local() or not self.online:
            QMessageBox.warning(self, "Sem internet", "Pedidos web só podem ser finalizados com conexão.")
            return
        payments = self._collect_payments(total)
        if payments is None:
            return
        payment_summary = ", ".join(
            f"{payment['meio']}: R$ {Decimal(str(payment['valor'])):.2f}"
            for payment in payments
        )
        confirm = QMessageBox.question(
            self, f"Finalizar pedido #{pedido['id']}",
            f"Cliente: {pedido['cliente_nome']}\n\n{resumo}\n\n"
            f"Total: R$ {total:.2f}\nPagamentos: {payment_summary}\n\n"
            "Confirmar recebimento e registrar a venda? O estoque será baixado.",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.api.finalizar_pedido_web(
                pedido["id"], self.cash_id, payments,
            )
            self.last_payments = payments
            QMessageBox.information(
                self, "Venda concluída",
                f"Pedido #{pedido['id']} finalizado como venda #{result['venda_id']}."
            )
            self._load_catalog()
        except Exception as exc:
            QMessageBox.critical(self, "Não foi possível finalizar", str(exc))

    def _cash_movement(self):
        if not self.cash_id:
            QMessageBox.warning(self, "Caixa", "Abra o caixa antes de registrar uma movimentação.")
            return
        kind, accepted = QInputDialog.getItem(
            self, "Movimentação do caixa", "Tipo:", ["Sangria", "Suprimento"], 0, False
        )
        if not accepted:
            return
        amount, accepted = QInputDialog.getDouble(
            self, kind, "Valor (R$):", 0.00, 0.01, 10000000.00, 2,
        )
        if not accepted:
            return
        reason, accepted = QInputDialog.getText(
            self, kind, "Motivo obrigatório:"
        )
        if not accepted or not reason.strip():
            return
        tipo = "SANGRIA" if kind == "Sangria" else "SUPRIMENTO"
        valor = str(Decimal(str(amount)).quantize(Decimal('0.01')))
        try:
            if not self.online or self._cash_is_local():
                raise requests.ConnectionError('offline')
            self.api.movimentar_caixa(self.cash_id, tipo, valor, reason.strip(), chave=str(uuid.uuid4()))
            QMessageBox.information(self, "Caixa", f"{kind} registrada e auditada.")
        except (requests.ConnectionError, requests.Timeout):
            self._set_online(False)
            dados = {'tipo': tipo, 'valor': valor, 'motivo': reason.strip()[:250]}
            dados.update({'caixa_local': self.cash_id[2:]} if self._cash_is_local() else {'caixa': self.cash_id})
            self.store.queue_cash_op(self.tenant_id, self.api.username, 'MOVIMENTO', dados)
            self._update_connection_label()
            QMessageBox.information(self, "Caixa", f"{kind} guardada neste computador; sobe com a próxima sincronização.")
        except Exception as exc:
            QMessageBox.critical(self, "Falha na movimentação", str(exc))

    def _close_cash(self):
        if self.store.rejected_sales(self.tenant_id, self.api.username):
            QMessageBox.warning(
                self, "Sincronização pendente",
                "Há vendas locais recusadas pelo servidor. "
                "Abra Sincronização para reenviar ou descartar com autorização do gerente antes de fechar.",
            )
            return
        if self.checkout_payload:
            QMessageBox.warning(self, "Venda pendente", "Confirme a venda pendente antes de fechar o caixa.")
            return
        if not self.cash_id:
            return
        if not self.online or self._cash_is_local() or self.store.pending_errors(self.tenant_id, self.api.username):
            self._close_cash_offline()
            return
        try:
            summary = self.api.resumo_caixa(self.cash_id)
            expected = Decimal(str(summary["esperado_dinheiro"]))
        except Exception as exc:
            QMessageBox.critical(self, "Fechamento do caixa", f"Não foi possível consultar o resumo: {exc}")
            return
        amount, accepted = QInputDialog.getDouble(
            self, "Fechamento do caixa",
            f"Dinheiro esperado: R$ {expected:.2f}\nInforme o valor contado (R$):",
            float(expected), 0.00, 10000000.00, 2,
        )
        if not accepted:
            return
        difference = Decimal(str(amount)) - expected
        confirm = QMessageBox.question(
            self, "Confirmar fechamento",
            f"Esperado: R$ {expected:.2f}\nContado: R$ {Decimal(str(amount)):.2f}\n"
            f"Diferença: R$ {difference:.2f}\n\nFechar este caixa?",
        )
        if confirm != QMessageBox.StandardButton.Yes:
            return
        try:
            result = self.api.fechar_caixa(self.cash_id, amount)
            difference = Decimal(str(result.get("resumo", {}).get("diferenca_fechamento", difference)))
            QMessageBox.information(
                self, "Caixa fechado",
                f"Caixa encerrado. Diferença apurada: R$ {difference:.2f}.",
            )
            self.cash_id = None
            self.store.set_current_cash(self.tenant_id, self.api.username, None)
            self.status.setText("Caixa fechado")
        except (requests.ConnectionError, requests.Timeout):
            self._set_online(False)
            QMessageBox.warning(self, "Fechamento do caixa", "A conexão caiu. Feche de novo: o fechamento será guardado neste computador.")
        except Exception as exc:
            QMessageBox.critical(self, "Falha ao fechar caixa", str(exc))

    def _close_cash_offline(self):
        """Fechamento às cegas: o servidor calcula o esperado e a diferença quando receber."""
        amount, accepted = QInputDialog.getDouble(
            self, "Fechamento do caixa (sem internet)",
            "Conte o dinheiro da gaveta e informe o valor (R$).\n"
            "O valor esperado e a diferença serão calculados pelo servidor depois que as vendas subirem.",
            0.00, 0.00, 10000000.00, 2,
        )
        if not accepted:
            return
        if QMessageBox.question(self, "Confirmar fechamento", f"Contado: R$ {Decimal(str(amount)):.2f}\n\nFechar este caixa?") != QMessageBox.StandardButton.Yes:
            return
        dados = {'saldo': str(Decimal(str(amount)).quantize(Decimal('0.01')))}
        dados.update({'caixa_local': self.cash_id[2:]} if self._cash_is_local() else {'caixa': self.cash_id})
        self.store.queue_cash_op(self.tenant_id, self.api.username, 'FECHAR', dados)
        self.store.set_current_cash(self.tenant_id, self.api.username, None)
        self.cash_id = None
        self.status.setText("Caixa fechado neste computador · aguardando sincronização")
        self._update_connection_label()
        QMessageBox.information(self, "Caixa fechado", "Fechamento guardado. Ele sobe depois das vendas deste caixa, e a diferença aparece no painel.")

    def _show_pending(self):
        from app.pending import PendingSalesDialog
        if self.sync_worker and self.sync_worker.isRunning():
            QMessageBox.information(self, 'Sincronização', 'Aguarde a tentativa de sincronização em andamento terminar.')
            return
        dialog = PendingSalesDialog(self.api, self.store, self.tenant_id, self.api.username, self)
        dialog.exec()
        self._sync_pending()

    def _update_company_logo(self):
        pixmap = QPixmap()
        logo = self.company_info.get('logo_data_url', '')
        if logo and ',' in logo:
            try:
                pixmap.loadFromData(base64.b64decode(logo.split(',', 1)[1]))
            except (ValueError, TypeError):
                pass
        if pixmap.isNull():
            pixmap = QPixmap(asset_path('appdv-logo-web.png'))
        self.company_logo_label.setPixmap(pixmap.scaled(210, 130, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))

    def _cart_lines(self):
        return [{'produto': pk, 'quantidade': str(item['quantidade']), 'desconto': str(item.get('desconto', '0'))} for pk, item in self.cart.items()]

    def _ensure_discount_approval(self, key, lines, allow_auto=False):
        gross = sum(((Decimal(str(item['produto']['preco_venda'])) * item['quantidade']).quantize(Decimal('.01')) for item in self.cart.values()), Decimal('0'))
        discount = sum((Decimal(str(line.get('desconto', '0'))) for line in lines), Decimal('0'))
        policy=self.company_info.get('politica_desconto',{})
        limit=Decimal(policy.get('limite_caixa','5')) if policy.get('modo')!='AUTOMATICO' else Decimal('0')
        if discount*100<=gross*limit or (allow_auto and discount<=getattr(self,'active_automatic_discount',Decimal('0'))):
            return True
        signature = json.dumps([key, lines], sort_keys=True)
        if self.discount_approval and self.discount_approval[0] == signature:
            return True
        user, ok = QInputDialog.getText(self, "Autorizar desconto acima de 5%", "Usuário do gerente ou administrador:")
        if not ok:
            return False
        password, ok = QInputDialog.getText(self, "Autorizar desconto", "Senha:", QLineEdit.EchoMode.Password)
        if not ok:
            return False
        try:
            code = self.api.autorizar_desconto(key, lines, user.strip(), password)
            self.discount_approval = (signature, code)
            return True
        except Exception as exc:
            QMessageBox.warning(self, "Desconto não autorizado", "É necessário validar a autorização online. " + str(exc))
            return False
        finally:
            password = ''

    def _sync_pending(self):
        if not self.tenant_id or (self.sync_worker and self.sync_worker.isRunning()):
            self._update_connection_label()
            return
        operator = self.api.username
        rows = [(key, raw) for key, raw in self.store.pending_sales(self.tenant_id) if json.loads(raw).get('operador_local') == operator]
        tenant = self.tenant_id
        self.sync_worker = PendingSyncWorker(self.api, rows, self, store=LocalStore(self.store.path), tenant_id=tenant, operator=operator)
        def result(key, error, response):
            if error:
                self.store.set_error(key, error)
                if self.tenant_id == tenant:
                    self.status.setText('Sincronização pendente: ' + error[:180])
            else:
                path = Path(self.store.path).parent / 'comprovantes' / f'cupom-PENDENTE-{key}.html'
                if path.exists():
                    text = path.read_text(encoding='utf-8').replace('PENDENTE — ' + key, str(response['id'])).replace('VENDA LOCAL PENDENTE DE SINCRONIZAÇÃO', f"VENDA SINCRONIZADA #{response['id']}")
                    self.store.save_receipt(response['id'], text)
                    path.write_text(text, encoding='utf-8')
                self.store.mark_synced(key)
                nfce = (response or {}).get('nfce') or {}
                if nfce and self.tenant_id == tenant:
                    self.nfce_pos_sync.append({'venda': response['id'], 'estado': nfce.get('estado_texto', ''),
                                               'danfe': nfce.get('danfe_url', ''), 'mensagem': nfce.get('mensagem', '')})
                    self.nfce_offline_button.setText(f"NFC-e das vendas offline ({len(self.nfce_pos_sync)})")
                    self.nfce_offline_button.setVisible(True)
                if self.tenant_id == tenant:
                    self.status.setText(f"Venda sincronizada #{response['id']}")
        def rejected(key, error):
            self.store.set_rejected(key, error)
            if self.tenant_id == tenant:
                self.status.setText('Venda pendente recusada pelo servidor · revise em Sincronização')
        def mapped(local_id, server_id):
            if self.tenant_id == tenant and self.cash_id == 'l:' + local_id:
                self.cash_id = server_id
                self.store.set_current_cash(tenant, operator, _cash_ref(server_id))
        def catalog():
            if self.tenant_id == tenant:
                self.products = self.store.list_products(tenant)
                self._render_catalog()
        def connection(online, message):
            if self.tenant_id == tenant:
                self._set_online(online, message)
        def auth(header, refresh):
            self.api.session.headers['Authorization'] = header
            if refresh:
                self.api.refresh_token = refresh
            self.api.offline_login = False
        self.sync_worker.result.connect(result)
        self.sync_worker.rejected.connect(rejected)
        self.sync_worker.cash_mapped.connect(mapped)
        self.sync_worker.catalog_changed.connect(catalog)
        self.sync_worker.connection.connect(connection)
        self.sync_worker.auth_updated.connect(auth)
        self.sync_worker.account_notice.connect(lambda kind, message: self.tenant_id == tenant and self._account_notice(kind, message))
        self.sync_worker.billing_notice.connect(lambda aviso: self.tenant_id == tenant and self._billing_notice(aviso))
        self.sync_worker.finished.connect(lambda: self._update_connection_label())
        self.sync_worker.start()

    # ------------------------------------------------------------------ assinatura do ApPdv
    def _account_notice(self, kind, message):
        if not self.tenant_id:
            return
        if kind == 'assinatura_suspensa':
            self.suspensao.registrar(self.tenant_id)
        elif kind == '':
            self.suspensao.limpar(self.tenant_id)
            self.account_limit_message = ''
        elif kind == 'limite_caixas':
            self.account_limit_message = message
        self._render_account_banner()

    def _billing_notice(self, aviso):
        """Aviso de pagamento vindo do servidor: aparece 10 dias antes do vencimento e some quando a fatura é paga."""
        if self.tenant_id:
            avisos_cobranca.salvar(self.settings, self.tenant_id, aviso)
        self._render_account_banner()

    def _render_account_banner(self):
        if not hasattr(self, 'account_banner'):
            return
        restantes = self.suspensao.dias_restantes(self.tenant_id) if self.tenant_id else None
        limite = getattr(self, 'account_limit_message', '')
        cobranca = avisos_cobranca.carregar(self.settings, self.tenant_id) if self.tenant_id else None
        if restantes is not None:
            if restantes <= 0:
                texto = ("⛔ Assinatura do ApPdv suspensa por falta de pagamento: novas vendas estão bloqueadas. "
                         "O administrador pode pagar em Assinatura do ApPdv e o caixa libera na hora.")
            else:
                horas = int(restantes * 24)
                texto = (f"⚠ Assinatura do ApPdv suspensa por falta de pagamento. As vendas ficam guardadas neste PC; "
                         f"o caixa será bloqueado em {horas // 24} dia(s) e {horas % 24} h se o pagamento não for feito.")
            self.account_banner.setStyleSheet("background:#c62828;color:white;font-weight:800;padding:8px 12px;border-radius:6px;")
        elif limite:
            texto = "⚠ " + limite
            self.account_banner.setStyleSheet("background:#b26a00;color:white;font-weight:700;padding:8px 12px;border-radius:6px;")
        elif cobranca:
            texto = avisos_cobranca.texto_faixa(cobranca, self.tenant_role)
            if cobranca.get('nivel') == 'erro':
                self.account_banner.setStyleSheet("background:#c62828;color:white;font-weight:800;padding:8px 12px;border-radius:6px;")
            else:
                self.account_banner.setStyleSheet("background:#fff4d6;color:#6b4a00;border:1px solid #f1d58a;"
                                                  "font-weight:700;padding:8px 12px;border-radius:6px;")
        else:
            self.account_banner.hide()
            return
        self.account_banner.setText(texto)
        self.account_banner.show()

    # ------------------------------------------------------------------ periféricos
    def _configure_devices(self):
        from app.perifericos_ui import PerifericosDialog
        dialog = PerifericosDialog(self.perifericos, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.perifericos = dialog.config
            perifericos.salvar(self.settings, self.perifericos)
            self.status.setText('Periféricos salvos neste computador')

    def _weigh(self, product):
        """Peso da balança para produto vendido por kg; se a leitura falhar, pede o peso digitado."""
        try:
            peso = perifericos.ler_peso(self.perifericos)
            self.status.setText(f"Balança: {peso} kg")
            return peso
        except perifericos.ErroPeriferico as exc:
            valor, ok = QInputDialog.getDouble(self, "Peso", f"{exc}\nInforme o peso de {product.get('nome', '')} (kg):", 0, 0, 999, 3)
            return Decimal(str(valor)).quantize(Decimal("0.001")) if ok and valor > 0 else None

    def _open_drawer_for_sale(self, payload):
        if not self.perifericos.get('gaveta_modo') or not self.perifericos.get('gaveta_dinheiro'):
            return
        if not any(p.get('meio') == 'DINHEIRO' for p in payload.get('pagamentos', [])):
            return
        try:
            perifericos.abrir_gaveta(self.perifericos)
        except perifericos.ErroPeriferico as exc:
            self.status.setText(str(exc)[:180])

    def _show_offline_nfce(self):
        linhas = []
        for item in self.nfce_pos_sync[-50:]:
            linha = f"Venda #{item['venda']}: {item['estado']}"
            if item.get('mensagem'):
                linha += f" — {item['mensagem']}"
            linhas.append(linha)
        box = QMessageBox(self)
        box.setWindowTitle("NFC-e das vendas feitas sem internet")
        box.setText("Notas emitidas ao sincronizar as vendas guardadas neste computador:")
        box.setInformativeText("\n".join(linhas) or "Nenhuma ainda.")
        com_danfe = [i for i in self.nfce_pos_sync if i.get('danfe')]
        abrir = box.addButton(f"Abrir DANFEs ({len(com_danfe)})", QMessageBox.ButtonRole.AcceptRole) if com_danfe else None
        box.addButton("Fechar", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        if abrir is not None and box.clickedButton() == abrir:
            for item in com_danfe:
                self._open_danfe(item['danfe'])
            self.nfce_pos_sync = [i for i in self.nfce_pos_sync if not i.get('danfe')]
            self.nfce_offline_button.setText(f"NFC-e das vendas offline ({len(self.nfce_pos_sync)})")
            self.nfce_offline_button.setVisible(bool(self.nfce_pos_sync))

    def _toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def _logout(self):
        aviso = "Sair e voltar para a tela de login?"
        if self.cash_id:
            aviso += ("\n\nO caixa continua aberto e será retomado quando este operador entrar de novo. "
                      "Para encerrar o dia, use Fechar caixa antes de sair.")
        if self.checkout_payload:
            aviso += "\n\nHá uma venda aguardando confirmação; ela fica guardada para o próximo login."
        if QMessageBox.question(self, "Sair", aviso) != QMessageBox.StandardButton.Yes:
            return
        self.logout_requested = True
        self.sync_timer.stop()
        if self.sync_worker and self.sync_worker.isRunning():
            self.status.setText("Terminando a sincronização antes de sair…")
            self.sync_worker.wait(15000)
        self.api.session.headers.pop("Authorization", None)
        self.api.refresh_token = None
        self.close()

    def closeEvent(self, event):
        if self.sync_worker and self.sync_worker.isRunning():
            if getattr(self, 'logout_requested', False):
                self.sync_worker.wait(15000)
            else:
                QMessageBox.information(self, 'Sincronização', 'Aguarde a tentativa de sincronização terminar antes de sair.')
                event.ignore()
                return
        super().closeEvent(event)
        self.closed.emit()


def main():
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    app = QApplication(sys.argv)
    app.setWindowIcon(QIcon(asset_path("appdv-icon-256.png")))
    app.setQuitOnLastWindowClosed(False)
    # Tela cheia automática; "Sair" no caixa volta para o login, "Sair" no login fecha o ApPdv.
    while True:
        login = LoginDialog()
        login.setWindowState(Qt.WindowState.WindowFullScreen)
        if login.exec() != QDialog.DialogCode.Accepted:
            break
        window = PDVWindow(login.api)
        session = QEventLoop()
        window.closed.connect(session.quit)
        window.showFullScreen()
        session.exec()
        logout = window.logout_requested
        window.deleteLater()
        if not logout:
            break
    app.quit()


if __name__ == "__main__":
    main()
