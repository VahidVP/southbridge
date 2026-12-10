package com.southbridge.phone.biometrics

/**
 * Where a PC-issued biometric challenge gets shown.
 *
 * The challenge can only be answered with a fingerprint prompt, which needs a
 * live [androidx.fragment.app.FragmentActivity]. The service may receive a
 * challenge while the app is backgrounded, so the nonce parks here until an
 * activity registers itself (or is launched by the pending intent).
 */
interface AuthHost {
    fun launchPrompt(nonce: ByteArray, responder: (Int, ByteArray?) -> Unit)
}

object AuthBridge {
    @Volatile
    var host: AuthHost? = null
        set(value) {
            field = value
            if (value != null) consumePending()
        }

    @Volatile
    private var pendingNonce: ByteArray? = null

    @Volatile
    private var pendingResponder: ((Int, ByteArray?) -> Unit)? = null

    /** True when an activity answered immediately, false when the request parked. */
    fun submit(nonce: ByteArray, responder: (Int, ByteArray?) -> Unit): Boolean {
        val current = host ?: run {
            pendingNonce = nonce
            pendingResponder = responder
            return false
        }
        current.launchPrompt(nonce, responder)
        return true
    }

    private fun consumePending() {
        val nonce = pendingNonce ?: return
        val responder = pendingResponder ?: return
        pendingNonce = null
        pendingResponder = null
        host?.launchPrompt(nonce, responder)
    }

    /** Activity going to the background: park until the next foreground. */
    fun detachHost(previous: AuthHost) {
        if (host === previous) host = null
    }
}
