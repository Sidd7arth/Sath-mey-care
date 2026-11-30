package org.caresaar.reminders;

import android.Manifest;
import android.app.AlarmManager;
import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteException;
import android.net.Uri;
import android.os.Build;

import java.io.File;
import java.io.IOException;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Map;
import java.util.Set;

public final class ReminderAlarmReceiver extends BroadcastReceiver {
    static final String CHANNEL = "caresaar_demo_reminders";
    static final String ACTION_OPEN = "org.caresaar.reminders.OPEN";
    static final String EXTRA_ID = "org.caresaar.reminders.OCCURRENCE_ID";
    private static final String ACTION_FIRE = "org.caresaar.reminders.FIRE";
    private static final String DATABASE = "reminder-demo/reminders.sqlite3";
    private static final String ALARM_IDS = "occurrence_ids";

    private static SharedPreferences preferences(Context context) {
        return context.getSharedPreferences("caresaar_demo_alarm", Context.MODE_PRIVATE);
    }

    private static String key(String id, String field) {
        return id + "." + field;
    }

    private static Set<String> registeredIds(SharedPreferences saved) {
        return new HashSet<>(saved.getStringSet(ALARM_IDS, new HashSet<>()));
    }

    private static AlarmManager alarms(Context context) {
        return context.getSystemService(AlarmManager.class);
    }

    static boolean exactAccess(Context context) {
        return Build.VERSION.SDK_INT < 31 || alarms(context).canScheduleExactAlarms();
    }

    static String notificationState(Context context) {
        NotificationManager manager = context.getSystemService(NotificationManager.class);
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel channel = new NotificationChannel(
                    CHANNEL, "Caresaar reminders", NotificationManager.IMPORTANCE_HIGH);
            channel.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
            manager.createNotificationChannel(channel);
        }
        if (Build.VERSION.SDK_INT >= 33 && context.checkSelfPermission(
                Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            return "permission_blocked";
        }
        if (!manager.areNotificationsEnabled()) {
            return "app_blocked";
        }
        if (Build.VERSION.SDK_INT >= 26
                && manager.getNotificationChannel(CHANNEL).getImportance()
                == NotificationManager.IMPORTANCE_NONE) {
            return "channel_blocked";
        }
        return "ready";
    }

    private static PendingIntent pendingAlarm(Context context, String id, int lookupFlag) {
        Intent fire = new Intent(context, ReminderAlarmReceiver.class).setAction(ACTION_FIRE)
                .setData(Uri.fromParts("caresaar-reminder", id, null));
        return PendingIntent.getBroadcast(context, 0, fire,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_ONE_SHOT | lookupFlag);
    }

    static Map<String, Object> status(Context context, String id) {
        SharedPreferences saved = preferences(context);
        Map<String, Object> state = new HashMap<>();
        state.put("notifications", notificationState(context));
        boolean exactAccess = exactAccess(context);
        String mode = null;
        state.put("exactAccess", exactAccess);
        if (registeredIds(saved).contains(id)) {
            mode = saved.getString(key(id, "mode"), null);
            state.put("mode", mode);
            state.put("triggerAtMs", saved.getLong(key(id, "trigger"), 0));
            if (saved.contains(key(id, "postedAtMs"))) {
                state.put("postedAtMs", saved.getLong(key(id, "postedAtMs"), 0));
            }
        }
        state.put("registered", pendingAlarm(context, id, PendingIntent.FLAG_NO_CREATE) != null
                && mode != null && (exactAccess || !mode.equals("exact")));
        return state;
    }

