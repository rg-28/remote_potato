package com.remotepotato.app

import android.annotation.SuppressLint
import android.app.Activity
import android.content.ActivityNotFoundException
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.view.KeyEvent
import android.view.View
import android.view.WindowManager
import android.view.inputmethod.EditorInfo
import android.view.inputmethod.InputMethodManager
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.CheckBox
import android.widget.EditText
import android.widget.Toast
import com.google.zxing.integration.android.IntentIntegrator

/**
 * Thin wrapper around the Remote Potato phone web UI (served by the laptop server or the relay).
 *
 * Adds what a browser tab can't: a QR scanner, remembering the last URL, keeping the screen on,
 * and mapping the phone's hardware volume buttons to the laptop's volume.
 */
class MainActivity : Activity() {

    private lateinit var web: WebView
    private lateinit var setup: View
    private lateinit var urlInput: EditText
    private lateinit var volumeKeys: CheckBox
    private val prefs by lazy { getSharedPreferences("remote", MODE_PRIVATE) }

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        setContentView(R.layout.activity_main)
        web = findViewById(R.id.web)
        setup = findViewById(R.id.setup)
        urlInput = findViewById(R.id.url)
        volumeKeys = findViewById(R.id.volume_keys)

        configureWebView()

        volumeKeys.isChecked = prefs.getBoolean(KEY_VOLUME_KEYS, true)
        volumeKeys.setOnCheckedChangeListener { _, checked ->
            prefs.edit().putBoolean(KEY_VOLUME_KEYS, checked).apply()
        }
        findViewById<Button>(R.id.scan).setOnClickListener { startScan() }
        findViewById<Button>(R.id.open).setOnClickListener { open(urlInput.text.toString()) }
        urlInput.setOnEditorActionListener { _, actionId, _ ->
            if (actionId == EditorInfo.IME_ACTION_GO || actionId == EditorInfo.IME_ACTION_DONE) {
                open(urlInput.text.toString())
                true
            } else {
                false
            }
        }

        val saved = prefs.getString(KEY_URL, null)
        urlInput.setText(saved.orEmpty())
        if (saved != null) open(saved)
    }

    @SuppressLint("SetJavaScriptEnabled")
    private fun configureWebView() {
        web.settings.javaScriptEnabled = true
        web.settings.domStorageEnabled = true
        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val current = Uri.parse(view.url ?: return false)
                val target = request.url
                if (target.host == current.host && target.port == current.port) return false
                // Anything off-site opens in the real browser.
                try {
                    startActivity(Intent(Intent.ACTION_VIEW, target))
                } catch (_: ActivityNotFoundException) {
                }
                return true
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) {
                    showSetup(getString(R.string.load_error, request.url.host ?: request.url.toString()))
                }
            }
        }
    }

    private fun normalize(raw: String): String? {
        var s = raw.trim()
        if (s.isEmpty()) return null
        if (!s.contains("://")) s = "http://$s"
        val uri = Uri.parse(s)
        if (uri.scheme !in setOf("http", "https") || uri.host.isNullOrEmpty()) return null
        return s
    }

    private fun open(raw: String) {
        val url = normalize(raw)
        if (url == null) {
            Toast.makeText(this, R.string.bad_url, Toast.LENGTH_LONG).show()
            return
        }
        prefs.edit().putString(KEY_URL, url).apply()
        urlInput.setText(url)
        getSystemService(InputMethodManager::class.java)?.hideSoftInputFromWindow(urlInput.windowToken, 0)
        setup.visibility = View.GONE
        web.visibility = View.VISIBLE
        window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (web.url != url) web.loadUrl(url)
    }

    private fun showSetup(error: String? = null) {
        web.visibility = View.GONE
        setup.visibility = View.VISIBLE
        window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (error != null) Toast.makeText(this, error, Toast.LENGTH_LONG).show()
    }

    private fun startScan() {
        IntentIntegrator(this)
            .setDesiredBarcodeFormats(IntentIntegrator.QR_CODE)
            .setPrompt(getString(R.string.scan_prompt))
            .setBeepEnabled(false)
            .setOrientationLocked(false)
            .initiateScan()
    }

    @Deprecated("Activity result API needs androidx; this app has no androidx dependency.")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        val result = IntentIntegrator.parseActivityResult(requestCode, resultCode, data)
        if (result != null) {
            result.contents?.let { open(it) }
            return
        }
        @Suppress("DEPRECATION")
        super.onActivityResult(requestCode, resultCode, data)
    }

    override fun dispatchKeyEvent(event: KeyEvent): Boolean {
        if (web.visibility == View.VISIBLE && volumeKeys.isChecked) {
            val cmd = when (event.keyCode) {
                KeyEvent.KEYCODE_VOLUME_UP -> "volume_up"
                KeyEvent.KEYCODE_VOLUME_DOWN -> "volume_down"
                else -> null
            }
            if (cmd != null) {
                // Key repeat while held gives repeated ACTION_DOWNs, i.e. hold-to-repeat for free.
                if (event.action == KeyEvent.ACTION_DOWN) {
                    web.evaluateJavascript("window.remote && window.remote.send('$cmd')", null)
                }
                return true // swallow, so the phone's own volume doesn't change
            }
        }
        return super.dispatchKeyEvent(event)
    }

    @Deprecated("Predictive back isn't needed for a two-screen app.")
    override fun onBackPressed() {
        if (web.visibility == View.VISIBLE) {
            web.loadUrl("about:blank") // closes the WebSocket
            showSetup()
        } else {
            @Suppress("DEPRECATION")
            super.onBackPressed()
        }
    }

    override fun onResume() {
        super.onResume()
        web.onResume()
    }

    override fun onPause() {
        web.onPause()
        super.onPause()
    }

    override fun onDestroy() {
        web.destroy()
        super.onDestroy()
    }

    private companion object {
        const val KEY_URL = "url"
        const val KEY_VOLUME_KEYS = "volume_keys"
    }
}
