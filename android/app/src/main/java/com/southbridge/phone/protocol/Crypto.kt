package com.southbridge.phone.protocol

import java.io.ByteArrayOutputStream
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.security.SecureRandom
import javax.crypto.Cipher
import javax.crypto.Mac
import javax.crypto.spec.GCMParameterSpec
import javax.crypto.spec.SecretKeySpec

object Crypto {
    const val KEY_SIZE = 32
    const val SALT_SIZE = 4
    const val ENC_PREFIX_SIZE = SALT_SIZE + 8
    const val NONCE_SIZE = 12
    private const val GCM_TAG_BITS = 128
    private const val HKDF_INFO = "southbridge-session-v1"

    fun randomBytes(size: Int): ByteArray = ByteArray(size).also { SecureRandom().nextBytes(it) }

    fun hkdfSha256(salt: ByteArray, ikm: ByteArray, info: String, length: Int = KEY_SIZE): ByteArray =
        hkdfSha256(salt, ikm, info.toByteArray(Charsets.UTF_8), length)

    fun hkdfSha256(salt: ByteArray, ikm: ByteArray, info: ByteArray, length: Int): ByteArray {
        val mac = Mac.getInstance("HmacSHA256")
        mac.init(SecretKeySpec(salt, "HmacSHA256"))
        val prk = mac.doFinal(ikm)
        val infoBytes = info
        mac.init(SecretKeySpec(prk, "HmacSHA256"))
        mac.update(infoBytes)
        var t = mac.doFinal(byteArrayOf(0x01))
        val okm = ByteArrayOutputStream(length)
        okm.write(t)
        while (okm.size() < length) {
            mac.init(SecretKeySpec(prk, "HmacSHA256"))
            mac.update(t)
            mac.update(infoBytes)
            t = mac.doFinal(byteArrayOf((okm.size() + 1).toByte()))
            okm.write(t)
        }
        return okm.toByteArray().copyOf(length)
    }

    fun deriveSessionKey(psk: ByteArray, clientRandom: ByteArray, serverRandom: ByteArray): ByteArray {
        require(psk.isNotEmpty()) { "empty psk" }
        require(clientRandom.size == 32 && serverRandom.size == 32) { "randoms must be 32 bytes" }
        return hkdfSha256(psk, clientRandom + serverRandom, HKDF_INFO)
    }

    private const val PAIR_SALT = "southbridge-pair-v1"
    private const val PAIR_INFO = "southbridge-pair-psk-v1"

    fun derivePairKey(pairCode: String, clientRandom: ByteArray, serverRandom: ByteArray): ByteArray {
        require(clientRandom.size == 32 && serverRandom.size == 32) { "randoms must be 32 bytes" }
        return hkdfSha256(
            PAIR_SALT.toByteArray(Charsets.UTF_8),
            pairCode.toByteArray(Charsets.UTF_8),
            PAIR_INFO.toByteArray(Charsets.UTF_8) + clientRandom + serverRandom,
            KEY_SIZE,
        )
    }

    fun encrypt(key: ByteArray, salt: ByteArray, counter: Long, plaintext: ByteArray): ByteArray {
        return SessionAesGcm(key).encrypt(salt, counter, plaintext)
    }

    fun decrypt(key: ByteArray, blob: ByteArray): ByteArray {
        return SessionAesGcm(key).decrypt(blob)
    }

    /**
     * Thread-confined AES-GCM state reusing a single [SecretKeySpec], [Cipher],
     * and 12-byte IV scratch buffer across frames. Never share one instance across threads.
     */
    class SessionAesGcm(key: ByteArray) {
        val keyBytes: ByteArray = key.copyOf()
        private val keySpec = SecretKeySpec(keyBytes, "AES")
        private val cipher: Cipher = Cipher.getInstance("AES/GCM/NoPadding")
        private val iv = ByteArray(NONCE_SIZE)
        private val ivBuf = ByteBuffer.wrap(iv).order(ByteOrder.LITTLE_ENDIAN)

        fun encrypt(salt: ByteArray, counter: Long, plaintext: ByteArray): ByteArray {
            require(salt.size == SALT_SIZE)
            System.arraycopy(salt, 0, iv, 0, SALT_SIZE)
            ivBuf.putLong(SALT_SIZE, counter)
            cipher.init(Cipher.ENCRYPT_MODE, keySpec, GCMParameterSpec(GCM_TAG_BITS, iv))
            val ctLen = cipher.getOutputSize(plaintext.size)
            val out = ByteArray(ENC_PREFIX_SIZE + ctLen)
            System.arraycopy(salt, 0, out, 0, SALT_SIZE)
            ByteBuffer.wrap(out, SALT_SIZE, 8).order(ByteOrder.LITTLE_ENDIAN).putLong(counter)
            val written = cipher.doFinal(plaintext, 0, plaintext.size, out, ENC_PREFIX_SIZE)
            return if (written == ctLen) out else out.copyOf(ENC_PREFIX_SIZE + written)
        }

        fun decrypt(blob: ByteArray): ByteArray {
            require(blob.size >= ENC_PREFIX_SIZE + 16) { "ciphertext too short" }
            System.arraycopy(blob, 0, iv, 0, SALT_SIZE)
            val counter = ByteBuffer.wrap(blob, SALT_SIZE, 8).order(ByteOrder.LITTLE_ENDIAN).long
            ivBuf.putLong(SALT_SIZE, counter)
            cipher.init(Cipher.DECRYPT_MODE, keySpec, GCMParameterSpec(GCM_TAG_BITS, iv))
            return cipher.doFinal(blob, ENC_PREFIX_SIZE, blob.size - ENC_PREFIX_SIZE)
        }
    }

    fun sessionKeyOr(pskHex: String, clientRandom: ByteArray, serverRandomHex: String): ByteArray? {
        if (pskHex.isBlank()) return null
        val psk = hexToBytes(pskHex)
        val serverRandom = hexToBytes(serverRandomHex)
        if (serverRandom.size != 32) return null
        return deriveSessionKey(psk, clientRandom, serverRandom)
    }

    fun bytesToHex(data: ByteArray): String = data.joinToString("") { "%02x".format(it) }

    fun hexToBytes(hex: String): ByteArray {
        val clean = hex.trim()
        require(clean.length % 2 == 0) { "odd hex length" }
        return ByteArray(clean.length / 2) {
            Integer.parseInt(clean.substring(it * 2, it * 2 + 2), 16).toByte()
        }
    }
}
