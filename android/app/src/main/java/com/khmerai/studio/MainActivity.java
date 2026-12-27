package com.khmerai.studio;

import android.app.Activity;
import android.os.Bundle;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient.FileChooserParams;
import android.content.Intent;
import android.net.ConnectivityManager;
import android.net.Network;
import android.net.NetworkCapabilities;
import android.content.Context;
import android.graphics.Color;
import android.view.View;
import android.widget.TextView;
import android.widget.FrameLayout;
import android.widget.Toast;

public class MainActivity extends Activity {
    private WebView webView;
    private TextView networkStatus;
    private ValueCallback<android.net.Uri[]> uploadCallback;\n    private static final int FILE_CHOOSER_REQUEST = 412;\n    private ConnectivityManager connectivity;
    private ConnectivityManager.NetworkCallback networkCallback;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        FrameLayout root = new FrameLayout(this);
        webView = new WebView(this);
        WebSettings settings = webView.getSettings();
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setMediaPlaybackRequiresUserGesture(true);
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(false);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        webView.setBackgroundColor(Color.rgb(9,13,24));
        webView.setWebViewClient(new WebViewClient());
        webView.setWebChromeClient(new WebChromeClient() {\n            @Override public boolean onShowFileChooser(WebView view, ValueCallback<android.net.Uri[]> callback, FileChooserParams params) {\n                if (uploadCallback != null) uploadCallback.onReceiveValue(null);\n                uploadCallback = callback;\n                Intent intent = params.createIntent();\n                try { startActivityForResult(intent, FILE_CHOOSER_REQUEST); }\n                catch (Exception e) { uploadCallback = null; callback.onReceiveValue(null); return false; }\n                return true;\n            }\n        });
        root.addView(webView, new FrameLayout.LayoutParams(-1,-1));

        networkStatus = new TextView(this);
        networkStatus.setTextColor(Color.WHITE);
        networkStatus.setTextSize(12);
        networkStatus.setPadding(24,12,24,12);
        networkStatus.setBackgroundColor(0xCC183B46);
        FrameLayout.LayoutParams badge = new FrameLayout.LayoutParams(-2,-2);
        badge.topMargin = 20;
        badge.leftMargin = 16;
        root.addView(networkStatus, badge);
        setContentView(root);
        webView.loadUrl(BuildConfig.STUDIO_URL);
        monitorNetwork();
    }

    private void monitorNetwork() {
        connectivity = (ConnectivityManager)getSystemService(Context.CONNECTIVITY_SERVICE);
        networkCallback = new ConnectivityManager.NetworkCallback() {
            private void update() {
                runOnUiThread(() -> {
                    boolean online = false;
                    Network n = connectivity.getActiveNetwork();
                    NetworkCapabilities caps = n == null ? null : connectivity.getNetworkCapabilities(n);
                    if (caps != null) online = caps.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET);
                    networkStatus.setText(online ? "● អ៊ីនធឺណិតកំពុងភ្ជាប់" : "● គ្មានអ៊ីនធឺណិត");
                    networkStatus.setBackgroundColor(online ? 0xCC17634B : 0xCC8A2638);
                });
            }
            @Override public void onAvailable(Network network) { update(); }
            @Override public void onLost(Network network) { update(); }
            @Override public void onCapabilitiesChanged(Network network, NetworkCapabilities caps) { update(); }
        };
        connectivity.registerDefaultNetworkCallback(networkCallback);
    }

    @Override protected void onActivityResult(int requestCode, int resultCode, Intent data) {\n        super.onActivityResult(requestCode, resultCode, data);\n        if (requestCode == FILE_CHOOSER_REQUEST && uploadCallback != null) {\n            android.net.Uri[] result = (resultCode == RESULT_OK && data != null) ? FileChooserParams.parseResult(resultCode, data) : null;\n            uploadCallback.onReceiveValue(result);\n            uploadCallback = null;\n        }\n    }\n\n    @Override public void onBackPressed() {
        if (webView != null && webView.canGoBack()) webView.goBack();
        else super.onBackPressed();
    }

    @Override protected void onDestroy() {
        if (connectivity != null && networkCallback != null) {
            try { connectivity.unregisterNetworkCallback(networkCallback); } catch (Exception ignored) {}
        }
        if (webView != null) webView.destroy();
        super.onDestroy();
    }
}
