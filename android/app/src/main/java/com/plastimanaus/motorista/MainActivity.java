package com.plastimanaus.motorista;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.Typeface;
import android.location.Location;
import android.location.LocationManager;
import android.graphics.BitmapFactory;
import android.graphics.Matrix;
import android.media.ExifInterface;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.PowerManager;
import android.provider.MediaStore;
import android.provider.Settings;
import android.view.View;
import android.webkit.CookieManager;
import android.webkit.GeolocationPermissions;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import androidx.core.content.FileProvider;

import java.io.File;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.Locale;

/**
 * App "Plasti Manaus Motorista": abre a tela do motorista no ERP da Plasti Manaus (sempre atualizada pelo servidor)
 * e acrescenta o que o navegador não faz: localização em segundo plano o tempo todo, câmera do canhoto direto e
 * abrir Waze, Maps e telefone nos aplicativos do celular.
 */
public class MainActivity extends Activity {

    static final String ENDERECO = BuildConfig.ENDERECO;
    static final String INICIO = ENDERECO + "/motorista";
    static final String HOST = Uri.parse(ENDERECO).getHost();

    private static final int REQ_ARQUIVO = 10;
    private static final int REQ_LOC = 11;
    private static final int REQ_LOC_PAGINA = 12;
    private static final int REQ_NOTIF = 13;
    private static final int REQ_LOC_SEMPRE = 14;

    private WebView web;
    private ValueCallback<Uri[]> arquivoCb;
    private Uri fotoUri;
    private File fotoArq;
    private boolean fotoDaCamera;
    private GeolocationPermissions.Callback geoCb;
    private String geoOrigem;
    private volatile String urlAtual = "";

    @Override
    protected void onCreate(Bundle salvo) {
        super.onCreate(salvo);
        web = new WebView(this);
        setContentView(web);

        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setGeolocationEnabled(true);
        s.setMediaPlaybackRequiresUserGesture(false);
        s.setUserAgentString(s.getUserAgentString() + " PlastiManausMotorista/" + BuildConfig.VERSION_NAME);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(web, false);

        web.addJavascriptInterface(new Ponte(), "PlastiApp");
        web.setWebViewClient(new Navegador());
        web.setWebChromeClient(new Cromo());

        String pedido = getIntent() != null ? getIntent().getStringExtra("abrir_url") : null;
        if (pedido != null && nossaPagina(Uri.parse(pedido))) {
            web.loadUrl(pedido);
        } else if (salvo != null) {
            web.restoreState(salvo);
        } else {
            web.loadUrl(INICIO);
        }
        // localização contínua: se já foi ligada antes, garante que está rodando ao abrir o app
        if (Rastreio.prefs(this).getBoolean("ativo", false)) Rastreio.ligar(this);
    }

    @Override
    protected void onSaveInstanceState(Bundle out) {
        super.onSaveInstanceState(out);
        web.saveState(out);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        // tocou numa notificação: abre a tela pedida (rota ou conversa)
        String pedido = intent != null ? intent.getStringExtra("abrir_url") : null;
        if (pedido != null && nossaPagina(Uri.parse(pedido))) web.loadUrl(pedido);
    }

    @Override
    protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    private boolean nossaPagina(Uri u) {
        return u != null && HOST != null && HOST.equalsIgnoreCase(u.getHost()) && "https".equals(u.getScheme());
    }

    /** Links de fora do sistema (Waze, Maps, telefone, WhatsApp...) abrem no aplicativo certo do celular. */
    private boolean abrirFora(Uri u) {
        if (nossaPagina(u)) return false;
        try {
            Intent i;
            if ("intent".equals(u.getScheme())) {
                i = Intent.parseUri(u.toString(), Intent.URI_INTENT_SCHEME);
            } else {
                i = new Intent(Intent.ACTION_VIEW, u);
            }
            i.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(i);
        } catch (ActivityNotFoundException e) {
            Toast.makeText(this, "Nenhum aplicativo para abrir este link.", Toast.LENGTH_LONG).show();
        } catch (Exception e) {
            Toast.makeText(this, "Não foi possível abrir o link.", Toast.LENGTH_LONG).show();
        }
        return true;
    }

    private class Navegador extends WebViewClient {
        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
            return abrirFora(r.getUrl());
        }

