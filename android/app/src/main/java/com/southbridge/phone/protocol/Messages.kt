package com.southbridge.phone.protocol

object MsgType {
    const val HELLO = 0x01
    const val WELCOME = 0x02
    const val HEARTBEAT = 0x03
    const val BYE = 0x04
    const val CONFIG = 0x05
    const val BIOMETRIC_CHALLENGE = 0x10
    const val BIOMETRIC_RESPONSE = 0x11
    const val BIOMETRIC_RESULT = 0x12
    const val IMU_SAMPLE = 0x20
    const val POINTER_DELTA = 0x21
    const val VIDEO_FRAME = 0x30
    const val AUDIO_PCM = 0x31
    const val GPS_NMEA = 0x40
    const val LIGHT_LUX = 0x41
    const val MACRO_EVENT = 0x50
    const val TELEMETRY = 0x51
    const val TEXT = 0x52
    const val CLIPBOARD_TEXT = 0x53
    const val CLIPBOARD_IMAGE = 0x54
    const val FILE_OFFER = 0x55
    const val FILE_CHUNK = 0x56
    const val FILE_END = 0x57
    const val FILE_RESULT = 0x58
    const val POWER = 0x59
    const val POWER_RESULT = 0x5A
    const val KEYSTROKES = 0x5B
    const val VOLUME_SET = 0x5C
    const val MONITOR_FRAME = 0x60
    const val MONITOR_TOUCH = 0x61
    const val MONITOR_CTRL = 0x62
    const val MONITOR_CURSOR = 0x63
    const val VOLUME_STATE = 0x64
    const val ERROR = 0x7E
}

object Channel {
    const val CONTROL = 0x0000
    const val BIOMETRIC = 0x0001
    const val MOTION = 0x0010
    const val VIDEO = 0x0020
    const val AUDIO = 0x0021
    const val GPS = 0x0030
    const val AMBIENT = 0x0031
    const val MACRO = 0x0040
    const val TELEMETRY = 0x0041
    const val MONITOR = 0x0050
    const val CLIPBOARD = 0x0060
    const val FILES = 0x0070
    const val POWER = 0x0080
}

object Flags {
    const val NONE = 0
    const val NEEDS_ACK = 1 shl 0
    const val REPLY = 1 shl 1
    const val ENCRYPTED = 1 shl 2
    const val FRAGMENT = 1 shl 3
    const val KEY_EXCHANGE = 1 shl 4
}

object BioStatus {
    const val OK = 0
    const val FAIL = 1
    const val TIMEOUT = 2
    const val UNAVAILABLE = 3
}

object Protocol {
    const val VERSION = 1
    const val MDNS_TYPE = "_southbridge._tcp.local."
    const val DEFAULT_TCP_PORT = 8710
    const val DEFAULT_UDP_PORT = 8711
}
