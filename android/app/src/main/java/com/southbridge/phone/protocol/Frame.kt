package com.southbridge.phone.protocol

import java.nio.ByteBuffer
import java.nio.ByteOrder

class ProtocolException(message: String) : Exception(message)

data class Frame(
    val msgType: Int,
    val channel: Int = 0,
    val flags: Int = Flags.NONE,
    val seq: Int = 0,
    val tsNs: Long = System.nanoTime(),
    val payload: ByteArray = ByteArray(0),
) {
    fun encode(): ByteArray {
        require(payload.size <= MAX_PAYLOAD) { "payload too large" }
        val buf = ByteBuffer.allocate(HEADER_SIZE + payload.size).order(ByteOrder.LITTLE_ENDIAN)
        buf.put(MAGIC[0])
        buf.put(MAGIC[1])
        buf.put(Protocol.VERSION.toByte())
        buf.put(msgType.toByte())
        buf.putShort(channel.toShort())
        buf.putShort(flags.toShort())
        buf.putInt(seq)
        buf.putLong(tsNs)
        buf.putInt(payload.size)
        buf.put(payload)
        return buf.array()
    }

    override fun equals(other: Any?): Boolean {
        if (this === other) return true
        if (other !is Frame) return false
        return msgType == other.msgType &&
            channel == other.channel &&
            flags == other.flags &&
            seq == other.seq &&
            tsNs == other.tsNs &&
            payload.contentEquals(other.payload)
    }

    override fun hashCode(): Int {
        var result = msgType
        result = 31 * result + channel
        result = 31 * result + flags
        result = 31 * result + seq
        result = 31 * result + tsNs.hashCode()
        result = 31 * result + payload.contentHashCode()
        return result
    }

    companion object {
        const val HEADER_SIZE = 24
        const val MAX_PAYLOAD = 16 * 1024 * 1024
        const val UDP_SAFE_PAYLOAD = 1400
        private val MAGIC = byteArrayOf('S'.code.toByte(), 'B'.code.toByte())

        fun decode(data: ByteArray, offset: Int = 0, length: Int = data.size - offset): Frame {
            if (length < HEADER_SIZE) throw ProtocolException("short header: $length")
            val buf = ByteBuffer.wrap(data, offset, length).order(ByteOrder.LITTLE_ENDIAN)
            if (buf.get() != MAGIC[0] || buf.get() != MAGIC[1]) throw ProtocolException("bad magic")
            val version = buf.get().toInt() and 0xFF
            if (version != Protocol.VERSION) throw ProtocolException("unsupported version: $version")
            val msgType = buf.get().toInt() and 0xFF
            val channel = buf.short.toInt() and 0xFFFF
            val flags = buf.short.toInt() and 0xFFFF
            val seq = buf.int
            val tsNs = buf.long
            val payloadLen = buf.int
            if (payloadLen < 0 || payloadLen > MAX_PAYLOAD) throw ProtocolException("bad payload_len")
            if (length != HEADER_SIZE + payloadLen) throw ProtocolException("payload length mismatch")
            val payload = ByteArray(payloadLen)
            buf.get(payload)
            return Frame(msgType, channel, flags, seq, tsNs, payload)
        }
    }
}

class StreamDecoder {
    private var buffer = ByteArray(16 * 1024)
    private var size = 0

    fun feed(data: ByteArray, length: Int = data.size): List<Frame> {
        if (length <= 0) return emptyList()
        ensureCapacity(size + length)
        System.arraycopy(data, 0, buffer, size, length)
        size += length
        val frames = mutableListOf<Frame>()
        var offset = 0
        while (size - offset >= Frame.HEADER_SIZE) {
            if (buffer[offset] != MAGIC_0 || buffer[offset + 1] != MAGIC_1) {
                throw ProtocolException("bad magic in stream")
            }
            val payloadLen = ByteBuffer.wrap(buffer, offset + 20, 4).order(ByteOrder.LITTLE_ENDIAN).int
            if (payloadLen < 0 || payloadLen > Frame.MAX_PAYLOAD) throw ProtocolException("bad payload_len")
            val total = Frame.HEADER_SIZE + payloadLen
            if (size - offset < total) break
            frames.add(Frame.decode(buffer, offset, total))
            offset += total
        }
        if (offset > 0) {
            System.arraycopy(buffer, offset, buffer, 0, size - offset)
            size -= offset
        }
        return frames
    }

    private fun ensureCapacity(required: Int) {
        if (required <= buffer.size) return
        var capacity = buffer.size
        while (capacity < required) capacity *= 2
        buffer = buffer.copyOf(capacity)
    }

    val pending: Int get() = size

    private companion object {
        private const val MAGIC_0 = 'S'.code.toByte()
        private const val MAGIC_1 = 'B'.code.toByte()
    }
}
