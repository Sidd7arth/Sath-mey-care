package org.caresaar.reminders;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.net.Uri;
import android.os.Build;
import android.provider.Settings;

import io.flutter.embedding.engine.plugins.FlutterPlugin;
import io.flutter.embedding.engine.plugins.activity.ActivityAware;
import io.flutter.embedding.engine.plugins.activity.ActivityPluginBinding;
import io.flutter.plugin.common.MethodCall;
import io.flutter.plugin.common.MethodChannel;
import io.flutter.plugin.common.PluginRegistry.NewIntentListener;

import java.util.UUID;

public final class AlarmPlugin implements FlutterPlugin, ActivityAware, NewIntentListener {
    private Context context;
    private ActivityPluginBinding activityBinding;
    private MethodChannel channel;
    private String tappedId;
    private ReminderVoice voice;

    @Override
    public void onAttachedToEngine(FlutterPluginBinding binding) {
        context = binding.getApplicationContext();
        voice = new ReminderVoice(context);
        channel = new MethodChannel(binding.getBinaryMessenger(), "org.caresaar.reminders/alarm");
        channel.setMethodCallHandler(this::onMethodCall);
    }

    @Override
    public void onDetachedFromEngine(FlutterPluginBinding binding) {
        voice.stop();
        channel.setMethodCallHandler(null);
        channel = null;
    }

    @Override
    public void onAttachedToActivity(ActivityPluginBinding binding) {
        activityBinding = binding;
        binding.addOnNewIntentListener(this);
        onNewIntent(binding.getActivity().getIntent());
    }

    @Override
    public void onDetachedFromActivity() {
        voice.stop();
        if (activityBinding != null) {
            activityBinding.removeOnNewIntentListener(this);
            activityBinding = null;
        }
    }

    @Override
    public void onDetachedFromActivityForConfigChanges() {
        onDetachedFromActivity();
    }

    @Override
    public void onReattachedToActivityForConfigChanges(ActivityPluginBinding binding) {
        onAttachedToActivity(binding);
    }

    @Override
    public boolean onNewIntent(Intent intent) {
        if (intent == null || !ReminderAlarmReceiver.ACTION_OPEN.equals(intent.getAction())) {
            return false;
        }
        String id = intent.getStringExtra(ReminderAlarmReceiver.EXTRA_ID);
        if (!validId(id)) {
            return false;
        }
        intent.removeExtra(ReminderAlarmReceiver.EXTRA_ID);
        tappedId = id;
        if (channel != null) {
            channel.invokeMethod("notificationTap", null);
        }
        return true;
    }

    private static boolean validId(String id) {
        if (id == null) {
            return false;
        }
        try {
            return UUID.fromString(id).toString().equals(id);
        } catch (IllegalArgumentException ex) {
            return false;
        }
    }

    private Activity activity() {
        if (activityBinding == null) {
            throw new IllegalStateException("Android activity is unavailable.");
        }
        return activityBinding.getActivity();
    }

    private void onMethodCall(MethodCall call, MethodChannel.Result result) {
        try {
            switch (call.method) {
                case "status": {
                    String id = call.argument("id");
                    if (!validId(id)) {
                        throw new IllegalArgumentException("An occurrence ID is required.");
                    }
                    result.success(ReminderAlarmReceiver.status(context, id));
                    break;
                }
                case "register": {
                    String id = call.argument("id");
                    String utc = call.argument("scheduledAtUtc");
                    String path = call.argument("databasePath");
                    Number trigger = call.argument("triggerAtMs");
                    if (!validId(id) || utc == null || path == null || trigger == null) {
                        throw new IllegalArgumentException("An occurrence and its saved time are required.");
                    }
                    result.success(ReminderAlarmReceiver.register(
                            context, id, trigger.longValue(), utc, path));
                    break;
                }
                case "cancel": {
                    String id = call.argument("id");
                    if (!validId(id)) throw new IllegalArgumentException("Invalid occurrence.");
                    ReminderAlarmReceiver.cancel(context, id);
                    result.success(null);
                    break;
                }
                case "playClip":
                    voice.playFile(call.argument("path"), result);
                    break;
                case "systemSpeech":
                    voice.speak(call.argument("text"), call.argument("language"), result);
                    break;
                case "stopVoice":
                    voice.stop();
                    result.success(null);
                    break;
                case "requestNotifications":
                    if (Build.VERSION.SDK_INT >= 33) {
                        activity().requestPermissions(
                                new String[]{Manifest.permission.POST_NOTIFICATIONS}, 4201);
                    }
                    result.success(null);
                    break;
                case "notificationSettings":
                    Intent settings = Build.VERSION.SDK_INT >= 26
                            ? new Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS)
                                .putExtra(Settings.EXTRA_APP_PACKAGE, context.getPackageName())
                            : new Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
                                .setData(Uri.fromParts("package", context.getPackageName(), null));
                    activity().startActivity(settings);
                    result.success(null);
                    break;
                case "exactAlarmSettings":
                    if (Build.VERSION.SDK_INT >= 31) {
                        activity().startActivity(new Intent(
                                Settings.ACTION_REQUEST_SCHEDULE_EXACT_ALARM,
                                Uri.fromParts("package", context.getPackageName(), null)));
                    }
                    result.success(null);
                    break;
                case "takeTap":
                    result.success(tappedId);
                    tappedId = null;
                    break;
                default:
                    result.notImplemented();
            }
        } catch (RuntimeException ex) {
            result.error("android_alarm_error", "Android could not complete the alarm request.", null);
        }
    }
}
