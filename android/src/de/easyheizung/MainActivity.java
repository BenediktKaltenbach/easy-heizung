package de.easyheizung;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.content.SharedPreferences;
import android.net.Uri;
import android.os.Bundle;
import android.text.InputType;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.EditText;

/** Zeigt die Web-App des Heizungs-Rechners. Dort liegt die ganze Logik. */
public class MainActivity extends Activity {
    /** Vorgabe beim ersten Start, in der App änderbar. */
    private static final String STANDARD = "http://192.168.0.10:8080";

    private WebView web;
    private SharedPreferences merker;
    private AlertDialog dialog;
    private boolean ausSpeicher, da;
    private final Runnable zuLangsam = () -> { if (!da) ohneVerbindung(); };

    @Override
    protected void onCreate(Bundle zustand) {
        super.onCreate(zustand);
        merker = getSharedPreferences("app", MODE_PRIVATE);
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setAllowFileAccess(false);
        s.setDomStorageEnabled(true); // dort merkt sich die Web-App die letzten Werte
        web.setWebViewClient(new Seite(this));
        web.setDownloadListener((url, agent, info, typ, laenge) -> extern(Uri.parse(url)));
        setContentView(web);
        lade();
    }

    private String adresse() {
        return merker.getString("adresse", STANDARD);
    }

    private void lade() {
        oeffne(false);
        web.postDelayed(zuLangsam, 6000);
    }

    private void oeffne(boolean speicher) {
        web.removeCallbacks(zuLangsam);
        ausSpeicher = speicher;
        da = false;
        web.getSettings().setCacheMode(speicher ? WebSettings.LOAD_CACHE_ONLY : WebSettings.LOAD_DEFAULT);
        web.loadUrl(adresse());
    }

    /** Erst die gemerkte Seite mit den letzten Werten zeigen. Gibt es keine, nachfragen. */
    private void ohneVerbindung() {
        if (!ausSpeicher) {
            oeffne(true);
        } else {
            web.loadUrl("about:blank");
            keineVerbindung();
        }
    }

    private void extern(Uri ziel) {
        try {
            startActivity(new Intent(Intent.ACTION_VIEW, ziel));
        } catch (ActivityNotFoundException kein) {
            // Kein Browser vorhanden, nichts zu tun
        }
    }

    private void keineVerbindung() {
        if (isFinishing() || dialog != null && dialog.isShowing()) return;
        dialog = new AlertDialog.Builder(this)
                .setTitle("Keine Verbindung")
                .setMessage("Bist du im richtigen WLAN?")
                .setCancelable(false)
                .setPositiveButton("Nochmal", (d, w) -> lade())
                .setNeutralButton("Adresse ändern", (d, w) -> adresseAendern())
                .setNegativeButton("Schließen", (d, w) -> finish())
                .show();
    }

    private void adresseAendern() {
        EditText feld = new EditText(this);
        feld.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        feld.setText(adresse());
        dialog = new AlertDialog.Builder(this)
                .setTitle("Adresse des Heizungs-Rechners")
                .setView(feld)
                .setCancelable(false)
                .setPositiveButton("Speichern", (d, w) -> {
                    String neu = feld.getText().toString().trim();
                    if (!neu.isEmpty() && !neu.contains("://")) neu = "http://" + neu;
                    merker.edit().putString("adresse", neu.isEmpty() ? STANDARD : neu).apply();
                    lade();
                })
                .setNegativeButton("Abbrechen", (d, w) -> lade())
                .show();
    }

    // Bewusst "static": Mit der versteckten Verbindung kommt d8 34 unter Java 21 nicht zurecht.
    private static class Seite extends WebViewClient {
        private final MainActivity app;

        Seite(MainActivity app) {
            this.app = app;
        }

        @Override
        public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest anfrage) {
            Uri ziel = anfrage.getUrl();
            if (ziel.getAuthority() != null && ziel.getAuthority().equals(Uri.parse(app.adresse()).getAuthority())) return false;
            app.extern(ziel);
            return true;
        }

        @Override
        public void onReceivedError(WebView v, WebResourceRequest anfrage, WebResourceError fehler) {
            if (anfrage.isForMainFrame() && !app.da) app.ohneVerbindung();
        }

        @Override
        public void onPageCommitVisible(WebView v, String url) {
            if (!url.startsWith("http")) return;
            app.da = true;
            v.removeCallbacks(app.zuLangsam);
        }

        @Override
        public void onPageFinished(WebView v, String url) {
            // Die Seite steht. Ab jetzt wieder normal laden, damit neue Werte kommen, sobald die Verbindung da ist.
            if (app.da) v.getSettings().setCacheMode(WebSettings.LOAD_DEFAULT);
        }
    }

    @Override
    protected void onDestroy() {
        if (dialog != null) dialog.dismiss();
        web.removeCallbacks(zuLangsam);
        web.destroy();
        super.onDestroy();
    }
}
