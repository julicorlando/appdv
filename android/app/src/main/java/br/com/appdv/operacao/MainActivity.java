package br.com.appdv.operacao;

import android.app.Activity;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.CookieManager;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.net.URI;
import java.net.URISyntaxException;

public final class MainActivity extends Activity {
    private static final int VERDE = 0xff163d30;
    private static final String PREF_SERVIDOR = "servidor";
    private WebView navegador;
    private String servidor;
    private LinearLayout raiz;
    private TextView aviso;

    @Override
    protected void onCreate(Bundle estado) {
        super.onCreate(estado);
        getWindow().setStatusBarColor(VERDE);
        getWindow().setNavigationBarColor(VERDE);
        servidor = getPreferences(MODE_PRIVATE).getString(PREF_SERVIDOR, null);
        if (servidor == null) mostrarConfiguracao();
        else mostrarOperacao();
    }

    private int dp(int valor) {
        return Math.round(valor * getResources().getDisplayMetrics().density);
    }

    private void prepararTela(String titulo) {
        liberarNavegador();
        raiz = new LinearLayout(this);
        raiz.setOrientation(LinearLayout.VERTICAL);
        raiz.setBackgroundColor(0xffeef3ef);
        TextView cabecalho = new TextView(this);
        cabecalho.setText(titulo);
        cabecalho.setTextColor(0xffffffff);
        cabecalho.setTextSize(20);
        cabecalho.setPadding(dp(16), dp(12), dp(16), dp(12));
        cabecalho.setBackgroundColor(VERDE);
        raiz.addView(cabecalho);
        setContentView(raiz);
    }

    private void mostrarConfiguracao() {
        prepararTela("ApPdv Operação");
        LinearLayout formulario = new LinearLayout(this);
        formulario.setOrientation(LinearLayout.VERTICAL);
        formulario.setPadding(dp(20), dp(20), dp(20), dp(20));
        TextView rotulo = new TextView(this);
        rotulo.setText("Endereço HTTPS do ApPdv");
        formulario.addView(rotulo);
        EditText endereco = new EditText(this);
        endereco.setSingleLine(true);
        endereco.setInputType(android.text.InputType.TYPE_CLASS_TEXT | android.text.InputType.TYPE_TEXT_VARIATION_URI);
        if (servidor != null) endereco.setText(servidor);
        formulario.addView(endereco);
        Button conectar = new Button(this);
        conectar.setText("Conectar");
        formulario.addView(conectar);
        raiz.addView(formulario);
        conectar.setOnClickListener(v -> {
            final String novo;
            try {
                novo = normalizarServidor(endereco.getText().toString());
            } catch (URISyntaxException e) {
                endereco.setError("Informe o endereço HTTPS do seu ApPdv.");
                return;
            }
            conectar.setEnabled(false);
            Runnable abrir = () -> {
                if (isFinishing() || isDestroyed()) return;
                servidor = novo;
                getPreferences(MODE_PRIVATE).edit().putString(PREF_SERVIDOR, servidor).apply();
                mostrarOperacao();
            };
            if (!novo.equals(servidor)) {
                CookieManager.getInstance().removeAllCookies(removidos -> {
                    CookieManager.getInstance().flush();
                    abrir.run();
                });
            } else abrir.run();
        });
    }

    static String normalizarServidor(String valor) throws URISyntaxException {
        String texto = valor.trim();
        if (!texto.contains("://")) texto = "https://" + texto;
        URI url = new URI(texto);
        String caminho = url.getRawPath();
        if (!"https".equalsIgnoreCase(url.getScheme()) || url.getHost() == null
                || url.getRawUserInfo() != null || url.getRawQuery() != null || url.getRawFragment() != null
                || !(caminho.isEmpty() || caminho.equals("/")) || url.getPort() > 65535 || url.getPort() == 0) {
            throw new URISyntaxException(texto, "Endereço HTTPS inválido");
        }
        int porta = url.getPort() == 443 ? -1 : url.getPort();
        return new URI("https", null, url.getHost().toLowerCase(java.util.Locale.ROOT), porta, null, null, null).toString();
    }

    private boolean mesmoServidor(String valor) {
        try {
            URI url = new URI(valor);
            if (url.getRawUserInfo() != null || url.getHost() == null) return false;
            return servidor.equals(normalizarServidor(new URI(
                url.getScheme(), null, url.getHost(), url.getPort(), null, null, null
            ).toString()));
        } catch (URISyntaxException e) {
            return false;
        }
    }

    private void mostrarOperacao() {
        prepararTela("ApPdv Operação");
        LinearLayout acoes = new LinearLayout(this);
        Button inicio = new Button(this);
        inicio.setText("Início");
        acoes.addView(inicio);
        Button config = new Button(this);
        config.setText("Servidor");
        acoes.addView(config);
        raiz.addView(acoes);
        aviso = new TextView(this);
        aviso.setPadding(dp(16), dp(8), dp(16), dp(8));
        aviso.setVisibility(View.GONE);
        raiz.addView(aviso);

        navegador = new WebView(this);
        navegador.getSettings().setJavaScriptEnabled(true);
        navegador.getSettings().setAllowFileAccess(false);
        navegador.getSettings().setAllowContentAccess(false);
        navegador.getSettings().setMixedContentMode(android.webkit.WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        CookieManager.getInstance().setAcceptThirdPartyCookies(navegador, false);
        navegador.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest requisicao) {
                if (mesmoServidor(requisicao.getUrl().toString())) return false;
                mostrarAviso("Abra links externos no navegador do celular.");
                return true;
            }

            @Override
            public void onPageStarted(WebView view, String endereco, android.graphics.Bitmap icon) {
                aviso.setVisibility(View.GONE);
                if (!mesmoServidor(endereco)) {
                    view.stopLoading();
                    mostrarAviso("O endereço aberto está fora do servidor configurado.");
                }
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest requisicao, WebResourceError erro) {
                if (requisicao.isForMainFrame()) mostrarAviso("Conexão indisponível. Confira o endereço e toque em Início.");
            }

            @Override
            public void onReceivedHttpError(WebView view, WebResourceRequest requisicao, WebResourceResponse resposta) {
                if (requisicao.isForMainFrame() && resposta.getStatusCode() == 404) {
                    mostrarAviso("Tela de operação indisponível. Confira se o ApPdv recebeu a atualização.");
                }
            }
        });
        raiz.addView(navegador, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        inicio.setOnClickListener(v -> navegador.loadUrl(servidor + "/mobile/"));
        config.setOnClickListener(v -> mostrarConfiguracao());
        navegador.loadUrl(servidor + "/mobile/");
    }

    private void mostrarAviso(String texto) {
        aviso.setText(texto);
        aviso.setVisibility(View.VISIBLE);
    }

    @Override
    protected void onStop() {
        CookieManager.getInstance().flush();
        super.onStop();
    }

    @Override
    public void onBackPressed() {
        if (navegador != null && navegador.canGoBack()) navegador.goBack();
        else super.onBackPressed();
    }

    private void liberarNavegador() {
        if (navegador == null) return;
        if (navegador.getParent() instanceof ViewGroup) {
            ((ViewGroup) navegador.getParent()).removeView(navegador);
        }
        navegador.destroy();
        navegador = null;
    }

    @Override
    protected void onDestroy() {
        liberarNavegador();
        super.onDestroy();
    }
}
