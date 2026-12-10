package com.southbridge.phone.protocol

import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.nio.file.Files
import java.nio.file.Paths

class FramingTest {

    private fun loadVectors(): Map<String, Any> {
        val candidates = listOf(
            Paths.get("..", "..", "protocol", "test_vectors.json"),
            Paths.get("protocol", "test_vectors.json"),
            Paths.get(System.getProperty("vectors.dir", "."), "test_vectors.json"),
        )
        val path = candidates.firstOrNull { Files.exists(it) }
            ?: error("test_vectors.json not found; set -Dvectors.dir=")
        val text = String(Files.readAllBytes(path))
        return JsonMini.parse(text)
    }

    @Test
    fun headerSizeIs24() {
        assertEquals(24, Frame.HEADER_SIZE)
    }

    @Test
    fun knownFrameHexMatchesSpec() {
        @Suppress("UNCHECKED_CAST")
        val vec = loadVectors()["frame_hello"] as Map<String, Any>
        val payload = hex(vec["payload_hex"] as String)
        val frame = Frame(
            msgType = (vec["msg_type"] as Number).toInt(),
            channel = (vec["channel"] as Number).toInt(),
            flags = (vec["flags"] as Number).toInt(),
            seq = (vec["seq"] as Number).toInt(),
            tsNs = (vec["ts_ns"] as Number).toLong(),
            payload = payload,
        )
        assertEquals(vec["frame_hex"] as String, bytesToHex(frame.encode()))
    }

    @Test
    fun decodeRoundtrip() {
        @Suppress("UNCHECKED_CAST")
        val vectors = loadVectors()
        for (key in listOf("frame_hello", "frame_imu")) {
            @Suppress("UNCHECKED_CAST")
            val vec = vectors[key] as Map<String, Any>
            val frame = Frame.decode(hex(vec["frame_hex"] as String))
            assertEquals((vec["msg_type"] as Number).toInt(), frame.msgType)
            assertEquals((vec["channel"] as Number).toInt(), frame.channel)
            assertEquals((vec["flags"] as Number).toInt(), frame.flags)
            assertEquals((vec["seq"] as Number).toInt(), frame.seq)
            assertEquals((vec["ts_ns"] as Number).toLong(), frame.tsNs)
            assertArrayEquals(hex(vec["payload_hex"] as String), frame.payload)
        }
    }

    @Test
    fun streamDecoderHandlesPartialReads() {
        val a = Frame(MsgType.HEARTBEAT, 0, Flags.NONE, 1, 1L, byteArrayOf(1, 2, 3)).encode()
        val b = Frame(MsgType.TEXT, 0, Flags.NONE, 2, 2L, "hello".toByteArray()).encode()
        val dec = StreamDecoder()
        assertTrue(dec.feed(a.copyOfRange(0, 10)).isEmpty())
        assertEquals(1, dec.feed(a.copyOfRange(10, a.size)).size)
        val headB = b.copyOfRange(0, 7)
        assertEquals(0, dec.feed(headB).size)
        assertEquals(1, dec.feed(b.copyOfRange(7, b.size)).size)
        assertEquals(0, dec.feed(a.copyOfRange(0, 5)).size)
        assertEquals(1, dec.feed(a.copyOfRange(5, a.size)).size)
        val scratch = ByteArray(b.size + 16)
        System.arraycopy(b, 0, scratch, 0, b.size)
        val decoded = dec.feed(scratch, b.size)
        assertEquals(1, decoded.size)
        assertEquals("hello", String(decoded[0].payload, Charsets.UTF_8))
    }

    @Test
    fun sessionAesGcmReusesCipherAcrossFrames() {
        val key = Crypto.randomBytes(Crypto.KEY_SIZE)
        val salt = Crypto.randomBytes(Crypto.SALT_SIZE)
        val enc = Crypto.SessionAesGcm(key)
        val dec = Crypto.SessionAesGcm(key)
        for (counter in 0L until 10L) {
            val plain = "frame-$counter".toByteArray(Charsets.UTF_8)
            val blob = enc.encrypt(salt, counter, plain)
            assertArrayEquals(plain, dec.decrypt(blob))
        }
    }