    static String register(Context context, String id, long trigger, String utc, String path) {
        if (trigger <= System.currentTimeMillis() || !isApproved(context, id, utc, path)) {
            throw new IllegalArgumentException("A future approved occurrence is required.");
        }
        SharedPreferences saved = preferences(context);
        if (trigger != saved.getLong(key(id, "trigger"), 0)) {
            context.getSystemService(NotificationManager.class).cancel(id, 1);
        }
        Set<String> ids = registeredIds(saved);
        ids.add(id);
        if (!saved.edit().putStringSet(ALARM_IDS, ids)
                .putString(key(id, "utc"), utc).putLong(key(id, "trigger"), trigger)
                .putString(key(id, "path"), path).remove(key(id, "postedAtMs"))
                .remove(key(id, "mode")).commit()) {
            throw new IllegalStateException("Could not persist Android alarm registration.");
        }
        PendingIntent pending = pendingAlarm(context, id, PendingIntent.FLAG_UPDATE_CURRENT);
        String mode = "inexact";
        try {
            if (exactAccess(context)) {
                alarms(context).setExactAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, trigger, pending);
                mode = "exact";
            }
        } catch (SecurityException ex) {
            // Exact-alarm access can change between the permission check and registration.
        }
        if (mode.equals("inexact")) {
            alarms(context).setAndAllowWhileIdle(AlarmManager.RTC_WAKEUP, trigger, pending);
        }
        saved.edit().putString(key(id, "mode"), mode).apply();
        return mode;
    }

    static void cancel(Context context, String id) {
        PendingIntent pending = pendingAlarm(context, id, PendingIntent.FLAG_NO_CREATE);
        if (pending != null) {
            alarms(context).cancel(pending);
            pending.cancel();
        }
        context.getSystemService(NotificationManager.class).cancel(id, 1);
        SharedPreferences saved = preferences(context);
        Set<String> ids = registeredIds(saved);
        ids.remove(id);
        saved.edit().putStringSet(ALARM_IDS, ids).remove(key(id, "utc"))
                .remove(key(id, "trigger")).remove(key(id, "path"))
                .remove(key(id, "postedAtMs")).remove(key(id, "mode")).apply();
    }

    private static boolean isApproved(Context context, String id, String utc, String path) {
        try {
            File database = new File(path).getCanonicalFile();
            String dataDir = new File(context.getApplicationInfo().dataDir).getCanonicalPath();
            String canonical = database.getPath();
            if (!canonical.startsWith(dataDir + File.separator) || !database.isFile()) {
                return false;
            }
            String relative = canonical.substring(dataDir.length() + 1);
            boolean demo = relative.endsWith(File.separator + DATABASE);
            boolean account = relative.matches(
                    "(?:.*/)?accounts/[0-9a-f]{64}/[0-9a-f-]{36}/caresaar_local\\.db");
            if (!demo && !account) {
                return false;
            }
            try (SQLiteDatabase db = SQLiteDatabase.openDatabase(database.getPath(), null,
                    SQLiteDatabase.OPEN_READONLY | SQLiteDatabase.NO_LOCALIZED_COLLATORS);
                 Cursor row = db.rawQuery(
                     "SELECT 1 FROM reminder_events AS r JOIN medication_schedules AS s "
                     + "ON r.schedule_id = s.id WHERE r.id = ? AND COALESCE(r.snoozed_until_utc, r.scheduled_at_utc) = ? "
                     + "AND r.patient_id = s.patient_id AND s.is_active = 1 "
                     + "AND s.confirmed_at_utc IS NOT NULL AND r.status IN ('PENDING', 'SNOOZED') "
                     + (demo ? "AND r.patient_id = 'reminder-demo-patient'" : ""),
                     new String[] {id, utc})) {
                return row.moveToFirst();
            }
        } catch (IOException | SQLiteException ex) {
            return false;
        }
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        SharedPreferences saved = preferences(context);
        if (Intent.ACTION_BOOT_COMPLETED.equals(intent.getAction())
                || Intent.ACTION_MY_PACKAGE_REPLACED.equals(intent.getAction())
                || AlarmManager.ACTION_SCHEDULE_EXACT_ALARM_PERMISSION_STATE_CHANGED
                        .equals(intent.getAction())) {
            for (String id : registeredIds(saved)) {
                restore(context, id, saved.getLong(key(id, "trigger"), 0),
                        saved.getString(key(id, "utc"), ""), saved.getString(key(id, "path"), ""));
            }
            restore(context, saved.getString("id", ""), saved.getLong("trigger", 0),
                    saved.getString("utc", ""), saved.getString("path", ""));
            saved.edit().remove("id").remove("utc").remove("trigger").remove("path")
                    .remove("postedAtMs").remove("mode").apply();
            return;
        }
        Uri data = intent.getData();
        if (!ACTION_FIRE.equals(intent.getAction()) || data == null) {
            return;
        }
        String id = data.getSchemeSpecificPart();
        String utc = saved.getString(key(id, "utc"), "");
        String path = saved.getString(key(id, "path"), "");
        long trigger = saved.getLong(key(id, "trigger"), 0);
        if (!registeredIds(saved).contains(id) || saved.contains(key(id, "postedAtMs"))
                || trigger > System.currentTimeMillis() || !isApproved(context, id, utc, path)
                || !notificationState(context).equals("ready")) {
            return;
        }
        Intent launch = context.getPackageManager().getLaunchIntentForPackage(
                context.getPackageName());
        if (launch == null) {
            return;
        }
        launch.setAction(ACTION_OPEN).setData(Uri.fromParts("caresaar-reminder", id, null))
                .putExtra(EXTRA_ID, id)
                .addFlags(Intent.FLAG_ACTIVITY_CLEAR_TOP | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        PendingIntent content = PendingIntent.getActivity(context, 0, launch,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
        Notification.Builder notification = Build.VERSION.SDK_INT >= 26
                ? new Notification.Builder(context, CHANNEL)
                : new Notification.Builder(context).setPriority(Notification.PRIORITY_HIGH);
        notification.setSmallIcon(R.drawable.ic_reminder)
                .setContentTitle("Caresaar")
                .setContentText("Open Caresaar to view your reminder.")
                .setContentIntent(content)
                .setVisibility(Notification.VISIBILITY_PRIVATE)
                .setOnlyAlertOnce(true)
                .setAutoCancel(true);
        try {
            context.getSystemService(NotificationManager.class).notify(id, 1, notification.build());
            saved.edit().putLong(key(id, "postedAtMs"), System.currentTimeMillis()).apply();
        } catch (SecurityException ex) {
            // Notification access may have changed after the initial check.
        }
    }

    private static void restore(Context context, String id, long trigger, String utc, String path) {
        if (trigger > System.currentTimeMillis()) {
            try {
                register(context, id, trigger, utc, path);
            } catch (IllegalArgumentException | IllegalStateException | SecurityException ex) {
                // An inaccessible schedule can be checked in the foreground.
            }
        }
    }
}
