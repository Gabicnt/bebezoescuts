package com.bugsappetit.bebezaocuts;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ProgressBar;
import android.widget.TextView;

import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import java.io.File;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Bebezão Cuts no Android: o backend Python (stdlib, fork Açoguibo) roda dentro do
 * app via Chaquopy, em 127.0.0.1:8765, e a interface abre na WebView.
 * Nada sai do celular — igual ao desktop/Termux.
 */
public class MainActivity extends Activity {
    private static final int FILE_CHOOSER = 42;
    private WebView webView;
    private ValueCallback<Uri[]> fileCallback;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        FrameLayout root = new FrameLayout(this);
        TextView loading = new TextView(this);
        loading.setText("Bebezão Cuts\nabrindo o editor local…");
        loading.setTextSize(20);
        loading.setPadding(64, 96, 64, 64);
        ProgressBar bar = new ProgressBar(this);
        FrameLayout.LayoutParams barLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        barLp.topMargin = 320;
        barLp.leftMargin = 64;
        root.addView(loading);
        root.addView(bar, barLp);
        setContentView(root);

        new Thread(() -> {
            try {
                if (!Python.isStarted()) {
                    Python.start(new AndroidPlatform(this));
                }
                String filesDir = getFilesDir().getAbsolutePath();
                String nativeDir = getApplicationInfo().nativeLibraryDir;
                // Sobe o servidor (main_android.start roda o server.py em thread).
                Python.getInstance().getModule("main_android")
                        .callAttr("start", filesDir, nativeDir);
                // Espera o servidor responder antes de abrir a WebView.
                for (int i = 0; i < 120; i++) {
                    try {
                        HttpURLConnection c = (HttpURLConnection)
                                new URL("http://127.0.0.1:8765/api/health").openConnection();
                        c.setConnectTimeout(500);
                        if (c.getResponseCode() == 200) break;
                    } catch (Exception ignored) {
                        Thread.sleep(500);
                    }
                }
                runOnUiThread(() -> showWebView(root));
            } catch (Exception e) {
                runOnUiThread(() -> loading.setText(
                        "Não consegui abrir o editor.\n\n" + e.getMessage()));
            }
        }).start();
    }

    private void showWebView(FrameLayout root) {
        webView = new WebView(this);
        webView.getSettings().setJavaScriptEnabled(true);
        webView.getSettings().setDomStorageEnabled(true);
        webView.getSettings().setMediaPlaybackRequiresUserGesture(false);
        // 60fps: aceleração de hardware + pré-raster fora da tela, sem
        // zoom de texto/controles que forçam relayout da página.
        webView.setLayerType(View.LAYER_TYPE_HARDWARE, null);
        webView.getSettings().setOffscreenPreRaster(true);
        webView.getSettings().setTextZoom(100);
        webView.getSettings().setBuiltInZoomControls(false);
        webView.getSettings().setDisplayZoomControls(false);
        webView.getSettings().setSupportZoom(false);
        webView.setOverScrollMode(View.OVER_SCROLL_NEVER);
        // Sem cache HTTP: a UI é local e muda a cada versão do APK;
        // cache velho = layout antigo (preview sobreposto) no celular.
        webView.getSettings().setCacheMode(WebSettings.LOAD_NO_CACHE);
        webView.clearCache(true);
        webView.setWebViewClient(new WebViewClient());
        webView.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onShowFileChooser(WebView view,
                                             ValueCallback<Uri[]> callback,
                                             FileChooserParams params) {
                fileCallback = callback;
                Intent intent = params.createIntent();
                // Áudio, vídeo, imagem, fonte e letra: aceita tudo que
                // a interface pede, com seleção múltipla p/ as mídias.
                intent.putExtra(Intent.EXTRA_ALLOW_MULTIPLE, true);
                try {
                    startActivityForResult(intent, FILE_CHOOSER);
                    return true;
                } catch (Exception e) {
                    fileCallback = null;
                    return false;
                }
            }
        });
        // Download do vídeo final: abre no navegador (o servidor local
        // continua de pé enquanto o app estiver aberto).
        webView.setDownloadListener((url, userAgent, disposition, mime, len) -> {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
            } catch (Exception ignored) {
            }
        });
        root.removeAllViews();
        root.addView(webView, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT,
                ViewGroup.LayoutParams.MATCH_PARENT));
        webView.loadUrl("http://127.0.0.1:8765/");
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FILE_CHOOSER && fileCallback != null) {
            Uri[] result = null;
            if (resultCode == RESULT_OK && data != null) {
                if (data.getClipData() != null) {
                    int n = data.getClipData().getItemCount();
                    result = new Uri[n];
                    for (int i = 0; i < n; i++) {
                        result[i] = data.getClipData().getItemAt(i).getUri();
                    }
                } else if (data.getData() != null) {
                    result = new Uri[]{data.getData()};
                }
            }
            fileCallback.onReceiveValue(result);
            fileCallback = null;
        }
    }

    @Override
    public void onBackPressed() {
        if (webView != null && webView.canGoBack()) {
            webView.goBack();
        } else {
            super.onBackPressed();
        }
    }
}