        @Override
        public void onPageStarted(WebView v, String url, Bitmap icone) {
            urlAtual = url == null ? "" : url;
        }

        @Override
        public void onPageFinished(WebView v, String url) {
            urlAtual = url == null ? "" : url;
            CookieManager.getInstance().flush();
        }

        @Override
        public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
            if (!r.isForMainFrame()) return;
            String html = "<html><head><meta name='viewport' content='width=device-width,initial-scale=1'></head>"
                    + "<body style='font-family:sans-serif;padding:32px 20px;color:#231F20;text-align:center'>"
                    + "<h2 style='color:#186575'>Sem conexão</h2>"
                    + "<p>Não foi possível abrir o sistema. Confira a internet do celular.</p>"
                    + "<p style='color:#5B6068;font-size:14px'>Se a rota já foi iniciada, a localização continua sendo guardada e é enviada quando o sinal voltar.</p>"
                    + "<p><a href='" + INICIO + "' style='display:inline-block;background:#A0781E;color:#fff;padding:14px 22px;border-radius:10px;text-decoration:none;font-weight:bold'>Tentar de novo</a></p>"
                    + "</body></html>";
            v.loadDataWithBaseURL(ENDERECO, html, "text/html", "utf-8", INICIO);
        }
    }

    private class Cromo extends WebChromeClient {
        @Override
        public void onGeolocationPermissionsShowPrompt(String origem, GeolocationPermissions.Callback cb) {
            if (temLocalizacao()) {
                cb.invoke(origem, true, false);
            } else {
                geoCb = cb;
                geoOrigem = origem;
                requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                        Manifest.permission.ACCESS_COARSE_LOCATION}, REQ_LOC_PAGINA);
            }
        }

        @Override
        public boolean onShowFileChooser(WebView v, ValueCallback<Uri[]> cb, FileChooserParams p) {
            if (arquivoCb != null) arquivoCb.onReceiveValue(null);
            arquivoCb = cb;
            Intent galeria = p.createIntent();
            Intent camera = null;
            try {
                File pasta = new File(getCacheDir(), "fotos");
                if (!pasta.exists()) pasta.mkdirs();
                limparFotosAntigas(pasta);
                fotoArq = new File(pasta, "canhoto-" + System.currentTimeMillis() + ".jpg");
                fotoUri = FileProvider.getUriForFile(MainActivity.this, getPackageName() + ".arquivos", fotoArq);
                camera = new Intent(MediaStore.ACTION_IMAGE_CAPTURE);
                camera.putExtra(MediaStore.EXTRA_OUTPUT, fotoUri);
                camera.addFlags(Intent.FLAG_GRANT_WRITE_URI_PERMISSION | Intent.FLAG_GRANT_READ_URI_PERMISSION);
            } catch (Exception e) {
                fotoArq = null;
                fotoUri = null;
            }
            Intent escolha;
            if (camera != null && p.isCaptureEnabled()) {
                escolha = camera;                       // "Tirar foto agora": abre a câmera direto
                fotoDaCamera = true;
            } else {
                escolha = galeria;                      // "Escolher da galeria": só a galeria
                fotoDaCamera = false;
            }
            try {
                startActivityForResult(escolha, REQ_ARQUIVO);
            } catch (ActivityNotFoundException e) {
                arquivoCb = null;
                Toast.makeText(MainActivity.this, "Não encontrei a câmera do celular.", Toast.LENGTH_LONG).show();
                return false;
            }
            return true;
        }
    }

    @Override
    protected void onActivityResult(int req, int res, Intent dados) {
        if (req != REQ_ARQUIVO) {
            super.onActivityResult(req, res, dados);
            return;
        }
        final ValueCallback<Uri[]> cb = arquivoCb;
        arquivoCb = null;
        if (cb == null) return;
        Uri origem = null;
        boolean daCamera = false;
        if (res == RESULT_OK) {
            if (fotoDaCamera && fotoArq != null && fotoArq.length() > 0) { origem = fotoUri; daCamera = true; }
            else if (dados != null && dados.getData() != null) origem = dados.getData();
            else if (fotoArq != null && fotoArq.length() > 0) { origem = fotoUri; daCamera = true; }
        }
        if (origem == null) {
            cb.onReceiveValue(null);
            return;
        }
        final Uri entrada = origem;
        final boolean carimbar = daCamera;
        final long tirada = System.currentTimeMillis();
        final Location onde = carimbar ? localAtual() : null;
        // foto de celular tem 5 a 12 MB: diminui para enviar rápido mesmo com sinal fraco;
        // a tirada na hora ganha o carimbo de data, hora e local (na imagem e nos dados da foto)
        new Thread(() -> {
            Uri pronta = reduzirFoto(entrada, carimbar, tirada, onde);
            runOnUiThread(() -> cb.onReceiveValue(new Uri[]{pronta != null ? pronta : entrada}));
        }).start();
    }

    /** Localização mais recente que o celular tem (o rastreamento mantém o GPS atualizado). */
    private Location localAtual() {
        if (!temLocalizacao()) return null;
        try {
            LocationManager lm = (LocationManager) getSystemService(LOCATION_SERVICE);
            if (lm == null) return null;
            Location g = lm.getLastKnownLocation(LocationManager.GPS_PROVIDER);
            Location n = lm.getLastKnownLocation(LocationManager.NETWORK_PROVIDER);
            Location l = g != null && (n == null || g.getTime() >= n.getTime() - 60000) ? g : n;
            return l != null && System.currentTimeMillis() - l.getTime() < 30 * 60 * 1000L ? l : null;
        } catch (SecurityException e) {
            return null;
        }
    }

    /** Coordenada no formato do EXIF: graus/1,minutos/1,segundos*1000/1000. */
    private static String gms(double v) {
        v = Math.abs(v);
        int g = (int) v;
        double resto = (v - g) * 60;
        int m = (int) resto;
        long seg = Math.round((resto - m) * 60 * 1000);
        return g + "/1," + m + "/1," + seg + "/1000";
    }

    /** Faixa no pé da foto: data e hora, coordenadas e o nome do app. */
    private static Bitmap carimbo(Bitmap b, long quando, Location onde) {
        if (!b.isMutable()) {
            Bitmap m = b.copy(Bitmap.Config.ARGB_8888, true);
            b.recycle();
            b = m;
        }
        Canvas c = new Canvas(b);
        float base = Math.max(b.getWidth(), b.getHeight());
        float tam = Math.max(18f, base * 0.024f);
        Paint fundo = new Paint();
        fundo.setColor(Color.argb(150, 0, 0, 0));
        float altura = tam * 3.2f;
        c.drawRect(0, b.getHeight() - altura, b.getWidth(), b.getHeight(), fundo);
        Paint t = new Paint(Paint.ANTI_ALIAS_FLAG);
        t.setColor(Color.WHITE);
        t.setTextSize(tam);
        t.setTypeface(Typeface.create(Typeface.DEFAULT, Typeface.BOLD));
        String data = new SimpleDateFormat("dd/MM/yyyy HH:mm", new Locale("pt", "BR")).format(new Date(quando));
        String local = onde == null ? "Localização indisponível"
                : String.format(Locale.US, "%.5f, %.5f", onde.getLatitude(), onde.getLongitude())
                  + (onde.hasAccuracy() ? String.format(Locale.US, " (±%d m)", Math.round(onde.getAccuracy())) : "");
        float x = tam * 0.6f;
        c.drawText(data, x, b.getHeight() - altura + tam * 1.25f, t);
        t.setTypeface(Typeface.DEFAULT);
        t.setTextSize(tam * 0.85f);
        c.drawText(local, x, b.getHeight() - altura + tam * 2.45f, t);
        t.setTextAlign(Paint.Align.RIGHT);
        t.setColor(Color.argb(230, 160, 120, 30));
        c.drawText("Plasti Manaus", b.getWidth() - x, b.getHeight() - altura + tam * 1.25f, t);
        return b;
    }

    private Uri reduzirFoto(Uri u, boolean carimbar, long quando, Location onde) {
        try {
            BitmapFactory.Options o = new BitmapFactory.Options();
            o.inJustDecodeBounds = true;
            try (InputStream in = getContentResolver().openInputStream(u)) { BitmapFactory.decodeStream(in, null, o); }
            if (o.outWidth <= 0) return null;
            int maior = Math.max(o.outWidth, o.outHeight), amostra = 1;
            while (maior / (amostra * 2) >= 1600) amostra *= 2;
            BitmapFactory.Options o2 = new BitmapFactory.Options();
            o2.inSampleSize = amostra;
            Bitmap b;
            try (InputStream in = getContentResolver().openInputStream(u)) { b = BitmapFactory.decodeStream(in, null, o2); }
            if (b == null) return null;
            int giro = 0;
            try (InputStream in = getContentResolver().openInputStream(u)) {
                int ori = new ExifInterface(in).getAttributeInt(ExifInterface.TAG_ORIENTATION, ExifInterface.ORIENTATION_NORMAL);
                giro = ori == ExifInterface.ORIENTATION_ROTATE_90 ? 90 : ori == ExifInterface.ORIENTATION_ROTATE_180 ? 180
                        : ori == ExifInterface.ORIENTATION_ROTATE_270 ? 270 : 0;
            } catch (Exception ignorado) { }
            float esc = Math.min(1f, 1600f / Math.max(b.getWidth(), b.getHeight()));
            if (esc < 1f || giro != 0) {
                Matrix m = new Matrix();
                m.postScale(esc, esc);
                m.postRotate(giro);
                Bitmap r = Bitmap.createBitmap(b, 0, 0, b.getWidth(), b.getHeight(), m, true);
                if (r != b) b.recycle();
                b = r;
            }
            if (carimbar) b = carimbo(b, quando, onde);
            File pasta = new File(getCacheDir(), "fotos");
            if (!pasta.exists()) pasta.mkdirs();
            File saida = new File(pasta, "envio-" + System.currentTimeMillis() + ".jpg");
            try (FileOutputStream out = new FileOutputStream(saida)) { b.compress(Bitmap.CompressFormat.JPEG, 82, out); }
            b.recycle();
            if (carimbar) {   // data e local também nos dados da foto (EXIF)
                try {
                    ExifInterface ex = new ExifInterface(saida.getAbsolutePath());
                    String d = new SimpleDateFormat("yyyy:MM:dd HH:mm:ss", Locale.US).format(new Date(quando));
                    ex.setAttribute(ExifInterface.TAG_DATETIME, d);
                    ex.setAttribute(ExifInterface.TAG_DATETIME_ORIGINAL, d);
                    if (onde != null) {
                        ex.setAttribute(ExifInterface.TAG_GPS_LATITUDE, gms(onde.getLatitude()));
                        ex.setAttribute(ExifInterface.TAG_GPS_LATITUDE_REF, onde.getLatitude() >= 0 ? "N" : "S");
                        ex.setAttribute(ExifInterface.TAG_GPS_LONGITUDE, gms(onde.getLongitude()));
                        ex.setAttribute(ExifInterface.TAG_GPS_LONGITUDE_REF, onde.getLongitude() >= 0 ? "E" : "W");
                    }
                    ex.saveAttributes();
                } catch (Exception ignorado) { }
            }
            return FileProvider.getUriForFile(this, getPackageName() + ".arquivos", saida);
        } catch (Exception | OutOfMemoryError e) {
            return null;
        }
    }

    private static void limparFotosAntigas(File pasta) {
        File[] fs = pasta.listFiles();
        if (fs == null) return;
        long limite = System.currentTimeMillis() - 2L * 24 * 3600 * 1000;
        for (File f : fs) if (f.lastModified() < limite) f.delete();
    }

    // ------------------------------------------------------------ rastreamento

    /** Chamado pela tela do motorista (JavaScript): window.PlastiApp.iniciarRastreio(...) */
    private class Ponte {
        @JavascriptInterface
        public void iniciarRastreio(String token, String url, int intervalo) {
            if (!paginaConfiavel() || token == null || token.isEmpty()) return;
            String destino = url != null && nossaPagina(Uri.parse(url)) ? url : ENDERECO + "/frota/gps/";
            Rastreio.prefs(MainActivity.this).edit()
                    .putString("token", token).putString("url", destino)
                    .putInt("intervalo", Math.max(30, Math.min(intervalo, 900)))
                    .putBoolean("ativo", true).apply();
            runOnUiThread(MainActivity.this::passoRastreio);
        }

        @JavascriptInterface
        public void pararRastreio() {
            // a localização é contínua: só o administrador desliga, pelo sistema (o servidor responde rastrear=false)
        }

        @JavascriptInterface
        public String versao() {
            return BuildConfig.VERSION_NAME;
        }

        @JavascriptInterface
        public boolean rastreando() {
            return Rastreio.prefs(MainActivity.this).getBoolean("ativo", false);
        }

    }

    private boolean paginaConfiavel() {
        return nossaPagina(Uri.parse(urlAtual));
    }

    private boolean tem(String p) {
        return checkSelfPermission(p) == PackageManager.PERMISSION_GRANTED;
    }

    private boolean temLocalizacao() {
        return tem(Manifest.permission.ACCESS_FINE_LOCATION) || tem(Manifest.permission.ACCESS_COARSE_LOCATION);
    }

    /** Pede o que falta, um passo de cada vez, e liga o serviço. */
    void passoRastreio() {
        SharedPreferences p = Rastreio.prefs(this);
        if (!p.getBoolean("ativo", false)) return;
        if (!temLocalizacao()) {
            requestPermissions(new String[]{Manifest.permission.ACCESS_FINE_LOCATION,
                    Manifest.permission.ACCESS_COARSE_LOCATION}, REQ_LOC);
            return;
        }
        if (Build.VERSION.SDK_INT >= 33 && !tem(Manifest.permission.POST_NOTIFICATIONS) && !p.getBoolean("pediu_notif", false)) {
            p.edit().putBoolean("pediu_notif", true).apply();
            requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, REQ_NOTIF);
            return;
        }
        Rastreio.ligar(this);
        if (Build.VERSION.SDK_INT >= 29 && !tem(Manifest.permission.ACCESS_BACKGROUND_LOCATION) && !p.getBoolean("pediu_sempre", false)) {
            p.edit().putBoolean("pediu_sempre", true).apply();
            new AlertDialog.Builder(this)
                    .setTitle("Localização o tempo todo")
                    .setMessage("O app Plasti Manaus envia a localização o tempo todo, mesmo com o Waze aberto ou com a tela desligada. Na próxima tela, escolha \"Permitir o tempo todo\".")
                    .setPositiveButton("Continuar", (d, w) -> requestPermissions(
                            new String[]{Manifest.permission.ACCESS_BACKGROUND_LOCATION}, REQ_LOC_SEMPRE))
                    .setNegativeButton("Agora não", (d, w) -> pedirBateria())
                    .show();
            return;
        }
        pedirBateria();
    }

    private void pedirBateria() {
        SharedPreferences p = Rastreio.prefs(this);
        PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
        if (pm == null || pm.isIgnoringBatteryOptimizations(getPackageName()) || p.getBoolean("pediu_bateria", false)) return;
        p.edit().putBoolean("pediu_bateria", true).apply();
        new AlertDialog.Builder(this)
                .setTitle("Bateria")
                .setMessage("Para o celular não desligar o rastreamento no meio da rota, toque em \"Permitir\" na próxima tela.")
                .setPositiveButton("Continuar", (d, w) -> {
                    try {
                        Intent i = new Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS);
                        i.setData(Uri.parse("package:" + getPackageName()));
                        startActivity(i);
                    } catch (Exception e) {
                        try { startActivity(new Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)); } catch (Exception ignorado) { }
                    }
                })
                .setNegativeButton("Agora não", null)
                .show();
    }

    @Override
    public void onRequestPermissionsResult(int req, String[] perms, int[] res) {
        super.onRequestPermissionsResult(req, perms, res);
        if (req == REQ_LOC_PAGINA) {
            if (geoCb != null) geoCb.invoke(geoOrigem, temLocalizacao(), false);
            geoCb = null;
            return;
        }
        if (req == REQ_LOC && !temLocalizacao()) {
            Toast.makeText(this, "Sem a permissão de localização o app não consegue mandar onde o caminhão está.", Toast.LENGTH_LONG).show();
            return;
        }
        if (req == REQ_LOC_SEMPRE) {
            pedirBateria();
            return;
        }
        passoRastreio();
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            web.removeJavascriptInterface("PlastiApp");
            web.setVisibility(View.GONE);
            web.destroy();
        }
        super.onDestroy();
    }
}