    @Test
    fun rejectsBadMagic() {
        val raw = hex((loadVectors()["frame_hello"] as Map<String, Any>)["frame_hex"] as String)
        raw[0] = 0
        try {
            Frame.decode(raw)
            fail("bad magic accepted")
        } catch (_: ProtocolException) {
        }
    }

    @Test
    fun sessionKeyMatchesVector() {
        @Suppress("UNCHECKED_CAST")
        val vec = loadVectors()["session"] as Map<String, Any>
        val key = Crypto.deriveSessionKey(
            hex(vec["psk_hex"] as String),
            hex(vec["client_random_hex"] as String),
            hex(vec["server_random_hex"] as String),
        )
        assertEquals(vec["session_key_hex"] as String, bytesToHex(key))
    }

    @Test
    fun pairKeyMatchesVector() {
        @Suppress("UNCHECKED_CAST")
        val vec = loadVectors()["pairing"] as Map<String, Any>
        val key = Crypto.derivePairKey(
            vec["pair_code"] as String,
            hex(vec["client_random_hex"] as String),
            hex(vec["server_random_hex"] as String),
        )
        assertEquals(vec["pair_key_hex"] as String, bytesToHex(key))
    }

    private fun hex(s: String): ByteArray {
        require(s.length % 2 == 0)
        return ByteArray(s.length / 2) { Integer.parseInt(s.substring(it * 2, it * 2 + 2), 16).toByte() }
    }

    private fun bytesToHex(data: ByteArray): String = data.joinToString("") { "%02x".format(it) }
}

object JsonMini {
    fun parse(text: String): Map<String, Any> {
        val root = text.trim()
        require(root.startsWith("{") && root.endsWith("}"))
        return parseObject(root)
    }

    private fun parseValue(s: String, start: Int): Pair<Any, Int> {
        var i = start
        while (i < s.length && s[i].isWhitespace()) i++
        return when (s[i]) {
            '{' -> parseObjectAt(s, i)
            '[' -> parseArrayAt(s, i)
            '"' -> {
                val end = s.indexOf('"', i + 1)
                s.substring(i + 1, end) to end + 1
            }
            else -> {
                var j = i
                while (j < s.length && s[j] !in ",}] \n\r\t") j++
                val tok = s.substring(i, j)
                val num: Any = when {
                    tok == "true" -> true
                    tok == "false" -> false
                    tok == "null" -> ""
                    tok.contains('.') || tok.contains('e', true) -> tok.toDouble()
                    else -> tok.toLong().let { if (it in Int.MIN_VALUE..Int.MAX_VALUE) it.toInt() else it }
                }
                num to j
            }
        }
    }

    private fun parseObject(s: String): Map<String, Any> {
        require(s.trim().startsWith("{"))
        val (obj, _) = parseObjectAt(s, s.indexOf('{'))
        @Suppress("UNCHECKED_CAST")
        return obj as Map<String, Any>
    }

    private fun parseObjectAt(s: String, start: Int): Pair<Map<String, Any>, Int> {
        val map = LinkedHashMap<String, Any>()
        var i = start + 1
        while (i < s.length) {
            while (i < s.length && (s[i].isWhitespace() || s[i] == ',')) i++
            if (i >= s.length || s[i] == '}') return map to i + 1
            if (s[i] != '"') throw IllegalArgumentException("expected key at $i")
            val keyEnd = s.indexOf('"', i + 1)
            val key = s.substring(i + 1, keyEnd)
            i = keyEnd + 1
            while (i < s.length && s[i] != ':') i++
            val (value, next) = parseValue(s, i + 1)
            map[key] = value
            i = next
        }
        throw IllegalArgumentException("unterminated object")
    }

    private fun parseArrayAt(s: String, start: Int): Pair<List<Any>, Int> {
        val list = mutableListOf<Any>()
        var i = start + 1
        while (i < s.length) {
            while (i < s.length && (s[i].isWhitespace() || s[i] == ',')) i++
            if (i >= s.length || s[i] == ']') return list to i + 1
            val (value, next) = parseValue(s, i)
            list.add(value)
            i = next
        }
        throw IllegalArgumentException("unterminated array")
    }
}
