package com.plastimanaus.motorista;

import android.Manifest;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.pm.ServiceInfo;
import android.location.Location;
import android.location.LocationListener;
import android.location.LocationManager;
import android.os.BatteryManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Serviço em primeiro plano ("Localização ativa" na barra do celular): pega a localização a cada
 * intervalo, o dia todo, guarda na fila e envia ao sistema. Só desliga se o administrador desligar no sistema.
 * Na mesma resposta o sistema diz se há mensagem nova da empresa, e o app mostra a notificação.
 */
public class RastreioService extends Service implements LocationListener {

    private static final String CANAL = "rota";
    private static final int NOTIF = 1;
    static volatile boolean rodando = false;

    private LocationManager lm;
    private PowerManager.WakeLock trava;
    private final Handler relogio = new Handler(Looper.getMainLooper());
    private final ExecutorService envio = Executors.newSingleThreadExecutor();
    private long ultimaGuardada = 0;
    private Location melhorDoPeriodo;
    private int intervalo = 120;

    private final Runnable aCadaIntervalo = new Runnable() {
        @Override
        public void run() {
            fecharPeriodo();
            enviar();
            relogio.postDelayed(this, intervalo * 1000L);
        }
    };

    @Override
    public IBinder onBind(Intent i) {
        return null;
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        SharedPreferences p = Rastreio.prefs(this);
        if (!p.getBoolean("ativo", false) || p.getString("token", "").isEmpty()) {
            stopSelf();
            return START_NOT_STICKY;
        }
        intervalo = p.getInt("intervalo", 120);
        try {
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIF, notificacao(), ServiceInfo.FOREGROUND_SERVICE_TYPE_LOCATION);
            } else {
                startForeground(NOTIF, notificacao());
            }
        } catch (Exception e) {
            stopSelf();                      // sem permissão de localização ou o Android não deixou agora
            return START_NOT_STICKY;
        }
        if (trava == null) {
            PowerManager pm = (PowerManager) getSystemService(POWER_SERVICE);
            if (pm != null) {
                trava = pm.newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "PlastiManausMotorista:rota");
                trava.setReferenceCounted(false);
            }
        }
        if (trava != null) trava.acquire(24L * 3600 * 1000);   // renovada a cada vez que o serviço liga
        rodando = true;
        Vigia.agendar(this);
        pedirLocalizacao();
        relogio.removeCallbacks(aCadaIntervalo);
        relogio.postDelayed(aCadaIntervalo, 15000);              // primeira posição logo no começo
        return START_STICKY;
    }

    private void pedirLocalizacao() {
        if (checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED
                && checkSelfPermission(Manifest.permission.ACCESS_COARSE_LOCATION) != PackageManager.PERMISSION_GRANTED) {
            stopSelf();
            return;
        }
        lm = (LocationManager) getSystemService(LOCATION_SERVICE);
        if (lm == null) return;
        lm.removeUpdates(this);
        long cada = Math.max(20000L, intervalo * 1000L / 4);  // várias leituras por período; guarda a melhor
        try {
            if (lm.isProviderEnabled(LocationManager.GPS_PROVIDER))
                lm.requestLocationUpdates(LocationManager.GPS_PROVIDER, cada, 0, this, Looper.getMainLooper());
        } catch (SecurityException | IllegalArgumentException ignorado) { }
        try {
            if (lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER))
                lm.requestLocationUpdates(LocationManager.NETWORK_PROVIDER, cada, 0, this, Looper.getMainLooper());
        } catch (SecurityException | IllegalArgumentException ignorado) { }
    }

    @Override
    public void onLocationChanged(Location l) {
        if (l == null) return;
        // dentro do período fica a leitura mais precisa; GPS sempre ganha da rede (antena/Wi-Fi),
        // a rede só entra quando o GPS não deu nenhuma leitura no período
        boolean novoGps = LocationManager.GPS_PROVIDER.equals(l.getProvider());
        boolean melhorGps = melhorDoPeriodo != null && LocationManager.GPS_PROVIDER.equals(melhorDoPeriodo.getProvider());
        if (melhorDoPeriodo == null || (novoGps && !melhorGps)) {
            melhorDoPeriodo = l;
        } else if (novoGps == melhorGps && (!melhorDoPeriodo.hasAccuracy()
                || (l.hasAccuracy() && l.getAccuracy() <= melhorDoPeriodo.getAccuracy())
                || l.getTime() - melhorDoPeriodo.getTime() > 60000)) {
            melhorDoPeriodo = l;
        }
        if (ultimaGuardada == 0) {          // a primeira vai na hora
            fecharPeriodo();
            enviar();
        }
    }

    private void fecharPeriodo() {
        Location l = melhorDoPeriodo;
        if (l == null && lm != null) {
            try {
                Location g = lm.getLastKnownLocation(LocationManager.GPS_PROVIDER);
                Location n = lm.getLastKnownLocation(LocationManager.NETWORK_PROVIDER);
                l = g != null && (n == null || g.getTime() >= n.getTime() - 120000) ? g : n;   // GPS de até 2 min ganha da rede
            } catch (SecurityException ignorado) { }
            if (l != null && l.getTime() <= ultimaGuardada) l = null;   // nada novo
        }
        if (l == null) return;
        Rastreio.guardar(this, l, bateria());
        ultimaGuardada = Math.max(l.getTime(), System.currentTimeMillis() - 1000);
        melhorDoPeriodo = null;
    }

    private float bateria() {
        try {
            Intent b = registerReceiver(null, new IntentFilter(Intent.ACTION_BATTERY_CHANGED));
            if (b == null) return -1;
            int nivel = b.getIntExtra(BatteryManager.EXTRA_LEVEL, -1), escala = b.getIntExtra(BatteryManager.EXTRA_SCALE, -1);
            return nivel >= 0 && escala > 0 ? nivel * 100f / escala : -1;
        } catch (Exception e) {
            return -1;
        }
    }

    private void enviar() {
        envio.execute(() -> {
            SharedPreferences p = Rastreio.prefs(this);
            JSONArray fila = Rastreio.ler(this);
            int n = Math.min(fila.length(), 200);   // vai mesmo vazio: a resposta diz se continua ligado
            HttpURLConnection c = null;
            try {
                JSONArray lote = new JSONArray();
                for (int i = 0; i < n; i++) lote.put(fila.get(i));
                byte[] corpo = new JSONObject().put("pontos", lote).toString().getBytes(StandardCharsets.UTF_8);
                c = (HttpURLConnection) new URL(p.getString("url", MainActivity.ENDERECO + "/frota/gps/")).openConnection();
                c.setConnectTimeout(15000);
                c.setReadTimeout(20000);
                c.setRequestMethod("POST");
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                c.setRequestProperty("X-Token", p.getString("token", ""));
                c.setRequestProperty("User-Agent", "PlastiManausMotorista/" + BuildConfig.VERSION_NAME + " Android " + Build.VERSION.RELEASE
                        + " " + Build.MANUFACTURER + " " + Build.MODEL);
                try (OutputStream o = c.getOutputStream()) { o.write(corpo); }
                int st = c.getResponseCode();
                if (st == 401 || st == 403) {           // código do aparelho não vale mais: para
                    Rastreio.remover(this, fila.length());
                    desligar();
                    return;
                }
                if (st != 200) return;                  // tenta de novo no próximo período
                Rastreio.remover(this, n);
                JSONObject r = new JSONObject(ler(c.getInputStream()));
                if (!r.optBoolean("rastrear", true)) {  // o administrador desligou o rastreamento deste celular
                    desligar();
                    return;
                }
                int novo = r.optInt("intervalo", intervalo);
                if (novo >= 30 && novo != intervalo) {
                    intervalo = novo;
                    p.edit().putInt("intervalo", novo).apply();
                    relogio.post(this::pedirLocalizacao);
                }
                if (fila.length() > n) relogio.post(this::enviar);   // ainda tem posições guardadas sem internet
            } catch (Exception e) {
                // sem internet: as posições ficam guardadas
            } finally {
                if (c != null) c.disconnect();
            }
        });
    }

    private static String ler(InputStream in) throws java.io.IOException {
        ByteArrayOutputStream b = new ByteArrayOutputStream();
        byte[] buf = new byte[2048];
        int k;
        while ((k = in.read(buf)) > 0) b.write(buf, 0, k);
        return b.toString("UTF-8");
    }

    private void desligar() {
        Rastreio.prefs(this).edit().putBoolean("ativo", false).apply();
        relogio.post(this::stopSelf);
    }

    private Notification notificacao() {
        NotificationManager nm = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (nm != null && nm.getNotificationChannel(CANAL) == null) {
            NotificationChannel ch = new NotificationChannel(CANAL, "Localização ativa", NotificationManager.IMPORTANCE_LOW);
            ch.setDescription("Aviso fixo enquanto a localização está sendo enviada");
            ch.setShowBadge(false);
            nm.createNotificationChannel(ch);
        }
        Intent abrir = new Intent(this, MainActivity.class).putExtra("abrir_url", MainActivity.INICIO)
                .addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pi = PendingIntent.getActivity(this, 0, abrir, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        return new Notification.Builder(this, CANAL)
                .setSmallIcon(R.drawable.ic_notif)
                .setContentTitle("Localização ativa")
                .setContentText("Plasti Manaus envia a localização a cada " + (intervalo >= 60 ? (intervalo / 60) + " min" : intervalo + " s"))
                .setContentIntent(pi)
                .setOngoing(true)
                .setColor(0xFF0059A8)
                .build();
    }

    @Override
    public void onDestroy() {
        rodando = false;
        relogio.removeCallbacksAndMessages(null);
        if (lm != null) lm.removeUpdates(this);
        // o que ficou na fila vai na próxima vez que a rota ligar o serviço
        envio.shutdown();
        if (trava != null && trava.isHeld()) trava.release();
        super.onDestroy();
    }

    // necessários em Android 9 e anteriores
    @Override public void onStatusChanged(String p, int s, Bundle b) { }
    @Override public void onProviderEnabled(String p) { pedirLocalizacao(); }
    @Override public void onProviderDisabled(String p) { }
}
