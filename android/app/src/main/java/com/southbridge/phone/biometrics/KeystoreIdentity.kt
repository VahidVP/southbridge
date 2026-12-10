package com.southbridge.phone.biometrics

import android.os.Build
import android.security.keystore.KeyGenParameterSpec
import android.security.keystore.KeyProperties
import java.security.KeyPairGenerator
import java.security.KeyStore
import java.security.PublicKey
import java.security.Signature

class KeystoreIdentity {
    fun ensureKey(): String {
        val keyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        if (keyStore.containsAlias(KEY_ALIAS)) return exportPublicKeyHex()
        val generator = KeyPairGenerator.getInstance(KeyProperties.KEY_ALGORITHM_EC, ANDROID_KEYSTORE)
        val builder = KeyGenParameterSpec.Builder(
            KEY_ALIAS,
            KeyProperties.PURPOSE_SIGN or KeyProperties.PURPOSE_VERIFY,
        )
            .setDigests(KeyProperties.DIGEST_SHA256)
            .setKeySize(256)
            .setUserAuthenticationRequired(true)
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            builder.setUserAuthenticationParameters(
                0,
                KeyProperties.AUTH_BIOMETRIC_STRONG,
            )
        } else {
            @Suppress("DEPRECATION")
            builder.setUserAuthenticationValidityDurationSeconds(-1)
        }
        generator.initialize(builder.build())
        generator.generateKeyPair()
        return exportPublicKeyHex()
    }

    fun exportPublicKeyHex(): String {
        val keyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
        val entry = keyStore.getEntry(KEY_ALIAS, null) as KeyStore.PrivateKeyEntry
        val pub: PublicKey = entry.certificate.publicKey
        return CryptoHex.bytesToHex(pub.encoded)
    }

    fun createSignature(): Signature =
        Signature.getInstance("SHA256withECDSA").apply {
            val keyStore = KeyStore.getInstance(ANDROID_KEYSTORE).apply { load(null) }
            if (!keyStore.containsAlias(KEY_ALIAS)) {
                ensureKey()
            }
            val entry = keyStore.getEntry(KEY_ALIAS, null) as KeyStore.PrivateKeyEntry
            initSign(entry.privateKey)
        }

    fun signWith(signature: Signature, data: ByteArray): ByteArray {
        signature.update(data)
        return signature.sign()
    }

    companion object {
        const val KEY_ALIAS = "southbridge_auth"
        const val AUTH_CONTEXT = "southbridge-auth-v1"
        private const val ANDROID_KEYSTORE = "AndroidKeyStore"
    }
}

object CryptoHex {
    fun bytesToHex(data: ByteArray): String = data.joinToString("") { "%02x".format(it) }

    fun hexToBytes(hex: String): ByteArray {
        val clean = hex.trim()
        return ByteArray(clean.length / 2) {
            Integer.parseInt(clean.substring(it * 2, it * 2 + 2), 16).toByte()
        }
    }
}
