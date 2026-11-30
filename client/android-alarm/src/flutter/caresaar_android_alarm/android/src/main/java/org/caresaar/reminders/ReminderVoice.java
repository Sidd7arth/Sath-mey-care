package org.caresaar.reminders;

import android.content.Context;
import android.media.MediaPlayer;
import android.os.Handler;
import android.os.Looper;
import android.speech.tts.TextToSpeech;
import android.speech.tts.UtteranceProgressListener;
import android.speech.tts.Voice;

import java.io.File;
import java.io.IOException;
import java.util.Locale;
import java.util.Set;

import io.flutter.plugin.common.MethodChannel;

/** Holds playback resources only for the current foreground announcement. */
final class ReminderVoice {
    private final Context context;
    private final Handler main = new Handler(Looper.getMainLooper());
    private MethodChannel.Result current;
    private MediaPlayer player;
    private TextToSpeech tts;
    private final Runnable timeout = () -> finish(current, "failed");

    ReminderVoice(Context context) {
        this.context = context;
    }

    private void start(MethodChannel.Result result) {
        stop();
        current = result;
        main.postDelayed(timeout, 45000);
    }

    void stop() {
        finish(current, "stopped");
    }

    private void finish(MethodChannel.Result request, String outcome) {
        if (request == null || current != request) return;
        current = null;
        main.removeCallbacks(timeout);
        if (player != null) {
            player.release();
            player = null;
        }
        if (tts != null) {
            tts.stop();
            tts.shutdown();
            tts = null;
        }
        request.success(outcome);
    }

    void playFile(String path, MethodChannel.Result result) {
        start(result);
        try {
            File file = new File(path).getCanonicalFile();
            String root = new File(context.getApplicationInfo().dataDir).getCanonicalPath();
            String parent = file.getParent();
            boolean cache = parent != null && parent.startsWith(root + File.separator)
                    && (parent.endsWith("/reminder-demo/audio") || parent.matches(
                    ".*/accounts/[0-9a-f]{64}/[0-9a-f-]{36}/audio"));
            if (!cache || !file.isFile()
                    || !(file.getName().endsWith(".mp3") || file.getName().endsWith(".wav"))) {
                finish(result, "failed");
                return;
            }
            player = new MediaPlayer();
            player.setOnPreparedListener(p -> {
                if (current != result) return;
                try {
                    p.start();
                } catch (IllegalStateException ex) {
                    finish(result, "failed");
                }
            });
            player.setOnCompletionListener(p -> finish(result, "completed"));
            player.setOnErrorListener((p, what, extra) -> {
                finish(result, "failed");
                return true;
            });
            player.setDataSource(file.getPath());
            player.prepareAsync();
        } catch (IOException | RuntimeException ex) {
            finish(result, "failed");
        }
    }

    void speak(String text, String language, MethodChannel.Result result) {
        start(result);
        Locale locale = Locale.forLanguageTag("hi".equals(language) ? "hi-IN" : "en-IN");
        try {
            tts = new TextToSpeech(context, status -> main.post(() -> {
                if (current != result) return;
                try {
                    if (status != TextToSpeech.SUCCESS || !chooseOfflineVoice(locale)) {
                        finish(result, "failed");
                        return;
                    }
                    tts.setOnUtteranceProgressListener(new UtteranceProgressListener() {
                        public void onStart(String id) {}
                        public void onDone(String id) {
                            main.post(() -> finish(result, "completed"));
                        }
                        public void onError(String id) {
                            main.post(() -> finish(result, "failed"));
                        }
                    });
                    if (tts.speak(text, TextToSpeech.QUEUE_FLUSH, null, "reminder")
                            != TextToSpeech.SUCCESS) finish(result, "failed");
                } catch (RuntimeException ex) {
                    finish(result, "failed");
                }
            }));
        } catch (RuntimeException ex) {
            finish(result, "failed");
        }
    }

    private boolean chooseOfflineVoice(Locale locale) {
        if (tts.isLanguageAvailable(locale) < TextToSpeech.LANG_AVAILABLE) return false;
        Set<Voice> voices = tts.getVoices();
        if (voices == null) return false;
        Voice selected = null;
        for (Voice voice : voices) {
            if (!voice.getLocale().getLanguage().equals(locale.getLanguage())
                    || voice.isNetworkConnectionRequired()
                    || (voice.getFeatures() != null && voice.getFeatures()
                        .contains(TextToSpeech.Engine.KEY_FEATURE_NOT_INSTALLED))) continue;
            selected = voice;
            if (voice.getLocale().equals(locale)) break;
        }
        return selected != null && tts.setVoice(selected) == TextToSpeech.SUCCESS;
    }
}
