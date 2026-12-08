package com.plastimanaus.motorista;

import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.location.Location;

import org.json.JSONArray;
import org.json.JSONObject;

/** Preferências do rastreamento e a fila de posições ainda não enviadas (guarda sem internet). */
final class Rastreio {
    private static final int FILA_MAX = 3000;   // ~4 dias de posições a cada 2 min
    private static final Object TRAVA = new Object();

    private Rastreio() { }

    static SharedPreferences prefs(Context c) {
        return c.getApplicationContext().getSharedPreferences("rastreio", Context.MODE_PRIVATE);
    }

    static void ligar(Context c) {
        Intent i = new Intent(c, RastreioService.class);
        try {
            c.startForegroundService(i);
        } catch (Exception e) {
            // Android não deixou iniciar agora (app em segundo plano); tenta de novo quando a tela abrir
        }
    }

    static void guardar(Context c, Location l, float bateria) {
        try {
            JSONObject p = new JSONObject();
            p.put("lat", l.getLatitude());
            p.put("lon", l.getLongitude());
            p.put("t", l.getTime());
            if (l.hasSpeed()) p.put("vel", l.getSpeed());
            if (l.hasAccuracy()) p.put("prec", l.getAccuracy());
            if (bateria >= 0) p.put("bat", bateria);
            synchronized (TRAVA) {
                JSONArray fila = ler(c);
                fila.put(p);
                while (fila.length() > FILA_MAX) fila.remove(0);
                prefs(c).edit().putString("fila", fila.toString()).apply();
            }
        } catch (Exception ignorado) { }
    }

    static JSONArray ler(Context c) {
        synchronized (TRAVA) {
            try {
                return new JSONArray(prefs(c).getString("fila", "[]"));
            } catch (Exception e) {
                return new JSONArray();
            }
        }
    }

    /** Tira da fila as primeiras n posições (as que o servidor confirmou). */
    static void remover(Context c, int n) {
        synchronized (TRAVA) {
            JSONArray fila = ler(c), resto = new JSONArray();
            for (int i = n; i < fila.length(); i++) resto.put(fila.opt(i));
            prefs(c).edit().putString("fila", resto.toString()).apply();
        }
    }
}
