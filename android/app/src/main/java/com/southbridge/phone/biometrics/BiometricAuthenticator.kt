package com.southbridge.phone.biometrics

import android.content.Context
import androidx.biometric.BiometricManager
import androidx.biometric.BiometricManager.Authenticators.BIOMETRIC_STRONG
import androidx.biometric.BiometricPrompt
import androidx.core.content.ContextCompat
import androidx.fragment.app.FragmentActivity
import com.southbridge.phone.protocol.BioStatus
import java.util.concurrent.Executor
import kotlin.coroutines.resume
import kotlinx.coroutines.suspendCancellableCoroutine

class BiometricAuthenticator(private val identity: KeystoreIdentity = KeystoreIdentity()) {

    fun canAuthenticate(context: Context): Int {
        val manager = BiometricManager.from(context)
        return manager.canAuthenticate(BIOMETRIC_STRONG)
    }

    fun isAvailable(context: Context): Boolean =
        canAuthenticate(context) == BiometricManager.BIOMETRIC_SUCCESS

    suspend fun signNonce(
        activity: FragmentActivity,
        nonce: ByteArray,
        title: String = "Southbridge authentication",
        subtitle: String = "Confirm on the phone to unlock the PC",
    ): Pair<Int, ByteArray?> =
        suspendCancellableCoroutine { continuation ->
            val executor: Executor = ContextCompat.getMainExecutor(activity)
            val signature = try {
                identity.createSignature()
            } catch (_: Exception) {
                if (continuation.isActive) continuation.resume(BioStatus.FAIL to null)
                return@suspendCancellableCoroutine
            }
            val cryptoObject = BiometricPrompt.CryptoObject(signature)
            val prompt = BiometricPrompt(
                activity,
                executor,
                object : BiometricPrompt.AuthenticationCallback() {
                    override fun onAuthenticationSucceeded(result: BiometricPrompt.AuthenticationResult) {
                        val crypto = result.cryptoObject?.signature ?: signature
                        val signed = try {
                            identity.signWith(crypto, nonce + KeystoreIdentity.AUTH_CONTEXT.toByteArray())
                        } catch (_: Exception) {
                            if (continuation.isActive) continuation.resume(BioStatus.FAIL to null)
                            return
                        }
                        if (continuation.isActive) continuation.resume(BioStatus.OK to signed)
                    }

                    override fun onAuthenticationError(errorCode: Int, errString: CharSequence) {
                        val status = when (errorCode) {
                            BiometricPrompt.ERROR_USER_CANCELED,
                            BiometricPrompt.ERROR_NEGATIVE_BUTTON,
                            BiometricPrompt.ERROR_CANCELED -> BioStatus.TIMEOUT
                            else -> BioStatus.FAIL
                        }
                        if (continuation.isActive) continuation.resume(status to null)
                    }

                    override fun onAuthenticationFailed() {
                        if (continuation.isActive) continuation.resume(BioStatus.FAIL to null)
                    }
                },
            )
            val promptInfo = BiometricPrompt.PromptInfo.Builder()
                .setTitle(title)
                .setSubtitle(subtitle)
                .setNegativeButtonText("Cancel")
                .setAllowedAuthenticators(BIOMETRIC_STRONG)
                .setConfirmationRequired(true)
                .build()
            prompt.authenticate(promptInfo, cryptoObject)
            continuation.invokeOnCancellation { prompt.cancelAuthentication() }
        }
}
