package com.plastimanaus.motorista;

import android.app.job.JobInfo;
import android.app.job.JobParameters;
import android.app.job.JobScheduler;
import android.app.job.JobService;
import android.content.BroadcastReceiver;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;

/**
 * Mantém a localização ligada: a cada 15 minutos confere se o serviço está rodando e liga de novo se o Android
 * fechou. Também liga depois que o celular reinicia ou o app é atualizado (Vigia.Inicio).
 */
public class Vigia extends JobService {
    private static final int JOB = 77;

    static void agendar(Context c) {
        JobScheduler js = (JobScheduler) c.getSystemService(Context.JOB_SCHEDULER_SERVICE);
        if (js == null) return;
        for (JobInfo j : js.getAllPendingJobs()) if (j.getId() == JOB) return;
        js.schedule(new JobInfo.Builder(JOB, new ComponentName(c, Vigia.class))
                .setPeriodic(15 * 60 * 1000L)
                .setPersisted(true)
                .build());
    }

    @Override
    public boolean onStartJob(JobParameters p) {
        if (Rastreio.prefs(this).getBoolean("ativo", false) && !RastreioService.rodando) Rastreio.ligar(this);
        return false;
    }

    @Override
    public boolean onStopJob(JobParameters p) {
        return true;
    }

    /** Celular ligou de novo, ou o app foi atualizado: volta a mandar a localização. */
    public static class Inicio extends BroadcastReceiver {
        @Override
        public void onReceive(Context c, Intent i) {
            if (Rastreio.prefs(c).getBoolean("ativo", false)) {
                Rastreio.ligar(c);
                agendar(c);
            }
        }
    }
}
